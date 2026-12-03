"""
Hands passwords to ``sshpass -f`` through named pipes, so they are never written to the disk.
Each pipe answers once (sshpass opens it when the server asks) and then disappears.
"""
import atexit
import os
import shutil
import tempfile
import threading
import time

WAIT_SECONDS = 600  # a pipe nobody reads is removed after this


class PasswordPipes:
    def __init__(self):
        self.folder = ""
        self._lock = threading.Lock()

    def add(self, name: str, password: str) -> str:
        """Returns the path of a new pipe that gives ``password`` to its first reader."""
        with self._lock:
            if not self.folder or not os.path.isdir(self.folder):  # removed once its pipes were read
                self.folder = tempfile.mkdtemp(prefix="nodehop_pw_")  # 0700
                atexit.register(self.close)
            folder = self.folder
            path = os.path.join(folder, name)
            os.mkfifo(path, 0o600)
        threading.Thread(target=self._serve, args=(path, password, folder), name="nodehop-password-pipe",
                         daemon=True).start()
        return path

    def _serve(self, path: str, password: str, folder: str):
        end = time.monotonic() + WAIT_SECONDS
        try:
            while time.monotonic() < end:
                try:
                    # Fails with ENXIO until a reader has opened the pipe
                    fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
                except FileNotFoundError:
                    return  # the terminal was closed
                except OSError:
                    time.sleep(0.1)
                    continue
                try:
                    os.write(fd, password.encode("utf-8") + b"\n")
                finally:
                    os.close(fd)
                return
        except OSError:
            pass
        finally:
            with self._lock:
                try:
                    os.unlink(path)
                    os.rmdir(folder)  # fails while another pipe is still waiting
                except OSError:
                    pass
                if not os.path.isdir(folder) and folder == self.folder:
                    self.folder = ""
                    atexit.unregister(self.close)

    def close(self):
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
