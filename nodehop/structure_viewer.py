"""
Opening crystal structures and trajectories in Latix Lite, when it is installed on this computer.

Latix Lite is found by its command, ``latix-lite``:
    latix-lite [--source PLACE]... FILE...
A file on a server is copied into a cache folder first; ``--source`` tells the viewer where it really is. Nothing is
ever written back to the server.

Comparing (``--compare``): the viewer shows the files side by side. A calculation's folder stands for the structure in
it: CONTCAR, or POSCAR while that is missing or still empty.

Following (``--live``): the viewer reads a file again whenever it changes. For a file on a server NodeHop keeps the
copy up to date meanwhile (Follower), for as long as the viewer touches ``<copy>.live``; ``<copy>.sync`` tells the
viewer how the last look at the server went.
"""
import hashlib
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from nodehop import places
from nodehop.file_kind import HEAD_BYTES, kind_of_head
from nodehop.transfer_manager import TransferWorker, local_name_for

NAME = "Latix Lite"
COMMAND = "latix-lite"
ASK_ABOVE = 100 * 1024 * 1024  # a bigger file on a server is fetched only after a question
MAX_FILES = 20  # opened at once
MAX_COMPARED = 12  # side by side in the viewer
IN_FOLDER = ("CONTCAR", "POSCAR")  # the structure of a calculation's folder, the likeliest first
KEEP_SECONDS = 3 * 24 * 3600  # copies of files from servers
LOOK_EVERY = 5.0  # seconds between looks at a followed file
START_SECONDS = 120.0  # the viewer may take this long to start
WANTED_SECONDS = 60.0  # not touched by the viewer for so long: it was closed
TAIL_CHECK = 4096  # bytes before the new end that must be the same in the copy

_NAMES = re.compile(r"^(POSCAR|CONTCAR|XDATCAR|OUTCAR|CHGCAR|LOCPOT|ELFCAR|PARCHG)(?![A-Za-z])", re.IGNORECASE)
_EXTENSIONS = (".cif", ".xyz", ".extxyz", ".vasp", ".poscar", ".contcar", ".pdb", ".xsf", ".cube", ".lmp",
               ".lammpstrj", ".dump", ".traj", ".mol", ".sdf", ".gen")
# POSCAR.png, OUTCAR.txt, CONTCAR.sh … are made from or for a structure
_OTHER = (".png", ".jpg", ".jpeg", ".svg", ".pdf", ".txt", ".csv", ".dat", ".log", ".py", ".sh", ".json", ".md",
          ".out", ".err", ".zip", ".tar", ".tgz")


# a structure may have any name: "mos2", "WS2_relaxed", "slab.old"; its content tells
_PLAIN = re.compile(r"^[^.][^.]*(\.(old|bak|orig|final|relaxed|opt|init|start|end|new|\d\w*))*$", re.IGNORECASE)
_NOT_PLAIN = re.compile(r"^((incar|kpoints|potcar|wavecar|waveder|chg|doscar|eigenval|procar|proout|oszicar|ibzkpt|pcdat|report|tmpcar|"
                        r"hillspot|iconst|bsefatband|ml_|readme|license|makefile|changelog|stdout|stderr|nohup|slurm|submit|job)"
                        r"(?![a-z])|ml_)", re.IGNORECASE)


class Cancelled(Exception):
    """The user stopped the copy."""


class NoStructure(Exception):
    """Folders without a structure, or a file that is none; the message names them."""


def is_structure_name(name: str) -> bool:
    low = name.lower()
    for packed in (".gz", ".bz2", ".xz"):
        if low.endswith(packed):
            low = low[: -len(packed)]
    if low.endswith(_OTHER):
        return False
    if _NAMES.match(low) or low.endswith(_EXTENSIONS):
        return True
    return (low.startswith("vasprun") and low.endswith(".xml")) or bool(re.match(r"(dump|data)\.\w", low))


def may_be_structure(name: str) -> bool:
    """A name that says nothing: the first lines have to tell (file_kind.py)."""
    return not is_structure_name(name) and bool(_PLAIN.match(name)) and not _NOT_PLAIN.match(name)


def find_viewer() -> Optional[str]:
    """The program to start, or None when it is not installed. Cheap enough to ask for every menu."""
    found = shutil.which(COMMAND)
    if found:
        return found
    own = Path.home() / ".local" / "bin" / COMMAND  # not on the PATH of programs started from a menu everywhere
    return str(own) if sys.platform != "win32" and os.access(own, os.X_OK) else None


def start(viewer: str, files: Sequence[str], sources: Sequence[str] = (), live: bool = False,
          server: str = "", compare: bool = False) -> None:
    """Hands the files over and returns at once; a viewer that is already open takes them."""
    args = [viewer, *(["--live"] if live else []), *(["--compare"] if compare else [])]
    for s in sources:
        args += ["--source", s]
        if server:  # the same machine for a program that does not know our site's name
            args += ["--server", server]
    # "--": a file called -x.cif is not an option
    launch([*args, "--", *files])


def launch(args: Sequence[str]) -> None:
    """Starts another program that does not end with NodeHop."""
    env = dict(os.environ)
    for key in ("QT_QPA_PLATFORM", "QTWEBENGINE_CHROMIUM_FLAGS", "PYTHONPATH"):  # NodeHop's own
        env.pop(key, None)
    subprocess.Popen(list(args), start_new_session=True, env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ copies of files on a server
def copies_dir() -> Path:
    if sys.platform.startswith("linux"):
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        return base / "nodehop" / "viewed"
    return Path(tempfile.gettempdir()) / "nodehop-viewed"


def _site(conn) -> Dict[str, Any]:
    site = getattr(conn, "current_site_info", None)
    return site if isinstance(site, dict) else {}


def place_of(conn, path: str) -> str:
    """"Site name:/path", what the viewer shows."""
    return f"{places.name_of(_site(conn))}:{path}"


def site_key(conn) -> str:
    site = _site(conn)
    return "\0".join(str(site.get(k) or "") for k in ("username", "host", "port"))


def copy_path(conn, path: str) -> Path:
    """Always the same place for the same remote file, so that opening it again refreshes the viewer."""
    key = site_key(conn) + "\0" + posixpath.normpath(path)
    return copies_dir() / hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:20] / local_name_for(path)


def _no_structure(folders: Sequence[str]) -> NoStructure:
    return NoStructure(f"No CONTCAR or POSCAR in: {', '.join(os.path.basename(f.rstrip('/')) for f in folders)}")


def structures_of(entries: Sequence[Dict[str, Any]], size_of: Callable[[str], int]) -> List[str]:
    """The files to compare: a file is itself, a folder its structure. ``size_of`` gives 0 for what is not there."""
    out, empty = [], []
    for e in entries:
        if not e["is_dir"]:
            out.append(e["path"])
            continue
        found = next((p for p in (posixpath.join(e["path"], n) for n in IN_FOLDER) if size_of(p)), None)
        if found:
            out.append(found)
        else:
            empty.append(e["path"])
    if empty:
        raise _no_structure(empty)
    return out


def local_size(path: str) -> int:
    return os.path.getsize(path) if os.path.isfile(path) else 0


def fetch_compared(conn, entries: Sequence[Dict[str, Any]], progress: Callable[[int, int], None],
                   cancelled: Callable[[], bool]) -> List[Tuple[str, str]]:
    """Like fetch, for a comparison (worker thread)."""
    if not any(e["is_dir"] for e in entries):
        return fetch(conn, [e["path"] for e in entries], progress, cancelled)
    with session(conn) as sftp:
        def size_of(path):
            try:
                st = sftp.stat(path)
            except FileNotFoundError:
                return 0
            return 0 if stat.S_ISDIR(st.st_mode or 0) else int(st.st_size or 0)

        paths = structures_of(entries, size_of)
    return fetch(conn, paths, progress, cancelled)


def remove_old_copies(now: Optional[float] = None) -> None:
    """Deletes copies that were not asked for in the last days."""
    limit = (time.time() if now is None else now) - KEEP_SECONDS
    try:
        folders = [e for e in os.scandir(copies_dir()) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for e in folders:
        try:
            if re.fullmatch(r"[0-9a-f]{20}", e.name) and e.stat(follow_symlinks=False).st_mtime < limit:
                shutil.rmtree(e.path, ignore_errors=True)
        except OSError:
            pass


@contextmanager
def session(conn):
    """An SFTP session of the connection (worker thread). One that failed half-way is not used again."""
    if not conn or not conn.is_connected:
        raise RuntimeError("The server is not connected.")
    sftp = conn.acquire_sftp()
    if sftp is None:
        raise RuntimeError("Could not open an SFTP session.")
    broken = False
    try:
        yield sftp
    except NoStructure:
        raise
    except Cancelled:
        broken = True  # the session still has answers under way
        raise
    except Exception:
        broken = not conn.check_alive()
        raise
    finally:
        conn.release_sftp(sftp, broken=broken)


def copy_file(sftp, path: str, st, target: Path, progress: Callable[[int], None], cancelled: Callable[[], bool]) -> None:
    """Copies one remote file, unless the copy is still current."""
    size, mtime = int(st.st_size or 0), int(st.st_mtime or 0)
    try:
        have = target.stat()
        if mtime and have.st_size == size and int(have.st_mtime) == mtime:
            return
    except OSError:
        pass
    part = target.with_name(target.name + ".part")

    def cb(n, _total):
        if cancelled():
            raise Cancelled()
        progress(n)

    try:
        TransferWorker._bounded_sftp_get(sftp, path, str(part), cb)
        if mtime:
            os.utime(part, (mtime, mtime))
        os.replace(part, target)  # the viewer never sees half a file
    finally:
        if part.exists():
            part.unlink()


def fetch(conn, paths: Sequence[str], progress: Callable[[int, int], None],
          cancelled: Callable[[], bool]) -> List[Tuple[str, str]]:
    """Copies remote files (worker thread). [(copy, place)]; a copy that is still current is used again."""
    with session(conn) as sftp:
        remove_old_copies()
        stats = [sftp.stat(p) for p in paths]
        for p in paths:  # looked at before it is copied: it may be anything, of any size
            if may_be_structure(posixpath.basename(p)):
                with sftp.open(p, "rb") as f:
                    if not kind_of_head(f.read(HEAD_BYTES)):
                        raise NoStructure(f"{posixpath.basename(p)} is not a structure file that {NAME} can read.")
        total = sum(int(s.st_size or 0) for s in stats)
        done = 0
        out = []
        for path, st in zip(paths, stats):
            target = copy_path(conn, path)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.utime(target.parent)  # asked for just now
            copy_file(sftp, path, st, target, lambda n, before=done: progress(before + n, total), cancelled)
            done += int(st.st_size or 0)
            progress(done, total)
            out.append((str(target), place_of(conn, path)))
        return out


# ------------------------------------------------------------------ following a file that is being written
def _write_beside(target: Path, text: str) -> None:
    part = target.with_name(target.name + ".part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, target)


def update_copy(sftp, path: str, target: Path, cancelled: Callable[[], bool]) -> bool:
    """Brings the copy up to date; True when it changed. Of a file that only grew (XDATCAR, a trajectory) just the
    new part is fetched, after a look that the copy's end is still the same there."""
    st = sftp.stat(path)
    size, mtime = int(st.st_size or 0), int(st.st_mtime or 0)
    have = target.stat()
    if not size or (have.st_size == size and int(have.st_mtime) == mtime):
        return False  # nothing new, or a run that just started emptied it: the last structure stays
    part = target.with_name(target.name + ".live-part")
    try:
        with sftp.open(path, "rb") as remote, open(part, "wb") as out:
            start = 0
            if size > have.st_size >= TAIL_CHECK:
                start = have.st_size
                with open(target, "rb") as f:
                    f.seek(start - TAIL_CHECK)
                    remote.seek(start - TAIL_CHECK)
                    if remote.read(TAIL_CHECK) == f.read():
                        f.seek(0)
                        shutil.copyfileobj(f, out, 1024 * 1024)
                    else:  # written anew
                        start = 0
                        remote.seek(0)
            left = size - start
            if left > 256 * 1024:
                TransferWorker._bounded_prefetch(remote, size)
            while left > 0:  # only what was there at the look: the file may go on growing meanwhile
                if cancelled():
                    raise Cancelled()
                data = remote.read(min(left, 256 * 1024))
                if not data:
                    raise OSError("the file became shorter")
                out.write(data)
                left -= len(data)
        if mtime:
            os.utime(part, (mtime, mtime))
        os.replace(part, target)
        return True
    finally:
        if part.exists():
            part.unlink()


class Follower(threading.Thread):
    """Keeps one copy up to date until the viewer does not want it any more, the tab is closed or NodeHop ends."""

    def __init__(self, conn, path: str, target: str, every: float = LOOK_EVERY):
        super().__init__(daemon=True, name="nodehop-follow")
        self.conn, self.path, self.target, self.every = conn, path, Path(target), every
        self.flag = self.target.with_name(self.target.name + ".live")
        self.sync = self.target.with_name(self.target.name + ".sync")
        self._stop_event = threading.Event()
        self._began = time.time()
        self.flag.write_text("", encoding="utf-8")
        os.utime(self.flag, (1, 1))  # 1: the viewer has not touched it yet
        _write_beside(self.sync, "ok")

    def wanted(self) -> bool:
        if self._stop_event.is_set():
            return False
        try:
            touched = self.flag.stat().st_mtime
        except OSError:
            return False  # the viewer deleted it
        now = time.time()
        return now - touched < WANTED_SECONDS or (touched <= 1 and now - self._began < START_SECONDS)

    def stop(self) -> None:
        self._stop_event.set()

    def _look(self) -> None:
        if not self.conn.is_connected:
            raise RuntimeError("not connected")
        sftp = self.conn.acquire_sftp()
        if sftp is None:
            raise RuntimeError("no SFTP session")
        broken = True
        try:
            update_copy(sftp, self.path, self.target, lambda: not self.wanted())
            broken = False
        except FileNotFoundError:
            broken = False
            raise
        finally:
            self.conn.release_sftp(sftp, broken=broken)

    def run(self) -> None:
        wait = self.every
        while not self._stop_event.wait(wait) and self.wanted():
            began = time.monotonic()
            try:
                self._look()
                state = "ok"
            except Cancelled:
                break
            except Exception as e:  # noqa: BLE001 - tried again: the connection comes back by itself
                state = f"error: {e or type(e).__name__}"
            try:
                _write_beside(self.sync, state)
            except OSError:
                break  # the folder is gone
            wait = max(self.every, 4 * (time.monotonic() - began))  # a slow link is not kept busy
        for f in (self.flag, self.sync):
            try:
                f.unlink()
            except OSError:
                pass


_followers: Dict[str, Follower] = {}


def follow(conn, path: str, target: str) -> Follower:
    """One follower per copy; asking again for a followed file changes nothing."""
    old = _followers.get(target)
    if old is not None and old.is_alive() and old.conn is conn and old.wanted():
        return old
    if old is not None and old.is_alive():
        old.stop()
        old.join(2)
    for key in [k for k, f in _followers.items() if not f.is_alive()]:
        del _followers[key]
    _followers[target] = f = Follower(conn, path, target)
    f.start()
    return f


def stop_following(conn=None) -> None:
    """Of this connection (its tab is closed), or of all."""
    for f in list(_followers.values()):
        if conn is None or f.conn is conn:
            f.stop()
