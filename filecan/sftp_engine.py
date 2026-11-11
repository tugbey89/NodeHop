import os
import stat
import time
import socket
import threading
from typing import List, Dict, Optional, Callable, Tuple, Any
from pathlib import Path

import paramiko
from filecan.utils.formatters import format_permissions

def load_private_key(key_path: str, password: Optional[str] = None) -> Optional[paramiko.PKey]:
    """Attempts to load private key using known key types (Ed25519, RSA, ECDSA)."""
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
    Manages an active SFTP and SSH connection, supporting both direct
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

    def connect(self, config: Dict[str, Any]) -> Tuple[bool, str]:
        """
        Establishes connection based on config dictionary.
        Returns (success: bool, message: str).
        """
        self.close()
        self.current_site_info = dict(config)

        target_host = config.get("host", "").strip()
        target_port = int(config.get("port", 22) or 22)
        target_user = config.get("username", "").strip()
        target_auth = config.get("auth_type", "password")
        target_pass = config.get("password", "")
        target_key = config.get("key_path", "")
        target_passphrase = config.get("key_passphrase", "")

        use_jump = config.get("use_jump", False)
        jump_host = config.get("jump_host", "").strip()
        jump_port = int(config.get("jump_port", 22) or 22)
        jump_user = config.get("jump_user", "").strip()
        jump_auth = config.get("jump_auth_type", "password")
        jump_pass = config.get("jump_password", "")
        jump_key = config.get("jump_key_path", "")

        if not target_host or not target_user:
            return False, "Hedef sunucu adresi ve kullanıcı adı gereklidir."

        try:
            if use_jump:
                if not jump_host or not jump_user:
                    return False, "Jump Host (Ara Bilgisayar) seçildi ancak sunucu veya kullanıcı adı boş."

                # Step 1: Connect to Jump Host
                self.jump_client = paramiko.SSHClient()
                self.jump_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                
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
                    look_for_keys=False
                )

                # Step 2: Open channel through Jump Host to Target
                jump_trans = self.jump_client.get_transport()
                if not jump_trans:
                    return False, "Jump host transport başlatılamadı."

                dest_addr = (target_host, target_port)
                local_addr = (jump_host, jump_port)
                channel = jump_trans.open_channel("direct-tcpip", dest_addr, local_addr, timeout=15)
                if not channel:
                    return False, f"Jump host üzerinden {target_host}:{target_port} adresine tünel açılamadı."

                # Step 3: Connect SSH Transport over the channel
                self.target_transport = paramiko.Transport(channel)
                self.target_transport.start_client(timeout=15)

                target_pkey = None
                if target_auth == "key" and target_key and os.path.exists(target_key):
                    target_pkey = load_private_key(target_key, target_passphrase or target_pass)

                if target_pkey:
                    self.target_transport.auth_publickey(target_user, target_pkey)
                elif target_pass:
                    self.target_transport.auth_password(target_user, target_pass)
                else:
                    try:
                        self.target_transport.auth_none(target_user)
                    except Exception:
                        return False, "Şifre veya geçerli SSH anahtarı sağlanmadı."

                if not self.target_transport.is_authenticated():
                    return False, f"{target_host} üzerinde kimlik doğrulanamadı."

                self.sftp = paramiko.SFTPClient.from_transport(self.target_transport)

            else:
                # Direct Connection
                self.ssh_client = paramiko.SSHClient()
                self.ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

                target_pkey = None
                if target_auth == "key" and target_key and os.path.exists(target_key):
                    target_pkey = load_private_key(target_key, target_passphrase or target_pass)

                use_keys = bool(target_pkey) or (target_auth == "key")
                self.ssh_client.connect(
                    hostname=target_host,
                    port=target_port,
                    username=target_user,
                    password=target_pass if not target_pkey else None,
                    pkey=target_pkey,
                    timeout=15,
                    look_for_keys=use_keys,
                    allow_agent=use_keys
                )
                self.sftp = self.ssh_client.open_sftp()

            self.is_connected = True
            msg = f"{target_host} sunucusuna bağlandı"
            if use_jump:
                msg += f" (Jump Host: {jump_host} üzerinden)"
            return True, msg

        except paramiko.AuthenticationException:
            self.close()
            return False, "Kimlik doğrulama hatası: Kullanıcı adı, şifre veya SSH anahtarı hatalı."
        except socket.timeout:
            self.close()
            return False, "Bağlantı zaman aşımına uğradı (Timeout). Ağ bağlantısını kontrol edin."
        except Exception as e:
            self.close()
            return False, f"Bağlantı hatası: {str(e)}"

    def close(self):
        """Closes all active SFTP and SSH connections."""
        with self._lock:
            self.is_connected = False
            if self.sftp:
                try:
                    self.sftp.close()
                except Exception:
                    pass
                self.sftp = None

            if self.target_transport:
                try:
                    self.target_transport.close()
                except Exception:
                    pass
                self.target_transport = None

            if self.ssh_client:
                try:
                    self.ssh_client.close()
                except Exception:
                    pass
                self.ssh_client = None

            if self.jump_client:
                try:
                    self.jump_client.close()
                except Exception:
                    pass
                self.jump_client = None

    def get_home_dir(self) -> str:
        """Returns the remote user's initial or home directory."""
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
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Sunucuya bağlı değilsiniz.")

            normalized = self.sftp.normalize(remote_path)
            items = self.sftp.listdir_attr(normalized)

            folders = []
            files = []

            for item in items:
                name = item.filename
                if not show_hidden and name.startswith(".") and name not in [".", ".."]:
                    continue

                mode = item.st_mode
                is_dir = stat.S_ISDIR(mode)
                is_link = stat.S_ISLNK(mode)

                full_path = (normalized.rstrip("/") + "/" + name) if normalized != "/" else "/" + name

                entry = {
                    "name": name,
                    "path": full_path,
                    "is_dir": is_dir,
                    "is_link": is_link,
                    "size": item.st_size if not is_dir else 0,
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
            return folders + files

    def mkdir(self, remote_path: str):
        """Creates remote directory."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Bağlantı yok.")
            self.sftp.mkdir(remote_path)

    def remove_file(self, remote_path: str):
        """Removes a single remote file."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Bağlantı yok.")
            self.sftp.remove(remote_path)

    def remove_dir_recursive(self, remote_path: str):
        """Recursively removes a remote directory and all its contents."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Bağlantı yok.")

            for item in self.sftp.listdir_attr(remote_path):
                child_path = remote_path.rstrip("/") + "/" + item.filename
                if stat.S_ISDIR(item.st_mode):
                    self.remove_dir_recursive(child_path)
                else:
                    self.sftp.remove(child_path)
            self.sftp.rmdir(remote_path)

    def rename(self, old_path: str, new_path: str):
        """Renames remote file or folder."""
        with self._lock:
            if not self.is_connected or not self.sftp:
                raise RuntimeError("Bağlantı yok.")
            self.sftp.rename(old_path, new_path)

    def exec_command(self, cmd: str, timeout: int = 15) -> Tuple[int, str, str]:
        """
        Executes an SSH command on the remote host (e.g. squeue, nvidia-smi).
        Returns (exit_code, stdout, stderr).
        """
        with self._lock:
            if not self.is_connected:
                raise RuntimeError("Bağlantı yok.")

            # Direct client
            if self.ssh_client:
                stdin, stdout, stderr = self.ssh_client.exec_command(cmd, timeout=timeout)
                exit_code = stdout.channel.recv_exit_status()
                return exit_code, stdout.read().decode('utf-8', errors='replace'), stderr.read().decode('utf-8', errors='replace')

            # Jump Host transport channel
            if self.target_transport:
                channel = self.target_transport.open_session(timeout=timeout)
                channel.exec_command(cmd)
                stdout_data = []
                stderr_data = []
                while not channel.exit_status_ready():
                    if channel.recv_ready():
                        stdout_data.append(channel.recv(4096).decode('utf-8', errors='replace'))
                    if channel.recv_stderr_ready():
                        stderr_data.append(channel.recv_stderr(4096).decode('utf-8', errors='replace'))
                    time.sleep(0.05)
                # Read remainder
                while channel.recv_ready():
                    stdout_data.append(channel.recv(4096).decode('utf-8', errors='replace'))
                while channel.recv_stderr_ready():
                    stderr_data.append(channel.recv_stderr(4096).decode('utf-8', errors='replace'))
                exit_code = channel.recv_exit_status()
                channel.close()
                return exit_code, "".join(stdout_data), "".join(stderr_data)

            return -1, "", "Geçerli SSH oturumu bulunamadı."
