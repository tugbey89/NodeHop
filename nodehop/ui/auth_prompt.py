"""
Login questions: keyboard-interactive prompts (password + verification code, Duo, ...) and
whether an unknown host key may be trusted.

The SFTP engine asks its questions from a background thread. ``install()`` registers
handlers that show them in a dialog on the GUI thread and block the asking thread until
the user answers or cancels.
"""
import threading
from typing import Any, Callable, List, Optional, Tuple

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QMessageBox, QVBoxLayout,
)

from nodehop import sftp_engine

Prompts = List[Tuple[str, bool]]


class InteractiveLoginDialog(QDialog):
    def __init__(self, host: str, user: str, title: str, instructions: str,
                 prompts: Prompts, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Login: {user}@{host}" if user else f"Login: {host}")
        self.setModal(True)
        self.setMinimumWidth(420)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        head = QLabel(f"The server <b>{_esc(host)}</b> asks for the following to log in"
                      f"{' as <b>' + _esc(user) + '</b>' if user else ''}:")
        head.setWordWrap(True)
        lay.addWidget(head)

        # Server text is shown as plain text, never interpreted as HTML.
        for text in (title, instructions):
            text = (text or "").strip()
            if text:
                lbl = QLabel(text)
                lbl.setTextFormat(Qt.TextFormat.PlainText)
                lbl.setWordWrap(True)
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                lbl.setObjectName("hintBox")
                lay.addWidget(lbl)

        form = QFormLayout()
        form.setVerticalSpacing(8)
        self.edits: List[QLineEdit] = []
        for text, echo in prompts:
            edit = QLineEdit()
            if not echo:
                edit.setEchoMode(QLineEdit.EchoMode.Password)
            label = QLabel((text or "").strip() or "Response:")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            form.addRow(label, edit)
            self.edits.append(edit)
        lay.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Log in")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        if self.edits:
            self.edits[0].setFocus()

    def answers(self) -> List[str]:
        return [e.text() for e in self.edits]


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _run_dialog(host, user, title, instructions, prompts) -> Optional[List[str]]:
    app = QApplication.instance()
    parent = QApplication.activeModalWidget() or QApplication.activeWindow()
    dlg = InteractiveLoginDialog(host, user, title, instructions, prompts, parent)
    dlg.raise_()
    dlg.activateWindow()
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    answers = dlg.answers() if ok else None
    dlg.deleteLater()
    if app is not None:
        app.processEvents()
    return answers


def _run_host_key_dialog(host, new_key, known_keys) -> bool:
    def line(key):
        return f"{key.get_name()}  {sftp_engine.host_key_fingerprint(key)}"

    parent = QApplication.activeModalWidget() or QApplication.activeWindow()
    box = QMessageBox(QMessageBox.Icon.Warning, "Unknown host key", "", parent=parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(f"The server {host} showed a key that NodeHop does not know for this host.")
    box.setInformativeText(
        "Clusters with several login nodes behind one address often have a different key on "
        "each node. A reinstalled server also changes its key. But it can also mean that "
        "someone is intercepting the connection.\n\n"
        "Trust it only if the fingerprint matches one published by the server's operator.\n\n"
        f"New key:\n{line(new_key)}\n\n"
        "Already known:\n" + "\n".join(line(k) for k in known_keys))
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    trust = box.addButton("Trust this key too", QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    ok = box.clickedButton() is trust
    box.deleteLater()
    return ok


class _PromptBridge(QObject):
    request = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.request.connect(self._show, Qt.ConnectionType.QueuedConnection)

    def _show(self, job: dict):
        try:
            # Nobody waits for the answer any more: do not ask
            if not job["expired"]:
                job["answer"] = job["run"]()
        finally:
            job["event"].set()


_bridge: Optional[_PromptBridge] = None
# One login dialog at a time (several tabs may connect at startup).
_prompt_lock = threading.Lock()


def _on_gui_thread(run: Callable[[], Any]) -> Any:
    """Runs the dialog function on the GUI thread and returns its result (None: no answer)."""
    if threading.current_thread() is threading.main_thread():
        return run()
    bridge = _bridge
    if bridge is None:
        return None
    with _prompt_lock:
        job = {"run": run, "answer": None, "expired": False, "event": threading.Event()}
        bridge.request.emit(job)
        # The server gives up after a while anyway; never leave the worker stuck forever.
        if not job["event"].wait(sftp_engine.INTERACTIVE_AUTH_TIMEOUT + 30):
            job["expired"] = True
            return None
        return job["answer"]


def _handler(host: str, user: str, title: str, instructions: str,
             prompts: Prompts) -> Optional[List[str]]:
    return _on_gui_thread(lambda: _run_dialog(host, user, title, instructions, prompts))


def _host_key_handler(host, new_key, known_keys) -> bool:
    return bool(_on_gui_thread(lambda: _run_host_key_dialog(host, new_key, known_keys)))


def install() -> None:
    """Call once on the GUI thread after the QApplication exists."""
    global _bridge
    if _bridge is None:
        _bridge = _PromptBridge()
    sftp_engine.set_interactive_prompt_handler(_handler)
    sftp_engine.set_host_key_prompt_handler(_host_key_handler)
