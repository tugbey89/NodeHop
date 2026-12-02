import os
# Never touch the user's real ~/.config/nodehop or password vault
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nodehop.config as C
from nodehop import vault as V

real_os_backends = V._os_backends


class FakeBackend:
    """Stands in for the OS vault."""
    def __init__(self):
        self.items = {}
        self.locked = False
        self.calls = 0

    def _check(self):
        self.calls += 1
        if self.locked:
            raise RuntimeError("locked")

    def get_password(self, service, user):
        self._check()
        return self.items.get(service)

    def set_password(self, service, user, value):
        self._check()
        self.items[service] = value

    def delete_password(self, service, user):
        self._check()
        del self.items[service]


SITES = [
    {"id": "a", "name": "A", "host": "a.example", "username": "u", "auth_type": "password",
     "password": "pw-a", "jump_password": "pw-jump"},
    {"id": "k", "name": "K", "host": "k.example", "username": "u", "auth_type": "key", "password": "passphrase"},
    {"id": "n", "name": "N", "host": "n.example", "username": "u", "auth_type": "agent", "password": ""},
]
SECRETS = ("pw-a", "pw-jump", "passphrase")


class TestPasswordVault(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name) / "cfg"
        self.dir.mkdir()
        self.backend = FakeBackend()
        self.backends = [self.backend]
        for p in (patch.object(C, "CONFIG_DIR", self.dir), patch.object(C, "CONFIG_FILE", self.dir / "config.json"),
                  patch.object(C, "SITES_FILE", self.dir / "sites.json"),
                  patch.object(C, "BACKUP_DIR", self.dir / "backups"),
                  patch.object(C, "parse_filezilla_sites", return_value=[]),
                  patch.object(V, "_os_backends", side_effect=lambda: list(self.backends))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(V.vault.retry)
        V.vault.retry()

    def write_sites(self, sites=SITES):
        (self.dir / "sites.json").write_text(json.dumps(sites))

    def disk(self):
        return "".join(p.read_text() for p in self.dir.rglob("*.json"))

    def restart(self):
        V.vault.retry()
        return C.ConfigManager()

    def test_migration_moves_everything_and_survives_restart(self):
        self.write_sites()
        (self.dir / "backups").mkdir()
        (self.dir / "backups" / "sites-20200101-000000-000.json").write_text(
            json.dumps({"saved_at": "x", "sites": [dict(SITES[0], password="older-pw")], "site_groups": []}))
        cfg = C.ConfigManager()
        self.assertEqual(cfg.sites, SITES)
        for secret in SECRETS + ("older-pw",):
            self.assertNotIn(secret, self.disk())
        n = len(C.list_backups())
        cfg = self.restart()
        self.assertEqual([(s["password"], s.get("jump_password")) for s in cfg.sites],
                         [("pw-a", "pw-jump"), ("passphrase", None), ("", None)])
        self.assertEqual(len(C.list_backups()), n)  # nothing changed: no new backup
        # An old backup still brings its own password back
        cfg.restore_backup(str(self.dir / "backups" / "sites-20200101-000000-000.json"))
        self.assertEqual(cfg.sites[0]["password"], "older-pw")
        self.assertEqual(self.restart().sites[0]["password"], "older-pw")

    def test_deleted_site_comes_back_with_its_password(self):
        self.write_sites()
        cfg = C.ConfigManager()
        before = C.list_backups()[0]["path"]
        cfg.delete_site("a")
        cfg = self.restart()
        self.assertNotIn("a", [s["id"] for s in cfg.sites])
        cfg.restore_backup(before)
        self.assertEqual(cfg.get_site_by_id("a")["password"], "pw-a")

    def test_unused_secrets_leave_the_vault(self):
        self.write_sites()
        cfg = C.ConfigManager()
        for i in range(C.MAX_BACKUPS + 3):
            cfg.save_sites([{"id": "x", "name": f"s{i}", "host": "h", "password": "last"}])
        self.assertEqual(set(self.backend.items.values()), {"last"})

    def test_secret_removed_by_another_window_is_stored_again(self):
        self.write_sites()
        cfg = C.ConfigManager()
        for p in (self.dir / "backups").glob("*.json"):
            p.unlink()
        self.write_sites([])
        self.backend.items.clear()
        cfg.save_sites(cfg.sites)
        self.assertEqual(self.restart().sites[0]["password"], "pw-a")

    def test_locked_vault_loses_nothing(self):
        self.write_sites()
        C.ConfigManager()
        self.backend.locked = True
        self.backend.calls = 0
        cfg = self.restart()
        self.assertEqual(self.backend.calls, 1)  # one unlock question, not one per password
        self.assertEqual(cfg.sites[0]["password"], "")
        self.assertEqual(cfg.password_storage_problem(), "unread")
        cfg.upsert_site(dict(cfg.sites[0], name="renamed"))
        self.backend.locked = False
        self.assertTrue(cfg.retry_vault())
        self.assertEqual(cfg.sites[0]["password"], "pw-a")
        self.assertEqual(self.restart().sites[0]["password"], "pw-a")
        self.assertEqual(cfg.password_storage_problem(), "")

    def test_no_vault_keeps_passwords_until_the_user_chooses(self):
        self.backends = []
        V.vault.retry()
        self.write_sites()
        cfg = C.ConfigManager()
        self.assertIn("pw-a", self.disk())
        self.assertEqual(cfg.password_storage_problem(), "plain")
        cfg.set_plaintext_passwords("allow")
        self.assertEqual(cfg.password_storage_problem(), "")
        self.assertEqual(self.restart().sites[0]["password"], "pw-a")
        cfg.set_plaintext_passwords("never")
        for secret in SECRETS:
            self.assertNotIn(secret, self.disk())
        again = self.restart()
        self.assertEqual(again.sites[0]["auth_type"], "ask_password")
        self.assertEqual(again.sites[1]["auth_type"], "key")

    def test_refused_secret_stays_in_the_file(self):
        self.write_sites()
        with patch.object(self.backend, "set_password", side_effect=ValueError("too long")):
            cfg = C.ConfigManager()
        self.assertIn("pw-a", self.disk())
        self.assertEqual(cfg.sites[0]["password"], "pw-a")

    def test_export_and_import(self):
        self.write_sites()
        cfg = C.ConfigManager()
        out = Path(self.dir).parent / "out.json"
        C.export_sites(str(out), cfg.sites, [], include_secrets=True)
        self.assertEqual(C.read_sites_file(str(out))["sites"][0]["password"], "pw-a")
        C.export_sites(str(out), cfg.sites, [])
        self.assertNotIn("_ref", out.read_text())
        # Our own sites.json gives its passwords; a copy from elsewhere must not
        own = C.read_sites_file(str(self.dir / "sites.json"))["sites"]
        self.assertEqual(own[0]["password"], "pw-a")
        out.write_text((self.dir / "sites.json").read_text())
        foreign = C.read_sites_file(str(out))["sites"]
        self.assertFalse(foreign[0].get("password"))
        self.assertNotIn("password_ref", foreign[0])

    def test_plain_file_backends_are_not_used(self):
        from keyring.backends import fail, null
        for backend in (fail.Keyring(), null.Keyring()):
            with patch("keyring.get_keyring", return_value=backend):
                self.assertEqual(real_os_backends(), [])


if __name__ == "__main__":
    unittest.main()
