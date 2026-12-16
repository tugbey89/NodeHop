import os
import sys
import json
import time
import base64
import hashlib
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Any, Set

from nodehop.vault import vault

# NODEHOP_CONFIG_DIR lets tests use a throw-away folder instead of the real settings and sites
DEFAULT_CONFIG_DIR = Path.home() / ".config" / "nodehop"
# The app used to be called "filecan" and kept its settings there
LEGACY_CONFIG_DIR = Path.home() / ".config" / "filecan"


def _migrate_legacy_config_dir() -> None:
    """Move ~/.config/filecan to ~/.config/nodehop once, so saved sites and settings carry over."""
    if DEFAULT_CONFIG_DIR.exists() or not LEGACY_CONFIG_DIR.is_dir():
        return
    try:
        DEFAULT_CONFIG_DIR.parent.mkdir(parents=True, exist_ok=True)
        os.replace(LEGACY_CONFIG_DIR, DEFAULT_CONFIG_DIR)
    except OSError:
        pass


if not os.environ.get("NODEHOP_CONFIG_DIR"):
    _migrate_legacy_config_dir()


def config_dir() -> Path:
    """The settings folder, read fresh each call so tests can point NODEHOP_CONFIG_DIR elsewhere."""
    env = os.environ.get("NODEHOP_CONFIG_DIR")
    if env:
        return Path(env)
    # fall back to the old folder only if the one-time move above failed
    if not DEFAULT_CONFIG_DIR.exists() and LEGACY_CONFIG_DIR.is_dir():
        return LEGACY_CONFIG_DIR
    return DEFAULT_CONFIG_DIR


CONFIG_DIR = config_dir()
CONFIG_FILE = CONFIG_DIR / "config.json"
SITES_FILE = CONFIG_DIR / "sites.json"
BACKUP_DIR = CONFIG_DIR / "backups"
MAX_BACKUPS = 30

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
        "notes": "ProxyJump through a lab PC (e.g. its VPN address) into an internal cluster"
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

IMPORT_NOTE = "Imported from another SFTP client"
AUTO_IMPORT_ID_PREFIX = "fz_"  # ids of sites merged in from another SFTP client's site list
DISMISSED_IMPORTS_KEY = "dismissed_imported_sites"  # such sites the user deleted
# Written by older builds into the names and notes of imported sites
_OLD_IMPORT_SUFFIX = " (FileZilla)"
_OLD_IMPORT_NOTE = "Imported via FileZilla sitemanager.xml"


def _neutral_import_labels(site: Dict[str, Any]) -> None:
    """Drops the program name older builds put into imported sites (both are display only)."""
    name, notes = site.get("name"), site.get("notes")
    if isinstance(name, str) and name.endswith(_OLD_IMPORT_SUFFIX):
        site["name"] = name[:-len(_OLD_IMPORT_SUFFIX)] or name
    if isinstance(notes, str) and notes.startswith(_OLD_IMPORT_NOTE):
        site["notes"] = IMPORT_NOTE + notes[len(_OLD_IMPORT_NOTE):]


def parse_filezilla_sites() -> List[Dict[str, Any]]:
    """Imports saved sites from FileZilla's sitemanager.xml if available."""
    candidates: List[Path] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "FileZilla" / "sitemanager.xml")
    candidates.append(Path.home() / ".config" / "filezilla" / "sitemanager.xml")
    fz_file = next((p for p in candidates if p.exists()), None)
    if fz_file is None:
        return []

    imported_sites = []
    try:
        tree = ET.parse(fz_file)
        root = tree.getroot()
        for idx, s in enumerate(root.iter("Server")):
            name = s.findtext("Name", f"Imported Site {idx+1}")
            host = s.findtext("Host", "")
            raw_port = (s.findtext("Port", "22") or "22").strip()
            try:
                port = int(raw_port)
                if not (1 <= port <= 65535):
                    port = 22
            except ValueError:
                port = 22
            user = s.findtext("User", "")
            pass_elem = s.find("Pass")
            password = ""
            if pass_elem is not None and pass_elem.text:
                enc = pass_elem.attrib.get("encoding", "")
                if enc == "base64":
                    try:
                        password = base64.b64decode(pass_elem.text).decode("utf-8")
                    except Exception:
                        password = pass_elem.text
                elif enc == "crypt":
                    # FileZilla master-key encrypted passwords cannot be used directly
                    password = ""
                else:
                    password = pass_elem.text

            # FileZilla logon types: 1 Normal, 2 Ask for password, 3 Interactive, 5 Key file
            logon_type = (s.findtext("Logontype", "") or "").strip()
            key_path = (s.findtext("Keyfile", "") or "").strip()
            auth_type = {"2": "ask_password", "3": "interactive"}.get(logon_type, "password")
            if logon_type == "5" and key_path:
                auth_type = "key"
            else:
                key_path = ""
            if auth_type == "ask_password":
                password = ""  # FileZilla does not store it either

            # Stable id (built-in hash() is randomized per process)
            site_id = AUTO_IMPORT_ID_PREFIX + hashlib.sha1(f"{name}|{host}|{port}|{user}".encode("utf-8")).hexdigest()[:10]
            imported_sites.append({
                "id": site_id,
                "name": name,
                "host": host,
                "port": port,
                "username": user,
                "auth_type": auth_type,
                "password": password,
                "key_path": key_path,
                "remote_dir": "",  # empty = start in the user's home directory
                "local_dir": str(Path.home()),
                "use_jump": False,
                "notes": f"{IMPORT_NOTE} ({name})"
            })
    except Exception as e:
        print(f"Error parsing FileZilla sites: {e}")

    return imported_sites

def parse_ssh_config_sites(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """One site per concrete Host alias of ~/.ssh/config. The site keeps the alias as its host
    and has "use_ssh_config" on, so HostName, Port, IdentityFile, ProxyJump ... are read from
    the file at every connect (later edits of the file are followed)."""
    import getpass
    from nodehop.sftp_engine import load_ssh_config, ssh_config_hosts, _ssh_lookup
    cfg = load_ssh_config(path)
    sites = []
    try:
        local_user = getpass.getuser()
    except Exception:
        local_user = ""
    for alias in ssh_config_hosts(cfg):
        found = _ssh_lookup(cfg, alias)  # without a slow DNS question per alias
        sites.append({
            "id": "sshcfg_" + hashlib.sha1(alias.encode("utf-8")).hexdigest()[:10],
            "name": alias,
            "folder": "SSH config",
            "host": alias,
            "port": 22,  # the file's Port is applied at connect
            "username": found.get("user") or local_user,
            "auth_type": "key",  # IdentityFile, else the SSH agent and ~/.ssh/id_*
            "password": "",
            "key_path": "",
            "remote_dir": "",
            "local_dir": "",
            "use_jump": False,
            "use_ssh_config": True,
            "notes": f"Imported from ~/.ssh/config (Host {alias})",
        })
    return sites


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
            os.chmod(tmp, 0o600)  # sites.json may contain credentials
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


def _snapshot_key(sites: Any, groups: Any) -> str:
    return hashlib.sha256(json.dumps([sites, groups], sort_keys=True).encode("utf-8")).hexdigest()


def list_backups() -> List[Dict[str, Any]]:
    """Saved snapshots of sites + groups, newest first."""
    out = []
    if not BACKUP_DIR.is_dir():
        return out
    for p in sorted(BACKUP_DIR.glob("sites-*.json"), reverse=True):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            sites = data.get("sites")
            if not isinstance(sites, list):
                continue
            out.append({"path": str(p), "saved_at": data.get("saved_at", p.stem[6:]),
                        "sites": sites, "site_groups": data.get("site_groups") or []})
        except Exception:
            continue
    return out


def _newest_backup() -> Optional[Dict[str, Any]]:
    """The newest readable backup (reads one file, not all of them)."""
    if not BACKUP_DIR.is_dir():
        return None
    for p in sorted(BACKUP_DIR.glob("sites-*.json"), reverse=True):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("sites"), list):
                return {"sites": data["sites"], "site_groups": data.get("site_groups") or []}
        except Exception:
            continue
    return None


# ------------------------------------------------------------- export / import
EXPORT_FORMAT = "nodehop-sites"
EXPORT_VERSION = 1
SECRET_FIELDS = ("password", "jump_password")  # passwords, or key passphrases for key sites
# In sites.json and its backups a secret kept in the OS vault is only "<field>_ref". Sites in
# memory (and exports) never carry these keys.
REF_FIELDS = tuple((f, f + "_ref") for f in SECRET_FIELDS)


def _refs_in(sites: Any) -> Set[str]:
    if not isinstance(sites, list):
        return set()
    return {s[r] for s in sites if isinstance(s, dict) for _, r in REF_FIELDS if isinstance(s.get(r), str)}


def _has_plain_secret(sites: List[Any]) -> bool:
    return any(isinstance(s, dict) and s.get(f) for s in sites for f in SECRET_FIELDS)


def _read_json(path: Path) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# path -> ((mtime_ns, size, inode), refs): every save asks which references sites.json and the backups
# use; parse a file again only when it changed (another NodeHop may write them too)
_refs_cache: Dict[str, Any] = {}


def _file_refs(path: Path, in_backup: bool) -> Set[str]:
    try:
        st = os.stat(path)
    except OSError:
        _refs_cache.pop(str(path), None)
        return set()
    stamp = (st.st_mtime_ns, st.st_size, st.st_ino)  # every save is a new file (atomic replace)
    hit = _refs_cache.get(str(path))
    if hit is not None and hit[0] == stamp:
        return hit[1]
    data = _read_json(path)
    if in_backup:
        refs = _refs_in(data.get("sites")) if isinstance(data, dict) else set()
    else:
        refs = _refs_in(data)
    _refs_cache[str(path)] = (stamp, refs)
    return refs


def _backup_refs() -> Set[str]:
    refs: Set[str] = set()
    for p in BACKUP_DIR.glob("sites-*.json"):
        refs |= _file_refs(p, True)
    return refs


def _refs_on_disk() -> Set[str]:
    return _file_refs(SITES_FILE, False) | _backup_refs()


def _secret_owner(site: Dict[str, Any]) -> str:
    return str(site.get("id") or _site_match_key(site))


def export_sites(path: str, sites: List[Dict[str, Any]], groups: List[str],
                 include_secrets: bool = False) -> int:
    """Writes sites + groups to a file another NodeHop can import. Passwords and key
    passphrases are left out unless asked for. Returns the number of sites written."""
    out = []
    for s in sites:
        if not isinstance(s, dict):
            continue
        s = dict(s)
        if not include_secrets:
            for k in SECRET_FIELDS:
                s.pop(k, None)
        out.append(s)
    data = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "includes_passwords": bool(include_secrets),
        "site_groups": [g for g in groups if isinstance(g, str) and g],
        "sites": out,
    }
    # 0600 either way: even without passwords it lists hosts and usernames
    _atomic_write_json(Path(path), data, private=True)
    return len(out)


def read_sites_file(path: str) -> Dict[str, Any]:
    """Reads a NodeHop export. Also accepts a sites.json (a bare list) or an automatic
    backup, so those can be brought over too. Returns {"sites": [...], "site_groups": [...]}."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        sites, groups = data, []
    elif isinstance(data, dict) and isinstance(data.get("sites"), list):
        if data.get("format") not in (None, EXPORT_FORMAT):
            raise ValueError("This is not a NodeHop sites file.")
        sites, groups = data["sites"], data.get("site_groups") or []
    else:
        raise ValueError("This is not a NodeHop sites file.")
    sites = [s for s in sites if isinstance(s, dict) and (s.get("host") or s.get("name"))]
    # References are followed only for this computer's own sites.json and backups: a file from
    # elsewhere must not be able to attach one of our passwords to a server of its choice
    own = CONFIG_DIR.resolve() in Path(path).resolve().parents
    for s in sites:
        if not isinstance(s.get("folder", ""), str):
            s["folder"] = ""
        for f, r in REF_FIELDS:
            ref = s.pop(r, None)
            if own and isinstance(ref, str) and not s.get(f):
                s[f] = vault.get(ref) or ""
    groups = [g for g in groups if isinstance(g, str) and g.strip()]
    return {"sites": sites, "site_groups": groups}


def _site_match_key(s: Dict[str, Any]):
    try:
        port = int(s.get("port") or 22)
    except (TypeError, ValueError):
        port = 22
    return ((s.get("host") or "").strip().lower(), port, (s.get("username") or "").strip())


class ConfigManager:
    """Manages application settings, site bookmarks, and recent connections."""
    _shared: Optional["ConfigManager"] = None

    def __init__(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self._last_backup_key: Optional[str] = None
        self._ref_of: Dict[str, str] = {}  # secret -> its vault reference
        self._new_refs: Set[str] = set()  # stored by this object just now
        self._unread_refs: Dict[Any, str] = {}  # (site, field) -> reference the vault did not answer
        self.settings = self._load_settings()
        self.protect_backups()  # first, so that saving the sites finds an equal newest backup
        self.sites = self._load_sites()
        ConfigManager._shared = self  # the newest instance is the one the window works with

    @classmethod
    def shared(cls) -> "ConfigManager":
        """The settings the running window uses. Everything that changes settings must go
        through this one object: a second ConfigManager keeps its own copy, and whichever
        saves last silently drops the other's changes (bookmarks used to vanish that way)."""
        if cls._shared is None:
            cls()
        return cls._shared

    def _load_settings(self) -> Dict[str, Any]:
        default_settings = {
            "theme": "light",  # Default theme set to light
            "accent": "daily",  # "daily" or one of nodehop.ui.theme.ACCENTS
            "show_hidden_files": False,
            "max_concurrent_transfers": 4,  # mid-size files; small ones always run 10 at once
            "direct_server_copy": True,  # relay copies: servers send to each other (agent forwarding)
            "buffer_size": 65536,
            "keepalive_interval": 30,
            "last_local_dir": str(Path.home()),
            "recent_sites": [],
            "site_groups": [],
            "onboarding_tutorial_seen": False,
        }
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    # The first builds defaulted to 2 parallel transfers and saved it; there is
                    # no control for it, so lift that stale value to today's default once
                    if "transfer_limits_version" not in data and data.get("max_concurrent_transfers") == 2:
                        data["max_concurrent_transfers"] = default_settings["max_concurrent_transfers"]
                    default_settings.update(data)
            except Exception:
                _backup_corrupt(CONFIG_FILE)
        default_settings["transfer_limits_version"] = 2
        return default_settings

    def save_settings(self):
        try:
            _atomic_write_json(CONFIG_FILE, self.settings)
        except Exception as e:
            print(f"Error saving settings: {e}")
        if hasattr(self, "sites"):
            self.backup_sites()  # groups live in the settings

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
                    _neutral_import_labels(s)
                self._decode_secrets(loaded)
            except Exception:
                # Never silently overwrite the user's saved sites: keep a backup copy
                _backup_corrupt(SITES_FILE)
                loaded = []

        # Sites saved in another SFTP client are merged in at every start. Only what is still
        # missing is filled in: a site the user deleted here does not come back (its id is
        # remembered), a site whose address was edited here is not added a second time, and a
        # password changed here is not replaced by the other client's (the explicit import in
        # the site manager still refreshes passwords).
        dismissed = set(self.settings.get(DISMISSED_IMPORTS_KEY) or [])
        for fz_s in parse_filezilla_sites():
            match = next((s for s in loaded if s.get("id") == fz_s.get("id")), None) or next(
                (s for s in loaded
                 if s.get("host") == fz_s.get("host") and s.get("username") == fz_s.get("username")), None)
            if match is not None:
                # Fill an empty password of a password site only: a site the user switched
                # to key authentication must not be switched back on every start.
                if (fz_s.get("password") and not match.get("password")
                        and match.get("auth_type", "password") == "password"):
                    match["password"] = fz_s["password"]
            elif fz_s.get("id") not in dismissed:
                loaded.append(fz_s)

        if not loaded:
            loaded = [dict(s) for s in DEFAULT_SITES]

        self.save_sites(loaded)
        return loaded

    def save_sites(self, sites: List[Dict[str, Any]]):
        self.sites = sites
        try:
            encoded = self._encode_secrets(sites)
            self._ensure_stored(encoded)
            before = set(_file_refs(SITES_FILE, False))
            _atomic_write_json(SITES_FILE, encoded, private=True)
        except Exception as e:
            print(f"Error saving sites: {e}")
            before = set()
        self.backup_sites()
        self._new_refs.clear()
        self._forget_unused(before)

    # ------------------------------------------------------------- passwords
    def _decode_secrets(self, sites: List[Dict[str, Any]]):
        """Replaces the vault references of sites read from disk with the secrets."""
        for s in sites:
            for f, r in REF_FIELDS:
                ref = s.pop(r, None)
                if not isinstance(ref, str) or s.get(f):
                    continue
                value = vault.get(ref)
                s[f] = value or ""
                if value:
                    self._ref_of.setdefault(value, ref)
                else:
                    self._unread_refs[(_secret_owner(s), f)] = ref

    def _encode_secrets(self, sites: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Copies of ``sites`` for the disk, with secrets moved to the vault. A secret the vault
        does not take stays in the file, unless the user chose not to save those."""
        out = []
        for site in sites:
            s = dict(site)
            for f, r in REF_FIELDS:
                s.pop(r, None)
                value = s.get(f)
                if not value or not isinstance(value, str):
                    # A vault that is locked now must not cost the user the saved password
                    unread = self._unread_refs.get((_secret_owner(s), f))
                    if unread:
                        s[r] = unread
                    continue
                ref = self._ref_of.get(value)
                if ref is None and vault.available():
                    ref = uuid.uuid4().hex
                    if vault.put(ref, value):
                        self._ref_of[value] = ref
                        self._new_refs.add(ref)
                    else:
                        ref = None
                if ref:
                    s[f] = ""
                    s[r] = ref
                elif self.settings.get("plaintext_passwords") == "never":
                    s[f] = ""
                    auth = "auth_type" if f == "password" else "jump_auth_type"
                    if s.get(auth, "password") == "password":
                        s[auth] = "ask_password"
            out.append(s)
        return out

    def _ensure_stored(self, encoded: List[Dict[str, Any]]):
        """Another NodeHop window may have removed a secret this one still uses: store it again."""
        wanted = _refs_in(encoded) - self._new_refs
        missing = wanted - _refs_on_disk() if wanted else set()
        for value, ref in self._ref_of.items():
            if ref in missing:
                vault.put(ref, value)

    def _forget_unused(self, refs: Set[str]):
        """Deletes the vault entries of ``refs`` that neither sites.json nor a backup uses."""
        if not refs:
            return
        for ref in refs - _refs_on_disk():
            vault.delete(ref)
            self._ref_of = {v: r for v, r in self._ref_of.items() if r != ref}

    def protect_backups(self):
        """Moves the passwords older builds wrote into the backups to the vault."""
        if not vault.available() and self.settings.get("plaintext_passwords") != "never":
            return
        for p in BACKUP_DIR.glob("sites-*.json"):
            data = _read_json(p)
            if not isinstance(data, dict) or not isinstance(data.get("sites"), list):
                continue
            if not _has_plain_secret(data["sites"]):
                continue
            try:
                sites = []
                for s in data["sites"]:
                    if not isinstance(s, dict):
                        continue
                    refs = {r: s[r] for f, r in REF_FIELDS if s.get(r) and not s.get(f)}
                    sites.append({**self._encode_secrets([s])[0], **refs})
                data["sites"] = sites
                _atomic_write_json(p, data, private=True)
            except Exception as e:
                print(f"Error protecting {p}: {e}")

    def password_storage_problem(self) -> str:
        """Why passwords are not (all) in the OS vault; "" when there is nothing to tell."""
        vault.available()
        if vault.problem and self._unread_refs:
            return "unread"
        if self.settings.get("plaintext_passwords") in ("allow", "never"):
            return ""
        on_disk = _read_json(SITES_FILE)
        return "plain" if isinstance(on_disk, list) and _has_plain_secret(on_disk) else ""

    def set_plaintext_passwords(self, choice: str):
        """"allow": keep them in the file while there is no vault; "never": do not save them."""
        self.settings["plaintext_passwords"] = choice
        self.save_settings()
        self.save_sites(self.sites)
        self.protect_backups()

    def retry_vault(self) -> bool:
        """Tries the vault again (e.g. after unlocking it) and reads what it did not answer."""
        if not vault.retry():
            return False
        for s in self.sites:
            for f, _ in REF_FIELDS:
                ref = self._unread_refs.get((_secret_owner(s), f))
                if not ref or s.get(f):
                    continue
                value = vault.get(ref)
                if vault.problem:
                    return False
                if value:
                    s[f] = value
                    self._ref_of.setdefault(value, ref)
                    del self._unread_refs[(_secret_owner(s), f)]
        self.save_sites(self.sites)
        self.protect_backups()
        return not vault.problem

    # ------------------------------------------------------------- backups
    def backup_sites(self) -> Optional[str]:
        """Keeps a timestamped copy of the sites and groups in ``backups/`` whenever they
        changed since the last copy (the newest MAX_BACKUPS are kept). Returns its path."""
        try:
            sites = self._encode_secrets(self.sites)
            groups = self.settings.get("site_groups") or []
            key = _snapshot_key(sites, groups)
            if key == self._last_backup_key:
                return None  # nothing changed since the last check (most settings saves)
            newest = _newest_backup()
            if newest and _snapshot_key(newest["sites"], newest["site_groups"]) == key:
                self._last_backup_key = key
                return None  # nothing changed
            self._ensure_stored(sites)
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(BACKUP_DIR, 0o700)  # the copies may contain passwords
            except OSError:
                pass
            now = time.time()
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"
            path = BACKUP_DIR / f"sites-{stamp}.json"
            n = 1
            while path.exists():  # two saves within the same millisecond
                path = BACKUP_DIR / f"sites-{stamp}-{n}.json"
                n += 1
            _atomic_write_json(path, {"saved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                                      "sites": sites, "site_groups": groups}, private=True)
            dropped: Set[str] = set()
            for old in sorted(BACKUP_DIR.glob("sites-*.json"), reverse=True)[MAX_BACKUPS:]:
                data = _read_json(old)
                try:
                    old.unlink()
                except OSError:
                    continue
                if isinstance(data, dict):
                    dropped |= _refs_in(data.get("sites"))
            self._forget_unused(dropped)
            self._last_backup_key = key
            return str(path)
        except Exception as e:
            print(f"Error backing up sites: {e}")
            return None

    def restore_backup(self, path: str):
        """Replaces the sites and groups with a backup (the current state stays backed up)."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        sites = data.get("sites")
        if not isinstance(sites, list):
            raise ValueError("Not a NodeHop sites backup.")
        self.backup_sites()  # make sure the state being replaced can be restored too
        self.settings["site_groups"] = list(data.get("site_groups") or [])
        try:
            _atomic_write_json(CONFIG_FILE, self.settings)
        except Exception as e:
            print(f"Error saving settings: {e}")
        sites = [s for s in sites if isinstance(s, dict)]
        self._decode_secrets(sites)
        self.save_sites(sites)

    def import_sites(self, sites: List[Dict[str, Any]], groups: List[str]) -> Dict[str, int]:
        """Merges imported sites into the saved ones. A site with the same id, or else the
        same host, port and username, is updated; others are added. What belongs to this
        machine is kept: saved passwords the file leaves out, the local start folder and
        the open-at-startup choice. Returns counts of added / updated / unchanged sites."""
        self.backup_sites()  # the state before the import can be restored
        current = self.sites
        by_id = {s.get("id"): s for s in current if s.get("id")}
        by_key = {}
        for s in current:
            by_key.setdefault(_site_match_key(s), s)
        counts = {"added": 0, "updated": 0, "unchanged": 0}
        for imp in sites:
            imp = dict(imp)
            existing = by_id.get(imp.get("id")) if imp.get("id") else None
            if existing is None:
                existing = by_key.get(_site_match_key(imp))
            if existing is not None:
                merged = dict(existing)
                merged.update(imp)
                merged["id"] = existing.get("id") or imp.get("id")
                for k in SECRET_FIELDS:
                    if not imp.get(k) and existing.get(k):
                        merged[k] = existing[k]
                for k in ("local_dir", "open_at_startup"):
                    if k in existing:
                        merged[k] = existing[k]
                    else:
                        merged.pop(k, None)
                if merged == existing:
                    counts["unchanged"] += 1
                    continue
                current[current.index(existing)] = merged
                if merged.get("id"):
                    by_id[merged["id"]] = merged
                by_key[_site_match_key(merged)] = merged
                counts["updated"] += 1
            else:
                if not imp.get("id") or imp["id"] in by_id:
                    imp["id"] = str(uuid.uuid4())
                imp["open_at_startup"] = False  # opening sessions at startup is this machine's choice
                local = imp.get("local_dir") or ""
                if local and not os.path.isdir(local):
                    imp["local_dir"] = ""  # a folder from the other machine
                current.append(imp)
                by_id[imp["id"]] = imp
                by_key.setdefault(_site_match_key(imp), imp)
                counts["added"] += 1

        known = self.settings.get("site_groups")
        known = list(known) if isinstance(known, list) else []
        wanted = list(groups) + [(s.get("folder") or "").strip() for s in sites]
        for g in wanted:
            if g and g not in known:
                known.append(g)
        self.settings["site_groups"] = known
        try:
            _atomic_write_json(CONFIG_FILE, self.settings)
        except Exception as e:
            print(f"Error saving settings: {e}")
        self.save_sites(current)
        return counts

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
        if isinstance(site_id, str) and site_id.startswith(AUTO_IMPORT_ID_PREFIX):
            self.dismiss_imported([site_id])
        self.save_sites(self.sites)

    def dismiss_imported(self, site_ids: List[str]):
        """Deleted sites that were merged in from another SFTP client: not added again at start."""
        dismissed = list(self.settings.get(DISMISSED_IMPORTS_KEY) or [])
        new = [i for i in site_ids if i not in dismissed]
        if new:
            self.settings[DISMISSED_IMPORTS_KEY] = dismissed + new
            self.save_settings()

    def undismiss_imported(self, site_ids: List[str]):
        """The user imported these sites on purpose: merge them in at start again."""
        dismissed = list(self.settings.get(DISMISSED_IMPORTS_KEY) or [])
        keep = [i for i in dismissed if i not in set(site_ids)]
        if len(keep) != len(dismissed):
            self.settings[DISMISSED_IMPORTS_KEY] = keep
            self.save_settings()

    def add_recent(self, site_name: str, host: str):
        recent = self.settings.get("recent_sites", [])
        entry = {"name": site_name, "host": host}
        if entry in recent:
            recent.remove(entry)
        recent.insert(0, entry)
        self.settings["recent_sites"] = recent[:10]
        self.save_settings()

    # Local bookmarks are one list; remote ones are kept per server ("user@host[:port]"), since a
    # path on one server rarely exists on another. Remote bookmarks saved before that (one list
    # for all servers) stay in "remote_bookmarks" and are shown on every server until they are
    # bookmarked again on one of them (that moves them there) or removed.
    def _bookmark_store(self, kind: str, site: str = ""):
        if kind == "remote" and site:
            by_site = self.settings.get("remote_bookmarks_by_site")
            if not isinstance(by_site, dict):
                by_site = self.settings["remote_bookmarks_by_site"] = {}
            return by_site, site
        return self.settings, f"{kind}_bookmarks"

    def get_bookmarks(self, kind: str = "local", site: str = "") -> List[Dict[str, str]]:
        store, key = self._bookmark_store(kind, site)
        bookmarks = store.get(key, [])
        if not isinstance(bookmarks, list):
            bookmarks = []
        return bookmarks

    def get_shared_remote_bookmarks(self, site: str) -> List[Dict[str, str]]:
        """Remote bookmarks from before they were kept per server (shown on every server)."""
        return self.get_bookmarks("remote") if site else []

    def _drop_bookmark(self, kind: str, site: str, path: str):
        store, key = self._bookmark_store(kind, site)
        store[key] = [b for b in self.get_bookmarks(kind, site) if b.get("path") != path]

    def add_bookmark(self, kind: str, path: str, name: str = "", site: str = ""):
        store, key = self._bookmark_store(kind, site)
        bookmarks = self.get_bookmarks(kind, site)
        label = name.strip() or os.path.basename(path.rstrip(os.sep + "/")) or path
        for b in bookmarks:
            if b.get("path") == path:
                b["name"] = label
                break
        else:
            bookmarks.append({"name": label, "path": path})
        store[key] = bookmarks
        if kind == "remote" and site:
            self._drop_bookmark("remote", "", path)  # now kept for this server only
        self.save_settings()

    def remove_bookmark(self, kind: str, path: str, site: str = ""):
        self._drop_bookmark(kind, site, path)
        if kind == "remote" and site:
            self._drop_bookmark("remote", "", path)
        self.save_settings()

    def clear_bookmarks(self, kind: str, site: str = ""):
        store, key = self._bookmark_store(kind, site)
        store[key] = []
        if kind == "remote" and site:
            self.settings["remote_bookmarks"] = []
        self.save_settings()

