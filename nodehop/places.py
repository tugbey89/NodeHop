"""Where a file is, in the words NodeHop and other programs on this computer share:

    /home/me/run/POSCAR          on this computer
    Site name:/home/me/POSCAR    on a server, with --server user@host:port for programs that do not know the name
"""
import getpass
import os
import posixpath
from typing import Any, Dict, Optional, Tuple

from nodehop.sftp_engine import _parse_jump_spec, resolve_with_ssh_config

Machine = Tuple[str, str, int]


def machine(site: Optional[Dict[str, Any]]) -> Optional[Machine]:
    """(user, host, port) of a site, with what ~/.ssh/config says about it."""
    if not site or not str(site.get("host") or "").strip():
        return None
    cfg = resolve_with_ssh_config({k: site.get(k) for k in ("host", "port", "username")})[0]
    user = str(cfg.get("username") or "").strip()
    if not user:
        try:
            user = getpass.getuser()
        except Exception:  # noqa: BLE001 - no such user in the password database
            pass
    return user, str(cfg["host"]).strip().lower(), int(cfg.get("port") or 22)


def server_text(site: Optional[Dict[str, Any]]) -> str:
    m = machine(site)
    if m is None:
        return ""
    user, host, port = m
    return f"{user}@{f'[{host}]' if ':' in host else host}:{port}"


def parse_server(text: str) -> Optional[Machine]:
    user, host, port = _parse_jump_spec(text or "")
    return machine({"username": user, "host": host, "port": port or 22}) if host else None


def split_place(place: str, on_server: bool = False) -> Optional[Tuple[str, str]]:
    """(name of the server, "" = this computer; path), None when it is neither.
    ``on_server``: the machine is known to be one, so "B:/run" is not a Windows drive."""
    if not place or any(ord(c) < 32 for c in place):
        return None
    if os.path.isabs(place) and not (on_server and ":/" in place):
        return "", os.path.normpath(place)
    name, sep, rest = place.partition(":/")
    return (name, posixpath.normpath("/" + rest.lstrip("/"))) if sep and name else None


def is_site(site: Optional[Dict[str, Any]], name: str, server: Optional[Machine]) -> bool:
    """The machine when it is known, else the name (as structure_viewer.place_of writes it)."""
    if not site:
        return False
    if server is not None:
        return machine(site) == server
    return bool(name) and name_of(site) == name


def name_of(site: Dict[str, Any]) -> str:
    name = site.get("name") or "@".join(x for x in (site.get("username"), site.get("host")) if x) or "server"
    return str(name).replace("/", "-")
