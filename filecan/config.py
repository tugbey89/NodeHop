import os
import json
from pathlib import Path
from typing import Dict, List, Optional, Any

CONFIG_DIR = Path.home() / ".config" / "filecan"
CONFIG_FILE = CONFIG_DIR / "config.json"
SITES_FILE = CONFIG_DIR / "sites.json"

DEFAULT_SITES = [
    {
        "id": "truba_sample",
        "name": "TRUBA / TRUNA (Doğrudan)",
        "host": "172.16.0.1",
        "port": 22,
        "username": "kullanici_adi",
        "auth_type": "key",
        "key_path": str(Path.home() / ".ssh" / "id_ed25519"),
        "remote_dir": "/truba/home/",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "jump_host": "",
        "jump_port": 22,
        "jump_user": "",
        "jump_auth_type": "password",
        "jump_key_path": "",
        "notes": "TÜBİTAK ULAKBİM TRUBA kümesi doğrudan bağlantı şablonu"
    },
    {
        "id": "uhem_sample",
        "name": "UHeM (Doğrudan)",
        "host": "login.uhem.itu.edu.tr",
        "port": 22,
        "username": "kullanici_adi",
        "auth_type": "key",
        "key_path": str(Path.home() / ".ssh" / "id_ed25519"),
        "remote_dir": "/home/",
        "local_dir": str(Path.home()),
        "use_jump": False,
        "jump_host": "",
        "jump_port": 22,
        "jump_user": "",
        "jump_auth_type": "password",
        "jump_key_path": "",
        "notes": "UHeM İTÜ kümesi doğrudan bağlantı şablonu"
    },
    {
        "id": "school_jump_sample",
        "name": "Okul Cluster (Okul PC Üzerinden - Jump Host)",
        "host": "10.0.0.100",  # Okul içi cluster IP'si
        "port": 22,
        "username": "cluster_user",
        "auth_type": "password",
        "remote_dir": "/home/",
        "local_dir": str(Path.home()),
        "use_jump": True,
        "jump_host": "192.168.1.50",  # veya Tailscale IP'si (ör. 100.x.x.x)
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

class ConfigManager:
    """Manages application settings, site bookmarks, and recent connections."""
    def __init__(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self.settings = self._load_settings()
        self.sites = self._load_sites()

    def _load_settings(self) -> Dict[str, Any]:
        default_settings = {
            "theme": "dark",
            "show_hidden_files": False,
            "max_concurrent_transfers": 2,
            "buffer_size": 65536,  # 64 KB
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
        if SITES_FILE.exists():
            try:
                with open(SITES_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        # Write default sites if not present
        self.save_sites(DEFAULT_SITES)
        return list(DEFAULT_SITES)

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
