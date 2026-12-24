"""
Values inside the output files of calculations, each as a series to plot.

An OUTCAR or a pw.x output holds far more text than numbers worth plotting. Each kind of file has
a recipe here that knows which lines carry a value (energy, forces, temperature, pressure ...).
On a server only those lines are fetched (grep / awk run there), so a file of several GB is no
problem; where there is no grep (Windows, some servers) the file is read line by line.

read_values() -> {"file", "kind", "series": [...], "facts": [(name, value)], "notes": [...]}.
A series is {"key", "label", "unit", "family", "axis", "x", "y", "log", "marks"}: series of one
family share a panel; axis is "step", "time" (ps) or "scf" (electronic iterations counted through
the whole file); marks are [(value, text)] reference lines.
"""
import math
import os
import posixpath
import re
import shlex
import subprocess
import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from nodehop.sftp_engine import SizeCancelled

RY = 13.605693122994  # eV
BOHR = 0.529177210903  # Angstrom
NAN = float("nan")
READ_WHOLE = 32 * 1024 * 1024  # text files up to this size are read whole, of bigger ones only some lines
XDATCAR_LIMIT = 64 * 1024 * 1024  # of a bigger one only the last frames are read
SCAN_LIMIT = 64 * 1024 * 1024  # remote file still downloaded when the server cannot search in it
PEEK = 8192  # start of a file that tells what it is
BLOCK = 4 * 1024 * 1024
SFTP_PIECE = 32 * 1024  # one SFTP read request (sent many at once with readv)
TIMEOUT = 900  # s, for a search on the server
MAX_PEEKS = 40  # doubtful files of a folder that are looked into

_N = r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[EeDd][-+]?\d+)?)"

Stopped = SizeCancelled  # raised when the window was closed meanwhile


class NotReadable(ValueError):
    """There is nothing to plot; the text says why."""


READABLE = ("Values can be read from:\n"
            "OUTCAR, OSZICAR, vasprun.xml, XDATCAR\n"
            "pw.x output (scf.out, relax.out …)\n"
            "log.lammps, thermo.out")

# key: (label, unit, family)
LABELS: Dict[str, Tuple[str, str, str]] = {
    "F": ("Free energy (TOTEN)", "eV", "energy"),
    "E0": ("Energy (σ→0)", "eV", "energy"),
    "E": ("Total energy", "eV", "energy"),
    "etot": ("Total + kinetic energy", "eV", "etot"),
    "ekin": ("Kinetic energy of the ions", "eV", "ekin"),
    "T": ("Temperature", "K", "T"),
    "P": ("Pressure", "kbar", "P"),
    "fmax": ("Largest force", "eV/Å", "force"),
    "frms": ("Mean force (RMS)", "eV/Å", "force"),
    "ftot": ("Total force", "eV/Å", "force"),
    "V": ("Cell volume", "Å³", "V"),
    "a": ("Cell length a", "Å", "cell"),
    "b": ("Cell length b", "Å", "cell"),
    "c": ("Cell length c", "Å", "cell"),
    "sxx": ("Stress xx", "kbar", "stress"),
    "syy": ("Stress yy", "kbar", "stress"),
    "szz": ("Stress zz", "kbar", "stress"),
    "sxy": ("Stress xy", "kbar", "stress"),
    "syz": ("Stress yz", "kbar", "stress"),
    "szx": ("Stress zx", "kbar", "stress"),
    "mag": ("Magnetic moment", "μB", "mag"),
    "absmag": ("Absolute magnetic moment", "μB", "mag"),
    "Ef": ("Fermi energy", "eV", "level"),
    "homo": ("Highest occupied level", "eV", "level"),
    "lumo": ("Lowest empty level", "eV", "level"),
    "nscf": ("Electronic iterations", "", "nscf"),
    "wall": ("Time per step", "s", "wall"),
    "msd": ("Displacement (MSD), all atoms", "Å²", "msd"),
    "scf_E": ("Energy, electronic iterations", "eV", "scf_E"),
    "scf_dE": ("Electronic convergence |ΔE|", "eV", "scf_dE"),
    "scf_acc": ("SCF accuracy", "eV", "scf_dE"),
}
STEP_ORDER = ("F", "E0", "E", "etot", "ekin", "T", "P", "fmax", "frms", "ftot", "V", "a", "b", "c",
              "sxx", "syy", "szz", "sxy", "syz", "szx", "mag", "absmag", "Ef", "homo", "lumo", "nscf", "wall")
AXIS_LABELS = {"step": "Step", "time": "Time (ps)", "scf": "Electronic iteration"}


def _f(text: str) -> float:
    return float(text.replace("D", "E").replace("d", "e"))


def _is_num(tok: str) -> bool:
    try:
        float(tok)
        return True
    except ValueError:
        return False


def _after(line: str, sep: str) -> Optional[float]:
    """The number that follows ``sep`` (a regular expression)."""
    m = re.search(sep + r"\s*" + _N, line)
    return _f(m.group(1)) if m else None


def _norm(v) -> float:
    return math.sqrt(sum(x * x for x in v))


# --------------------------------------------------------------------------- where the files are
class _Source:
    """Reads files of one computer. ``cancel`` stops a long reading."""

    def __init__(self):
        self.cancel = threading.Event()
        self._texts: Dict[str, bytes] = {}  # files read whole: a growing one is only continued

    def check(self):
        if self.cancel.is_set():
            raise Stopped("Stopped.")

    # what each side does its own way
    def join(self, folder: str, name: str) -> str:
        raise NotImplementedError

    def split(self, path: str) -> Tuple[str, str]:
        raise NotImplementedError

    def stat(self, path: str) -> Optional[Tuple[int, float]]:
        """(size, mtime) of a file; None when there is none."""
        raise NotImplementedError

    def listdir(self, folder: str) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def chunks(self, path: str, offset: int, length: int) -> Iterator[bytes]:
        raise NotImplementedError

    # shared
    def read_range(self, path: str, offset: int, length: int) -> bytes:
        return b"".join(self.chunks(path, offset, length))

    def read_small(self, folder: str, name: str, limit: int = 1024 * 1024) -> str:
        """A small file beside the output (an INCAR); empty when it is missing."""
        path = self.join(folder, name)
        st = self.stat(path)
        if st is None or st[0] > limit:
            return ""
        return self.read_range(path, 0, st[0]).decode("utf-8", "replace")

    def read_whole(self, path: str) -> str:
        """All of a file. When it only grew since the last time, just the new part is read."""
        st = self.stat(path)
        if st is None:
            raise FileNotFoundError(f"File not found: {path}")
        size, have = st[0], self._texts.get(path, b"")
        if have and len(have) <= size:
            probe = min(4096, len(have))
            if self.read_range(path, len(have) - probe, probe) != have[-probe:]:
                have = b""
        else:
            have = b""
        if len(have) < size:
            have += self.read_range(path, len(have), size - len(have))
        self._texts = {path: have}  # (one file is shown at a time)
        return have.decode("utf-8", "replace")

    def lines(self, path: str, pattern: str) -> List[str]:
        """The lines of a text file; of a big one only those that match ``pattern``."""
        st = self.stat(path)
        if st is not None and st[0] > READ_WHOLE:
            return [text for _n, text in self.grep(path, pattern)]
        return self.read_whole(path).split("\n")

    def _scan(self, path: str) -> Iterator[Tuple[int, bytes]]:
        """(number, line) of every line, read piece by piece."""
        st = self.stat(path)
        if st is None:
            raise FileNotFoundError(f"File not found: {path}")
        n, rest = 0, b""
        for chunk in self.chunks(path, 0, st[0]):
            parts = (rest + chunk).split(b"\n")
            rest = parts.pop()
            for line in parts:
                n += 1
                yield n, line
        if rest:
            yield n + 1, rest

    def grep(self, path: str, pattern: str, after: int = 0) -> List[Tuple[int, str]]:
        """(number, line) of the lines that match, and ``after`` more behind each. The pattern
        must mean the same to grep -E and to Python."""
        rx, out, left = re.compile(pattern.encode()), [], 0
        for n, line in self._scan(path):
            if rx.search(line):
                left = after + 1
            if left:
                left -= 1
                out.append((n, line.decode("utf-8", "replace").rstrip("\r")))
        return out

    def vector_tables(self, path: str, start: str, end: str, col: int) -> List[Tuple[int, int, float, float]]:
        """Tables of vectors (forces): (line of the title, rows, longest vector, RMS length). The
        vector stands in the columns ``col`` … ``col`` + 2, counted from 1; an unfinished table is left out."""
        rs, re_, tag = re.compile(start.encode()), re.compile(end.encode()), re.compile(rb"<[^>]*>")
        out, at, k, top, total = [], 0, 0, 0.0, 0.0
        for n, line in self._scan(path):
            if rs.search(line):
                at, k, top, total = n, 0, 0.0, 0.0
            elif at and re_.search(line):
                if k:
                    out.append((at, k, math.sqrt(top), math.sqrt(total / k)))
                    at = 0
            elif at:
                v = tag.sub(b" ", line).split()
                if len(v) >= col + 2:
                    try:
                        f2 = sum(float(x) ** 2 for x in v[col - 1:col + 2])
                    except ValueError:
                        continue
                    k, top, total = k + 1, max(top, f2), total + f2
        return out

    def heads(self, folder: str, names: List[str]) -> Dict[str, str]:
        """The first bytes of some files of a folder."""
        out = {}
        for n in names:
            self.check()
            try:
                out[n] = self.read_range(self.join(folder, n), 0, PEEK).decode("utf-8", "replace")
            except OSError:
                pass  # not readable: not offered
        return out


class _Searching(_Source):
    """Searches with grep and awk where there are any: far faster than reading every line here."""

    def _run(self, cmd: str) -> Tuple[int, str, str]:
        raise NotImplementedError

    def _far(self, size: int) -> bool:
        """Too much to be fetched only to look for lines in it."""
        return False

    def _search(self, path: str, cmd: str, none_code: int, parse: Callable[[str], list], scan: Callable[[], list]) -> list:
        """Runs a search where the file is. Without such a program (Windows, servers that only
        transfer files) the file is read line by line, unless it would be a very large download."""
        st = self.stat(path)
        if st is None:
            raise FileNotFoundError(f"File not found: {path}")
        problem = ""
        try:
            code, out, err = self._run(cmd)
            found = parse(out)
            if found or (code in (0, none_code) and not (out.strip() or err.strip())):
                return found
            problem = (err or out).strip()[:300] or f"exit code {code}"
            if code in (0, none_code) and self._far(st[0]):
                return found  # nothing found; the text is only a greeting of the login shell
        except (Stopped, TimeoutError):
            raise
        except Exception as e:  # noqa: BLE001 - no commands here
            problem = str(e) or e.__class__.__name__
        if self._far(st[0]):
            raise RuntimeError(f"The server could not search in this file: {problem}")
        return scan()

    def grep(self, path, pattern, after=0):
        def parse(out):
            return [(int(m.group(1)), m.group(2).rstrip("\r"))
                    for m in (re.match(r"(\d+)[:-](.*)", line, re.S) for line in out.split("\n")) if m]
        more = f"-A {int(after)} " if after else ""
        # env: also works in csh-type shells; -a: a log with stray zero bytes is still text
        return self._search(path, f"env LC_ALL=C grep -a -n {more}-E -e {shlex.quote(pattern)} -- {shlex.quote(path)}",
                            1, parse, lambda: _Source.grep(self, path, pattern, after))

    def vector_tables(self, path, start, end, col):
        prog = ('BEGIN{OFMT="%.10g"} /' + start + '/{n=NR;k=0;m=0;s=0;next} n&&/' + end + '/{if(k){print n,k,m,s;n=0} next} '
                'n{gsub(/<[^>]*>/," ");if(NF>=' + str(col + 2) + '){f=' +
                "+".join(f"${c}*${c}" for c in range(col, col + 3)) + ';if(f>m)m=f;s+=f;k++}}')

        def parse(out):
            rows = [line.split() for line in out.split("\n")]
            return [(int(r[0]), int(r[1]), math.sqrt(float(r[2])), math.sqrt(float(r[3]) / int(r[1])))
                    for r in rows if len(r) == 4 and r[0].isdigit() and r[1].isdigit() and _is_num(r[2]) and _is_num(r[3])]
        return self._search(path, f"env LC_ALL=C awk {shlex.quote(prog)} {shlex.quote(path)}", 0, parse,
                            lambda: _Source.vector_tables(self, path, start, end, col))


class LocalSource(_Searching):
    """Files on this computer."""

    def join(self, folder, name):
        return os.path.join(folder, name)

    def split(self, path):
        return os.path.split(path)

    def stat(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_size, st.st_mtime) if os.path.isfile(path) else None

    def listdir(self, folder):
        out = []
        with os.scandir(folder) as it:
            for e in it:
                try:
                    if e.is_file():
                        st = e.stat()
                        out.append({"name": e.name, "size": st.st_size, "mtime": st.st_mtime})
                except OSError:
                    pass
        return out

    def chunks(self, path, offset, length):
        with open(path, "rb") as f:
            f.seek(offset)
            while length > 0:
                self.check()
                data = f.read(min(BLOCK, length))
                if not data:
                    return
                length -= len(data)
                yield data

    def _run(self, cmd):
        if os.name != "posix":
            raise OSError("no grep on this system")
        p = subprocess.Popen(["/bin/sh", "-c", "exec " + cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        try:
            while True:
                self.check()
                try:
                    out, err = p.communicate(timeout=0.2)
                    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if p.poll() is None:  # stopped
                p.kill()
                p.communicate()


class RemoteSource(_Searching):
    """Files on a server: searched there, so that only the values travel."""

    def __init__(self, conn):
        super().__init__()
        self.conn = conn

    def join(self, folder, name):
        return posixpath.join(folder, name)

    def split(self, path):
        return posixpath.split(path)

    @contextmanager
    def _sftp(self):
        if not self.conn or not self.conn.is_connected:
            raise RuntimeError("The server is not connected.")
        client = self.conn.acquire_sftp()
        if client is None:
            raise RuntimeError("Could not open an SFTP session.")
        broken = False
        try:
            yield client
        except (OSError, Stopped):
            raise
        except BaseException:
            broken = True
            raise
        finally:
            self.conn.release_sftp(client, broken=broken or not self.conn.check_alive())

    def stat(self, path):
        import stat as st_mod
        with self._sftp() as sftp:
            try:
                st = sftp.stat(path)
            except FileNotFoundError:
                return None
        return (st.st_size or 0, st.st_mtime or 0) if st_mod.S_ISREG(st.st_mode or 0) else None

    def listdir(self, folder):
        with self._sftp() as sftp:
            _path, items = self.conn.list_with(sftp, folder, True)
        return [e for e in items if not e["is_dir"]]

    def chunks(self, path, offset, length):
        with self._sftp() as sftp, sftp.open(path, "rb") as f:
            end = offset + length
            while offset < end:
                self.check()
                stop = min(offset + BLOCK, end)
                data = b"".join(f.readv([(o, min(SFTP_PIECE, stop - o)) for o in range(offset, stop, SFTP_PIECE)]))
                if not data:
                    return
                offset += len(data)
                yield data

    def _far(self, size):
        if not self.conn.is_connected:
            raise RuntimeError("The server is not connected.")
        return size > SCAN_LIMIT

    def _run(self, cmd):
        self.check()
        code, out, err, _time = self.conn._exec_cancellable(cmd, TIMEOUT, self.cancel)
        return code, out, err

    def heads(self, folder, names):
        args = " ".join(shlex.quote(posixpath.join(folder, n)) for n in names)
        try:  # /dev/null: names are printed even for a single file
            _code, text, _err = self._run(f"env LC_ALL=C head -c {PEEK} /dev/null {args}")
        except (Stopped, TimeoutError):
            raise
        except Exception:  # noqa: BLE001 - the server refuses commands
            text = ""
        out: Dict[str, List[str]] = {}
        name = None
        for line in text.split("\n"):
            m = re.match(r"==> (.*) <==$", line)
            if m and (m.group(1) == "/dev/null" or posixpath.basename(m.group(1)) in names):
                name = posixpath.basename(m.group(1))
                out[name] = []
            elif name:
                out[name].append(line)
        return {n: "\n".join(t) for n, t in out.items()} if out else super().heads(folder, names)


# --------------------------------------------------------------------------- which files
def kind_by_name(name: str) -> str:
    """The recipe of a file from its name; "?": only its first lines can tell; "": none."""
    low = name.lower()
    if low.endswith((".gz", ".bz2", ".xz", ".zip", ".tar", ".tgz", ".png", ".jpg", ".pdf", ".h5")):
        return ""
    for start, kind in (("OUTCAR", "outcar"), ("OSZICAR", "oszicar"), ("XDATCAR", "xdatcar")):
        if re.match(start + r"(?![A-Za-z0-9])", name):
            return kind
    if low.startswith("vasprun") and low.endswith(".xml"):
        return "vasprun"
    if low == "log.lammps":
        return "lammps"
    if low == "thermo.out":
        return "gpumd"
    if low.endswith((".out", ".pwo", ".log", ".lammps")) or low.startswith("log.") or re.search(r"\.o\d+$", low):
        return "?"
    return ""


def _kind_by_head(text: str) -> str:
    if "Program PWSCF" in text:
        return "qe"
    return "lammps" if re.search(r"^LAMMPS \(", text, re.M) else ""


def value_files(src: _Source, folder: str, files: Optional[List[dict]] = None) -> Dict[str, str]:
    """{file name: recipe} for the files of a folder, newest first."""
    out: Dict[str, str] = {}
    files = src.listdir(folder) if files is None else files
    for f in sorted(files, key=lambda f: -(f.get("mtime") or 0)):
        kind = kind_by_name(f["name"]) if f["size"] else ""
        if kind:
            out[f["name"]] = kind
    ask = [n for n, k in out.items() if k == "?"][:MAX_PEEKS]
    heads = src.heads(folder, ask) if ask else {}
    for n in [n for n, k in out.items() if k == "?"]:
        out[n] = _kind_by_head(heads.get(n, ""))
    return {n: k for n, k in out.items() if k}


def best_file(src: _Source, folder: str, files: Dict[str, str]) -> str:
    """The file that tells most about the calculation; of several alike the newest."""
    for kind in ("outcar", "vasprun", "oszicar", "qe", "lammps", "gpumd", "xdatcar"):
        names = [n for n, k in files.items() if k == kind]
        if kind == "qe" and len(names) > 1:  # band runs have no total energy
            for n in names[:8]:
                if src.grep(src.join(folder, n), "total energy +="):
                    return n
        if names:
            return names[0]
    return ""


# --------------------------------------------------------------------------- building series
def make(key: str, axis: str, x, y, log: bool = False) -> dict:
    label, unit, family = LABELS[key]
    return {"key": key, "label": label, "unit": unit, "family": family, "axis": axis, "x": list(x),
            "y": [float(v) for v in y], "log": log, "marks": []}


def _series(steps: List[dict], keys, times=None) -> List[dict]:
    n = len(steps)
    axis, x = ("time", times) if times is not None and len(times) == n and n > 1 else ("step", range(1, n + 1))
    out = []
    for k in keys:
        y = [s.get(k, NAN) for s in steps]
        if any(math.isfinite(v) for v in y):
            out.append(make(k, axis, x, y))
    return out


def _scf_series(energy: List[float], change: Optional[List[float]] = None, key: str = "scf_dE") -> List[dict]:
    """Energy of every electronic iteration and its convergence. Without a printed change: differences."""
    n = len(energy)
    if n < 2:
        return []
    if change is None:
        change = [NAN] + [b - a for a, b in zip(energy, energy[1:])]
    y = [abs(v) or NAN for v in change]  # a log axis cannot show 0
    out = [make("scf_E", "scf", range(1, n + 1), energy)]
    if any(math.isfinite(v) for v in y):
        out.append(make(key, "scf", range(1, n + 1), y, log=True))
    return out


class _Steps:
    """Values met line by line, sorted into ionic steps."""

    def __init__(self):
        self.done: List[dict] = []
        self.cur: dict = {}

    def close(self):
        if self.cur:
            self.done.append(self.cur)
        self.cur = {}


def _put_forces(tables, steps: List[dict], where: List[int], nions: int):
    """Forces into their steps: the table stands before the line ``where`` of its step."""
    i = 0
    for ln, rows, top, rms in tables:
        while i < len(where) and where[i] < ln:
            i += 1
        if i < len(where) and (not nions or rows == nions):
            steps[i]["fmax"], steps[i]["frms"] = top, rms


# --------------------------------------------------------------------------- INCAR
def parse_incar(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in text.splitlines():
        for part in re.split(r"[!#]", line, maxsplit=1)[0].split(";"):
            k, eq, v = part.partition("=")
            if eq and k.strip():
                out[k.strip().upper()] = v.strip()
    return out


def _incar_num(incar: Dict[str, str], key: str) -> Optional[float]:
    try:
        return _f(incar[key].split()[0])
    except (KeyError, ValueError, IndexError):
        return None


def _md_times(incar: Dict[str, str], n: int, block: bool = False) -> Optional[List[float]]:
    """Times (ps) of MD steps; ``block``: only every NBLOCK-th step was written."""
    potim = _incar_num(incar, "POTIM")
    if _incar_num(incar, "IBRION") != 0 or not potim:
        return None
    dt = potim / 1000.0 * (max(1, int(_incar_num(incar, "NBLOCK") or 1)) if block else 1)
    return [(i + 1) * dt for i in range(n)]


# --------------------------------------------------------------------------- OUTCAR
_OUTCAR_LINES = ("free  energy (ML )?  ?TOTEN|energy ( ?ML )? ?without entropy|external pressure|in kB|volume of cell|"
                 "FORCES: max|\\(temperature|EKIN  |ETOTAL|number of electron|E-fermi|LOOP\\+|-- Iteration|"
                 "   POTIM  =|   IBRION =|NIONS =|reached required accuracy - stopping")
_AFTER = {"E0", "ekin", "T", "etot", "wall"}  # printed after the energy of the same step


def _outcar(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    st, scf, notes = _Steps(), [], []
    potim = ibrion = ionic = None
    nions, vector, reached = 0, False, False

    def put(**kw):
        if "F" in st.cur and any(k not in _AFTER for k in kw):
            st.close()
        st.cur.update({k: v for k, v in kw.items() if v is not None})
    for ln, line in src.grep(path, _OUTCAR_LINES):
        if "Iteration" in line:
            m = re.search(r"Iteration\s+(\d+)\(\s*(\d+)\)", line)
            if m:
                if ionic != m.group(1):
                    st.close()
                    ionic = m.group(1)
                put(nscf=float(m.group(2)))
        elif "TOTEN" in line and "free  energy" in line:
            v = _after(line, "=")
            if v is not None:
                put(F=v, _line=ln)
        elif "without entropy" in line:
            v = _after(line, r"sigma->0\)\s*=")
            if v is not None and "F" in st.cur:
                put(E0=v)
            elif v is not None:
                scf.append(v)
        elif "external pressure" in line:
            put(P=_after(line, "pressure ="))
        elif "in kB" in line:
            v = re.findall(_N, line.split("in kB", 1)[1])
            if len(v) >= 6:
                put(**dict(zip(("sxx", "syy", "szz", "sxy", "syz", "szx"), map(_f, v))))
        elif "volume of cell" in line:
            if ionic is not None or st.done or st.cur:
                put(V=_after(line, ":"))
        elif "FORCES: max" in line:
            v = re.findall(_N, line.split("RMS", 1)[-1])
            if len(v) >= 2:
                put(fmax=_f(v[0]), frms=_f(v[1]))
        elif "EKIN  " in line or "(temperature" in line:
            if "F" in st.cur:
                put(ekin=_after(line, r"EKIN\s+="), T=_after(line, r"\(temperature"))
        elif "ETOTAL" in line:
            if "F" in st.cur:
                put(etot=_after(line, "="))
        elif "number of electron" in line:
            v = [_f(x) for x in re.findall(_N, line.partition("magnetization")[2])]
            if v and "F" not in st.cur and ionic is not None:
                vector = vector or len(v) == 3
                put(mag=_norm(v) if len(v) == 3 else v[0])
        elif "E-fermi" in line:
            if "F" not in st.cur:
                put(Ef=_after(line, ":"))
        elif "LOOP+" in line:
            if "F" in st.cur:
                put(wall=_after(line, "real time"))
        elif "POTIM" in line:
            potim = _after(line, "=")
        elif "IBRION" in line:
            ibrion = _after(line, "=")
        elif "NIONS" in line:
            nions = int(_after(line, "NIONS =") or 0)
        elif "reached required accuracy" in line:
            reached = True
    st.close()
    steps = [s for s in st.done if "F" in s]  # the step still running has no energy yet
    where = [s.pop("_line") for s in steps]
    if steps and not any("fmax" in s for s in steps):
        _put_forces(src.vector_tables(path, "TOTAL-FORCE", "^ *---", 4), steps, where, nions)
    if vector:
        notes.append("Magnetic moment: length of the vector.")
    times = [(i + 1) * potim / 1000.0 for i in range(len(steps))] if ibrion == 0 and potim else None
    return {"series": _series(steps, STEP_ORDER, times) + _scf_series(scf), "notes": notes, "nions": nions,
            "ibrion": ibrion, "reached": reached}


# --------------------------------------------------------------------------- OSZICAR
_OSZ = {"T": "T", "E": "etot", "F": "F", "E0": "E0", "EK": "ekin", "mag": "mag"}
_OSZ_ITER = r"^ *[A-Z][A-Za-z]+: +[0-9]+ "
_OSZ_STEP = r"^ *[0-9]+ +(T=|F=)"


def _oszicar(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    steps, scf, change, n = [], [], [], 0
    for line in src.lines(path, _OSZ_ITER + "|" + _OSZ_STEP):
        if re.match(_OSZ_ITER, line):
            t = line.split(":", 1)[1].split()
            n = int(t[0])
            nums = [_f(v) if _is_num(v.replace("D", "E")) else NAN for v in t[1:3]]  # stars: did not fit
            if len(nums) == 2:
                scf.append(nums[0])
                change.append(nums[1])
        elif re.match(_OSZ_STEP, line):
            s = {_OSZ[k]: _f(v) for k, v in re.findall(r"\b(T|EK|E0|E|F|mag)=\s*" + _N, line.replace("d E =", "dE:"))}
            steps.append(dict(s, nscf=float(n)) if n else s)
            n = 0
    times = _md_times(incar, len(steps)) if any("T" in s for s in steps) else None
    return {"series": _series(steps, STEP_ORDER, times) + _scf_series(scf, change), "notes": []}


# --------------------------------------------------------------------------- vasprun.xml
_XML = {"e_fr_energy": "F", "volume": "V", "kinetic": "ekin", "total": "etot"}


def _vasprun(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    steps, scf, where, cur, e0, table = [], [], [], None, None, None
    nions, ibrion, potim = 0, None, None
    for ln, line in src.grep(path, "<atoms>|name=\"(IBRION|POTIM)\"|<calculation>|</calculation>|</scstep>|"
                             "name=\"(e_fr_energy|e_0_energy|volume|kinetic|total)\"|name=\"(stress|basis)\"", after=3):
        text = re.sub(r"<[^>]*>", " ", line).split()
        v = [_f(x) for x in text] if all(_is_num(x) for x in text) else []
        if table is not None and "<v>" in line and len(v) == 3:
            table[1].append(v)
            if len(table[1]) == 3 and cur is not None:
                t = table[1]
                if table[0] == "stress":
                    cur.update(sxx=t[0][0], syy=t[1][1], szz=t[2][2], sxy=t[0][1], syz=t[1][2], szx=t[2][0],
                               P=(t[0][0] + t[1][1] + t[2][2]) / 3)
                else:
                    cur.update(zip("abc", map(_norm, t)))
            continue
        table = None
        if "<atoms>" in line and v:
            nions = int(v[0])
        elif 'name="IBRION"' in line and v:
            ibrion = v[0]
        elif 'name="POTIM"' in line and v:
            potim = v[0]
        elif "<calculation>" in line:
            cur = {"nscf": 0.0}
        elif cur is None:
            continue
        elif "</calculation>" in line:
            if "F" in cur:
                steps.append(cur)
                where.append(ln)
            cur = None
        elif "</scstep>" in line:
            cur["nscf"] += 1
            if e0 is not None:
                scf.append(e0)
                cur["E0"] = e0  # the closing block prints a wrong one
            e0 = None
        elif "<varray" in line:
            table = ("stress" if '"stress"' in line else "basis" if '"basis"' in line else "", [])
            table = table if table[0] else None
        elif "<i " in line and len(v) == 1:
            m = re.search(r'name="(\w+)"', line)
            key = m.group(1) if m else ""
            if key == "e_0_energy":
                e0 = v[0]
            elif key in _XML:  # (the lines behind a match bring neighbours too)
                cur[_XML[key]] = v[0]
    if steps:
        _put_forces(src.vector_tables(path, 'varray name="forces"', r"<\/varray>", 1), steps, where, nions)
    times = [(i + 1) * potim / 1000.0 for i in range(len(steps))] if ibrion == 0 and potim else None
    return {"series": _series(steps, STEP_ORDER, times) + _scf_series(scf), "notes": [], "nions": nions, "ibrion": ibrion}


# --------------------------------------------------------------------------- XDATCAR
def _xdatcar_layout(lines: List[str]) -> Tuple[List[str], int, bool]:
    """(header lines, atoms, the cell changes and is written before every frame)."""
    if len(lines) < 8:
        raise NotReadable("This XDATCAR has no frames yet.")
    nh = 7 if all(t.isdigit() for t in lines[6].split()) and lines[6].split() else 6  # 6: no line of elements
    try:
        nat = sum(int(t) for t in lines[nh - 1].split())
        [float(x) for row in lines[1:5] for x in row.split()[:3]]
    except ValueError:
        raise NotReadable("The start of this XDATCAR could not be understood.") from None
    if not nat:
        raise NotReadable("The start of this XDATCAR could not be understood.")
    nxt = nh + 1 + nat
    variable = len(lines) > nxt and "configuration" not in lines[nxt].lower() and lines[nxt].strip() != ""
    return lines[:nh], nat, variable


def _cell(rows: List[str]) -> List[List[float]]:
    s = float(rows[1].split()[0])
    m = [[float(x) for x in row.split()[:3]] for row in rows[2:5]]
    if s < 0:  # a negative scale is the volume of the cell
        s = (-s / _volume(m)) ** (1 / 3)
    return [[x * s for x in r] for r in m]


def _volume(m: List[List[float]]) -> float:
    (a, b, c), (d, e, f), (g, h, i) = m
    return abs(a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g))


def _xdatcar(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    size = (src.stat(path) or (0, 0))[0]
    first, notes = 1, []
    if size <= XDATCAR_LIMIT:
        text = src.read_whole(path)
        header, nat, variable = _xdatcar_layout(text.split("\n", 200000)[:200000])
        lines = text.split("\n")
    else:
        head = b""
        while len(head) < XDATCAR_LIMIT:  # until the second frame shows whether the cell changes
            head = src.read_range(path, 0, max(256 * 1024, len(head) * 4))
            header, nat, variable = _xdatcar_layout(head.decode("utf-8", "replace").split("\n")[:-1])
            if head.count(b"\n") > len(header) + nat + 2:
                break
        text = src.read_range(path, size - XDATCAR_LIMIT, XDATCAR_LIMIT).decode("utf-8", "replace")
        lines = text.split("\n")
        back = len(header) if variable else 0
        start = next((i for i in range(1 + back, len(lines)) if "configuration" in lines[i].lower()), None)
        if start is None:
            raise NotReadable("One frame of this XDATCAR is too large to be read.")
        m = re.search(r"(\d+)\s*$", lines[start])
        first = int(m.group(1)) if m else 1
        lines = (lines[start - back:]) if variable else header + lines[start:]
    lines.pop()  # behind the last line break: empty, or a line still being written
    counts = [int(t) for t in header[-1].split()]
    names = header[-2].split() if len(header) == 7 else [str(i + 1) for i in range(len(counts))]
    nh = len(header)
    block = nat + 1 + (nh if variable else 0)
    body = 0 if variable else nh
    off = nh if variable else 0
    cell = _cell(header)
    steps: List[dict] = []
    disp = [[0.0, 0.0, 0.0] for _ in range(nat)]
    prev = None
    for at in range(body, len(lines) - block + 1, block):
        if len(steps) % 50 == 0:
            src.check()
        try:
            if variable:
                cell = _cell(lines[at:at + nh])
            pos = [tuple(map(float, row.split()[:3])) for row in lines[at + off + 1:at + block]]
        except (ValueError, IndexError):
            break
        if any(len(p) != 3 for p in pos):
            break
        if prev is not None:
            (ax, ay, az), (bx, by, bz), (cx, cy, cz) = cell
            for d, p, q in zip(disp, pos, prev):  # over the edge of the cell = the short way
                u, v, w = p[0] - q[0], p[1] - q[1], p[2] - q[2]
                u, v, w = u - round(u), v - round(v), w - round(w)
                d[0] += u * ax + v * bx + w * cx
                d[1] += u * ay + v * by + w * cy
                d[2] += u * az + v * bz + w * cz
        prev = pos
        sq = [d[0] * d[0] + d[1] * d[1] + d[2] * d[2] for d in disp]
        s, k = {"msd": sum(sq) / nat}, 0
        for j, c in enumerate(counts):
            s[f"msd_{j}"] = sum(sq[k:k + c]) / c if c else 0.0
            k += c
        if variable:
            s.update(zip("abc", map(_norm, cell)), V=_volume(cell))
        steps.append(s)
    times = _md_times(incar, len(steps), block=True)
    if times and first > 1:
        t0 = times[0] * (first - 1)
        times = [t + t0 for t in times]
    out = _series(steps, ("msd",), times)
    if len(counts) > 1:
        for j, el in enumerate(names[:len(counts)]):
            for s in _series([{"msd": x[f"msd_{j}"]} for x in steps], ("msd",), times):
                out.append(dict(s, key=f"msd_{j}", label=f"Displacement (MSD), {el}"))
    if variable:
        out += _series(steps, ("V", "a", "b", "c"), times)
    if size > XDATCAR_LIMIT:
        notes.append(f"Very large file: only the last {len(steps)} frames were read; "
                     "displacement counts from the first of them.")
    return {"series": out if len(steps) > 1 else [], "notes": notes, "nions": nat}


# --------------------------------------------------------------------------- pw.x
_QE_LINES = ("total energy  +=|estimated scf accuracy|iteration #|Fermi energy is|highest occupied|Total force =|P= |"
             "(total|absolute) magnetization +=|unit-cell volume|convergence NOT achieved|"
             "^ +temperature +=|kinetic energy \\(Ekin\\)|Ekin \\+ Etot|^ +time +=.*pico|bfgs converged in|"
             "number of atoms/cell")


def _qe(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    lines = [t for _n, t in src.grep(path, _QE_LINES)]
    final = "!!" if any(t.startswith("!!") for t in lines) else "!"  # hybrids: one ! per outer loop, !! at the end
    steps: List[dict] = []
    scf, acc, notes = [], [], []
    wait: dict = {}  # met before the energy of their step
    vol, now, failed, nions, reached = None, None, 0, 0, False

    def put(**kw):
        (now if now is not None else wait).update({k: v for k, v in kw.items() if v is not None})

    def in_ev(v: Optional[float]) -> Optional[float]:
        return None if v is None else v * RY
    for t in lines:
        if t.startswith("!"):
            v = in_ev(_after(t, "="))
            if v is None or re.match("!*", t).group(0) != final:
                continue
            now = dict(wait, E=v)
            if vol is not None:
                now["V"] = vol
            steps.append(now)
            wait = {}
            scf.append(v)  # the closing iteration is printed only here
            acc.append(NAN)
        elif re.search(r"total energy\s+=", t):
            v = in_ev(_after(t, "="))
            if v is not None and now is None:
                scf.append(v)
                acc.append(NAN)
        elif "estimated scf accuracy" in t:
            v = in_ev(_after(t, "<"))
            if v is not None and acc and acc[-1] != acc[-1]:
                acc[-1] = v
        elif "iteration #" in t:
            now = None  # the next step has begun
            put(nscf=_after(t, "#"))
        elif "unit-cell volume" in t:
            v = _after(t, "=")
            if v is not None:
                vol, now = v * BOHR ** 3, None
        elif "Fermi energy is" in t:
            put(Ef=_after(t, "is"))
        elif "highest occupied" in t:
            v = [_f(x) for x in re.findall(_N, t.split(":", 1)[-1])]
            if v:
                put(homo=v[0], lumo=v[1] if len(v) > 1 else None)
        elif "Total force" in t:
            v = in_ev(_after(t, "="))
            put(ftot=None if v is None else v / BOHR)
        elif "P= " in t:
            put(P=_after(t, "P="))
        elif "magnetization" in t:
            v = [_f(x) for x in re.findall(_N, t.split("=", 1)[-1].split("Bohr")[0])]
            if v:
                put(**{"absmag" if "absolute" in t else "mag": _norm(v) if len(v) == 3 else v[0]})
        elif "NOT achieved" in t:
            failed += 1
        elif "bfgs converged" in t:
            reached = True
        elif "number of atoms/cell" in t:
            nions = int(_after(t, "=") or 0)
        elif "Ekin + Etot" in t:
            put(etot=in_ev(_after(t, "=")))
        elif "(Ekin)" in t:
            put(ekin=in_ev(_after(t, "=")))
        elif "temperature" in t:
            put(T=_after(t, "="))
        elif "pico" in t:
            put(_t=_after(t, "="))
    if not steps and wait:
        steps = [wait]  # a band run: levels, no energy
    if failed:
        notes.append(f"The SCF did not converge in {failed} step{'s' if failed > 1 else ''}.")
    times = [s.get("_t") for s in steps]
    good = len(steps) > 1 and all(t is not None for t in times) and all(b > a for a, b in zip(times, times[1:]))
    return {"series": _series(steps, STEP_ORDER, times if good else None) + _scf_series(scf, acc, "scf_acc"),
            "notes": notes, "nions": nions, "reached": reached}


# --------------------------------------------------------------------------- thermo tables of MD programs
_TIME_TO_FS = {"metal": 1000.0, "real": 1.0, "electron": 1.0, "si": 1e15, "cgs": 1e15, "micro": 1e9, "nano": 1e6}
_DEFAULT_STEP = {"metal": 0.001, "real": 1.0}
_ENERGY = ("PotEng", "KinEng", "TotEng", "E_pair", "Enthalpy")
_LAMMPS_UNITS = {
    "metal": dict({"Temp": "K", "Press": "bar", "Volume": "Å³", "Lx": "Å", "Ly": "Å", "Lz": "Å"},
                  **{e: "eV" for e in _ENERGY}),
    "real": dict({"Temp": "K", "Press": "atm", "Volume": "Å³", "Lx": "Å", "Ly": "Å", "Lz": "Å"},
                 **{e: "kcal/mol" for e in _ENERGY}),
}
_LAMMPS_LINES = (r"^ *(Step|Time) |^Loop time|^ *[-+0-9.][-+0-9.eEnaif ]*.?$|^(units|timestep|run|minimize) |"
                 "^ *(Unit style|Time step) +:")


def _columns(names: List[str], data: Dict[str, List[float]], x_name: str, units: Dict[str, str],
             ps_per_x: Optional[float]) -> List[dict]:
    """Every column of a table as a series under its own name."""
    x = data[x_name]
    axis = "step"
    if ps_per_x:
        axis, x = "time", [v * ps_per_x for v in x]
    return [{"key": c, "label": c, "unit": units.get(c, ""), "family": c, "axis": axis, "x": x, "y": data[c],
             "log": False, "marks": []}
            for c in names if c != x_name and any(math.isfinite(v) for v in data[c])]


def _lammps(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    """The thermo tables of all runs, one behind the other; a column a run did not print is empty there."""
    units, dt, planned, minimize, runs = "lj", None, 0, False, 0
    names: List[str] = []
    rows: List[Dict[str, float]] = []
    cols: List[str] = []  # of the table being read
    fresh = False  # no row of this table yet
    for line in src.lines(path, _LAMMPS_LINES):
        t = line.split()
        if not t:
            continue
        if t[0] in ("Step", "Time") and len(t) > 1 and t[1] != "step" and not any(_is_num(x) for x in t):
            cols, fresh, runs = t, True, runs + 1
            names += [c for c in cols if c not in names]
        elif line.startswith("Loop time"):
            cols = []
        elif cols and len(t) == len(cols) and all(_is_num(x) for x in t):
            row = dict(zip(cols, map(float, t)))
            # a run starts with the last step of the one before
            if not (fresh and rows and rows[-1].get(cols[0]) == row[cols[0]]):
                rows.append(row)
            fresh = False
        elif t[0] == "units" and len(t) > 1:
            units = t[1]
        elif t[0] == "timestep" and len(t) > 1 and _is_num(t[1]):
            dt = float(t[1])
        elif t[0] == "run" and len(t) > 1 and t[1].isdigit():
            planned += int(t[1])
        elif t[0] == "minimize":
            minimize = True
        elif line.strip().startswith("Unit style") and t[-1] != ":":
            units = t[-1]  # (the screen output does not repeat the commands)
        elif line.strip().startswith("Time step") and _is_num(t[-1]) and dt is None:
            dt = float(t[-1])
    out = {"notes": [], "table": True, "md": bool(planned) or not minimize, "planned": planned, "runs": runs}
    if not rows:
        return dict(out, series=[])
    data = {c: [r.get(c, NAN) for r in rows] for c in names}
    x = "Step" if "Step" in data else names[0]
    fs = (dt if dt is not None else _DEFAULT_STEP.get(units, 0.0)) * _TIME_TO_FS.get(units, 0.0)
    steady = x == "Step" and fs and out["md"] and not minimize  # steps of a minimization are no time
    return dict(out, series=_columns(names, data, x, _LAMMPS_UNITS.get(units, {}), fs / 1000.0 if steady else None),
                last_step=data[x][-1], main=("Temp", "PotEng", "E_pair", "TotEng"))


_BOX = ["ax", "ay", "az", "bx", "by", "bz", "cx", "cy", "cz"]
_GPUMD_COLUMNS = {
    18: ["T", "K", "U", "Px", "Py", "Pz", "Pyz", "Pxz", "Pxy"] + _BOX,
    15: ["T", "K", "U", "Px", "Py", "Pz"] + _BOX,
    12: ["T", "K", "U", "Px", "Py", "Pz", "Pyz", "Pxz", "Pxy", "Lx", "Ly", "Lz"],
    9: ["T", "K", "U", "Px", "Py", "Pz", "Lx", "Ly", "Lz"],
}
_GPUMD_UNITS = dict({"T": "K", "K": "eV", "U": "eV", "Volume": "Å³"},
                    **{c: "GPa" for c in ("Px", "Py", "Pz", "Pyz", "Pxz", "Pxy")},
                    **{c: "Å" for c in ["Lx", "Ly", "Lz"] + _BOX})


def _gpumd(src: _Source, path: str, incar: Dict[str, str]) -> dict:
    dt, every, planned = 1.0, 0, 0
    for raw in src.read_small(src.split(path)[0], "run.in").splitlines():
        t = raw.split("#", 1)[0].split()
        if len(t) > 1 and t[0] == "time_step" and _is_num(t[1]):
            dt = float(t[1])
        elif len(t) > 1 and t[0] == "dump_thermo" and t[1].isdigit():
            every = every or int(t[1])
        elif len(t) > 1 and t[0] == "run" and t[1].isdigit():
            planned += int(t[1])
    rows = []
    for line in src.lines(path, "^ *[-+0-9.]"):
        t = line.split()
        if t and all(_is_num(x) for x in t) and (not rows or len(t) == len(rows[0])):
            rows.append([float(x) for x in t])
    out = {"notes": [], "table": True, "md": True, "planned": planned, "runs": 1}
    if not rows:
        return dict(out, series=[])
    n = len(rows[0])
    names = list(_GPUMD_COLUMNS.get(n, [f"Column {i + 1}" for i in range(n)]))
    data = {c: [r[i] for r in rows] for i, c in enumerate(names)}
    if "ax" in data:  # lengths and volume of the box from its vectors
        cells = [[r[i:i + 3] for i in range(n - 9, n, 3)] for r in rows]
        for j, c in enumerate(("Lx", "Ly", "Lz")):
            data[c] = [_norm(m[j]) for m in cells]
        data["Volume"] = [_volume(m) for m in cells]
        names += ["Lx", "Ly", "Lz", "Volume"]
    elif "Lx" in data:
        data["Volume"] = [a * b * c for a, b, c in zip(data["Lx"], data["Ly"], data["Lz"])]
        names.append("Volume")
    data["Row"] = [float(i + 1) for i in range(len(rows))]
    return dict(out, series=_columns(names, data, "Row", _GPUMD_UNITS, every * dt / 1000.0 if every else None),
                last_step=len(rows) * (every or 1), main=("T", "U"))


# --------------------------------------------------------------------------- summary
def number(v: float) -> str:
    if v != v:
        return "–"
    a = abs(v)
    if a and (a < 1e-3 or a >= 1e7):
        return f"{v:.3e}"
    return f"{v:.5g}" if a < 100 else f"{v:.2f}"


def last_value(s: dict) -> float:
    return next((v for v in reversed(s["y"]) if v == v), NAN)


def _facts(res: dict, incar: Dict[str, str]) -> List[Tuple[str, str]]:
    """The calculation in a few lines."""
    by = {s["key"]: s for s in res["series"]}
    rows: List[Tuple[str, str]] = []
    if not by:
        return rows
    whole = next((s for s in res["series"] if s["axis"] != "scf"), None)
    n = len(whole["x"]) if whole else 0

    def mean_t(s: dict):
        t = [v for v in s["y"] if v == v]
        t = t[len(t) // 2:] if len(t) > 4 else t
        m = sum(t) / len(t)
        d = 0 if abs(m) >= 10 else 3  # (reduced units: temperatures around 1)
        text = f"{m:.{d}f} ± {math.sqrt(sum((v - m) ** 2 for v in t) / len(t)):.{d}f} {s['unit']}".rstrip()
        target = _incar_num(incar, "TEBEG")
        rows.append(("Temperature (second half)", text + (f" (target {target:g})" if target else "")))
    if res.get("table"):
        done, planned = int(res["last_step"]), res["planned"]
        rows.append(("Steps", f"{done:,}" + (f" of {planned:,}" if planned >= done else "")))
        if whole["axis"] == "time":
            rows.append(("Time", f"{whole['x'][-1]:.4g} ps"))
        if res["runs"] > 1:
            rows.append(("Runs", str(res["runs"])))
        t = next((by[k] for k in ("Temp", "T") if k in by), None)
        if t and res["md"]:
            mean_t(t)
        e = next((by[k] for k in res["main"][1:] if k in by), None)
        if e:
            rows.append((f"Last {e['label']}", f"{last_value(e):.5f} {e['unit']}".rstrip()))
        return rows
    nsw = _incar_num(incar, "NSW")
    if n:
        rows.append(("Steps", f"{n:,}" + (f" of {int(nsw):,}" if nsw and nsw >= n else "")))
    if whole and whole["axis"] == "time":
        rows.append(("Time", f"{whole['x'][-1]:.4g} ps"))
    energy = next((by[k] for k in ("E0", "F", "E") if k in by), None)
    md = "T" in by
    if energy:
        rows.append(("Last energy", f"{last_value(energy):.5f} eV"))
        if n > 1 and not md:
            d = last_value(energy) - energy["y"][0]
            if d == d:
                per = f" ({1000 * d / res['nions']:+.1f} meV/atom)" if res.get("nions") else ""
                rows.append(("Change since step 1", f"{d:+.4f} eV{per}"))
    if md:
        mean_t(by["T"])
    if "fmax" in by:
        rows.append(("Largest force", f"{last_value(by['fmax']):.4f} eV/Å"))
    if "ftot" in by:
        rows.append(("Total force", f"{last_value(by['ftot']):.4f} eV/Å"))
    if "P" in by:
        rows.append(("Pressure", f"{last_value(by['P']):.2f} kbar"))
    if "Ef" in by:
        rows.append(("Fermi energy", f"{last_value(by['Ef']):.4f} eV"))
    ibrion = res.get("ibrion")
    if res.get("reached"):
        rows.append(("Relaxation", "converged"))
    elif "reached" in res and not md and (n > 1 and res["kind"] == "qe" or n and ibrion in (1, 2, 3) and nsw != 0):
        rows.append(("Relaxation", "not converged yet"))
    keys = [k for k in ("ENCUT", "ISIF", "IBRION", "ISPIN", "MDALGO") if k in incar]
    if keys:
        rows.append(("INCAR", ", ".join(f"{k}={incar[k]}" for k in keys)))
    return rows


def overview(res: dict) -> List[dict]:
    """What is drawn while nothing is chosen: a few telling series."""
    by = {s["key"]: s for s in res["series"]}
    if res.get("table"):
        t = by.get(res.get("main", ("",))[0])
        e = next((by[k] for k in res.get("main", ())[1:] if k in by), None)
        return [s for s in (t, e) if s] or res["series"][:2]
    if "msd" in by:
        return [s for s in res["series"] if s["family"] == "msd"]
    energy = next((by[k] for k in ("E0", "F", "E") if k in by), None)
    if energy and len(energy["x"]) > 1:
        out = [energy] + [by[k] for k in ("T",) if k in by]
        force = next((by[k] for k in ("fmax", "ftot") if k in by), None)
        if force and "T" not in by:  # over several decades while relaxing
            out.append(dict(force, log=all(v > 0 for v in force["y"] if v == v)))
        if res["kind"] == "qe" and "P" in by:
            out.append(by["P"])
        return out
    return [by[k] for k in ("scf_E", "scf_dE", "scf_acc") if k in by] or res["series"][:2]


# --------------------------------------------------------------------------- entry
_READERS = {"outcar": _outcar, "oszicar": _oszicar, "vasprun": _vasprun, "xdatcar": _xdatcar, "qe": _qe,
            "lammps": _lammps, "gpumd": _gpumd}


def find_files(src: _Source, path: str, is_dir: bool) -> Tuple[str, Dict[str, str], str]:
    """(folder, {file name: recipe}, the file to start with). ``path``: a folder, or one file of it."""
    folder, wanted = (path, "") if is_dir else src.split(path)
    files = value_files(src, folder)
    if wanted and wanted not in files:
        kind = _kind_by_head(src.heads(folder, [wanted]).get(wanted, ""))  # (a name that says nothing)
        if not kind:
            raise NotReadable(f"No values to plot were found in {wanted}: its format is not known.\n\n" + READABLE)
        files = dict({wanted: kind}, **files)
    if not files:
        raise NotReadable("This folder has no output file with values to plot.\n\n" + READABLE)
    return folder, files, wanted or best_file(src, folder, files)


def read_values(src: _Source, folder: str, name: str, kind: str) -> dict:
    """All values of one output file."""
    path = src.join(folder, name)
    st = src.stat(path)
    if st is None:
        raise FileNotFoundError(f"File not found: {path}")
    vasp = kind in ("outcar", "oszicar", "vasprun", "xdatcar")
    incar = parse_incar(src.read_small(folder, "INCAR")) if vasp else {}
    res = _READERS[kind](src, path, incar)
    res.update(file=name, kind=kind, stat=st)
    ediffg, tebeg = _incar_num(incar, "EDIFFG"), _incar_num(incar, "TEBEG")
    for s in res["series"]:
        if s["key"] == "fmax" and ediffg and ediffg < 0 and "T" not in {x["key"] for x in res["series"]}:
            s["marks"] = [(-ediffg, "EDIFFG")]
        elif s["key"] == "T" and s["family"] == "T" and tebeg:
            s["marks"] = [(tebeg, "TEBEG")]
    res["facts"] = _facts(res, incar)
    if not res["series"]:
        res["notes"].insert(0, "There are no values to plot in this file yet.")
    return res


def to_csv(series: List[dict]) -> str:
    """Series as a table; one x column per axis (steps and electronic iterations differ in length)."""
    cols: List[Tuple[str, List[float]]] = []
    for axis in dict.fromkeys(s["axis"] for s in series):
        same = [s for s in series if s["axis"] == axis]
        cols.append((AXIS_LABELS[axis], same[0]["x"]))
        cols += [(s["label"] + (f" ({s['unit']})" if s["unit"] else ""), s["y"]) for s in same]
    lines = [",".join('"' + name.replace('"', "'") + '"' for name, _v in cols)]
    for i in range(max((len(v) for _n, v in cols), default=0)):
        lines.append(",".join(f"{v[i]:.10g}" if i < len(v) and v[i] == v[i] else "" for _n, v in cols))
    return "\n".join(lines) + "\n"
