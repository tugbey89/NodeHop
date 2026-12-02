import os
# Never touch the user's real ~/.config/nodehop
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault

import shlex
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import paramiko

from nodehop import sftp_engine
from nodehop.sftp_engine import (SftpConnection, expand_proxy_command, resolve_with_ssh_config,
                                 ssh_config_hosts, _parse_jump_spec)
from tests.test_interactive_auth import _serve, _KEY_FILE

SSH_CONFIG = """
Host hpc
    HostName login.hpc.example.edu
    User alice
    Port 2200
    IdentityFile {key}
    ProxyJump gw

Host gw
    HostName gateway.example.edu
    User gwuser
    Port 2022

Host chain
    HostName inner.example.edu
    ProxyJump a,b@bastion:2222

Host viaproxy
    HostName target.example.edu
    ProxyCommand nc -X 5 -x socks:1080 %h %p

Host *.wild other?
    User nobody
"""


def _cfg():
    return paramiko.SSHConfig.from_text(SSH_CONFIG.format(key=_KEY_FILE))


class SshConfigTests(unittest.TestCase):
    def test_hosts_skip_wildcards(self):
        self.assertEqual(ssh_config_hosts(_cfg()), ["chain", "gw", "hpc", "viaproxy"])

    def test_resolve_alias_with_proxyjump(self):
        site = {"host": "hpc", "port": 22, "username": "", "auth_type": "key", "key_path": "",
                "use_ssh_config": True}
        cfg, used = resolve_with_ssh_config(site, _cfg())
        self.assertEqual(cfg["host"], "login.hpc.example.edu")
        self.assertEqual(cfg["username"], "alice")
        self.assertEqual(cfg["port"], 2200)
        self.assertEqual(cfg["key_path"], _KEY_FILE)
        self.assertTrue(cfg["use_jump"])
        self.assertEqual((cfg["jump_host"], cfg["jump_port"], cfg["jump_user"]),
                         ("gateway.example.edu", 2022, "gwuser"))
        self.assertEqual(cfg["jump_auth_type"], "key")
        self.assertEqual(used, ["HostName", "User", "Port", "IdentityFile", "ProxyJump"])

    def test_lookup_asks_dns_only_for_percent_l(self):
        # Asking DNS for this computer's name can take ~35 s (seen on macOS)
        with patch("socket.getfqdn", return_value="me.example") as fqdn, \
                patch("paramiko.config._addressfamily_host_lookup", return_value=None):
            resolve_with_ssh_config({"host": "hpc", "auth_type": "key"}, _cfg())
            self.assertFalse(fqdn.called)
            cfg = paramiko.SSHConfig.from_text("Host x\n    IdentityFile ~/.ssh/%l.key\n")
            key = sftp_engine._ssh_lookup(cfg, "x")["identityfile"][0]
            self.assertTrue(fqdn.called)
        self.assertTrue(key.endswith("me.example.key"), key)

    def test_site_values_win(self):
        site = {"host": "hpc", "port": 2300, "username": "bob", "auth_type": "password",
                "use_jump": True, "jump_host": "mine"}
        cfg, used = resolve_with_ssh_config(site, _cfg())
        self.assertEqual((cfg["port"], cfg["username"], cfg["jump_host"]), (2300, "bob", "mine"))
        self.assertNotIn("key_path", cfg)
        self.assertEqual(used, ["HostName"])

    def test_multi_hop_becomes_proxy_command(self):
        cfg, used = resolve_with_ssh_config({"host": "chain", "auth_type": "agent"}, _cfg())
        self.assertFalse(cfg.get("use_jump"))
        self.assertEqual(cfg["proxy_command"], "ssh -J a -W %h:%p b@bastion:2222")
        self.assertIn("ProxyJump", used)

    def test_proxy_command_from_config(self):
        cfg, used = resolve_with_ssh_config({"host": "viaproxy"}, _cfg())
        # paramiko already expands the tokens with the file's HostName / Port
        self.assertEqual(cfg["proxy_command"], "nc -X 5 -x socks:1080 target.example.edu 22")
        self.assertEqual(used, ["HostName", "ProxyCommand"])

    def test_unknown_host_is_left_alone(self):
        site = {"host": "elsewhere.org", "port": 22}
        self.assertEqual(resolve_with_ssh_config(site, _cfg()), (site, []))

    def test_jump_spec(self):
        self.assertEqual(_parse_jump_spec("u@h:22"), ("u", "h", 22))
        self.assertEqual(_parse_jump_spec("ssh://h"), ("", "h", 0))
        self.assertEqual(_parse_jump_spec("[::1]:2200"), ("", "::1", 2200))

    def test_import_sites(self):
        from nodehop.config import parse_ssh_config_sites
        with _tempfile.NamedTemporaryFile("w", suffix=".cfg", delete=False) as f:
            f.write(SSH_CONFIG.format(key=_KEY_FILE))
        try:
            with patch("socket.getfqdn", return_value="me.example") as fqdn, \
                    patch("paramiko.config._addressfamily_host_lookup", return_value=None):
                sites = parse_ssh_config_sites(Path(f.name))
            self.assertFalse(fqdn.called)
        finally:
            os.remove(f.name)
        by_name = {s["name"]: s for s in sites}
        self.assertEqual(sorted(by_name), ["chain", "gw", "hpc", "viaproxy"])
        self.assertEqual(by_name["hpc"]["host"], "hpc")
        self.assertEqual(by_name["hpc"]["username"], "alice")
        self.assertTrue(by_name["hpc"]["use_ssh_config"])
        self.assertEqual(by_name["hpc"]["auth_type"], "key")


@unittest.skipIf(sys.platform == "win32", "uses a Python one-liner through /bin/sh")
class ProxyCommandTests(unittest.TestCase):
    """A real ProxyCommand: a tiny Python TCP relay started through the shell."""

    @classmethod
    def setUpClass(cls):
        cls.key_port = _serve("key")

    def _relay_cmd(self):
        relay = ("import socket,sys,threading;"
                 "s=socket.create_connection((sys.argv[1],int(sys.argv[2])));"
                 "o=sys.stdout.buffer;"
                 "threading.Thread(target=lambda:[(o.write(d), o.flush()) for d in iter(lambda:s.recv(65536),b'')],daemon=True).start();"
                 "[s.sendall(d) for d in iter(lambda:sys.stdin.buffer.read1(65536),b'')]")
        return f"{shlex.quote(sys.executable)} -c {shlex.quote(relay)} %h %p"

    def test_tokens(self):
        self.assertEqual(expand_proxy_command("x %h:%p %r %n 100%%", "h", 22, "u", "al"),
                         "x h:22 u al 100%")

    def test_connect_through_proxy_command(self):
        conn = SftpConnection()
        try:
            ok, msg = conn.connect({"host": "127.0.0.1", "port": self.key_port, "username": "u",
                                    "auth_type": "key", "key_path": _KEY_FILE,
                                    "proxy_command": self._relay_cmd()})
            self.assertTrue(ok, msg)
            self.assertIn("proxy command", msg)
            self.assertEqual(conn.get_home_dir(), "/")
        finally:
            conn.close()

    def test_failing_proxy_command_is_explained(self):
        conn = SftpConnection()
        try:
            ok, msg = conn.connect({"host": "127.0.0.1", "port": self.key_port, "username": "u",
                                    "auth_type": "key", "key_path": _KEY_FILE,
                                    "proxy_command": "echo no route to gateway >&2; exit 3"})
        finally:
            conn.close()
        self.assertFalse(ok)
        self.assertIn("Proxy command failed", msg)
        self.assertIn("no route to gateway", msg)

    def test_proxy_command_that_ends_later_fails_at_once(self):
        # It takes our SSH greeting first, so the write succeeds and only the read shows the end
        for cmd in ("head -c 5 >/dev/null; sleep 0.3; echo no route >&2; exit 3",
                    "sleep 0.3; echo no route >&2; exit 3"):
            conn = SftpConnection()
            start = time.monotonic()
            try:
                ok, msg = conn.connect({"host": "127.0.0.1", "port": self.key_port, "username": "u",
                                        "auth_type": "key", "key_path": _KEY_FILE, "proxy_command": cmd})
            finally:
                conn.close()
            self.assertFalse(ok)
            self.assertIn("exit code 3: no route", msg)
            self.assertLess(time.monotonic() - start, 8)

    def test_connect_with_ssh_config_alias(self):
        cfg_text = f"Host testalias\n    HostName 127.0.0.1\n    Port {self.key_port}\n    User u\n" \
                   f"    IdentityFile {_KEY_FILE}\n"
        with patch.object(sftp_engine, "load_ssh_config",
                          return_value=paramiko.SSHConfig.from_text(cfg_text)):
            conn = SftpConnection()
            try:
                ok, msg = conn.connect({"host": "testalias", "port": 22, "username": "",
                                        "auth_type": "key", "key_path": "", "use_ssh_config": True})
                self.assertTrue(ok, msg)
                self.assertIn("~/.ssh/config", msg)
                self.assertEqual(conn.current_site_info["host"], "testalias")  # terminal keeps alias
                self.assertEqual(conn.current_site_info["resolved"]["host"], "127.0.0.1")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
