#!/usr/bin/env python3
"""
NodeHop Local Test SFTP Server.
Designed for local end-to-end testing without needing an external cluster or server.

Usage:
    python3 test_server.py [port]
Default Port: 2222
Username: testuser
Password: testpassword
"""

import sys
import os
import posixpath
import time
import socket
import threading
from pathlib import Path
import paramiko

HOST = "127.0.0.1"
PORT = 2222
if len(sys.argv) > 1:
    try:
        PORT = int(sys.argv[1])
    except ValueError:
        pass

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "test_sftp_root"))

# Ensure root dir and dummy files exist
os.makedirs(ROOT_DIR, exist_ok=True)
os.makedirs(os.path.join(ROOT_DIR, "ornek_proje"), exist_ok=True)
os.makedirs(os.path.join(ROOT_DIR, "cluster_datalari"), exist_ok=True)

with open(os.path.join(ROOT_DIR, "README_TEST.txt"), "w", encoding="utf-8") as f:
    f.write("Congratulations! You have successfully connected to the NodeHop local test server.\n"
            "You can upload, download, and edit files directly in this environment.\n")

with open(os.path.join(ROOT_DIR, "ornek_proje", "slurm_job.sh"), "w", encoding="utf-8") as f:
    f.write("#!/bin/bash\n#SBATCH -p short\n#SBATCH -N 1\necho 'Test job running on cluster...'\n")

KEY_PATH = os.path.join(os.path.dirname(__file__), ".test_server_key")
if not os.path.exists(KEY_PATH):
    key = paramiko.RSAKey.generate(2048)
    key.write_private_key_file(KEY_PATH)
else:
    key = paramiko.RSAKey.from_private_key_file(KEY_PATH)

class StubServer(paramiko.ServerInterface):
    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_auth_password(self, username, password):
        if username == "testuser" and password == "testpassword":
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_exec_request(self, channel, command):
        # Stub command execution (e.g. squeue, nvidia-smi, terminal sync) in background thread
        def run_exec():
            time.sleep(0.05)
            cmd_str = command.decode('utf-8', errors='replace').strip()
            if "squeue" in cmd_str:
                channel.send("JOBID PARTITION     NAME     USER ST       TIME  NODES NODELIST(REASON)\n"
                             "10492     short  test_job   testuser  R       0:15      1 cn01\n")
            elif "sinfo" in cmd_str:
                channel.send("PARTITION AVAIL  TIMELIMIT  NODES  STATE NODELIST\n"
                             "short*       up 1-00:00:00      4   idle cn[01-04]\n"
                             "gpu          up 2-00:00:00      2   idle gpu[01-02]\n")
            elif "nvidia-smi" in cmd_str:
                channel.send("+-----------------------------------------------------------------------------+\n"
                             "| NVIDIA-SMI 535.129.03             Driver Version: 535.129.03   CUDA: 12.2   |\n"
                             "| 0  NVIDIA A100-SXM...  On   | 00000000:00:04.0 Off |                    0 |\n"
                             "| N/A   42C    P0              |   1234MiB / 81920MiB |     0%      Default  |\n"
                             "+-----------------------------------------------------------------------------+\n")
            elif "df" in cmd_str:
                channel.send("Filesystem     1K-blocks      Used Available Use% Mounted on\n"
                             "/dev/root       98858924  24521400  74320800  25% /\n"
                             "/truba/home    500000000  84210000 415790000  17% /truba/home\n")
            elif "readlink" in cmd_str or "pts" in cmd_str or "terminal" in cmd_str:
                # Simulated terminal path for terminal sync feature
                channel.send("/ornek_proje\n")
            else:
                channel.send(f"Simulated execution for: {cmd_str}\n")
            channel.send_exit_status(0)
            channel.shutdown_write()
            channel.close()

        threading.Thread(target=run_exec, daemon=True).start()
        return True

class CustomSFTPServer(paramiko.SFTPServer):
    pass

class StubSftpHandle(paramiko.SFTPHandle):
    def stat(self):
        f = self.readfile or self.writefile
        if f is None:
            return paramiko.SFTP_FAILURE
        try:
            return paramiko.SFTPAttributes.from_stat(os.fstat(f.fileno()))
        except OSError:
            return paramiko.SFTPAttributes()

class StubSFTPInterface(paramiko.SFTPServerInterface):
    def __init__(self, server, *args, **kwargs):
        super().__init__(server, *args, **kwargs)

    def _real_path(self, path):
        # Prevent escaping ROOT_DIR (always normalize as POSIX SFTP path, even on Windows)
        clean = posixpath.normpath("/" + (path or "").replace("\\", "/").lstrip("/"))
        if clean == "/":
            return ROOT_DIR
        rel_parts = [p for p in clean.lstrip("/").split("/") if p and p != ".."]
        return os.path.join(ROOT_DIR, *rel_parts) if rel_parts else ROOT_DIR

    def list_folder(self, path):
        rpath = self._real_path(path)
        try:
            out = []
            for fname in os.listdir(rpath):
                fpath = os.path.join(rpath, fname)
                attr = paramiko.SFTPAttributes.from_stat(os.lstat(fpath))
                attr.filename = fname
                out.append(attr)
            return out
        except Exception:
            return paramiko.SFTP_NO_SUCH_FILE

    def stat(self, path):
        rpath = self._real_path(path)
        try:
            return paramiko.SFTPAttributes.from_stat(os.stat(rpath))
        except Exception:
            return paramiko.SFTP_NO_SUCH_FILE

    def lstat(self, path):
        rpath = self._real_path(path)
        try:
            return paramiko.SFTPAttributes.from_stat(os.lstat(rpath))
        except Exception:
            return paramiko.SFTP_NO_SUCH_FILE

    def open(self, path, flags, attr):
        rpath = self._real_path(path)
        try:
            mode = (attr.st_mode & 0o777) if (attr and attr.st_mode) else 0o644
            fd = os.open(rpath, flags | getattr(os, "O_BINARY", 0), mode)
            if flags & os.O_RDWR:
                pymode = "ab+" if (flags & os.O_APPEND) else "r+b"
            elif flags & os.O_WRONLY:
                pymode = "ab" if (flags & os.O_APPEND) else "wb"
            else:
                pymode = "rb"
            try:
                f = os.fdopen(fd, pymode)
            except Exception:
                os.close(fd)
                raise
            fobj = StubSftpHandle(flags)
            fobj.filename = rpath
            fobj.readfile = f if (flags & os.O_WRONLY == 0) else None
            fobj.writefile = f if (flags & (os.O_WRONLY | os.O_RDWR)) else None
            return fobj
        except OSError as e:
            return paramiko.SFTPServer.convert_errno(e.errno)
        except Exception:
            return paramiko.SFTP_PERMISSION_DENIED

    def remove(self, path):
        rpath = self._real_path(path)
        try:
            os.remove(rpath)
            return paramiko.SFTP_OK
        except Exception:
            return paramiko.SFTP_PERMISSION_DENIED

    def rename(self, oldpath, newpath):
        rold = self._real_path(oldpath)
        rnew = self._real_path(newpath)
        try:
            os.replace(rold, rnew)
            return paramiko.SFTP_OK
        except Exception:
            return paramiko.SFTP_PERMISSION_DENIED

    def mkdir(self, path, attr):
        rpath = self._real_path(path)
        try:
            os.mkdir(rpath)
            return paramiko.SFTP_OK
        except Exception:
            return paramiko.SFTP_PERMISSION_DENIED

    def rmdir(self, path):
        rpath = self._real_path(path)
        try:
            os.rmdir(rpath)
            return paramiko.SFTP_OK
        except Exception:
            return paramiko.SFTP_PERMISSION_DENIED

def handle_client(sock):
    transport = paramiko.Transport(sock)
    transport.add_server_key(key)
    transport.set_subsystem_handler("sftp", paramiko.SFTPServer, StubSFTPInterface)
    server = StubServer()
    transport.start_server(server=server)
    chan = transport.accept(20)
    if chan is None:
        return
    while transport.is_active():
        transport.join(1)

def start_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, PORT))
    sock.listen(5)
    print(f"==================================================")
    print(f"🚀 NodeHop Local Test SFTP Server Started!")
    print(f"📍 Address:  {HOST}:{PORT}")
    print(f"👤 Username: testuser")
    print(f"🔑 Password: testpassword")
    print(f"📁 Root Dir: {ROOT_DIR}")
    print(f"==================================================")
    print(f"Press Ctrl+C to terminate.")

    try:
        while True:
            conn, addr = sock.accept()
            t = threading.Thread(target=handle_client, args=(conn,), daemon=True)
            t.start()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    finally:
        sock.close()

if __name__ == "__main__":
    start_server()
