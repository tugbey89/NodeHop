"""
What a structure file is, from its first lines: a CIF, a POSCAR, a trajectory … may have any name ("mos2_relaxed").

The same rules are in NodeHop (nodehop/file_kind.py, this file) and Ulak (src/shared/file-kind.ts), which offer
"Open in Latix Lite" for such a file.
"""
from __future__ import annotations

import re
from typing import List

HEAD_BYTES = 16384

_PDB_ATOM = re.compile(r"^(ATOM  |HETATM).{24}( *-?\d+\.\d+ *){3}")
_PDB_TOP = re.compile(r"^(HEADER .*\d\d-[A-Z]{3}-\d\d|CRYST1( +\d+\.\d+){6})")
_OUTCAR = re.compile(r"^\s*vasp\.\d")


def _numbers(row: List[str], n: int) -> bool:
    try:
        return len(row) >= n and all(abs(float(x)) < 1e12 for x in row[:n])
    except ValueError:
        return False


def _count(row: List[str]) -> bool:
    return bool(row) and row[0].isdigit()


def _symbol(word: str) -> bool:
    return bool(re.match(r"^[A-Z][a-z]?(?![a-z])", word))


def _poscar(rows: List[List[str]]) -> str:
    """Scale, three cell vectors, symbols and counts, Direct or Cartesian, a position."""
    if not (_numbers(rows[1], 1) and float(rows[1][0]) and all(_numbers(r, 3) for r in rows[2:5])):
        return ""
    at = 5
    if not _count(rows[at]) and rows[at] and rows[at][0][0].isalpha():
        at += 1
    if not _count(rows[at]):
        return ""
    at += 1
    if not rows[at]:                              # old XDATCAR: an empty line before every frame
        return ".xdatcar" if _numbers(rows[at + 1], 3) else ""
    if " ".join(rows[at]).lower().startswith("direct configuration"):
        return ".xdatcar"
    if rows[at][0][0] in "Ss":                    # Selective dynamics
        at += 1
    return ".vasp" if rows[at] and rows[at][0][0] in "DdCcKk" and _numbers(rows[at + 1], 3) else ""


def kind_of_head(head: bytes) -> str:
    """The extension such a file usually has (".vasp", ".cif", ".xdatcar" …); "" when it is no structure."""
    if head.startswith(b"- of Ulm"):
        return ".traj"
    if b"\0" in head:
        return ""
    lines = head.decode("utf-8", "ignore").lstrip("\ufeff").splitlines()[:400]
    text = "\n".join(lines)
    lines += [""] * 12
    rows = [ln.split() for ln in lines]
    said = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    first = said[0] if said else ""
    if first.lower().startswith("data_") and re.search(r"^\s*_(cell|atom_site|symmetry|space_group|entry|chemical|audit|database)", text, re.M | re.I):
        return ".cif"
    if re.match(r"^<(\?xml|modeling)\b", first) and "<modeling>" in text:
        return ".vasprun"
    if _OUTCAR.match(lines[0]):
        return ".outcar"
    if first.startswith("ITEM: TIMESTEP"):
        return ".lammpstrj"
    if re.search(r"^.*\bxlo\s+xhi\b", text, re.M) and re.search(r"^\s*\d+\s+atoms\b", text, re.M):
        return ".lmp"
    if first.split(" ")[0] in ("CRYSTAL", "SLAB", "POLYMER", "MOLECULE", "ATOMS", "ANIMSTEPS", "DIM-GROUP") \
            and re.search(r"^\s*(PRIMVEC|CONVVEC|PRIMCOORD|ATOMS)\b", text, re.M):
        return ".xsf"
    if any(_PDB_ATOM.match(ln) for ln in lines) or _PDB_TOP.match(lines[0]):
        return ".pdb"
    if re.match(r"^\s*\d+\s*\d*.*\bV[23]000\s*$", lines[3]):
        return ".sdf" if "$$$$" in text else ".mol"
    if len(rows[0]) == 1 and _count(rows[0]) and int(rows[0][0]) and rows[2] and _symbol(rows[2][0]) and _numbers(rows[2][1:], 3):
        return ".extxyz" if re.search(r"(lattice|properties)\s*=", lines[1], re.I) else ".xyz"
    if len(rows[0]) == 2 and _count(rows[0]) and rows[0][1].upper() in "CSF" and rows[1] and all(_symbol(w) for w in rows[1]) \
            and _numbers(rows[2], 5):
        return ".gen"
    if all(len(r) in (4, 5) and re.match(r"^-?\d+$", r[0]) and _numbers(r, 4) and "." in r[1] for r in rows[2:6]) \
            and len(rows[6]) == 5 and _count(rows[6]) and _numbers(rows[6], 5):
        return ".cube"
    return _poscar(rows)


def kind_of(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return kind_of_head(f.read(HEAD_BYTES))
    except OSError:
        return ""
