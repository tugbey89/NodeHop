"""
Saved passwords in the operating system's password vault: Secret Service (GNOME Keyring,
KWallet) on Linux, Credential Manager on Windows, Keychain on macOS.

Each secret is stored under a random reference; sites.json and its backups hold only the
reference. No Qt here, and the keyring package is imported on first use.
"""
import sys
from typing import List, Optional

USERNAME = "nodehop"
# Only real OS vaults: keyring may also offer backends that keep plain files
_OS_BACKENDS = ("keyring.backends.SecretService", "keyring.backends.kwallet",
                "keyring.backends.libsecret", "keyring.backends.Windows", "keyring.backends.macOS")


def _os_backends() -> List[object]:
    import keyring
    from keyring.backends import chainer
    chosen = keyring.get_keyring()
    found = list(chosen.backends) if isinstance(chosen, chainer.ChainerBackend) else [chosen]
    return [b for b in found if type(b).__module__.startswith(_OS_BACKENDS)]


class Vault:
    def __init__(self):
        self._backends: Optional[List[object]] = None
        # Why the vault cannot be used ("" = it can). A locked vault is not asked again (it
        # would open one unlock window per password) until retry().
        self.problem = ""

    def available(self) -> bool:
        if self._backends is None:
            try:
                self._backends = _os_backends()
                if not self._backends:
                    self.problem = "No password vault was found on this computer."
            except ImportError:
                self._backends = []
                self.problem = ("The Python package 'keyring' is not installed "
                                "(pip install -r requirements.txt).")
            except Exception as e:
                self._backends = []
                self.problem = f"The password vault could not be opened: {e}"
        return bool(self._backends) and not self.problem

    def retry(self) -> bool:
        self._backends = None
        self.problem = ""
        return self.available()

    @staticmethod
    def _service(ref: str) -> str:
        return f"NodeHop/{ref}"  # one per secret: Windows keeps one entry per service name

    def get(self, ref: str) -> Optional[str]:
        """The secret, or None when it is not there or the vault cannot be used."""
        if not self.available():
            return None
        for backend in self._backends:
            try:
                value = backend.get_password(self._service(ref), USERNAME)
            except Exception as e:
                self.problem = f"The password vault is locked or not answering: {e}"
                return None
            if value is not None:
                return value
        return None

    def put(self, ref: str, value: str) -> bool:
        """Stores a secret; True only when the vault hands the same value back."""
        if not self.available():
            return False
        if sys.platform == "win32" and len(value.encode("utf-16-le")) > 2500:
            return False  # Credential Manager refuses longer values
        backend = self._backends[0]
        try:
            backend.set_password(self._service(ref), USERNAME, value)
            return backend.get_password(self._service(ref), USERNAME) == value
        except Exception as e:
            # One value may be refused while the vault itself works
            if type(e).__name__ != "PasswordSetError" and not isinstance(e, ValueError):
                self.problem = f"The password vault is locked or not answering: {e}"
            return False

    def delete(self, ref: str) -> None:
        if not self.available():
            return
        for backend in self._backends:
            try:
                backend.delete_password(self._service(ref), USERNAME)
            except Exception:
                pass  # not stored in this one


vault = Vault()
