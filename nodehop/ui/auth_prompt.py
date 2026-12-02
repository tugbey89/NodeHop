"""
Keyboard-interactive login prompts (password + verification code, Duo, ...).

The SFTP engine asks its questions from a background thread (paramiko's transport
thread). ``install()`` registers a handler that shows them in a dialog on the GUI thread
and blocks the asking thread until the user answers or cancels.
"""
import threading
from typing import List, Optional, Tuple

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout,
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


class _PromptBridge(QObject):
    request = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.request.connect(self._show, Qt.ConnectionType.QueuedConnection)

    def _show(self, job: dict):
        try:
            job["answers"] = _run_dialog(job["host"], job["user"], job["title"],
                                         job["instructions"], job["prompts"])
        finally:
            job["event"].set()


_bridge: Optional[_PromptBridge] = None
# One login dialog at a time (several tabs may connect at startup).
_prompt_lock = threading.Lock()


def _handler(host: str, user: str, title: str, instructions: str,
             prompts: Prompts) -> Optional[List[str]]:
    if threading.current_thread() is threading.main_thread():
        return _run_dialog(host, user, title, instructions, prompts)
    bridge = _bridge
    if bridge is None:
        return None
    with _prompt_lock:
        job = {"host": host, "user": user, "title": title, "instructions": instructions,
               "prompts": prompts, "answers": None, "event": threading.Event()}
        bridge.request.emit(job)
        # The server gives up after a while anyway; never leave the worker stuck forever.
        if not job["event"].wait(sftp_engine.INTERACTIVE_AUTH_TIMEOUT + 30):
            return None
        return job["answers"]


def install() -> None:
    """Call once on the GUI thread after the QApplication exists."""
    global _bridge
    if _bridge is None:
        _bridge = _PromptBridge()
    sftp_engine.set_interactive_prompt_handler(_handler)
