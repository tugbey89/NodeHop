import os
# Never touch the user's real ~/.config/nodehop (known_hosts gets test keys otherwise)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault

import socket
import threading
import unittest
from unittest.mock import patch

import paramiko

from nodehop import sftp_engine
from nodehop.sftp_engine import SftpConnection, set_interactive_prompt_handler

_HOST_KEY = paramiko.RSAKey.generate(2048)
_USER_KEY = paramiko.RSAKey.generate(2048)
# Long form: paramiko takes the "~" of a short Windows name (RUNNER~1) for the home folder
_KEY_DIR = os.path.realpath(_tempfile.mkdtemp(prefix="nodehop_keys_"))
_KEY_FILE = os.path.join(_KEY_DIR, "id_test")
_ENC_KEY_FILE = os.path.join(_KEY_DIR, "id_test_enc")
_USER_KEY.write_private_key_file(_KEY_FILE)
_USER_KEY.write_private_key_file(_ENC_KEY_FILE, password="secret")


class _TwoFactorServer(paramiko.ServerInterface):
    """mode="kbi": keyboard-interactive "Password:" then "Verification code:".
    mode="pwonly": password auth only. mode="key": public key only.
    mode="key2fa": public key, then keyboard-interactive "Verification code:"."""

    def __init__(self, mode):
        self.mode = mode
        self.stage = 0
        self.key_ok = False

    def get_allowed_auths(self, username):
        if self.mode == "pwonly":
            return "password"
        if self.mode == "key" or (self.mode == "key2fa" and not self.key_ok):
            return "publickey"
        return "keyboard-interactive"

    def check_auth_publickey(self, username, key):
        if self.mode not in ("key", "key2fa") or key != _USER_KEY:
            return paramiko.AUTH_FAILED
        if self.mode == "key":
            return paramiko.AUTH_SUCCESSFUL
        self.key_ok = True
        return paramiko.AUTH_PARTIALLY_SUCCESSFUL

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if password == "pw" else paramiko.AUTH_FAILED

    def check_auth_interactive(self, username, submethods):
        if self.mode in ("pwonly", "key") or (self.mode == "key2fa" and not self.key_ok):
            return paramiko.AUTH_FAILED
        if self.mode == "key2fa":
            self.stage = 2
            q = paramiko.InteractiveQuery("", "Two-factor authentication")
            q.add_prompt("Verification code: ", True)
            return q
        self.stage = 1
        q = paramiko.InteractiveQuery("HPC login", "Enter your password")
        q.add_prompt("Password: ", False)
        return q

    def check_auth_interactive_response(self, responses):
        if self.stage == 1:
            if list(responses) != ["pw"]:
                return paramiko.AUTH_FAILED
            self.stage = 2
            q = paramiko.InteractiveQuery("", "Two-factor authentication")
            q.add_prompt("Verification code: ", True)
            return q
        if self.stage == 2:
            return paramiko.AUTH_SUCCESSFUL if list(responses) == ["123456"] else paramiko.AUTH_FAILED
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


def _serve(mode) -> int:
    ls = socket.socket()
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("127.0.0.1", 0))
    ls.listen(5)

    def handle(conn):
        t = paramiko.Transport(conn)
        t.add_server_key(_HOST_KEY)
        t.set_subsystem_handler("sftp", paramiko.SFTPServer, paramiko.SFTPServerInterface)
        try:
            t.start_server(server=_TwoFactorServer(mode))
        except (paramiko.SSHException, EOFError, OSError):
            # the client left during the key exchange: tests that reject a host key do that
            # on purpose. On a slow machine this raised in the accept loop and ended it, so
            # every later connection waited for a banner that never came.
            t.close()

    def loop():
        while True:
            conn, _ = ls.accept()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return ls.getsockname()[1]


class InteractiveAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = _serve("kbi")
        cls.pw_port = _serve("pwonly")
        cls.key_port = _serve("key")
        cls.key2fa_port = _serve("key2fa")

    def tearDown(self):
        set_interactive_prompt_handler(None)
        sftp_engine.set_host_key_prompt_handler(None)

    def _connect(self, answer, **cfg):
        asked = []

        def handler(host, user, title, instructions, prompts):
            asked.append([text for text, _echo in prompts])
            return answer(prompts)

        set_interactive_prompt_handler(handler)
        conn = SftpConnection()
        config = {"host": "127.0.0.1", "port": self.port, "username": "u", "auth_type": "interactive"}
        config.update(cfg)
        try:
            ok, msg = conn.connect(config)
            if ok:
                self.assertEqual(conn.get_home_dir(), "/")
            return ok, msg, asked
        finally:
            conn.close()

    def test_password_and_code_are_asked(self):
        ok, _, asked = self._connect(lambda p: ["pw"] if "Password" in p[0][0] else ["123456"])
        self.assertTrue(ok)
        self.assertEqual(asked, [["Password: "], ["Verification code: "]])

    def test_saved_password_answers_password_prompt(self):
        ok, _, asked = self._connect(lambda p: ["123456"], password="pw")
        self.assertTrue(ok)
        self.assertEqual(asked, [["Verification code: "]])

    def test_wrong_code_fails(self):
        ok, msg, _ = self._connect(lambda p: ["000000"], password="pw")
        self.assertFalse(ok)
        self.assertIn("verification code", msg)

    def test_cancel(self):
        ok, msg, _ = self._connect(lambda p: None)
        self.assertFalse(ok)
        self.assertEqual(msg, SftpConnection.LOGIN_CANCELLED)

    def test_falls_back_to_password_auth(self):
        ok, _, asked = self._connect(lambda p: ["pw"], port=self.pw_port)
        self.assertTrue(ok)
        self.assertEqual(asked, [["Password: "]])

    def test_ask_password_is_asked_once_then_remembered(self):
        asked = []

        def handler(host, user, title, instructions, prompts):
            asked.append([t for t, _ in prompts])
            return ["pw"]

        set_interactive_prompt_handler(handler)
        conn = SftpConnection()
        cfg = {"host": "127.0.0.1", "port": self.pw_port, "username": "u",
               "auth_type": "ask_password", "password": "ignored-not-used"}
        try:
            self.assertTrue(conn.connect(cfg)[0])
            self.assertTrue(conn.connect(cfg)[0])  # reconnect: no second question
        finally:
            conn.close()
        self.assertEqual(asked, [["Password: "]])

    def test_ask_password_wrong_is_forgotten(self):
        ok, msg, asked = self._connect(lambda p: ["nope"], port=self.pw_port, auth_type="ask_password")
        self.assertFalse(ok)

    def test_key_file(self):
        ok, msg, asked = self._connect(lambda p: None, port=self.key_port, auth_type="key",
                                       key_path=_KEY_FILE)
        self.assertTrue(ok, msg)
        self.assertEqual(asked, [])

    def test_encrypted_key_with_passphrase(self):
        ok, msg, _ = self._connect(lambda p: None, port=self.key_port, auth_type="key",
                                   key_path=_ENC_KEY_FILE, password="secret")
        self.assertTrue(ok, msg)

    def test_encrypted_key_wrong_passphrase_is_explained(self):
        with patch.dict(os.environ, {"SSH_AUTH_SOCK": ""}), \
                patch.object(sftp_engine, "_default_key_files", return_value=[]):
            ok, msg, _ = self._connect(lambda p: None, port=self.key_port, auth_type="key",
                                       key_path=_ENC_KEY_FILE, password="wrong")
        self.assertFalse(ok)
        self.assertIn("passphrase", msg)

    def test_key_then_verification_code(self):
        ok, msg, asked = self._connect(lambda p: ["123456"], port=self.key2fa_port, auth_type="key",
                                       key_path=_KEY_FILE)
        self.assertTrue(ok, msg)
        self.assertEqual(asked, [["Verification code: "]])

    def test_agent_without_agent_is_explained(self):
        with patch.object(paramiko.Agent, "get_keys", return_value=()):
            ok, msg, _ = self._connect(lambda p: None, port=self.key_port, auth_type="agent")
        self.assertFalse(ok)
        self.assertIn("agent", msg)

    def test_agent_keys_are_used(self):
        with patch.object(paramiko.Agent, "get_keys", return_value=(_USER_KEY,)):
            ok, msg, _ = self._connect(lambda p: None, port=self.key2fa_port, auth_type="agent")
        self.assertFalse(ok)  # code answered with None -> cancelled after the key was accepted
        self.assertEqual(msg, SftpConnection.LOGIN_CANCELLED)

    def test_certificate_is_attached(self):
        key = paramiko.RSAKey.from_private_key_file(_KEY_FILE)
        with patch.object(paramiko.RSAKey, "load_certificate") as load_cert:
            open(_KEY_FILE + "-cert.pub", "w").close()
            try:
                sftp_engine._attach_certificate(key, _KEY_FILE)
            finally:
                os.remove(_KEY_FILE + "-cert.pub")
        load_cert.assert_called_once_with(_KEY_FILE + "-cert.pub")

    def test_other_login_node_with_its_own_key(self):
        """Several login nodes behind one name: an unknown key is asked about, then all work."""
        node2_key = paramiko.RSAKey.generate(2048)
        asked = []

        def connect(auth_type):
            conn = SftpConnection()
            try:
                return conn.connect({
                    "host": "127.0.0.1", "port": port, "username": "u", "password": "pw",
                    "auth_type": auth_type, "key_path": _KEY_FILE})
            finally:
                conn.close()

        for auth_type, mode in (("password", "pwonly"), ("key", "key")):
            with self.subTest(auth_type), patch(f"{__name__}._HOST_KEY", _HOST_KEY):
                port = _serve(mode)
                asked.clear()
                answer = False

                def handler(label, key, known):
                    asked.append((label, key, list(known)))
                    return answer

                sftp_engine.set_host_key_prompt_handler(handler)
                node1_key = _HOST_KEY
                self.assertTrue(connect(auth_type)[0])
                self.assertEqual(asked, [])  # first connection: pinned without a question

                globals()["_HOST_KEY"] = node2_key
                self.assertEqual(connect(auth_type), (False, SftpConnection.LOGIN_CANCELLED))
                self.assertEqual(asked, [(f"[127.0.0.1]:{port}", node2_key, [node1_key])])
                self.assertEqual(sftp_engine._lookup_known_host_keys("127.0.0.1", port), [node1_key])

                answer = True
                self.assertTrue(connect(auth_type)[0])
                self.assertEqual(len(asked), 2)
                for key in (node1_key, node2_key, node1_key):  # both nodes are known now
                    globals()["_HOST_KEY"] = key
                    self.assertTrue(connect(auth_type)[0])
                self.assertEqual(len(asked), 2)

                # Nobody to ask: refused, with both fingerprints in the message
                sftp_engine.set_host_key_prompt_handler(None)
                globals()["_HOST_KEY"] = other = paramiko.RSAKey.generate(2048)
                ok, msg = connect(auth_type)
                self.assertFalse(ok)
                self.assertIn(sftp_engine.host_key_fingerprint(other), msg)
                self.assertIn(sftp_engine.host_key_fingerprint(node1_key), msg)

    def test_long_auth_timeout_is_used(self):
        self.assertGreaterEqual(sftp_engine.INTERACTIVE_AUTH_TIMEOUT, 120)


if __name__ == "__main__":
    unittest.main()
