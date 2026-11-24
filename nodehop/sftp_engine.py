import errno
import os
import sys
import posixpath
import stat
import time
import socket
import tempfile
import threading
import shlex
import subprocess
from typing import List, Dict, Optional, Callable, Tuple, Any
from pathlib import Path

import paramiko
from nodehop.utils.formatters import format_permissions

_HOST_KEYS_LOCK = threading.Lock()


def _app_known_hosts_path() -> Path:
    from nodehop.config import config_dir
    return config_dir() / "known_hosts"


def _kh_host_label(host: str, port: int) -> str:
    p = int(port or 22)
    return host if p == 22 else f"[{host}]:{p}"


def _load_host_keys_file(path: Path) -> paramiko.HostKeys:
    hk = paramiko.HostKeys()
    if path.is_file():
        try:
            hk.load(str(path))
        except Exception:
            pass
    return hk


def _lookup_known_host_keys(host: str, port: int) -> Dict[str, paramiko.PKey]:
    label = _kh_host_label(host, port)
    found: Dict[str, paramiko.PKey] = {}
    for kh_path in (Path.home() / ".ssh" / "known_hosts", _app_known_hosts_path()):
        entry = _load_host_keys_file(kh_path).lookup(label)
        if entry:
            for ktype in entry.keys():
                found[ktype] = entry[ktype]
    return found


def _trust_host_key(host: str, port: int, remote_key: paramiko.PKey) -> None:
    label = _kh_host_label(host, port)
    kh_path = _app_known_hosts_path()
    kh_path.parent.mkdir(parents=True, exist_ok=True)
    hk = _load_host_keys_file(kh_path)
    hk.add(label, remote_key.get_name(), remote_key)
    fd, tmp = tempfile.mkstemp(prefix="known_hosts.", suffix=".tmp", dir=str(kh_path.parent))
    try:
        os.close(fd)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        hk.save(tmp)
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
        if known:
            expected = known.get(remote_key.get_name())
            if expected != remote_key:
                if expected is None:
                    expected = next(iter(known.values()))
                raise paramiko.BadHostKeyException(label, remote_key, expected)
            return
        _trust_host_key(host, port, remote_key)


def _prefer_known_key_types(transport: paramiko.Transport, host: str, port: int) -> None:
    with _HOST_KEYS_LOCK:
        known = _lookup_known_host_keys(host, port)
    if not known:
        return
    keytype = next(iter(known.keys()))
    sec_opts = transport.get_security_options()
    if keytype == "ssh-rsa":
        if "rsa-sha2-512" in sec_opts.key_types:
            keytype = "rsa-sha2-512"
        elif "rsa-sha2-256" in sec_opts.key_types:
            keytype = "rsa-sha2-256"
    sec_opts.key_types = [keytype] + [k for k in sec_opts.key_types if k != keytype]


class _TrustOnFirstUsePolicy(paramiko.MissingHostKeyPolicy):
    """Verify server keys against known_hosts; trust & pin on first connection."""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port

    def missing_host_key(self, client, hostname, key):
        _verify_or_trust_host_key(self.host, self.port, key)
        client.get_host_keys().add(hostname, key.get_name(), key)


def _configure_ssh_client_host_keys(client: paramiko.SSHClient, host: str, port: int) -> None:
    try:
        client.load_system_host_keys()
    except Exception:
        pass
    app_kh = _app_known_hosts_path()
    if app_kh.is_file():
        try:
            client.load_host_keys(str(app_kh))
        except Exception:
            pass
    client.set_missing_host_key_policy(_TrustOnFirstUsePolicy(host, port))

def replace_remote_file(sftp: paramiko.SFTPClient, src: str, dst: str):
    """Moves ``src`` over ``dst`` on the server, replacing it atomically when possible.

    SFTP v3 rename fails if the target exists; OpenSSH's posix-rename extension does not."""
    try:
        sftp.posix_rename(src, dst)
        return
    except IOError:
        pass
    try:
        sftp.rename(src, dst)
        return
    except IOError:
        pass
    try:
        sftp.remove(dst)
    except IOError:
        pass
    sftp.rename(src, dst)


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

class SftpConnection:
    """
    Manages active SFTP and SSH connections, supporting both direct
    and Jump Host (ProxyJump / Bastion) connections.
    """
    def __init__(self):
        self.ssh_client: Optional[paramiko.SSHClient] = None
        self.jump_client: Optional[paramiko.SSHClient] = None
        self.target_transport: Optional[paramiko.Transport] = None
        self.sftp: Optional[paramiko.SFTPClient] = None
        self.is_connected: bool = False
        self.current_site_info: Dict[str, Any] = {}
        self._lock = threading.RLock()
        # Pool of idle SFTP sessions reused by the transfer workers.
        self._pool: List[paramiko.SFTPClient] = []
        self._pool_lock = threading.Lock()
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

        target_host = config.get("host", "").strip()
        target_port = int(config.get("port", 22) or 22)
        target_user = config.get("username", "").strip()
        target_auth = config.get("auth_type", "password")
        target_pass = config.get("password", "")
        # If auth_type is password, ignore any SSH key configured!
        target_key = config.get("key_path", "") if target_auth == "key" else ""
        target_passphrase = config.get("key_passphrase", "")

        use_jump = config.get("use_jump", False)
        jump_host = config.get("jump_host", "").strip()
        jump_port = int(config.get("jump_port", 22) or 22)
        jump_user = config.get("jump_user", "").strip()
        jump_auth = config.get("jump_auth_type", "password")
        jump_pass = config.get("jump_password", "")
        jump_key = config.get("jump_key_path", "") if jump_auth == "key" else ""

        if not target_host or not target_user:
            return False, "Target host and username are required."

        try:
            if use_jump:
                if not jump_host or not jump_user:
                    return False, "Jump Host (Intermediate host) was enabled, but host or username is empty."

                # Step 1: Connect to Jump Host
                self.jump_client = paramiko.SSHClient()
                _configure_ssh_client_host_keys(self.jump_client, jump_host, jump_port)
                
                jump_pkey = None
                if jump_auth == "key" and jump_key and os.path.exists(jump_key):
                    jump_pkey = load_private_key(jump_key, jump_pass)

                self.jump_client.connect(
                    hostname=jump_host,
                    port=jump_port,
                    username=jump_user,
                    password=jump_pass if not jump_pkey else None,
                    pkey=jump_pkey,
                    timeout=15,
                    banner_timeout=20,
                    auth_timeout=30,
                    look_for_keys=(jump_auth == "key"),
                    allow_agent=(jump_auth == "key")
                )

                # Step 2: Open channel through Jump Host to Target
                jump_trans = self.jump_client.get_transport()
                if not jump_trans:
                    self.close()
                    return False, "Failed to start Jump host transport."

                dest_addr = (target_host, target_port)
                local_addr = ("127.0.0.1", 0)
                channel = jump_trans.open_channel("direct-tcpip", dest_addr, local_addr, timeout=15)
                if not channel:
                    self.close()
                    return False, f"Failed to open tunnel to {target_host}:{target_port} via Jump host."

                # Step 3: Connect SSH Transport over the channel
                self.target_transport = paramiko.Transport(channel)
                _prefer_known_key_types(self.target_transport, target_host, target_port)
                self.target_transport.start_client(timeout=15)
                _verify_or_trust_host_key(
                    target_host, target_port, self.target_transport.get_remote_server_key()
                )

                target_pkey = None
                if target_auth == "key" and target_key and os.path.exists(target_key):
                    target_pkey = load_private_key(target_key, target_passphrase or target_pass)

                if not target_pkey and target_auth == "key":
                    target_pkey = self._agent_auth(self.target_transport, target_user)
                if target_pkey is True:
                    pass  # authenticated with an SSH agent key
                elif target_pkey:
                    self.target_transport.auth_publickey(target_user, target_pkey)
                elif target_pass:
                    self.target_transport.auth_password(target_user, target_pass)
                else:
                    try:
                        self.target_transport.auth_none(target_user)
                    except Exception:
                        self.close()
                        return False, "Password or valid SSH key not provided."

                if not self.target_transport.is_authenticated():
                    self.close()
                    return False, f"Authentication failed on {target_host}."

                self.sftp = paramiko.SFTPClient.from_transport(self.target_transport)
                if self.sftp is None:
                    self.close()
                    return False, f"Failed to start SFTP subsystem on {target_host}."

            else:
                # Direct Connection
                self.ssh_client = paramiko.SSHClient()
                _configure_ssh_client_host_keys(self.ssh_client, target_host, target_port)

                target_pkey = None
                if target_auth == "key" and target_key and os.path.exists(target_key):
                    target_pkey = load_private_key(target_key, target_passphrase or target_pass)

                # Key auth without a loadable key file: let paramiko try the SSH agent and
                # ~/.ssh/id_* (before, nothing was tried and the login always failed).
                use_keys = target_auth == "key" and not target_pkey
                self.ssh_client.connect(
                    hostname=target_host,
                    port=target_port,
                    username=target_user,
                    password=target_pass if not target_pkey else None,
                    pkey=target_pkey,
                    timeout=15,
                    banner_timeout=20,
                    auth_timeout=30,
                    look_for_keys=use_keys,
                    allow_agent=use_keys
                )
                self.sftp = self.ssh_client.open_sftp()

            self._set_sftp_timeout(self.sftp)

            for trans in (self.get_transport(), self.jump_client.get_transport() if self.jump_client else None):
                if trans is not None:
                    try:
                        trans.set_keepalive(self.keepalive_interval)
                    except Exception:
                        pass

            self.is_connected = True
            msg = f"Connected to {target_host}"
            if use_jump:
                msg += f" (via Jump Host: {jump_host})"
            return True, msg

        except paramiko.BadHostKeyException as e:
            self.close()
            return False, (
                f"SSH host key verification failed for {e.hostname}! The server key changed "
                f"(got {e.key.get_name()}, expected {e.expected_key.get_name()}). "
                f"If this is expected, remove the old entry from known_hosts."
            )
        except paramiko.ChannelException as e:
            self.close()
            return False, (f"Jump host could not open a tunnel to {target_host}:{target_port} "
                           f"({e}). Check the target address and that TCP forwarding is allowed.")
        except paramiko.AuthenticationException:
            self.close()
            return False, "Authentication failed: Invalid username, password, or SSH key."
        except (socket.timeout, TimeoutError):
            self.close()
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
            return False, f"Connection error: {str(e) or e.__class__.__name__}"

    @staticmethod
    def _agent_auth(transport: paramiko.Transport, user: str):
        """Tries the keys of a running SSH agent. Returns True when one was accepted."""
        try:
            keys = paramiko.Agent().get_keys()
        except Exception:
            return None
        for key in keys:
            try:
                transport.auth_publickey(user, key)
                if transport.is_authenticated():
                    return True
            except paramiko.AuthenticationException:
                continue
            except Exception:
                break
        return None

    def _detach(self) -> list:
        """Marks the connection closed and hands back everything that still has to be closed."""
        with self._pool_lock:
            self.is_connected = False
            pool, self._pool = self._pool, []
            sftp, self.sftp = self.sftp, None
            target, self.target_transport = self.target_transport, None
            ssh, self.ssh_client = self.ssh_client, None
            jump, self.jump_client = self.jump_client, None
        return [o for o in (*pool, sftp, target, ssh, jump) if o is not None]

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
                    if self.is_connected and trans is self.get_transport() and len(self._pool) < 10:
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
            link_stats = self._batch_stat_symlinks(sftp, symlink_paths)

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
        Refuses to overwrite an existing ``dst`` unless ``overwrite=True``.
        """
        existing = self.lstat(dst)
        if existing is not None:
            if not overwrite:
                raise FileExistsError(f"'{posixpath.basename(dst)}' already exists in destination.")
            if stat.S_ISDIR(existing.st_mode) and not stat.S_ISLNK(existing.st_mode):
                self.remove_tree(dst)
            else:
                self.remove_file(dst)
        try:
            self.rename(src, dst)
            return
        except Exception as rename_err:
            # Cross-filesystem moves (EXDEV) cannot be done via SFTP rename; try shell mv.
            q_src, q_dst = shlex.quote(src), shlex.quote(dst)
            if overwrite:
                cmd = f"mv -- {q_src} {q_dst}"
            else:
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

        channel = trans.open_session(timeout=timeout)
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
