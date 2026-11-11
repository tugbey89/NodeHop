import os
import json
import time
import base64
import hashlib
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Any

CONFIG_DIR = Path.home() / ".config" / "filecan"
CONFIG_FILE = CONFIG_DIR / "config.json"
SITES_FILE = CONFIG_DIR / "sites.json"

DEFAULT_SITES = [
    {
        "id": "example_direct",
        "name": "Example Cluster (Direct)",
        "host": "login.cluster.example.edu",
        "port": 22,
        "username": "your_username",
        "auth_type": "password",
        "remote_dir": "",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "notes": "Direct SSH/SFTP access (public host or via VPN)"
    },
    {
        "id": "example_jump",
        "name": "Example Cluster (Jump Host)",
        "host": "10.0.0.100",
        "port": 22,
        "username": "cluster_user",
        "auth_type": "password",
        "remote_dir": "",
        "local_dir": str(Path.home()),
        "use_jump": True,
        "jump_host": "100.64.0.10",
        "jump_port": 22,
        "jump_user": "lab_pc_user",
        "jump_auth_type": "password",
        "jump_key_path": "",
        "notes": "ProxyJump through a lab PC (e.g. its Tailscale address) into an internal cluster"
    },
    {
        "id": "localhost_test",
        "name": "Local Test (Localhost / Test Server)",
        "host": "127.0.0.1",
        "port": 2222,
        "username": "testuser",
        "auth_type": "password",
        "password": "testpassword",
        "remote_dir": "/",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "notes": "NodeHop local test server connection"
    }
]

def parse_filezilla_sites() -> List[Dict[str, Any]]:
    """Imports saved sites from ~/.config/filezilla/sitemanager.xml if available."""
    fz_file = Path.home() / ".config" / "filezilla" / "sitemanager.xml"
    if not fz_file.exists():
        return []

    imported_sites = []
    try:
        tree = ET.parse(fz_file)
        root = tree.getroot()
        for idx, s in enumerate(root.iter("Server")):
            name = s.findtext("Name", f"FileZilla Site {idx+1}")
            host = s.findtext("Host", "")
            port = int(s.findtext("Port", "22") or 22)
            user = s.findtext("User", "")
            pass_elem = s.find("Pass")
            password = ""
            if pass_elem is not None and pass_elem.text:
                if pass_elem.attrib.get("encoding") == "base64":
                    try:
                        password = base64.b64decode(pass_elem.text).decode("utf-8")
                    except Exception:
                        password = pass_elem.text
                else:
                    password = pass_elem.text

            # Stable id (built-in hash() is randomized per process)
            site_id = "fz_" + hashlib.sha1(f"{name}|{host}|{user}".encode("utf-8")).hexdigest()[:10]
            imported_sites.append({
                "id": site_id,
                "name": f"{name} (FileZilla)",
                "host": host,
                "port": port,
                "username": user,
                "auth_type": "password",
                "password": password,
                "key_path": "",
                "remote_dir": "",  # empty = start in the user's home directory
                "local_dir": str(Path.home()),
                "use_jump": False,
                "notes": f"Imported via FileZilla sitemanager.xml ({name})"
            })
    except Exception as e:
        print(f"Error parsing FileZilla sites: {e}")

    return imported_sites

def _atomic_write_json(path: Path, data: Any, private: bool = False):
    """Writes JSON atomically (temp file + rename) so a crash never leaves a truncated file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        if private:
            os.chmod(tmp, 0o600)  # sites.json contains credentials
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _backup_corrupt(path: Path):
    try:
        bak = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
        os.replace(path, bak)
        print(f"Warning: {path} was unreadable; moved to {bak}")
    except OSError:
        pass


class ConfigManager:
    """Manages application settings, site bookmarks, and recent connections."""
    def __init__(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self.settings = self._load_settings()
        self.sites = self._load_sites()

    def _load_settings(self) -> Dict[str, Any]:
        default_settings = {
            "theme": "light",  # Default theme set to light
            "accent": "red",  # one of filecan.ui.theme.ACCENTS
            "show_hidden_files": False,
            "max_concurrent_transfers": 4,
            "buffer_size": 65536,
            "keepalive_interval": 30,
            "last_local_dir": str(Path.home()),
            "recent_sites": [],
            "site_groups": []
        }
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    default_settings.update(data)
            except Exception:
                _backup_corrupt(CONFIG_FILE)
        return default_settings

    def save_settings(self):
        try:
            _atomic_write_json(CONFIG_FILE, self.settings)
        except Exception as e:
            print(f"Error saving settings: {e}")

    def _load_sites(self) -> List[Dict[str, Any]]:
        # Check if sites.json already exists
        loaded = []
        if SITES_FILE.exists():
            try:
                with open(SITES_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if not isinstance(loaded, list):
                    raise ValueError("sites.json must contain a list")
                loaded = [s for s in loaded if isinstance(s, dict)]
                for s in loaded:
                    # Older builds could save a bool here ("New site" passed Qt's
                    # clicked(bool) argument as the folder); treat it as root level.
                    if not isinstance(s.get("folder", ""), str):
                        s["folder"] = ""
            except Exception:
                # Never silently overwrite the user's saved sites: keep a backup copy
                _backup_corrupt(SITES_FILE)
                loaded = []

        # Auto-merge FileZilla sites and update passwords
        fz_sites = parse_filezilla_sites()
        for fz_s in fz_sites:
            found = False
            for s in loaded:
                if s.get("host") == fz_s.get("host") and s.get("username") == fz_s.get("username"):
                    if fz_s.get("password"):
                        s["password"] = fz_s["password"]
                        s["auth_type"] = "password"
                    found = True
                    break
            if not found:
                loaded.append(fz_s)

        if not loaded:
            loaded = list(DEFAULT_SITES)

        self.save_sites(loaded)
        return loaded

    def save_sites(self, sites: List[Dict[str, Any]]):
        self.sites = sites
        try:
            _atomic_write_json(SITES_FILE, sites, private=True)
        except Exception as e:
            print(f"Error saving sites: {e}")

    def get_site_by_id(self, site_id: str) -> Optional[Dict[str, Any]]:
        for site in self.sites:
            if site.get("id") == site_id:
                return site
        return None

    def upsert_site(self, site_data: Dict[str, Any]):
        found = False
        for idx, site in enumerate(self.sites):
            if site.get("id") == site_data.get("id"):
                self.sites[idx] = site_data
                found = True
                break
        if not found:
            self.sites.append(site_data)
        self.save_sites(self.sites)

    def delete_site(self, site_id: str):
        self.sites = [s for s in self.sites if s.get("id") != site_id]
        self.save_sites(self.sites)

    def add_recent(self, site_name: str, host: str):
        recent = self.settings.get("recent_sites", [])
        entry = {"name": site_name, "host": host}
        if entry in recent:
            recent.remove(entry)
        recent.insert(0, entry)
        self.settings["recent_sites"] = recent[:10]
        self.save_settings()

    def get_bookmarks(self, kind: str = "local") -> List[Dict[str, str]]:
        key = f"{kind}_bookmarks"
        bookmarks = self.settings.get(key, [])
        if not isinstance(bookmarks, list):
            bookmarks = []
        return bookmarks

    def add_bookmark(self, kind: str, path: str, name: str = ""):
        key = f"{kind}_bookmarks"
        bookmarks = self.get_bookmarks(kind)
        label = name.strip() or os.path.basename(path.rstrip("/")) or path
        # Check if already present
        for b in bookmarks:
            if b.get("path") == path:
                b["name"] = label
                self.settings[key] = bookmarks
                self.save_settings()
                return
        bookmarks.append({"name": label, "path": path})
        self.settings[key] = bookmarks
        self.save_settings()

    def remove_bookmark(self, kind: str, path: str):
        key = f"{kind}_bookmarks"
        bookmarks = self.get_bookmarks(kind)
        new_bookmarks = [b for b in bookmarks if b.get("path") != path]
        self.settings[key] = new_bookmarks
        self.save_settings()

