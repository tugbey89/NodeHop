"""
Opening the output of a VASP run in Latix's analysis windows, when Latix is installed on this computer:

    latix --analyse [--source PLACE] [--server USER@HOST:PORT] FILE

Latix looks at the INCAR, KPOINTS … beside the file to choose the window (MD Analysis, band structure, energies and
forces). For a file on a server the small neighbours are therefore copied with it into one folder, whose last names are
those on the server. Nothing is written back.
"""
import hashlib
import os
import posixpath
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from nodehop import structure_viewer as viewer
from nodehop.transfer_manager import local_name_for

NAME = "Latix"
COMMAND = "latix"
# as core/analysis_open.py of Latix reads them
NEIGHBOURS = ("INCAR", "KPOINTS", "KPOINTS_OPT", "POSCAR", "CONTCAR", "IBZKPT", "OSZICAR", "DOSCAR", "BSEFATBAND")
NEIGHBOUR_MAX = 64 * 1024 * 1024  # a bigger one stays on the server
DOSCAR_MAX = 4 * 1024 * 1024  # its top has all that is needed: the Fermi level and the total DOS

_OUTPUT = re.compile(r"^(outcar(?![a-z])(?!.*\.(txt|png|jpg|pdf|csv|dat|log|py|sh)$).*|vasprun.*\.xml(\.(gz|bz2|xz))?)$")


def is_run_output(name: str) -> bool:
    return bool(_OUTPUT.match(name.lower()))


def _menu_command() -> Optional[List[str]]:
    """The command of Latix's entry in the applications menu, without its %f."""
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    rest = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    for folder in [home, *rest.split(":")]:
        try:
            with open(os.path.join(folder, "applications", f"{COMMAND}.desktop"), encoding="utf-8") as f:
                entry = f.read().split("[Desktop Entry]", 1)[1].split("\n[", 1)[0]
            line = re.search(r"^Exec\s*=\s*(.+)$", entry, re.M).group(1)
            args = [a.replace("%%", "%") for a in shlex.split(line) if not re.fullmatch(r"%[A-Za-z]", a)]
        except (OSError, IndexError, AttributeError, ValueError):
            continue
        if args and shutil.which(args[0]):
            return args
    return None


def find() -> Optional[List[str]]:
    """The command that starts Latix, None when it is not installed."""
    found = shutil.which(COMMAND)
    if found:
        return [found]
    own = Path.home() / ".local" / "bin" / COMMAND
    if sys.platform != "win32" and os.access(own, os.X_OK):
        return [str(own)]
    return _menu_command() if sys.platform.startswith("linux") else None


def start(command: List[str], file: str, source: str = "", server: str = "") -> None:
    args = [*command, "--analyse"]
    if source:
        args += ["--source", source]
        if server:
            args += ["--server", server]
    viewer.launch([*args, "--", file])


def copy_folder(conn, path: str) -> Path:
    """One folder per remote file: <key>/<last folder names as on the server>."""
    site = viewer.site_key(conn)
    key = hashlib.sha256(f"analysis\0{site}\0{posixpath.normpath(path)}".encode("utf-8", "replace")).hexdigest()[:20]
    last = [n for n in posixpath.dirname(posixpath.normpath(path)).split("/") if n][-3:]
    return viewer.copies_dir().joinpath(key, *(local_name_for(n) for n in last))


def fetch(conn, path: str, progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> Tuple[str, str]:
    """Copies the file and its neighbours (worker thread). (copy, place on the server)."""
    with viewer.session(conn) as sftp:
        viewer.remove_old_copies()
        folder, name = posixpath.split(path)
        files = {a.filename: a for a in sftp.listdir_attr(folder)}
        if name not in files:
            raise FileNotFoundError(f"{name} is not there any more.")
        jobs = [(name, sftp.stat(path), None)]  # stat: it may be a link
        for n in NEIGHBOURS:
            if n in files and n != name:
                try:
                    st = sftp.stat(posixpath.join(folder, n))
                except OSError:  # a dead link
                    continue
                limit = DOSCAR_MAX if n == "DOSCAR" else None
                if st.st_size and not stat.S_ISDIR(st.st_mode or 0) and (limit or st.st_size <= NEIGHBOUR_MAX):
                    jobs.append((n, st, limit))
        target = copy_folder(conn, path)
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.utime(viewer.copies_dir() / target.relative_to(viewer.copies_dir()).parts[0])  # asked for just now
        wanted = {local_name_for(n) for n, _st, _l in jobs}
        for old in target.iterdir():  # of an earlier look: not there any more
            if old.is_file() and old.name not in wanted:
                old.unlink()
        sizes = [min(int(st.st_size or 0), limit or int(st.st_size or 0)) for _n, st, limit in jobs]
        done = 0
        for (n, st, limit), size in zip(jobs, sizes):
            to = target / local_name_for(n)
            source = posixpath.join(folder, n)
            if limit and int(st.st_size) > limit:
                with sftp.open(source, "rb") as f:
                    top = f.read(limit)
                to.write_bytes(top[:top.rfind(b"\n") + 1])  # whole lines only
            else:
                viewer.copy_file(sftp, source, st, to, lambda k, before=done: progress(before + k, sum(sizes)), cancelled)
            done += size
            progress(done, sum(sizes))
        return str(target / local_name_for(name)), viewer.place_of(conn, path)
