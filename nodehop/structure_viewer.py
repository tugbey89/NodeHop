"""
Opening crystal structures and trajectories in Latix Lite, when it is installed on this computer.

Latix Lite is found by its command, ``latix-lite``:
    latix-lite [--source PLACE]... FILE...
A file on a server is copied into a cache folder first; ``--source`` tells the viewer where it really is. Nothing is
ever written back to the server.
"""
import hashlib
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from nodehop.transfer_manager import TransferWorker, local_name_for

NAME = "Latix Lite"
COMMAND = "latix-lite"
ASK_ABOVE = 100 * 1024 * 1024  # a bigger file on a server is fetched only after a question
MAX_FILES = 20  # opened at once
KEEP_SECONDS = 3 * 24 * 3600  # copies of files from servers

_NAMES = re.compile(r"^(POSCAR|CONTCAR|XDATCAR|OUTCAR|CHGCAR|LOCPOT|ELFCAR|PARCHG)(?![A-Za-z])", re.IGNORECASE)
_EXTENSIONS = (".cif", ".xyz", ".extxyz", ".vasp", ".poscar", ".contcar", ".pdb", ".xsf", ".cube", ".lmp",
               ".lammpstrj", ".dump", ".traj", ".mol", ".mol2", ".sdf", ".gen")
# POSCAR.png, OUTCAR.txt, CONTCAR.sh … are made from or for a structure
_OTHER = (".png", ".jpg", ".jpeg", ".svg", ".pdf", ".txt", ".csv", ".dat", ".log", ".py", ".sh", ".json", ".md",
          ".out", ".err", ".zip", ".tar", ".tgz")


class Cancelled(Exception):
    """The user stopped the copy."""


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


def find_viewer() -> Optional[str]:
    """The program to start, or None when it is not installed. Cheap enough to ask for every menu."""
    found = shutil.which(COMMAND)
    if found:
        return found
    own = Path.home() / ".local" / "bin" / COMMAND  # not on the PATH of programs started from a menu everywhere
    return str(own) if sys.platform != "win32" and os.access(own, os.X_OK) else None


def start(viewer: str, files: Sequence[str], sources: Sequence[str] = ()) -> None:
    """Hands the files over and returns at once; a viewer that is already open takes them."""
    env = dict(os.environ)
    for key in ("QT_QPA_PLATFORM", "QTWEBENGINE_CHROMIUM_FLAGS", "PYTHONPATH"):  # NodeHop's own
        env.pop(key, None)
    args = [viewer]
    for s in sources:
        args += ["--source", s]
    # "--": a file called -x.cif is not an option
    subprocess.Popen([*args, "--", *files], start_new_session=True, env=env,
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
    site = _site(conn)
    name = site.get("name") or "@".join(x for x in (site.get("username"), site.get("host")) if x) or "server"
    return f"{str(name).replace('/', '-')}:{path}"


def copy_path(conn, path: str) -> Path:
    """Always the same place for the same remote file, so that opening it again refreshes the viewer."""
    site = _site(conn)
    key = "\0".join(str(site.get(k) or "") for k in ("username", "host", "port")) + "\0" + posixpath.normpath(path)
    return copies_dir() / hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:20] / local_name_for(path)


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


def fetch(conn, paths: Sequence[str], progress: Callable[[int, int], None],
          cancelled: Callable[[], bool]) -> List[Tuple[str, str]]:
    """Copies remote files (worker thread). [(copy, place)]; a copy that is still current is used again."""
    if not conn or not conn.is_connected:
        raise RuntimeError("The server is not connected.")
    remove_old_copies()
    sftp = conn.acquire_sftp()
    if sftp is None:
        raise RuntimeError("Could not open an SFTP session.")
    broken = False
    try:
        stats = [sftp.stat(p) for p in paths]
        total = sum(int(s.st_size or 0) for s in stats)
        done = 0
        out = []
        for path, st in zip(paths, stats):
            size, mtime = int(st.st_size or 0), int(st.st_mtime or 0)
            target = copy_path(conn, path)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.utime(target.parent)  # asked for just now
            try:
                have = target.stat()
                current = bool(mtime) and have.st_size == size and int(have.st_mtime) == mtime
            except OSError:
                current = False
            if not current:
                part = target.with_name(target.name + ".part")

                def cb(n, _total, before=done):
                    if cancelled():
                        raise Cancelled()
                    progress(before + n, total)

                try:
                    TransferWorker._bounded_sftp_get(sftp, path, str(part), cb)
                    if mtime:
                        os.utime(part, (mtime, mtime))
                    os.replace(part, target)  # the viewer never sees half a file
                finally:
                    if part.exists():
                        part.unlink()
            done += size
            progress(done, total)
            out.append((str(target), place_of(conn, path)))
        return out
    except Cancelled:
        broken = True  # the session still has answers under way
        raise
    except Exception:
        broken = not conn.check_alive()
        raise
    finally:
        conn.release_sftp(sftp, broken=broken)
