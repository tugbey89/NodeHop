"""
Direct server-to-server copies with SSH agent forwarding.

A copy between the two sides of a tab normally streams through this computer (see
TransferWorker._exec_relay). When the two servers can reach each other, it is much faster
to let one of them send the file to the other: the data then never crosses this
computer's (often slow) internet link.

How it works:
- One server (the "runner") runs ``ssh`` to the other one (the "target"). The runner has no
  password or key of its own for the target: the login is answered by this computer's SSH
  agent, forwarded over NodeHop's existing connection to the runner. No key or password is
  ever stored on a server, and the forwarding ends with the command.
- The target's host key is the one NodeHop already verified for its own connection; it is
  written to a temporary known_hosts file on the runner for that one command, so the
  runner's own known_hosts is never touched and a different machine answering at that
  address is refused.
- Before the first copy NodeHop checks once (per pair of connections) whether the source can
  reach the destination, then the other way round. When neither works, or a direct copy
  fails, the copy goes through this computer as before and resumes from what arrived.
"""
import shlex
import threading
import time
import weakref
from typing import Callable, Dict, Optional, Tuple

import paramiko

DIRECT_MIN_SIZE = 4 * 1024 * 1024  # smaller files: the ssh start-up costs more than relaying
PROBE_TIMEOUT = 25                 # seconds for one "can A log in to B" check
STALL_TIMEOUT = 90                 # direct copy with no progress for this long is given up
HOST_ALIAS = "nodehop-target"
MARK_NOAGENT = "NODEHOP_NO_AGENT"


class DirectUnavailable(Exception):
    """No direct route (or it broke): copy through this computer instead."""


def local_agent_keys() -> int:
    """Number of keys in this computer's SSH agent (0 = no agent or empty)."""
    try:
        return len(paramiko.Agent().get_keys())
    except Exception:  # noqa: BLE001
        return 0


def _site(conn) -> Dict:
    return getattr(conn, "current_site_info", None) or {}


def site_label(conn) -> str:
    info = _site(conn)
    return info.get("name") or info.get("host") or "server"


def _known_hosts_line(conn) -> Tuple[str, str]:
    """(known_hosts line, HostKeyAlgorithms) for the host key NodeHop verified for ``conn``."""
    trans = conn.get_transport()
    key = trans.get_remote_server_key() if trans is not None else None
    if key is None:
        raise DirectUnavailable("host key unknown")
    name = key.get_name()
    algos = "rsa-sha2-512,rsa-sha2-256" if name == "ssh-rsa" else name
    return f"{HOST_ALIAS} {name} {key.get_base64()}", algos


def _ssh_cmd(target) -> str:
    """``ssh`` invocation (run by the runner's /bin/sh) that logs in to ``target``.
    Expects the temporary known_hosts file in "$kh"."""
    info = _site(target)
    # The address actually dialled (a ~/.ssh/config alias resolves to its HostName etc.)
    info = dict(info, **{k: v for k, v in (info.get("resolved") or {}).items() if v})
    host = (info.get("host") or "").strip()
    user = (info.get("username") or "").strip()
    port = int(info.get("port") or 22)
    if not host or not user:
        raise DirectUnavailable("no address for the other server")
    _line, algos = _known_hosts_line(target)
    opts = [
        "BatchMode=yes",  # never wait for a password or a question
        "ConnectTimeout=10",
        "StrictHostKeyChecking=yes",
        "GlobalKnownHostsFile=/dev/null",
        f"HostKeyAlias={HOST_ALIAS}",
        f"HostKeyAlgorithms={algos}",
        "ForwardAgent=no",  # the agent stays on the runner's side
        "Compression=no",
        "ServerAliveInterval=15",
        "ServerAliveCountMax=4",
        "LogLevel=ERROR",
    ]
    parts = ["ssh", "-T", '-o "UserKnownHostsFile=$kh"']
    parts += [f"-o {shlex.quote(o)}" for o in opts]
    parts += ["-p", str(port), "-l", shlex.quote(user), "--", shlex.quote(host)]
    return " ".join(parts)


def _wrap(target, body: str) -> str:
    """Full command for the runner: temp known_hosts with the target's key, ``body``, clean-up.
    Runs under /bin/sh whatever the login shell is (csh on some clusters)."""
    line, _ = _known_hosts_line(target)
    script = (
        f'[ -n "$SSH_AUTH_SOCK" ] || {{ echo {MARK_NOAGENT}; exit 97; }}; '
        'umask 077; kh=$(mktemp "${TMPDIR:-/tmp}/nodehop-kh.XXXXXX") || exit 98; '
        f"printf '%s\\n' {shlex.quote(line)} > \"$kh\"; "
        f"{body}; rc=$?; rm -f \"$kh\"; exit $rc"
    )
    return "sh -c " + shlex.quote(script)


def _remote_sh(cmd: str) -> str:
    """A command for the target's login shell, run under /bin/sh there as well."""
    return shlex.quote("sh -c " + shlex.quote(cmd))


def _run(runner, command: str, timeout: Optional[float] = None,
         poll: Optional[Callable[[], None]] = None) -> Tuple[int, str]:
    """Run ``command`` on ``runner`` with this computer's SSH agent forwarded. With a PTY,
    so closing the channel (cancel) also stops ssh on the runner. ``poll`` is called about
    twice a second and may raise to stop the command. Returns (exit code, output)."""
    trans = runner.get_transport()
    if trans is None or not trans.is_active():
        raise DirectUnavailable("connection closed")
    chan = runner.open_session(15, trans)
    handler = None
    try:
        handler = paramiko.agent.AgentRequestHandler(chan)
        chan.get_pty(term="dumb", width=200, height=24)
        chan.settimeout(0.5)
        chan.exec_command(command)
        out = []
        start = time.monotonic()
        last_poll = 0.0
        while True:
            if chan.recv_ready():
                out.append(chan.recv(4096))
            elif chan.exit_status_ready():
                break
            else:
                time.sleep(0.05)
            now = time.monotonic()
            if timeout is not None and now - start > timeout:
                raise DirectUnavailable("timed out")
            if poll is not None and now - last_poll >= 0.5:
                last_poll = now
                poll()
        while chan.recv_ready():
            out.append(chan.recv(4096))
        return chan.recv_exit_status(), b"".join(out).decode("utf-8", "replace").strip()
    finally:
        try:
            chan.close()
        except Exception:  # noqa: BLE001
            pass
        if handler is not None:
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass


def explain(code: int, output: str, runner, target) -> str:
    """Short, readable reason why ``runner`` could not log in to ``target``."""
    low = output.lower()
    r, t = site_label(runner), site_label(target)
    if MARK_NOAGENT.lower() in low or code == 97:
        return f"{r} does not allow agent forwarding"
    if "permission denied" in low:
        return f"{t} did not accept your SSH agent's keys from {r}"
    if "host key verification failed" in low or "remote host identification" in low:
        return f"{t} answered with a different host key when reached from {r}"
    if "could not resolve" in low or "name or service not known" in low:
        return f"{r} cannot resolve {t}'s address"
    if any(k in low for k in ("timed out", "no route", "refused", "unreachable")):
        return f"{r} cannot reach {t}"
    if "not found" in low and "ssh" in low:
        return f"{r} has no ssh command"
    if not output and (code < 0 or code == 255):
        return f"the connection between {r} and {t} was cut"
    line = output.splitlines()[-1] if output else f"exit code {code}"
    return f"{r} → {t}: {line[:120]}"


class DirectRoutes:
    """Finds (once per pair of connections) which server can send to which."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: Dict[tuple, Tuple[Optional[str], str]] = {}  # key -> (mode or None, note)
        self._probing: Dict[tuple, threading.Event] = {}
        self._tids: "weakref.WeakKeyDictionary[object, int]" = weakref.WeakKeyDictionary()
        self._next_tid = 1

    def _tid(self, trans) -> Tuple[str, int]:
        try:
            tid = self._tids.get(trans)
            if tid is None:
                tid = self._next_tid
                self._next_tid += 1
                self._tids[trans] = tid
            return ("w", tid)
        except TypeError:
            return ("id", id(trans))

    def _key(self, t1, t2) -> tuple:
        return self._tid(t1), self._tid(t2)

    def forget(self):
        with self._lock:
            self._cache.clear()

    def route(self, src, dst, log: Callable[[str, str], None]) -> Tuple[Optional[str], str]:
        """("push", note): the source sends; ("pull", note): the destination fetches;
        (None, reason): no direct route. Concurrent callers wait for one check."""
        t1, t2 = src.get_transport(), dst.get_transport()
        if t1 is None or t2 is None:
            return None, "connection closed"
        with self._lock:
            key = self._key(t1, t2)
            if key in self._cache:
                return self._cache[key]
            ev = self._probing.get(key)
            if ev is None:
                ev = self._probing[key] = threading.Event()
                owner = True
            else:
                owner = False
        if not owner:
            ev.wait(PROBE_TIMEOUT * 2 + 5)
            with self._lock:
                if key in self._cache:
                    return self._cache[key]
            return None, "direct probe did not finish"
        try:
            result = self._probe(src, dst, log)
        except Exception as e:  # noqa: BLE001
            result = (None, str(e) or e.__class__.__name__)
        with self._lock:
            self._cache[key] = result
            self._probing.pop(key, None)
        ev.set()
        return result

    def _probe(self, src, dst, log) -> Tuple[Optional[str], str]:
        if not local_agent_keys():
            reason = "no SSH agent with keys on this computer (add your key with ssh-add)"
            log("INFO", f"Server-to-server copy not tried: {reason}. Copies go through this computer.")
            return None, reason
        s, d = site_label(src), site_label(dst)
        log("INFO", f"Checking whether {s} and {d} can copy to each other directly…")
        reasons = []
        for mode, runner, target in (("push", src, dst), ("pull", dst, src)):
            try:
                code, out = _run(runner, _wrap(target, f"{_ssh_cmd(target)} true"), timeout=PROBE_TIMEOUT)
            except DirectUnavailable as e:
                reasons.append(f"{site_label(runner)} → {site_label(target)}: {e}")
                continue
            if code == 0:
                note = f"{s} sends straight to {d}" if mode == "push" else f"{d} fetches straight from {s}"
                log("SUCCESS", f"Direct copy available: {note} (your SSH agent is forwarded, no key is left "
                               f"on either server).")
                return mode, note
            reasons.append(explain(code, out, runner, target))
        reason = "; ".join(reasons)
        log("INFO", f"No direct route between {s} and {d} ({reason}). Copies go through this computer.")
        return None, reason


def copy_direct(mode: str, src_conn, dst_conn, src_path: str, part_path: str, offset: int,
                size_of_part: Callable[[], int], progress: Callable[[int], None],
                check_cancelled: Optional[Callable[[], None]] = None) -> None:
    """Copy ``src_path`` (from byte ``offset``) to ``part_path`` with one server sending to
    the other. ``size_of_part`` reads the destination size (for progress), ``progress`` reports
    it and raises to cancel. Raises DirectUnavailable when the copy did not work."""
    q = shlex.quote
    read = f"cat -- {q(src_path)}" if offset <= 0 else f"tail -c +{offset + 1} -- {q(src_path)}"
    write = ">>" if offset > 0 else ">"
    if mode == "push":  # source runs: read here | ssh destination "cat > part"
        runner, target = src_conn, dst_conn
        body = f"{read} | {_ssh_cmd(target)} {_remote_sh(f'cat {write} {q(part_path)}')}"
    else:  # destination runs: ssh source "read" > part
        runner, target = dst_conn, src_conn
        body = f"{_ssh_cmd(target)} {_remote_sh(read)} {write} {q(part_path)}"

    state = {"size": -1, "t": time.monotonic()}

    def poll():
        if check_cancelled is not None:
            check_cancelled()
        try:
            size = size_of_part()
        except (IOError, OSError):
            size = state["size"]
        now = time.monotonic()
        if size != state["size"]:
            state["size"], state["t"] = size, now
            if size >= 0:
                progress(size)
        else:
            if check_cancelled is None and state["size"] >= 0:
                progress(state["size"])
            if now - state["t"] > STALL_TIMEOUT:
                raise DirectUnavailable(f"no progress for {STALL_TIMEOUT} s")

    code, out = _run(runner, _wrap(target, body), poll=poll)
    if code != 0:
        raise DirectUnavailable(explain(code, out, runner, target))
