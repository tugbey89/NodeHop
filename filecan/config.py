import os
import json
import base64
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Any

CONFIG_DIR = Path.home() / ".config" / "filecan"
CONFIG_FILE = CONFIG_DIR / "config.json"
SITES_FILE = CONFIG_DIR / "sites.json"

DEFAULT_SITES = [
    {
        "id": "uhem_your_username",
        "name": "UHeM (your_username)",
        "host": "10.0.0.40",
        "port": 22,
        "username": "your_username",
        "auth_type": "password",
        "remote_dir": "/ari/users/your_username",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "notes": "UHeM Hesaplama Kümesi Doğrudan Erişim"
    },
    {
        "id": "truba_your_username",
        "name": "TRUBA (your_username)",
        "host": "172.16.0.11",
        "port": 22,
        "username": "your_username",
        "auth_type": "password",
        "remote_dir": "/truba/home/",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "notes": "TRUBA Kümesi Doğrudan Erişim"
    },
    {
        "id": "school_jump_sample",
        "name": "Okul Cluster (Jump Host Örneği)",
        "host": "10.0.0.100",
        "port": 22,
        "username": "cluster_user",
        "auth_type": "password",
        "remote_dir": "/home/",
        "local_dir": str(Path.home()),
        "use_jump": True,
        "jump_host": "192.168.1.50",
        "jump_port": 22,
        "jump_user": "okul_pc_user",
        "jump_auth_type": "password",
        "jump_key_path": "",
        "notes": "Evden okul PC'sine, oradan da iç ağdaki cluster'a tek tıkla zıplama (ProxyJump)"
    },
    {
        "id": "localhost_test",
        "name": "Yerel Test (Localhost / Test Server)",
        "host": "127.0.0.1",
        "port": 2222,
        "username": "testuser",
        "auth_type": "password",
        "password": "testpassword",
        "remote_dir": "/",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "notes": "Filecan yerel test sunucusu bağlantısı"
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

            site_id = f"fz_{abs(hash(name + host + user)) % 1000000}"
            imported_sites.append({
                "id": site_id,
                "name": f"{name} (FileZilla)",
                "host": host,
                "port": port,
                "username": user,
                "auth_type": "password",
                "password": password,
                "key_path": "",
                "remote_dir": "/ari/users/" + user if "uhem" in name.lower() or "10.0.0" in host else "/",
                "local_dir": str(Path.home()),
                "use_jump": False,
                "notes": f"FileZilla sitemanager.xml üzerinden aktarıldı ({name})"
            })
    except Exception as e:
        print(f"Error parsing FileZilla sites: {e}")

    return imported_sites

class ConfigManager:
    """Manages application settings, site bookmarks, and recent connections."""
    def __init__(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self.settings = self._load_settings()
        self.sites = self._load_sites()

    def _load_settings(self) -> Dict[str, Any]:
        default_settings = {
            "theme": "light",  # Default theme set to light
            "show_hidden_files": False,
            "max_concurrent_transfers": 2,
            "buffer_size": 65536,
            "keepalive_interval": 30,
            "last_local_dir": str(Path.home()),
            "recent_sites": []
        }
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    default_settings.update(data)
            except Exception:
                pass
        return default_settings

    def save_settings(self):
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Error saving settings: {e}")

    def _load_sites(self) -> List[Dict[str, Any]]:
        # Check if sites.json already exists
        loaded = []
        if SITES_FILE.exists():
            try:
                with open(SITES_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
            except Exception:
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
            with open(SITES_FILE, "w", encoding="utf-8") as f:
                json.dump(sites, f, indent=2, ensure_ascii=False)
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
