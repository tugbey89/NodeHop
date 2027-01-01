"""
Files handed over by other programs on this computer, to be uploaded, and folders to be shown:

    nodehop --send FILE...
    nodehop --show PLACE [--server USER@HOST:PORT]      opens the folder of that file (places.py)

A NodeHop that is already open takes the files (its connections are the reason to ask it) and the new process ends.
Nothing is uploaded by this command itself: the window asks for the server, the folder and a yes (ui/send_dialog.py).
"""
import getpass
import hashlib
import json
import os
import sys
from typing import Callable, List, Optional

from PyQt6.QtCore import QObject
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

from nodehop.config import CONFIG_DIR

OPTION = "--send"
SHOW = "--show"
SERVER = "--server"
MAX_MESSAGE = 1024 * 1024


def take_files(argv: List[str]) -> Optional[List[str]]:
    """The files after ``--send`` (absolute; missing ones left out), or None without it. They are removed from
    ``argv``, so that a restart after an update does not offer them again."""
    if OPTION not in argv[1:]:
        return None
    at = argv.index(OPTION, 1)
    names = [a for a in argv[at + 1:] if a != "--"]
    del argv[at:]
    return [os.path.abspath(n) for n in names if os.path.isfile(n)]


def take_show(argv: List[str]) -> Optional[List[str]]:
    """[place, server or ""] of ``--show``, or None without it. Removed from ``argv`` as above."""
    got = {}
    for option in (SHOW, SERVER):
        if option in argv[1:-1]:
            at = argv.index(option, 1)
            got[option] = argv[at + 1]
            del argv[at:at + 2]
    return [got[SHOW], got.get(SERVER, "")] if SHOW in got else None


def server_name() -> str:
    """Per user and settings folder."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no such user in the password database
        user = str(getattr(os, "getuid", lambda: "user")())
    name = "nodehop-" + hashlib.sha256(f"{user}|{CONFIG_DIR}".encode("utf-8", "replace")).hexdigest()[:16]
    private = os.environ.get("XDG_RUNTIME_DIR", "")  # only this user can make files there, unlike /tmp
    return os.path.join(private, name) if sys.platform.startswith("linux") and os.path.isdir(private) else name


def _connect(timeout: int) -> Optional[QLocalSocket]:
    sock = QLocalSocket()
    sock.connectToServer(server_name())
    return sock if sock.waitForConnected(timeout) else None


def give_to_running(files: Optional[List[str]] = None, timeout: int = 5000, show: Optional[List[str]] = None) -> bool:
    """True when a NodeHop that is open took the files, or the place to show."""
    sock = _connect(1000)
    if sock is None:
        return False
    sock.write((json.dumps({"show": show} if show else {"send": files or []}) + "\n").encode("utf-8"))
    sock.flush()
    answer = b""
    while b"\n" not in answer and sock.waitForReadyRead(timeout):
        answer += bytes(sock.readAll())
    sock.disconnectFromServer()
    return answer.startswith(b"ok")


class Receiver(QObject):
    """Takes files from later ``--send`` and ``--show`` starts. Of several NodeHops, the first one that is open does it."""

    def __init__(self, on_files: Callable[[List[str]], None], parent=None,
                 on_show: Optional[Callable[[str, str], None]] = None):
        super().__init__(parent)
        self._on_files, self._on_show = on_files, on_show
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._accept)
        self.listening = self._listen()

    def _listen(self) -> bool:
        other = _connect(300)  # asked first: with access options, listen() would take the name over
        if other is not None:
            other.abort()
            return False  # another NodeHop is open
        QLocalServer.removeServer(server_name())  # left behind by a crash
        return self._server.listen(server_name())

    def _accept(self):
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            buf = bytearray()
            sock.disconnected.connect(sock.deleteLater)
            sock.readyRead.connect(lambda s=sock, b=buf: self._read(s, b))
            self._read(sock, buf)

    def _read(self, sock, buf: bytearray):
        buf.extend(bytes(sock.readAll()))
        if len(buf) > MAX_MESSAGE:
            sock.abort()
            return
        if b"\n" not in buf:
            return
        line = bytes(buf).split(b"\n", 1)[0]
        buf.clear()
        try:
            message = json.loads(line.decode("utf-8"))
            if "show" in message and self._on_show is not None:
                place, server = (str(x) for x in message["show"])
                sock.write(b"ok\n")
                sock.flush()
                self._on_show(place, server)
                return
            files = message["send"]
            files = [f for f in files if isinstance(f, str) and os.path.isabs(f) and os.path.isfile(f)]
        except (ValueError, KeyError, TypeError):
            sock.abort()
            return
        sock.write(b"ok\n")
        sock.flush()
        self._on_files(files)

    def close(self):
        self._server.close()
