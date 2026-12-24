import base64
import errno
import hashlib
import os
import re
import sys
import posixpath
import stat
import time
import select
import socket
import tempfile
import threading
import shlex
import subprocess
from collections import deque
from typing import List, Dict, Optional, Callable, Tuple, Any
from pathlib import Path

import paramiko
from paramiko.hostkeys import HostKeyEntry
from nodehop.utils.formatters import format_permissions

_HOST_KEYS_LOCK = threading.Lock()


class SizeCancelled(Exception):
    """A folder size calculation was stopped by the user."""


def _du_lines(out: str, times: bool = False) -> Dict[str, Tuple[int, Optional[int]]]:
    """'<number>\\t<path>' lines of du output -> {path: (number, None)}; with ``times`` (du
    --time) '<number>\\t<unix time>\\t<path>' lines -> {path: (number, time)}."""
    sizes: Dict[str, Tuple[int, Optional[int]]] = {}
    for line in out.splitlines():
        num, sep, path = line.partition("\t")
        newest: Optional[int] = None
        if times:
            stamp, sep, path = path.partition("\t")
            try:
                newest = int(stamp)
            except ValueError:
                pass
        if sep and num.strip().isdigit():
            sizes[path] = (int(num), newest)
    return sizes


_FIND_TYPES = {"d": stat.S_IFDIR, "f": stat.S_IFREG, "l": stat.S_IFLNK, "p": stat.S_IFIFO, "s": stat.S_IFSOCK,
               "b": stat.S_IFBLK, "c": stat.S_IFCHR}
SEARCH_SKIP = ("/proc", "/sys", "/dev")  # not real files; left out of a search that starts at "/"


def _find_entry(record: bytes) -> Optional[Dict[str, Any]]:
    """'<type> <type behind a link> <size> <time> <octal mode> <path>' (see
    SftpConnection.search_tree) -> an entry like those of list_dir()."""
    parts = record.decode("utf-8", errors="replace").split(" ", 5)
    if len(parts) != 6 or not parts[5].startswith("/"):
        return None
    kind, target, size, mtime, perms, path = parts
    try:
        mode = int(perms, 8) | _FIND_TYPES.get(kind, 0)
        is_dir = target == "d"
        return {"name": posixpath.basename(path), "path": path, "is_dir": is_dir, "is_link": kind == "l",
                "size": 0 if is_dir else int(size), "mtime": int(float(mtime)), "mode": mode,
                "permissions": format_permissions(mode)}
    except ValueError:
        return None


def _mentions_path(line: str, path: str) -> bool:
    """du's message ``line`` is about ``path`` or something inside it."""
    start = line.find(path)
    while start >= 0:
        end = start + len(path)
        if (start == 0 or line[start - 1] in " '\"‘`") and (end == len(line) or line[end] in "/'\"’:"):
            return True
        start = line.find(path, start + 1)
    return False


def _error_path(line: str) -> Optional[str]:
    """The path a du error message is about: 'du: cannot read directory '/a/b': ...' (GNU,
    also with ‘…’ quotes) or 'du: /a/b: ...' (BSD)."""
    for open_q, close_q in (("'", "'"), ("‘", "’"), ('"', '"')):
        start = line.find(open_q + "/")
        if start >= 0:
            end = line.find(close_q, start + 1)
            if end > start:
                return line[start + 1:end]
    if line.startswith("du: /"):
        return line[4:].split(": ", 1)[0]
    return None


def parse_du_output(out: str, err: str, paths: List[str], unit: int = 1,
                    times: bool = False) -> Dict[str, Dict[str, Any]]:
    """Results of ``du [-d N] <paths>``: path -> {"bytes", "partial", "approx", "error"} (see
    dir_sizes). du still prints a total when some subfolders are unreadable; that total is marked
    partial. Subfolders du also listed (with -d) come with "child": True. ``times``: the output
    is of ``du --time``, whose newest change inside each folder is returned as "newest"."""
    sizes = _du_lines(out, times)
    err_lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
    results: Dict[str, Dict[str, Any]] = {}
    wanted = set(paths)
    unreadable_in = set()  # subfolders with something unreadable inside
    for ln in err_lines:
        p = _error_path(ln)
        while p and p not in wanted and p != "/":
            unreadable_in.add(p)
            p = posixpath.dirname(p)
    for p, (n, _newest) in sizes.items():
        if p not in wanted:
            results[p] = {"bytes": n * unit, "partial": p in unreadable_in, "approx": unit != 1,
                          "error": "", "child": True}
    for p in paths:
        mine = [ln for ln in err_lines if _mentions_path(ln, p)]
        if p in sizes:
            results[p] = {"bytes": sizes[p][0] * unit, "partial": bool(mine), "approx": unit != 1,
                          "error": mine[0] if mine else ""}
        else:
            results[p] = {"bytes": None, "partial": False, "approx": False,
                          "error": mine[0] if mine else (err_lines[0] if err_lines else "du gave no result")}
    for p, (_n, newest) in sizes.items():
        if newest is not None:
            results[p]["newest"] = newest
    return results


def _app_known_hosts_path() -> Path:
    from nodehop.config import config_dir
    return config_dir() / "known_hosts"


def _kh_host_label(host: str, port: int) -> str:
    p = int(port or 22)
    return host if p == 22 else f"[{host}]:{p}"


def _load_host_keys_file(path: Path) -> paramiko.HostKeys:
    """Line by line, not hk.load(): that stops at the first damaged line, so every host after
    it looked new and its key was accepted without a question."""
    hk = paramiko.HostKeys()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return hk
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            entry = HostKeyEntry.from_line(line, number)
        except Exception:  # noqa: BLE001 - damaged line: skip only this one
            continue
        if entry is not None:
            hk._entries.append(entry)
    return hk


def _lookup_known_host_keys(host: str, port: int) -> List[paramiko.PKey]:
    """Every key known for the host. One name can have several keys of the same type: clusters
    put several login nodes, each with its own key, behind one address."""
    label = _kh_host_label(host, port)
    found: List[paramiko.PKey] = []
    for kh_path in (Path.home() / ".ssh" / "known_hosts", _app_known_hosts_path()):
        entry = _load_host_keys_file(kh_path).lookup(label)
        if entry:
            # The mapping itself only exposes the first key of each type
            for e in entry._entries:
                if e.key is not None and e.key not in found:
                    found.append(e.key)
    return found


def host_key_fingerprint(key: paramiko.PKey) -> str:
    """SHA256 fingerprint as OpenSSH prints it."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


# Asks whether an unknown key of an already known host may be trusted as well. The GUI
# registers it at startup: handler(host_label, new_key, known_keys) -> bool. It is called
# from a background thread and may block. Without a handler such a key is refused.
HostKeyPromptHandler = Callable[[str, paramiko.PKey, List[paramiko.PKey]], bool]
_host_key_prompt_handler: Optional[HostKeyPromptHandler] = None


def set_host_key_prompt_handler(handler: Optional[HostKeyPromptHandler]) -> None:
    global _host_key_prompt_handler
    _host_key_prompt_handler = handler


def _trust_host_key(host: str, port: int, remote_key: paramiko.PKey) -> None:
    label = _kh_host_label(host, port)
    kh_path = _app_known_hosts_path()
    kh_path.parent.mkdir(parents=True, exist_ok=True)
    # Add one line and keep the rest of the file as it is, also lines we cannot read
    try:
        content = kh_path.read_bytes()
    except FileNotFoundError:
        content = b""
    if content and not content.endswith(b"\n"):
        content += b"\n"
    content += HostKeyEntry([label], remote_key).to_line().encode("ascii")
    fd, tmp = tempfile.mkstemp(prefix="known_hosts.", suffix=".tmp", dir=str(kh_path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, kh_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _verify_or_trust_host_key(host: str, port: int, remote_key: paramiko.PKey) -> None:
    label = _kh_host_label(host, port)
    with _HOST_KEYS_LOCK:
        known = _lookup_known_host_keys(host, port)
        if remote_key in known:
            return
        if not known:
            _trust_host_key(host, port, remote_key)
            return
    # Known host, unknown key: only the user may accept it (never hold the lock while asking)
    handler = _host_key_prompt_handler
    if handler is None:
        name = remote_key.get_name()
        expected = next((k for k in known if k.get_name() == name), known[0])
        raise paramiko.BadHostKeyException(label, remote_key, expected)
    if not handler(label, remote_key, known):
        raise InteractiveAuthCancelled("Login cancelled.")
    with _HOST_KEYS_LOCK:
        if remote_key not in _lookup_known_host_keys(host, port):
            _trust_host_key(host, port, remote_key)


def _prefer_known_key_types(transport: paramiko.Transport, host: str, port: int) -> None:
    with _HOST_KEYS_LOCK:
        known = _lookup_known_host_keys(host, port)
    if not known:
        return
    sec_opts = transport.get_security_options()
    preferred: List[str] = []
    for key in known:
        name = key.get_name()
        algos = ("rsa-sha2-512", "rsa-sha2-256", "ssh-rsa") if name == "ssh-rsa" else (name,)
        preferred += [a for a in algos if a in sec_opts.key_types and a not in preferred]
    sec_opts.key_types = preferred + [k for k in sec_opts.key_types if k not in preferred]


class _TrustOnFirstUsePolicy(paramiko.MissingHostKeyPolicy):
    """Verify server keys against known_hosts; trust & pin on first connection."""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port

    def missing_host_key(self, client, hostname, key):
        _verify_or_trust_host_key(self.host, self.port, key)
        client.get_host_keys().add(hostname, key.get_name(), key)


def _ssh_client_host_key_args(client: paramiko.SSHClient, host: str, port: int) -> Dict[str, Any]:
    """Makes ``client`` check the server key through NodeHop; returns arguments for connect().

    No known_hosts file is loaded into the client: SSHClient compares with a single key per
    type and would refuse the other login nodes of a cluster before the policy is asked."""
    client.set_missing_host_key_policy(_TrustOnFirstUsePolicy(host, port))

    def make_transport(sock, **kwargs):
        transport = paramiko.Transport(sock, **kwargs)
        _prefer_known_key_types(transport, host, port)
        return transport

    return {"transport_factory": make_transport}


def replace_remote_file(sftp: paramiko.SFTPClient, src: str, dst: str):
    """Moves ``src`` over ``dst`` on the server, replacing it atomically when possible.

    SFTP v3 rename fails if the target exists; OpenSSH's posix-rename extension does not.
    Without it the old ``dst`` is parked next to it first and only deleted once ``src`` took its
    place: if that fails, ``dst`` is put back, so it is never lost (it used to be deleted first)."""
    try:
        sftp.posix_rename(src, dst)
        return
    except IOError:
        pass
    try:
        sftp.rename(src, dst)
        return
    except IOError as e:
        rename_err = e
    try:
        sftp.lstat(dst)
    except IOError:
        raise rename_err  # nothing in the way: the rename itself does not work
    backup = f"{dst}.nodehop-old-{os.urandom(4).hex()}"
    sftp.rename(dst, backup)
    try:
        sftp.rename(src, dst)
    except BaseException:
        try:
            sftp.rename(backup, dst)
        except Exception:
            pass
        raise
    try:
        sftp.remove(backup)
    except IOError:
        pass


def load_private_key(key_path: str, password: Optional[str] = None) -> Optional[paramiko.PKey]:
    """Attempts to load a private key using supported key types (Ed25519, RSA, ECDSA)."""
    if not key_path or not os.path.exists(key_path):
        return None
    for key_cls in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
        try:
            return key_cls.from_private_key_file(key_path, password=password)
        except Exception:
            continue
    return None

class InteractiveAuthCancelled(paramiko.SSHException):
    """The user closed the keyboard-interactive (2FA / OTP) prompt."""


# Shows keyboard-interactive prompts to the user. The GUI registers it at startup:
#   handler(host, username, title, instructions, prompts) -> list of answers, or None if
#   the user cancelled. ``prompts`` is a list of (text, echo) pairs as sent by the server.
# It is called from a background (paramiko transport) thread and may block.
InteractivePromptHandler = Callable[[str, str, str, str, List[Tuple[str, bool]]], Optional[List[str]]]
_interactive_prompt_handler: Optional[InteractivePromptHandler] = None

# Time allowed for an interactive login: the user may need to type a code or approve a push.
INTERACTIVE_AUTH_TIMEOUT = 300


def set_interactive_prompt_handler(handler: Optional[InteractivePromptHandler]) -> None:
    global _interactive_prompt_handler
    _interactive_prompt_handler = handler


def _ask_user(host: str, user: str, title: str, instructions: str,
              prompts: List[Tuple[str, bool]]) -> List[str]:
    """Shows ``prompts`` to the user through the registered handler. Raises
    InteractiveAuthCancelled if the user cancels."""
    handler = _interactive_prompt_handler
    if handler is None:
        raise paramiko.AuthenticationException(
            "The server asks interactive questions but no prompt window is available.")
    answers = handler(host, user, title or "", instructions or "", prompts)
    if answers is None:
        raise InteractiveAuthCancelled("Login cancelled.")
    answers = [str(a) for a in answers]
    return (answers + [""] * len(prompts))[:len(prompts)]


def _auth_keyboard_interactive(transport: paramiko.Transport, host: str, user: str,
                               saved_password: str = "") -> None:
    """Keyboard-interactive login (password + OTP / Duo etc.): every question the server
    asks is shown to the user. A saved password answers the first password prompt once,
    so with "password + code" logins only the code has to be typed.

    Falls back to plain password auth (asked the same way) for servers that do not offer
    keyboard-interactive. Raises paramiko.AuthenticationException on failure and
    InteractiveAuthCancelled when the user cancels."""
    pw_left = [saved_password]

    def ask(title: str, instructions: str, prompts: List[Tuple[str, bool]]) -> List[str]:
        prompts = [(str(t), bool(e)) for t, e in prompts]
        if not prompts:
            # Info-only round (banner text, "Duo push sent" ...): nothing to answer.
            # Show nothing; the server continues on its own.
            return []
        if (pw_left[0] and len(prompts) == 1 and not prompts[0][1]
                and "password" in prompts[0][0].lower()):
            answer, pw_left[0] = pw_left[0], ""
            return [answer]
        return _ask_user(host, user, title, instructions, prompts)

    old_timeout = transport.auth_timeout
    transport.auth_timeout = INTERACTIVE_AUTH_TIMEOUT
    try:
        try:
            transport.auth_interactive(user, ask)
        except paramiko.BadAuthenticationType as e:
            allowed = list(getattr(e, "allowed_types", []) or [])
            if "password" not in allowed:
                raise paramiko.AuthenticationException(
                    "The server does not accept interactive or password login "
                    f"(it allows: {', '.join(allowed) or 'nothing'}). Use the SSH key logon type.")
            answers = ask("", "", [("Password: ", False)])
            transport.auth_password(user, answers[0], fallback=False)
    finally:
        transport.auth_timeout = old_timeout
    if not transport.is_authenticated():
        raise paramiko.AuthenticationException("Authentication failed.")


def _attach_certificate(key: paramiko.PKey, key_path: str) -> paramiko.PKey:
    """Loads ``<key>-cert.pub`` next to the key when it exists (OpenSSH certificates, as
    handed out by e.g. sshproxy or step-ca); the server then sees a certificate login."""
    for cert in (key_path + "-cert.pub", os.path.splitext(key_path)[0] + "-cert.pub"):
        if os.path.isfile(cert):
            try:
                key.load_certificate(cert)
                break
            except Exception:
                continue
    return key


_DEFAULT_KEY_NAMES = ("id_ed25519", "id_ecdsa", "id_rsa")


def _default_key_files() -> List[str]:
    out = []
    for d in (".ssh", "ssh"):
        for name in _DEFAULT_KEY_NAMES:
            path = str(Path.home() / d / name)
            if os.path.isfile(path):
                out.append(path)
    return out


class _KeySource:
    """Yields the keys to offer for "key" / "agent" logins, opening the agent lazily."""

    def __init__(self, auth: str, key_path: str, passphrase: str, cert_path: str = ""):
        self.auth = auth
        self.cert_path = os.path.expanduser(cert_path or "")
        self.key_path = os.path.expanduser(key_path or "")
        self.passphrase = passphrase or None
        self.agent: Optional[paramiko.Agent] = None
        self.problem = ""  # why no key could be offered

    def _agent_keys(self):
        try:
            self.agent = paramiko.Agent()
            return list(self.agent.get_keys())
        except Exception:
            return []

    def __iter__(self):
        if self.auth == "agent":
            keys = self._agent_keys()
            if not keys:
                self.problem = ("No SSH agent is running or it holds no keys "
                                "(start your SSH agent and add your key, e.g. with ssh-add).")
            yield from keys
            return
        if self.key_path:
            if not os.path.isfile(self.key_path):
                self.problem = f"SSH key file not found: {self.key_path}"
            else:
                key = load_private_key(self.key_path, self.passphrase)
                if key is not None:
                    _attach_certificate(key, self.key_path)
                    if self.cert_path and os.path.isfile(self.cert_path):
                        try:
                            key.load_certificate(self.cert_path)
                        except Exception:
                            pass
                    yield key
                    return  # an explicit key is the only one offered
                self.problem = (f"Could not read the SSH key {self.key_path} "
                                "(wrong passphrase or unsupported key type).")
        # No usable key file: try the agent, then ~/.ssh/id_*
        yield from self._agent_keys()
        for path in _default_key_files():
            if os.path.abspath(path) == os.path.abspath(self.key_path or "-"):
                continue
            key = load_private_key(path, self.passphrase)
            if key is not None:
                yield _attach_certificate(key, path)

    def close(self):
        if self.agent is not None:
            try:
                self.agent.close()
            except Exception:
                pass


def _auth_publickeys(transport: paramiko.Transport, user: str, keys: _KeySource) -> List[str]:
    """Offers the keys one by one. Returns [] when logged in, or the methods the server
    still wants after a key was accepted ("publickey,keyboard-interactive" two-factor)."""
    tried = 0
    for key in keys:
        tried += 1
        try:
            allowed = transport.auth_publickey(user, key)
        except paramiko.BadAuthenticationType as e:
            allowed_types = list(getattr(e, "allowed_types", []) or [])
            raise paramiko.AuthenticationException(
                "The server does not accept SSH keys "
                f"(it allows: {', '.join(allowed_types) or 'nothing'}).")
        except paramiko.AuthenticationException:
            continue
        if transport.is_authenticated():
            return []
        if allowed:
            return list(allowed)  # partial success: a second step is required
    if tried == 0:
        raise paramiko.AuthenticationException(keys.problem or "No SSH key available.")
    raise paramiko.AuthenticationException(
        keys.problem or "The server did not accept the SSH key.")


# ------------------------------------------------------------------ ~/.ssh/config
def ssh_config_path() -> Path:
    return Path.home() / ".ssh" / "config"


def load_ssh_config(path: Optional[Path] = None) -> Optional[paramiko.SSHConfig]:
    p = Path(path) if path else ssh_config_path()
    if not p.is_file():
        return None
    try:
        return paramiko.SSHConfig.from_path(str(p))
    except Exception:
        return None


def ssh_config_hosts(cfg: Optional[paramiko.SSHConfig]) -> List[str]:
    """Concrete host aliases (no wildcard / negated patterns) of an ssh config."""
    if cfg is None:
        return []
    out = []
    for name in sorted(cfg.get_hostnames()):
        if name and not any(c in name for c in "*?!") and name not in out:
            out.append(name)
    return out


class _LookupConfig(paramiko.SSHConfig):
    """paramiko asks DNS for this computer's full name (%l) whenever a value *could* hold
    it, e.g. every IdentityFile. Where DNS is slow (often on macOS) that is ~35 s per
    lookup, so only ask when the value really contains %l."""

    _skip_fqdn = threading.local()

    def _allowed_tokens(self, key):
        tokens = super()._allowed_tokens(key)
        if getattr(self._skip_fqdn, "on", False):
            tokens = [t for t in tokens if t != "%l"]
        return tokens

    def _tokenize(self, config, target_hostname, key, value):
        self._skip_fqdn.on = "%l" not in str(value)
        try:
            return super()._tokenize(config, target_hostname, key, value)
        finally:
            self._skip_fqdn.on = False


def _ssh_lookup(cfg: Optional[paramiko.SSHConfig], host: str) -> Dict[str, Any]:
    if cfg is None or not host:
        return {}
    try:
        fast = _LookupConfig()
        fast._config = cfg._config
        return dict(fast.lookup(host))
    except Exception:
        return {}


def _first_existing_file(paths) -> str:
    if isinstance(paths, str):
        paths = [paths]
    for p in paths or []:
        p = os.path.expanduser(str(p))
        if os.path.isfile(p):
            return p
    return ""


def _parse_jump_spec(spec: str) -> Tuple[str, str, int]:
    """``[user@]host[:port]`` or ``ssh://[user@]host[:port]`` -> (user, host, port)."""
    spec = spec.strip()
    if spec.startswith("ssh://"):
        spec = spec[len("ssh://"):]
    user = ""
    if "@" in spec:
        user, spec = spec.rsplit("@", 1)
    port = 0
    if spec.startswith("["):  # [ipv6]:port
        host, _, rest = spec[1:].partition("]")
        if rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
    elif spec.count(":") == 1:
        host, _, p = spec.partition(":")
        port = int(p) if p.isdigit() else 0
    else:
        host = spec
    return user, host, port


def resolve_with_ssh_config(config: Dict[str, Any],
                            ssh_cfg: Optional[paramiko.SSHConfig] = None) -> Tuple[Dict[str, Any], List[str]]:
    """Fills a site from ~/.ssh/config like OpenSSH would (only what the site leaves open):
    HostName, User, Port, IdentityFile, CertificateFile, ProxyJump, ProxyCommand.
    Returns (new config, names of the settings that were used)."""
    cfg = dict(config)
    if ssh_cfg is None:
        ssh_cfg = load_ssh_config()
    alias = (cfg.get("host") or "").strip()
    found = _ssh_lookup(ssh_cfg, alias)
    used: List[str] = []
    if set(found) <= {"hostname"} and (found.get("hostname") or alias) == alias:
        return cfg, used  # no Host entry applies (paramiko always echoes the hostname)
    cfg["ssh_alias"] = alias

    hostname = (found.get("hostname") or "").strip()
    if hostname and hostname != alias:
        cfg["host"] = hostname
        used.append("HostName")
    if not (cfg.get("username") or "").strip() and found.get("user"):
        cfg["username"] = found["user"]
        used.append("User")
    if int(cfg.get("port") or 22) == 22 and str(found.get("port", "")).isdigit():
        if int(found["port"]) != 22:
            cfg["port"] = int(found["port"])
            used.append("Port")
    if cfg.get("auth_type") == "key":
        if not (cfg.get("key_path") or "").strip():
            key = _first_existing_file(found.get("identityfile"))
            if key:
                cfg["key_path"] = key
                used.append("IdentityFile")
        cert = _first_existing_file(found.get("certificatefile"))
        if cert and not cfg.get("cert_path"):
            cfg["cert_path"] = cert
            used.append("CertificateFile")

    has_route = bool(cfg.get("use_jump")) or bool((cfg.get("proxy_command") or "").strip())
    proxy_jump = (found.get("proxyjump") or "").strip()
    proxy_cmd = (found.get("proxycommand") or "").strip()
    if not has_route and proxy_jump and proxy_jump.lower() != "none":
        hops = [h for h in proxy_jump.split(",") if h.strip()]
        if len(hops) == 1:
            j_user, j_host, j_port = _parse_jump_spec(hops[0])
            j_found = _ssh_lookup(ssh_cfg, j_host)
            cfg.update({
                "use_jump": True,
                "jump_host": (j_found.get("hostname") or j_host).strip(),
                "jump_port": j_port or int(j_found.get("port") or 22),
                "jump_user": j_user or j_found.get("user") or cfg.get("username", ""),
                "jump_auth_type": "key",
                "jump_key_path": _first_existing_file(j_found.get("identityfile")),
                "jump_password": "",
            })
        else:
            # Several hops: let OpenSSH walk the chain and hand us the last stream.
            *first, last = [h.strip() for h in hops]
            # (cmd.exe does not know single quotes)
            quote = (lambda x: subprocess.list2cmdline([x])) if sys.platform == "win32" else shlex.quote
            cfg["proxy_command"] = f"ssh -J {quote(','.join(first))} -W %h:%p {quote(last)}"
        used.append("ProxyJump")
    elif not has_route and proxy_cmd and proxy_cmd.lower() != "none":
        cfg["proxy_command"] = proxy_cmd
        used.append("ProxyCommand")
    return cfg, used


# ------------------------------------------------------------------ ProxyCommand
def expand_proxy_command(cmd: str, host: str, port: int, user: str, alias: str = "") -> str:
    """OpenSSH tokens: %h host, %p port, %r user, %n alias as typed, %% a literal %."""
    tokens = {"h": host, "p": str(port), "r": user, "n": alias or host, "%": "%"}
    out, i = [], 0
    while i < len(cmd):
        c = cmd[i]
        if c == "%" and i + 1 < len(cmd) and cmd[i + 1] in tokens:
            out.append(tokens[cmd[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


class ShellProxyCommand(paramiko.ProxyCommand):
    """paramiko.ProxyCommand run through the shell like OpenSSH does (pipes, quoting and
    ``~`` work), with no console window on Windows."""

    def __init__(self, command_line: str):
        if sys.platform == "win32":
            # One string, not a list: Python would write quotes inside it as \", which cmd.exe
            # does not understand. /s removes just the outer pair of quotes.
            argv = f'cmd.exe /d /s /c "{command_line}"'
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.cmd = ["cmd.exe", "/d", "/s", "/c", command_line]
        else:
            self.cmd = argv = ["/bin/sh", "-c", command_line]
            flags = 0
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0, creationflags=flags)
        self.timeout = None
        self._eof = False
        self._closed_once = False
        self._close_lock = threading.Lock()  # paramiko's thread and ours can both close it
        self._close_done = threading.Event()
        self._own_code: Optional[int] = None  # exit code, if it ended before close() stopped it
        # stderr is read all the time: a talkative command (ssh -v ...) would otherwise fill
        # the pipe and hang. Only its end is kept, for the error message.
        self._err_tail = bytearray()
        self._err_lock = threading.Lock()
        self._err_reader = threading.Thread(target=self._drain_stderr, name="nodehop-proxy-stderr",
                                            daemon=True)
        self._err_reader.start()
        # Windows: select() works on sockets only, so a thread reads the output for recv()
        self._out = bytearray()
        self._out_cond = threading.Condition()
        self._out_ended = False
        if sys.platform == "win32":
            threading.Thread(target=self._pump_stdout, name="nodehop-proxy-stdout", daemon=True).start()

    ERR_KEEP = 4096
    OUT_MAX = 4 * 1024 * 1024  # read ahead at most this much (Windows)

    def _pump_stdout(self):
        try:
            fd = self.process.stdout.fileno()
            while True:
                data = os.read(fd, 65536)
                if not data:
                    break
                with self._out_cond:
                    self._out += data
                    self._out_cond.notify_all()
                    while len(self._out) >= self.OUT_MAX and not self._closed_once:
                        self._out_cond.wait(0.5)
        except (OSError, ValueError):
            pass
        with self._out_cond:
            self._out_ended = True
            self._out_cond.notify_all()

    def _drain_stderr(self):
        try:
            fd = self.process.stderr.fileno()
            while True:
                data = os.read(fd, 4096)
                if not data:
                    return
                with self._err_lock:
                    self._err_tail += data
                    del self._err_tail[:-self.ERR_KEEP]
        except (OSError, ValueError):
            pass

    def recv(self, size):
        """Like a socket: what is there, and b"" once the command has ended. paramiko's own
        version never notices the end and spins until the login times out."""
        if sys.platform == "win32":
            with self._out_cond:
                if not self._out_cond.wait_for(lambda: self._out or self._out_ended, self.timeout):
                    raise socket.timeout()
                data = bytes(self._out[:size])
                del self._out[:size]
                self._out_cond.notify_all()
            if not data:
                self._eof = True
            return data
        ready, _, _ = select.select([self.process.stdout], [], [], self.timeout)
        if not ready:
            raise socket.timeout()
        data = os.read(self.process.stdout.fileno(), size)
        if not data:
            self._eof = True
        return data

    def close(self):
        with self._close_lock:
            if self._closed_once:
                return
            self._closed_once = True
        try:
            self._close_now()
        finally:
            self._close_done.set()

    def _close_now(self):
        if self._eof:
            try:
                self.process.wait(1)  # its output is closed, so it is just ending
            except subprocess.TimeoutExpired:
                pass
        self._own_code = self.process.poll()
        if self._own_code is None:
            self.process.terminate()
        try:
            self.process.stdin.close()  # ends what the shell started, too
        except (OSError, ValueError):
            pass

    def failure(self) -> str:
        """Why the command stopped (exit code + the end of its stderr), or "" if it ran."""
        if self._closed_once:
            self._close_done.wait(2)  # another thread may be closing it right now
            code = self._own_code
        else:
            code = self.process.poll()
            if code is None and self._eof:
                # Its output closed a moment before the process is seen as ended, so the
                # SSH error can come first: wait for the exit code, not report "no banner".
                try:
                    code = self.process.wait(1)
                except subprocess.TimeoutExpired:
                    pass
        if code is None:
            return ""
        self._err_reader.join(0.5)  # it has ended: the reader picks up its last lines
        with self._err_lock:
            err = bytes(self._err_tail).decode("utf-8", "replace").strip()[-600:]
        return f"exit code {code}" + (f": {err}" if err else "")


class SftpConnection:
    """
    Manages active SFTP and SSH connections, supporting both direct
    and Jump Host (ProxyJump / Bastion) connections.
    """
    def __init__(self):
        self.ssh_client: Optional[paramiko.SSHClient] = None
        self.jump_client: Optional[paramiko.SSHClient] = None
        self.jump_transport: Optional[paramiko.Transport] = None  # jump login without SSHClient
        # "Ask for password" answers, kept in memory only, so reconnects do not ask again
        self._asked_passwords: Dict[Tuple[str, int, str], str] = {}
        self.target_transport: Optional[paramiko.Transport] = None
        self.sftp: Optional[paramiko.SFTPClient] = None
        self.is_connected: bool = False
        self.current_site_info: Dict[str, Any] = {}
        self._lock = threading.RLock()
        # Pool of idle SFTP sessions reused by the transfer workers.
        self._pool: List[paramiko.SFTPClient] = []
        self._pool_lock = threading.Lock()
        self._session_waiters = 0  # open_session() calls waiting for a channel of the pool
        self._connect_lock = threading.Lock()  # serializes connect() attempts
        self.keepalive_interval = 30

    def connect(self, config: Dict[str, Any]) -> Tuple[bool, str]:
        """
        Establishes connection based on config dictionary.
        Returns (success: bool, message: str).
        """
        with self._connect_lock:
            return self._connect(config)

    def _connect(self, config: Dict[str, Any]) -> Tuple[bool, str]:
        self.close()
        self.current_site_info = dict(config)
        ssh_config_used: List[str] = []
        if config.get("use_ssh_config"):
            config, ssh_config_used = resolve_with_ssh_config(config)
        # What was actually dialled (direct server-to-server copy needs the real address)
        self.current_site_info["resolved"] = {
            k: config.get(k) for k in ("host", "port", "username", "use_jump", "proxy_command")}

        target_host = config.get("host", "").strip()
        target_port = int(config.get("port", 22) or 22)
        target_user = config.get("username", "").strip()
        target_auth = config.get("auth_type", "password")
        target_pass = config.get("password", "")
        # If auth_type is password, ignore any SSH key configured!
        target_key = config.get("key_path", "") if target_auth == "key" else ""
        target_passphrase = config.get("key_passphrase", "")
        target_cert = config.get("cert_path", "") if target_auth == "key" else ""
        ssh_alias = config.get("ssh_alias", "")

        use_jump = config.get("use_jump", False)
        jump_host = config.get("jump_host", "").strip()
        jump_port = int(config.get("jump_port", 22) or 22)
        jump_user = config.get("jump_user", "").strip()
        jump_auth = config.get("jump_auth_type", "password")
        jump_pass = config.get("jump_password", "")
        jump_key = config.get("jump_key_path", "") if jump_auth == "key" else ""

        if not target_host or not target_user:
            return False, "Target host and username are required."

        def target_login(t: paramiko.Transport):
            self._login(t, target_host, target_port, target_user, target_auth, target_pass,
                        target_key, target_passphrase or target_pass, target_cert)

        # ProxyCommand opens the first connection (the jump host's, if there is one)
        proxy_template = (config.get("proxy_command") or "").strip()
        proxy: Optional[ShellProxyCommand] = None

        def first_socket(host: str, port: int, user: str):
            nonlocal proxy
            if proxy_template:
                proxy = ShellProxyCommand(expand_proxy_command(
                    proxy_template, host, port, user, ssh_alias if host == target_host else host))
                return proxy
            return socket.create_connection((host, port), timeout=15)

        try:
            if use_jump:
                if not jump_host or not jump_user:
                    return False, "Jump Host (Intermediate host) was enabled, but host or username is empty."

                # Step 1: Connect to Jump Host
                if jump_auth == "password":
                    self.jump_client = paramiko.SSHClient()
                    hk_args = _ssh_client_host_key_args(self.jump_client, jump_host, jump_port)
                    self.jump_client.connect(
                        hostname=jump_host,
                        port=jump_port,
                        username=jump_user,
                        password=jump_pass,
                        sock=first_socket(jump_host, jump_port, jump_user) if proxy_template else None,
                        timeout=15,
                        banner_timeout=20,
                        auth_timeout=30,
                        look_for_keys=False,
                        allow_agent=False,
                        **hk_args
                    )
                else:
                    self.jump_transport = self._open_transport(
                        first_socket(jump_host, jump_port, jump_user),
                        jump_host, jump_port,
                        lambda t: self._login(t, jump_host, jump_port, jump_user, jump_auth,
                                              jump_pass, jump_key, jump_pass))

                # Step 2: Open channel through Jump Host to Target
                jump_trans = (self.jump_transport if self.jump_transport is not None
                              else self.jump_client.get_transport())
                if not jump_trans:
                    self.close()
                    return False, "Failed to start Jump host transport."

                dest_addr = (target_host, target_port)
                local_addr = ("127.0.0.1", 0)
                channel = jump_trans.open_channel("direct-tcpip", dest_addr, local_addr, timeout=15)
                if not channel:
                    self.close()
                    return False, f"Failed to open tunnel to {target_host}:{target_port} via Jump host."

                # Step 3: SSH to the target over the tunnel
                self.target_transport = self._open_transport(channel, target_host, target_port, target_login)
                self.sftp = paramiko.SFTPClient.from_transport(self.target_transport)
                if self.sftp is None:
                    self.close()
                    return False, f"Failed to start SFTP subsystem on {target_host}."

            elif target_auth == "password":
                # Direct connection, saved password
                self.ssh_client = paramiko.SSHClient()
                hk_args = _ssh_client_host_key_args(self.ssh_client, target_host, target_port)
                self.ssh_client.connect(
                    hostname=target_host,
                    port=target_port,
                    username=target_user,
                    password=target_pass,
                    sock=first_socket(target_host, target_port, target_user) if proxy_template else None,
                    timeout=15,
                    banner_timeout=20,
                    auth_timeout=30,
                    look_for_keys=False,
                    allow_agent=False,
                    **hk_args
                )
                self.sftp = self.ssh_client.open_sftp()

            else:
                # Direct connection with any other logon type. Built on a bare Transport:
                # SSHClient.connect() would answer 2FA questions on stdin.
                self.target_transport = self._open_transport(
                    first_socket(target_host, target_port, target_user),
                    target_host, target_port, target_login)
                self.sftp = paramiko.SFTPClient.from_transport(self.target_transport)
                if self.sftp is None:
                    self.close()
                    return False, f"Failed to start SFTP subsystem on {target_host}."

            self._set_sftp_timeout(self.sftp)

            jump_t = self.jump_transport or (self.jump_client.get_transport() if self.jump_client else None)
            for trans in (self.get_transport(), jump_t):
                if trans is not None:
                    try:
                        trans.set_keepalive(self.keepalive_interval)
                    except Exception:
                        pass

            self.is_connected = True
            msg = f"Connected to {target_host}"
            if use_jump:
                msg += f" (via Jump Host: {jump_host})"
            if proxy_template:
                msg += " (via proxy command)"
            if ssh_config_used:
                msg += f" [~/.ssh/config: {', '.join(ssh_config_used)}]"
            return True, msg

        except paramiko.BadHostKeyException as e:
            self.close()
            return False, (
                f"SSH host key verification failed for {e.hostname}! The server showed a key that "
                f"is not known for this host ({e.key.get_name()}, {host_key_fingerprint(e.key)}; "
                f"expected {e.expected_key.get_name()}, {host_key_fingerprint(e.expected_key)}). "
                f"If this is expected, remove the old entry from known_hosts."
            )
        except paramiko.ChannelException as e:
            self.close()
            return False, (f"Jump host could not open a tunnel to {target_host}:{target_port} "
                           f"({e}). Check the target address and that TCP forwarding is allowed.")
        except InteractiveAuthCancelled:
            self.close()
            return False, self.LOGIN_CANCELLED
        except paramiko.AuthenticationException as e:
            self.close()
            detail = str(e).strip()
            if detail and detail.rstrip(".") not in ("Authentication failed", "Authentication timeout"):
                return False, f"Authentication failed: {detail}"
            if detail.startswith("Authentication timeout"):
                return False, "Authentication timed out (no answer in time)."
            if "interactive" in (target_auth, jump_auth):
                return False, "Authentication failed: wrong password or verification code."
            return False, "Authentication failed: Invalid username, password, or SSH key."
        except (socket.timeout, TimeoutError):
            self.close()
            if proxy is not None:
                why = proxy.failure()
                if why:
                    return False, f"Proxy command failed ({why})."
                return False, "No SSH answer through the proxy command (timed out). Check the command."
            return False, "Connection timed out. Please check network connection and host settings."
        except paramiko.ssh_exception.NoValidConnectionsError:
            self.close()
            h, pt = (jump_host, jump_port) if use_jump else (target_host, target_port)
            return False, f"Could not reach {h}:{pt}. The host is down, the port is wrong or a firewall blocks it."
        except socket.gaierror:
            self.close()
            return False, f"Host name could not be resolved: {target_host if not use_jump else jump_host}"
        except ConnectionRefusedError:
            self.close()
            return False, "Connection refused. Is the SSH service running on that host/port?"
        except Exception as e:
            self.close()
            if proxy is not None:
                why = proxy.failure()
                if why:
                    return False, f"Proxy command failed ({why})."
            return False, f"Connection error: {str(e) or e.__class__.__name__}"

    LOGIN_CANCELLED = "Login cancelled."

    @staticmethod
    def _open_transport(sock, host: str, port: int,
                        login: Callable[[paramiko.Transport], None]) -> paramiko.Transport:
        """Starts SSH on ``sock`` (a socket or a jump-host channel), checks the host key and
        runs ``login`` on the new transport. Closes it again on any failure."""
        try:
            sock.settimeout(None)
        except Exception:
            pass
        trans = paramiko.Transport(sock)
        try:
            trans.banner_timeout = 20
            _prefer_known_key_types(trans, host, port)
            trans.start_client(timeout=15)
            if not trans.is_active() or not getattr(trans, "initial_kex_done", True):
                # paramiko returns from start_client() on timeout without raising
                raise TimeoutError("SSH handshake timed out")
            _verify_or_trust_host_key(host, port, trans.get_remote_server_key())
            login(trans)
            if not trans.is_authenticated():
                raise paramiko.AuthenticationException("Authentication failed.")
        except BaseException:
            trans.close()
            raise
        return trans

    def _login(self, t: paramiko.Transport, host: str, port: int, user: str, auth: str,
               password: str, key_path: str, passphrase: str, cert_path: str = "") -> None:
        """Authenticates ``t`` with the site's logon type."""
        if auth == "interactive":
            _auth_keyboard_interactive(t, host, user, password)
            return

        if auth == "ask_password":
            # Asked once, then kept in memory (never saved) so reconnects do not ask again.
            mem_key = (host, port, user)
            pw = self._asked_passwords.get(mem_key)
            if pw is None:
                pw = _ask_user(host, user, "", "", [("Password: ", False)])[0]
            old_timeout = t.auth_timeout
            t.auth_timeout = INTERACTIVE_AUTH_TIMEOUT
            try:
                # fallback=True also answers a one-question keyboard-interactive login
                t.auth_password(user, pw)
            except paramiko.AuthenticationException:
                self._asked_passwords.pop(mem_key, None)
                raise
            finally:
                t.auth_timeout = old_timeout
            if t.is_authenticated():
                self._asked_passwords[mem_key] = pw
            return

        if auth == "password":
            if password:
                t.auth_password(user, password)
            else:
                try:
                    t.auth_none(user)
                except paramiko.BadAuthenticationType:
                    pass
                if not t.is_authenticated():
                    raise paramiko.AuthenticationException("Password not provided.")
            return

        # "key" or "agent". A server may accept the key and then still ask for a code
        # (sshd "AuthenticationMethods publickey,keyboard-interactive"): ask it.
        keys = _KeySource(auth, key_path if auth == "key" else "", passphrase if auth == "key" else "",
                          cert_path if auth == "key" else "")
        try:
            remaining = _auth_publickeys(t, user, keys)
        finally:
            keys.close()
        if t.is_authenticated():
            return
        if "keyboard-interactive" in remaining or "password" in remaining:
            _auth_keyboard_interactive(t, host, user, "")
            return
        raise paramiko.AuthenticationException(
            f"The SSH key was accepted, but the server also requires: {', '.join(remaining)} "
            "(not supported).")

    def _detach(self) -> list:
        """Marks the connection closed and hands back everything that still has to be closed."""
        with self._pool_lock:
            self.is_connected = False
            pool, self._pool = self._pool, []
            sftp, self.sftp = self.sftp, None
            target, self.target_transport = self.target_transport, None
            ssh, self.ssh_client = self.ssh_client, None
            jump, self.jump_client = self.jump_client, None
            jump_t, self.jump_transport = self.jump_transport, None
        return [o for o in (*pool, sftp, target, ssh, jump, jump_t) if o is not None]

    @staticmethod
    def _close_objects(objs: list):
        for obj in objs:
            try:
                obj.close()
            except Exception:
                pass

    def close(self):
        """Closes all active SFTP and SSH connections.

        Never waits for ``_lock``: a listing that hangs on a dead or slow link holds it, and
        close() is called from the GUI thread. Closing the transports makes such pending
        requests fail at once, so they let go of the lock."""
        self._close_objects(self._detach())

    def close_async(self):
        """Detaches the connection now (a new connect() may start right away) and closes the
        old sockets on a helper thread, so the GUI never waits for the network."""
        objs = self._detach()
        if objs:
            threading.Thread(target=self._close_objects, args=(objs,),
                             name="nodehop-conn-close", daemon=True).start()

    SFTP_TIMEOUT = 60.0  # seconds a single SFTP request may take before it fails

    @classmethod
    def _set_sftp_timeout(cls, client: Optional[paramiko.SFTPClient]):
        try:
            if client is not None:
                client.get_channel().settimeout(cls.SFTP_TIMEOUT)
        except Exception:
            pass

    def get_transport(self) -> Optional[paramiko.Transport]:
        if self.ssh_client is not None:
            return self.ssh_client.get_transport()
        return self.target_transport

    def check_alive(self) -> bool:
        """Cheap, non-blocking liveness check. Marks the connection as lost if the transport died."""
        if not self.is_connected:
            return False
        trans = self.get_transport()
        if trans is None or not trans.is_active():
            self.is_connected = False
            return False
        return True

    def open_sftp_client(self) -> Optional[paramiko.SFTPClient]:
        """Opens a new independent SFTP client channel over the active connection.

        Does not hold ``self._lock`` across network I/O so directory browsing and background
        transfer channel creation never block each other."""
        with self._pool_lock:
            if not self.is_connected:
                return None
            ssh_client = self.ssh_client
            target_transport = self.target_transport
        try:
            client = None
            if ssh_client is not None:
                client = ssh_client.open_sftp()
            elif target_transport is not None:
                client = paramiko.SFTPClient.from_transport(target_transport)
            self._set_sftp_timeout(client)
            return client
        except Exception:
            return None

    SESSION_WAIT = 3.0  # seconds open_session() keeps trying when the server has no free channel

    def open_session(self, timeout: float = 30, transport: Optional[paramiko.Transport] = None) -> paramiko.Channel:
        """Opens a session channel for a command or shell.

        Servers limit the channels per connection (OpenSSH: MaxSessions, 10 by default), and
        idle pooled SFTP sessions count. When the server refuses, idle ones are closed to make
        room, so finished transfers never keep commands (squeue, terminal) from running."""
        trans = transport or self.get_transport()
        if trans is None or not trans.is_active():
            raise RuntimeError("SSH session is no longer active.")
        waiting = False
        deadline = 0.0
        try:
            while True:
                try:
                    return trans.open_session(timeout=timeout)
                except paramiko.ChannelException as e:
                    if e.code not in (2, 4):  # only "connect failed" / "resource shortage"
                        raise
                    now = time.monotonic()
                    if not waiting:
                        waiting = True
                        deadline = now + min(self.SESSION_WAIT, timeout)
                        with self._pool_lock:
                            self._session_waiters += 1
                    elif now >= deadline:
                        raise
                with self._pool_lock:
                    # (a retry soon after may still be refused: the server frees the channel
                    # once its sftp process has exited)
                    idle = self._pool.pop() if self._pool and trans is self.get_transport() else None
                if idle is not None:
                    self._close_objects([idle])
                time.sleep(0.1)
        finally:
            if waiting:
                with self._pool_lock:
                    self._session_waiters -= 1

    def acquire_sftp(self, open_new: bool = True) -> Optional[paramiko.SFTPClient]:
        """Returns a dedicated SFTP session (reused from the pool when possible).
        ``open_new=False``: only a pooled one, never a new channel (None if none is free)."""
        while True:
            with self._pool_lock:
                client = self._pool.pop() if self._pool else None
                cur_trans = self.get_transport()
            if client is None:
                return self.open_sftp_client() if open_new else None
            chan = client.get_channel()
            trans = chan.get_transport() if chan is not None else None
            if (chan is not None and not chan.closed and trans is not None
                    and trans.is_active() and (cur_trans is None or trans is cur_trans)):
                return client
            try:
                client.close()
            except Exception:
                pass

    def release_sftp(self, client: Optional[paramiko.SFTPClient], broken: bool = False):
        """Gives a session back to the pool (or closes it if it is broken / pool is full)."""
        if client is None:
            return
        if not broken:
            chan = client.get_channel()
            trans = chan.get_transport() if chan is not None else None
            if chan is not None and not chan.closed and trans is not None and trans.is_active():
                with self._pool_lock:
                    if (self.is_connected and trans is self.get_transport() and len(self._pool) < 10
                            and not self._session_waiters):  # (a command waits for this channel)
                        self._pool.append(client)
                        return
        try:
            client.close()
        except Exception:
            pass

    def get_home_dir(self) -> str:
        """Returns the remote user's initial or home directory."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                return "/"
            try:
                return self.sftp.normalize(".")
            except Exception:
                return "/"

    def list_dir(self, remote_path: str, show_hidden: bool = False) -> List[Dict[str, Any]]:
        """
        Lists files and directories in remote_path.
        Returns list of dicts with file metadata.
        """
        return self.list_dir_resolved(remote_path, show_hidden)[1]

    @staticmethod
    def _batch_stat_symlinks(sftp: paramiko.SFTPClient, paths: List[str]) -> Dict[str, Any]:
        """Resolve symlink targets in pipelined batches of 32 instead of N serial round-trips."""
        results: Dict[str, Any] = {}
        if not paths:
            return results
        if len(paths) <= 2 or not isinstance(sftp, paramiko.SFTPClient):
            for p in paths:
                try:
                    results[p] = sftp.stat(p)
                except Exception:
                    pass
            return results
        from paramiko.sftp import CMD_ATTRS, CMD_STAT
        batch_size = 32
        for i in range(0, len(paths), batch_size):
            batch = paths[i:i + batch_size]
            pending = []
            for p in batch:
                try:
                    adj = sftp._adjust_cwd(p)
                    num = sftp._async_request(type(None), CMD_STAT, adj)
                    pending.append((p, num))
                except Exception:
                    pass
            for p, num in pending:
                try:
                    t, msg = sftp._read_response(num)
                    if t == CMD_ATTRS:
                        results[p] = paramiko.SFTPAttributes._from_msg(msg)
                except Exception:
                    pass  # dangling link or stat error
        return results

    def list_dir_resolved(self, remote_path: str, show_hidden: bool = False) -> Tuple[str, List[Dict[str, Any]]]:
        """Like list_dir(), but also returns the normalized (absolute, resolved) folder path."""
        with self._lock:
            sftp = self.sftp  # close() may clear the attribute meanwhile
            if not self.is_connected or not sftp:
                raise RuntimeError("Not connected to server.")
            return self.list_with(sftp, remote_path, show_hidden)

    @classmethod
    def list_with(cls, sftp: paramiko.SFTPClient, remote_path: str,
                  show_hidden: bool = False) -> Tuple[str, List[Dict[str, Any]]]:
        """list_dir_resolved() on a given SFTP session (e.g. a pooled one of a background job,
        so walking a big folder tree does not hold up browsing on the shared session)."""
        normalized = sftp.normalize(remote_path)
        items = sftp.listdir_attr(normalized)

        prefix = normalized.rstrip("/") + "/" if normalized != "/" else "/"
        visible_items = []
        symlink_paths = []
        for item in items:
            name = item.filename
            if not show_hidden and name.startswith(".") and name not in [".", ".."]:
                continue
            full_path = prefix + name
            is_link = stat.S_ISLNK(item.st_mode)
            if is_link:
                symlink_paths.append(full_path)
            visible_items.append((item, name, full_path, is_link))

        # Follow symlinks in pipelined batches so directories with many links stay fast.
        link_stats = cls._batch_stat_symlinks(sftp, symlink_paths)

        folders = []
        files = []

        for item, name, full_path, is_link in visible_items:
            mode = item.st_mode
            is_dir = stat.S_ISDIR(mode)
            size = item.st_size

            if is_link:
                target_st = link_stats.get(full_path)
                if target_st is not None:
                    is_dir = stat.S_ISDIR(target_st.st_mode)
                    if not is_dir:
                        size = target_st.st_size

            entry = {
                "name": name,
                "path": full_path,
                "is_dir": is_dir,
                "is_link": is_link,
                "size": size if not is_dir else 0,
                "mtime": item.st_mtime,
                "mode": mode,
                "permissions": format_permissions(mode)
            }

            if is_dir:
                folders.append(entry)
            else:
                files.append(entry)

        # Sort alphabetically (folders first)
        folders.sort(key=lambda x: x["name"].lower())
        files.sort(key=lambda x: x["name"].lower())
        return normalized, folders + files

    def mkdir(self, remote_path: str):
        """Creates remote directory."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Not connected to server.")
            self.sftp.mkdir(remote_path)

    def create_file(self, remote_path: str):
        """Creates an empty remote file. Fails if something with that name already exists."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Not connected to server.")
            try:
                self.sftp.stat(remote_path)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError(f"'{posixpath.basename(remote_path)}' already exists.")
            # "x" = O_EXCL: never truncates an existing file, even if one appeared since the check
            with self.sftp.open(remote_path, "x"):
                pass

    def remove_file(self, remote_path: str):
        """Removes a single remote file."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Not connected to server.")
            self.sftp.remove(remote_path)

    def remove_dir_recursive(self, remote_path: str):
        """Recursively removes a remote directory and all its contents."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Not connected to server.")

            for item in self.sftp.listdir_attr(remote_path):
                child_path = remote_path.rstrip("/") + "/" + item.filename
                if stat.S_ISDIR(item.st_mode) and not stat.S_ISLNK(item.st_mode):
                    self.remove_dir_recursive(child_path)
                else:
                    self.sftp.remove(child_path)
            self.sftp.rmdir(remote_path)

    def remove_tree(self, remote_path: str):
        """Deletes a remote folder with everything in it.

        One ``rm -rf`` on the server instead of one SFTP request per file (thousands of round
        trips over a jump host). Servers without a shell (SFTP-only) fall back to deleting
        over SFTP on a separate session, so browsing is not blocked while it runs."""
        path = posixpath.normpath(remote_path.strip()) if remote_path and remote_path.strip() else ""
        if not path or path in ("/", ".", ".."):
            raise RuntimeError(f"Refusing to delete '{remote_path}'.")
        try:
            code, _out, err = self.exec_command(f"rm -rf -- {shlex.quote(path)}", timeout=3600)
        except TimeoutError:
            raise
        except Exception:
            code, err = None, ""
        if code == 0:
            try:
                with self._lock:
                    if self.sftp is not None:
                        self.sftp.lstat(path)
                # still there (a restricted shell that ignores commands): delete over SFTP
            except IOError:
                return  # gone, as expected
            except Exception:
                return
        sftp = self.acquire_sftp()
        if sftp is None:
            if code is not None and err.strip():
                raise RuntimeError(err.strip())
            self.remove_dir_recursive(path)
            return
        broken = False
        try:
            self._remove_tree_sftp(sftp, path)
        except Exception:
            broken = not self.check_alive()
            raise
        finally:
            self.release_sftp(sftp, broken=broken)

    @classmethod
    def _remove_tree_sftp(cls, sftp: paramiko.SFTPClient, path: str):
        for item in sftp.listdir_attr(path):
            child = path.rstrip("/") + "/" + item.filename
            if stat.S_ISDIR(item.st_mode) and not stat.S_ISLNK(item.st_mode):
                cls._remove_tree_sftp(sftp, child)
            else:
                sftp.remove(child)
        sftp.rmdir(path)

    def rename(self, old_path: str, new_path: str):
        """Renames remote file or folder."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Not connected to server.")
            self.sftp.rename(old_path, new_path)

    def lstat(self, remote_path: str):
        """Returns lstat attributes for ``remote_path``, or None if it does not exist."""
        with self._lock:
            sftp = self.sftp
            if not self.is_connected or not sftp:
                raise RuntimeError("Not connected to server.")
            try:
                return sftp.lstat(remote_path)
            except FileNotFoundError:
                return None
            except IOError as e:
                if getattr(e, "errno", None) == errno.ENOENT:
                    return None
                raise

    def normalize_path(self, remote_path: str) -> str:
        """Resolves ``remote_path`` to its canonical path on the server."""
        with self._lock:
            sftp = self.sftp
            if not self.is_connected or not sftp:
                raise RuntimeError("Not connected to server.")
            return sftp.normalize(remote_path)

    def move_entry(self, src: str, dst: str, overwrite: bool = False):
        """Moves a remote file or folder from ``src`` to ``dst``.

        Uses SFTP ``rename`` first (atomic and works on SFTP-only servers). Falls back to
        ``mv`` over SSH when ``rename`` fails (e.g. across mount points / filesystems).
        Refuses to overwrite an existing ``dst`` unless ``overwrite=True``. An overwritten
        ``dst`` is only deleted once the move worked: if it fails, ``dst`` is left as it was.
        """
        existing = self.lstat(dst)
        if existing is None:
            self._move_to_free_path(src, dst)
            return
        if not overwrite:
            raise FileExistsError(f"'{posixpath.basename(dst)}' already exists in destination.")
        existing_dir = stat.S_ISDIR(existing.st_mode) and not stat.S_ISLNK(existing.st_mode)
        if not existing_dir:
            # File (or link) over file: posix-rename swaps it in atomically
            try:
                with self._lock:
                    if not self.is_connected or not self.sftp:
                        raise RuntimeError("Not connected to server.")
                    self.sftp.posix_rename(src, dst)
                return
            except Exception:
                pass  # no posix-rename, a folder onto a file, another filesystem...
        # Park the old one next to it (same folder, so a plain rename) until the move worked
        backup = f"{dst}.nodehop-old-{os.urandom(4).hex()}"
        self.rename(dst, backup)
        try:
            self._move_to_free_path(src, dst)
        except BaseException:
            try:
                self.rename(backup, dst)
            except Exception:
                pass
            raise
        try:
            if existing_dir:
                self.remove_tree(backup)
            else:
                self.remove_file(backup)
        except Exception as e:
            raise RuntimeError(f"Moved, but the replaced item could not be deleted; it is kept "
                               f"as {posixpath.basename(backup)} ({e})") from e

    def _move_to_free_path(self, src: str, dst: str):
        """Moves ``src`` to ``dst``, which does not exist: SFTP rename, else ``mv`` on the server."""
        try:
            self.rename(src, dst)
            return
        except Exception as rename_err:
            # Cross-filesystem moves (EXDEV) cannot be done via SFTP rename; try shell mv.
            q_src, q_dst = shlex.quote(src), shlex.quote(dst)
            cmd = (f"if [ -e {q_dst} ] || [ -L {q_dst} ]; then "
                   f"echo 'already exists' >&2; exit 1; fi; mv -- {q_src} {q_dst}")
            try:
                code, out, err = self.exec_command(cmd, timeout=3600)
            except Exception:
                raise rename_err
            if code != 0:
                msg = err.strip() or out.strip()
                raise RuntimeError(msg) if msg else rename_err
            # Verify the move actually took place (a restricted/stub shell may exit 0 without acting)
            if self.lstat(dst) is None:
                raise rename_err

    def exec_command(self, cmd: str, timeout: int = 30) -> Tuple[int, str, str]:
        """
        Executes an SSH command on the remote host (e.g. squeue, nvidia-smi).
        Returns (exit_code, stdout, stderr). Runs on its own channel so it never
        blocks directory listing or transfers.
        """
        if not self.is_connected:
            raise RuntimeError("Not connected to server.")
        trans = self.get_transport()
        if trans is None or not trans.is_active():
            raise RuntimeError("SSH session is no longer active.")

        channel = self.open_session(timeout, trans)
        try:
            channel.settimeout(1.0)
            channel.exec_command(cmd)
            out_chunks: List[bytes] = []
            err_chunks: List[bytes] = []
            deadline = time.monotonic() + timeout
            while True:
                got = False
                if channel.recv_ready():
                    out_chunks.append(channel.recv(65536))
                    got = True
                if channel.recv_stderr_ready():
                    err_chunks.append(channel.recv_stderr(65536))
                    got = True
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                if channel.closed and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Command timed out after {timeout} s: {cmd}")
                if not got:
                    time.sleep(0.03)
            exit_code = channel.recv_exit_status() if channel.exit_status_ready() else -1
            return (exit_code,
                    b"".join(out_chunks).decode("utf-8", errors="replace"),
                    b"".join(err_chunks).decode("utf-8", errors="replace"))
        finally:
            try:
                channel.close()
            except Exception:
                pass

    # ----------------------------------------------------------- folder sizes (du)
    DU_BATCH = 200  # folders per du command (keeps the command line short)
    DU_DEPTH = 3  # subfolders this many levels down are listed too (same reading, more lines)

    def dir_sizes(self, paths: List[str], timeout: int = 3600,
                  cancel: Optional[threading.Event] = None) -> Dict[str, Dict[str, Any]]:
        """Total size of everything inside each folder, measured by ``du`` on the server.

        Returns path -> {"bytes": int or None, "partial": bool, "approx": bool, "error": str,
        "since": server time (s) when du started, or None, "newest": time (s) of the newest change
        anywhere inside, missing when the server's du cannot tell}. Subfolders up to DU_DEPTH levels
        down come for free from the same du run and are included with "child": True.
        "partial": some subfolders could not be read, so the total is a lower bound.
        "approx": the server's du could only report disk usage in KiB (not GNU du).
        Raises SizeCancelled when ``cancel`` is set; du is then stopped on the server too."""
        results: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(paths), self.DU_BATCH):
            results.update(self._du_batch(paths[i:i + self.DU_BATCH], timeout, cancel))
        return results

    def _du_batch(self, paths: List[str], timeout: int,
                  cancel: Optional[threading.Event]) -> Dict[str, Dict[str, Any]]:
        args = " ".join(shlex.quote(p) for p in paths)
        depth = int(self.DU_DEPTH)
        # -b: the bytes the files hold (as listed and as downloaded), -D: a folder given as a
        # symlink is measured, links inside are not followed, -l: each folder counts all its
        # files (else du skips what an earlier folder already counted, e.g. a folder and a
        # symlink to it, or hard links). --time: the newest change inside, from the same reading.
        # env: also works in csh-type shells.
        _code, out, err, since = self._exec_cancellable(
            f"env LC_ALL=C du -bDl --time --time-style=+%s -d {depth} -- {args}", timeout, cancel)
        unit, times = 1, True
        if not _du_lines(out, times) and ("illegal option" in err or "invalid option" in err
                                          or "unrecognized option" in err):
            # BSD / BusyBox du: no -b / -D / --time; disk usage in KiB is the closest it gets
            _code, out, err, since = self._exec_cancellable(
                f"env LC_ALL=C du -kH -d {depth} -- {args}", timeout, cancel)
            unit, times = 1024, False
        results = parse_du_output(out, err, paths, unit=unit, times=times)
        for res in results.values():
            res["since"] = since
        return results

    # ----------------------------------------------------------- search by name (find)
    def search_tree(self, root: str, query: str, on_found: Callable[[List[Dict[str, Any]]], bool],
                    show_hidden: bool = False, cancel: Optional[threading.Event] = None,
                    timeout: int = 3600) -> bool:
        """Files and folders at any depth inside ``root`` whose name contains ``query`` (lower
        case), looked for by ``find`` on the server; links to folders are not followed.

        ``on_found`` gets them (entries like those of list_dir) in groups as they are found and
        returns False to stop. Returns True when some folders could not be read. Raises
        SizeCancelled when ``cancel`` is set; find is then stopped on the server too."""
        skip: List[str] = []
        if root == "/":
            for folder in SEARCH_SKIP:
                skip += ["-path", folder, "-prune", "-o"]
        if not show_hidden:
            skip += ["-name", ".?*", "-prune", "-o"]
        # find folds only the letters its locale knows, so others match anything there and are
        # compared here (as in the list of the open folder)
        pattern = "".join(c if c.isascii() else "*" for c in re.sub(r"([\\*?\[\]])", r"\\\1", query))
        # env: also works in csh-type shells. -mindepth 1: a hidden folder can be searched itself
        cmd = "env find -H " + shlex.join([root, "-mindepth", "1", *skip, "-iname", f"*{pattern}*",
                                           "-printf", r"%y %Y %s %T@ %m %p\0"])
        rest = b""
        any_found = False

        def on_out(chunk: bytes) -> bool:
            nonlocal rest, any_found
            *records, rest = (rest + chunk).split(b"\0")
            entries = [e for e in map(_find_entry, records) if e and query in e["name"].lower()]
            any_found = any_found or bool(records)
            self._add_link_sizes(entries)
            return on_found(entries) if entries else True

        code, _out, err, since = self._exec_cancellable(cmd, timeout, cancel, on_out)
        if not any_found and (since is None or code == 127 or "-printf" in err):
            # No find, not GNU find (macOS, BusyBox), or no Unix shell (Windows): read the folders
            return self._search_sftp(root, query, on_found, show_hidden, cancel)
        if not any_found:
            for line in err.splitlines():
                if any(q in line for q in (f"'{root}'", f"‘{root}’", f": {root}: ")):
                    raise RuntimeError(line)  # the folder itself is gone or unreadable
        return bool(err.strip())

    def _add_link_sizes(self, entries: List[Dict[str, Any]]):
        """find tells the length of a link; the lists show the size of the file behind it."""
        links = [e for e in entries if e["is_link"] and not e["is_dir"]]
        if not links:
            return
        with self._lock:
            stats = self._batch_stat_symlinks(self.sftp, [e["path"] for e in links]) if self.sftp else {}
        for e in links:
            if e["path"] in stats:
                e["size"] = stats[e["path"]].st_size or 0

    def _search_sftp(self, root: str, query: str, on_found: Callable[[List[Dict[str, Any]]], bool],
                     show_hidden: bool, cancel: Optional[threading.Event]) -> bool:
        """search_tree() without a command on the server: every folder is listed over SFTP."""
        sftp = self.acquire_sftp()  # one of its own: browsing goes on meanwhile
        partial = broken = False
        folders = deque([root])
        try:
            while folders:
                if cancel is not None and cancel.is_set():
                    raise SizeCancelled("Stopped.")
                folder = folders.popleft()
                try:
                    items = (self.list_with(sftp, folder, show_hidden)[1] if sftp is not None
                             else self.list_dir(folder, show_hidden))
                except OSError:
                    if folder == root or not self.is_connected:
                        raise
                    partial = True  # no permission, or deleted meanwhile
                    continue
                folders.extend(e["path"] for e in items if e["is_dir"] and not e["is_link"]
                               and not (root == "/" and e["path"] in SEARCH_SKIP))
                found = [e for e in items if query in e["name"].lower()]
                if found and not on_found(found):
                    break
        except SizeCancelled:
            raise
        except Exception:
            broken = True
            raise
        finally:
            self.release_sftp(sftp, broken=broken)
        return partial

    PID_MARK = "NODEHOP_PID"

    def _exec_cancellable(self, cmd: str, timeout: int, cancel: Optional[threading.Event],
                          on_out: Optional[Callable[[bytes], bool]] = None) -> Tuple[int, str, str, Optional[int]]:
        """Like exec_command, but ``cancel`` (or the timeout) stops the command on the server:
        the shell prints its PID (and the server's clock) and then becomes the command, which
        is killed by that PID. Returns (exit code, stdout, stderr, server time at the start).
        ``on_out`` gets the output piece by piece as it arrives (stdout is then returned empty);
        when it returns False the command is stopped too, without an error."""
        if not self.is_connected:
            raise RuntimeError("Not connected to server.")
        trans = self.get_transport()
        if trans is None or not trans.is_active():
            raise RuntimeError("SSH session is no longer active.")

        channel = self.open_session(30, trans)
        pid: Optional[str] = None
        server_time: Optional[int] = None
        head = b""  # output until the PID line
        out_chunks: List[bytes] = []
        err_chunks: List[bytes] = []
        try:
            channel.settimeout(1.0)
            # backticks, not $(...): also understood by csh-type login shells. The marker keeps
            # a number printed by a chatty shell rc file from being taken for the PID (and killed)
            channel.exec_command(f"echo {self.PID_MARK} $$ `date +%s`; exec {cmd}")
            deadline = time.monotonic() + timeout
            while True:
                got = False
                if channel.recv_ready():
                    chunk = channel.recv(65536)
                    got = True
                    if pid is None:
                        head += chunk
                        while pid is None and b"\n" in head:  # (lines before it: a chatty shell rc file)
                            first, head = head.split(b"\n", 1)
                            parts = first.decode("ascii", "replace").split()
                            if (len(parts) in (2, 3) and parts[0] == self.PID_MARK
                                    and parts[1].isdigit()):
                                pid = parts[1]
                                if len(parts) == 3 and parts[2].isdigit():
                                    server_time = int(parts[2])
                        chunk = head if pid is not None else b""
                    if chunk and on_out is None:
                        out_chunks.append(chunk)
                    elif chunk and not on_out(chunk):
                        self._kill_remote_pid(pid)
                        return 0, "", b"".join(err_chunks).decode("utf-8", errors="replace"), server_time
                if channel.recv_stderr_ready():
                    err_chunks.append(channel.recv_stderr(65536))
                    got = True
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                if channel.closed and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                if cancel is not None and cancel.is_set():
                    self._kill_remote_pid(pid)
                    raise SizeCancelled("Stopped.")
                if time.monotonic() > deadline:
                    self._kill_remote_pid(pid)
                    raise TimeoutError(f"Gave up after {timeout // 60} min.")
                if not got:
                    time.sleep(0.05)
            exit_code = channel.recv_exit_status() if channel.exit_status_ready() else -1
            if pid is None:
                out_chunks = [head]  # no PID line came: keep the output anyway
            return (exit_code, b"".join(out_chunks).decode("utf-8", errors="replace"),
                    b"".join(err_chunks).decode("utf-8", errors="replace"), server_time)
        finally:
            try:
                channel.close()
            except Exception:
                pass

    def _kill_remote_pid(self, pid: Optional[str]):
        if pid:
            try:
                self.exec_command(f"kill {pid}", timeout=10)
            except Exception:  # noqa: BLE001 - best effort; the channel is closed anyway
                pass

    def get_active_terminal_cwds(self) -> List[str]:
        """
        Detects all current working directories of active interactive terminal shells
        (bash, zsh, sh, fish) for the current user on the remote cluster.
        Returns a list of unique directory paths ordered by most recently active.
        """
        if not self.is_connected:
            return []

        # Script to query active TTYs ordered by access time, and their cwd
        script = (
            'for dev in $(ls -t /dev/pts/ 2>/dev/null); do '
            '  case "$dev" in '
            '    ptmx) continue ;; '
            '    [0-9]*) '
            '      tty="pts/$dev"; '
            '      for p in $(pgrep -u "$USER" -t "$tty" 2>/dev/null); do '
            '        c=$(readlink -e "/proc/$p/cwd" 2>/dev/null); '
            '        if [ -n "$c" ] && [ -d "$c" ]; then '
            '          echo "$c"; '
            '        fi; '
            '      done ;; '
            '  esac; '
            'done; '
            'ps -u "$USER" -o pid=,tty=,comm= 2>/dev/null | while read -r pid tty comm; do '
            '  if [ -n "$tty" ] && [ "$tty" != "?" ]; then '
            '    case "$comm" in '
            '      *bash*|*zsh*|*sh*|*csh*|*tcsh*|*fish*) '
            '        c=$(readlink -e "/proc/$pid/cwd" 2>/dev/null); '
            '        if [ -n "$c" ] && [ -d "$c" ]; then '
            '          echo "$c"; '
            '        fi ;; '
            '    esac; '
            '  fi; '
            'done'
        )
        cwds = []
        try:
            code, stdout, stderr = self.exec_command(f"sh -c '{script}'", timeout=5)
            if code == 0 and stdout:
                for line in stdout.splitlines():
                    path = line.strip()
                    if path.startswith("/") and path not in cwds:
                        cwds.append(path)
        except Exception:
            pass

        # Also inspect local terminal window titles for host match
        try:
            target_user = (self.current_site_info.get("username") or "").strip()
            target_host = (self.current_site_info.get("host") or "").strip()
            if target_user or target_host:
                titles: List[str] = []
                if sys.platform == "win32":
                    titles = self._windows_terminal_titles()
                elif sys.platform == "darwin":
                    titles = self._macos_terminal_titles()
                else:
                    w_out = subprocess.check_output(['xprop', '-root', '_NET_CLIENT_LIST'], text=True, timeout=2, stderr=subprocess.DEVNULL)
                    if '#' in w_out:
                        for wid in w_out.split('#')[1].strip().split(','):
                            wid = wid.strip()
                            try:
                                w_class = subprocess.check_output(['xprop', '-id', wid, 'WM_CLASS'], text=True, timeout=2, stderr=subprocess.DEVNULL).lower()
                                if 'terminal' in w_class:
                                    w_name = subprocess.check_output(['xprop', '-id', wid, '_NET_WM_NAME'], text=True, timeout=2, stderr=subprocess.DEVNULL).strip()
                                    titles.append(w_name)
                            except Exception:
                                pass
                for w_name in titles:
                    # Title format: username@host:path
                    matches_user = bool(target_user) and target_user in w_name
                    matches_host = bool(target_host) and target_host in w_name
                    if ':' in w_name and (matches_user or matches_host):
                        raw_path = w_name.split(':')[-1].strip().strip('"')
                        if raw_path.startswith('~'):
                            home = self.get_home_dir() or "/"
                            resolved = home.rstrip('/') + raw_path[1:]
                            if resolved not in cwds:
                                cwds.append(resolved)
                        elif raw_path.startswith('/'):
                            if raw_path not in cwds:
                                cwds.append(raw_path)
        except Exception:
            pass

        return cwds

    @staticmethod
    def _windows_terminal_titles() -> List[str]:
        """Returns titles of visible Windows terminal windows (Windows Terminal, Console, mintty, PuTTY)."""
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        term_classes = ("cascadia_hosting_window_class", "consolewindowclass", "mintty", "putty")
        titles: List[str] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            if cls_buf.value.lower() not in term_classes:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value:
                    titles.append(buf.value)
            return True

        user32.EnumWindows(_cb, 0)
        return titles

    @staticmethod
    def _macos_terminal_titles() -> List[str]:
        """Returns window titles of macOS Terminal.app (only if Terminal is already running)."""
        script = (
            'if application "Terminal" is running then\n'
            '  tell application "Terminal"\n'
            '    set out to ""\n'
            '    repeat with w in windows\n'
            '      try\n'
            '        set out to out & (name of w) & linefeed\n'
            '      end try\n'
            '    end repeat\n'
            '    return out\n'
            '  end tell\n'
            'end if'
        )
        try:
            out = subprocess.check_output(
                ["osascript", "-e", script],
                text=True, encoding="utf-8", errors="replace", timeout=2,
                stderr=subprocess.DEVNULL,
            )
            return [line.strip() for line in out.splitlines() if line.strip()]
        except Exception:
            return []

    def get_active_terminal_cwd(self) -> Optional[str]:
        """Returns the most recent active terminal cwd, or None."""
        cwds = self.get_active_terminal_cwds()
        return cwds[0] if cwds else None
