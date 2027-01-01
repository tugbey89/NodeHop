"""Where to upload a file that another program handed over (``nodehop --send FILE``): server, folder, name."""
import os
import posixpath
import shutil
import tempfile
from typing import List

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QVBoxLayout
)

from nodehop.ui import icons, theme
from nodehop.ui.async_utils import run_async
from nodehop.utils.formatters import format_size

UP = ".."


class SendDialog(QDialog):
    """Not modal: a connection can be opened meanwhile and is listed here as soon as it is up."""

    def __init__(self, window, files: List[str]):
        super().__init__(window)
        self.window_ = window
        self.files = list(files)
        self.folder = ""  # the listed one ("" while none is)
        self._names = set()
        self._req = 0
        self._shown = []  # the sessions in the list of servers
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Send to a server")
        self.resize(520, 460)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        form = QFormLayout()
        size = format_size(sum(os.path.getsize(f) for f in self.files))
        one = len(self.files) == 1
        self.name_edit = QLineEdit(os.path.basename(self.files[0]) if one else f"{len(self.files)} files")
        self.name_edit.setEnabled(one)
        self.name_edit.textChanged.connect(self._update)
        row = QHBoxLayout()
        row.addWidget(self.name_edit, 1)
        row.addWidget(QLabel(size))
        form.addRow("File", row)
        self.server_box = QComboBox()
        self.server_box.currentIndexChanged.connect(self._server_chosen)
        form.addRow("Server", self.server_box)
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("/path/on/the/server")
        self.path_edit.returnPressed.connect(lambda: self.open_folder(self.path_edit.text()))
        self.path_edit.textChanged.connect(self._update)
        form.addRow("Folder", self.path_edit)
        lay.addLayout(form)
        self.list = QListWidget()
        self.list.itemActivated.connect(self._enter)
        lay.addWidget(self.list, 1)
        self.note = QLabel()
        self.note.setObjectName("mutedLabel")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setObjectName("ghostBtn")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.btn_send = QPushButton("Send")
        self.btn_send.setObjectName("primaryBtn")
        self.btn_send.setAutoDefault(False)  # Enter in "Folder" opens the folder
        self.btn_send.clicked.connect(self.send)
        buttons.addWidget(cancel)
        buttons.addWidget(self.btn_send)
        lay.addLayout(buttons)

        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._fill_servers)
        self._timer.start()
        self._fill_servers()

    # ------------------------------------------------------------------ server
    @staticmethod
    def _label(s) -> str:
        site = s.site or {}
        who = f"{site.get('username', '')}@{site.get('host', '')}".strip("@")
        name = site.get("name") or who
        return f"{name}  ({who})" if who and who != name else name

    def session(self):
        i = self.server_box.currentIndex()
        return self._shown[i] if 0 <= i < len(self._shown) else None

    def _fill_servers(self):
        """Connected tabs, the one being looked at first."""
        now = [s for s in self.window_.sessions if s.conn.is_connected and not s.closed]
        now.sort(key=lambda s: s is not self.window_.session)
        if [id(s) for s in sorted(now, key=id)] == [id(s) for s in sorted(self._shown, key=id)] and self.server_box.count():
            return
        old = self.session()
        self.server_box.blockSignals(True)
        self.server_box.clear()
        self._shown = now
        for s in now:
            self.server_box.addItem(self._label(s))
        if not now:
            self.server_box.addItem("Not connected")
        self.server_box.setEnabled(bool(now))
        self.server_box.setCurrentIndex(now.index(old) if old in now else 0)
        self.server_box.blockSignals(False)
        if old is None or old not in now:
            self._server_chosen()

    def _server_chosen(self, *_):
        s = self.session()
        self._req += 1
        self.list.clear()
        self.folder = ""
        if s is None:
            self.path_edit.setText("")
            self._update()
        else:
            self.open_folder(s.remote_pane.current_path)

    # ------------------------------------------------------------------ folder
    def open_folder(self, path: str):
        s = self.session()
        path = path.strip()
        if s is None or not path:
            return
        home = s.remote_pane.home_path()
        if home and (path == "~" or path.startswith("~/")):
            path = home + path[1:]
        self._req += 1
        req = self._req
        self.folder = ""
        self.path_edit.setText(path)
        self.note.setText("Loading…")

        def done(res):
            if req != self._req:
                return
            self.folder, items = res
            self._names = {e["name"]: bool(e["is_dir"]) for e in items}
            self.path_edit.setText(self.folder)
            self.list.clear()
            color = theme.current()["accent"]
            names = sorted((n for n, is_dir in self._names.items() if is_dir), key=str.lower)
            for n in ([UP] if self.folder != "/" else []) + names:
                self.list.addItem(QListWidgetItem(icons.icon("folder", color), n))
            self._update()

        def failed(msg):
            if req == self._req:
                self.list.clear()
                self._update()
                self.note.setText(f"Could not open the folder: {msg}")

        run_async(lambda: s.conn.list_dir_resolved(path, show_hidden=True), on_result=done, on_error=failed, owner=self)

    def _enter(self, item):
        if self.folder:
            self.open_folder(posixpath.normpath(posixpath.join(self.folder, item.text())))

    # ------------------------------------------------------------------ sending
    def _name(self) -> str:
        return self.name_edit.text().strip()

    def _problem(self) -> str:
        if self.session() is None:
            return "Connect to a server in NodeHop's window; it is listed here as soon as it is connected."
        if not self.folder or self.path_edit.text().strip() != self.folder:
            return "Press Enter to open the folder."
        if len(self.files) == 1 and (not self._name() or "/" in self._name() or self._name() in (".", "..")):
            return "Give the file a name."
        return ""

    def _update(self, *_):
        problem = self._problem()
        self.btn_send.setEnabled(not problem)
        names = [self._name()] if len(self.files) == 1 else [os.path.basename(f) for f in self.files]
        there = [n for n in names if n in self._names]
        self.note.setText(problem or (f"Already in this folder: {', '.join(there[:5])}. You are asked before it is replaced."
                                      if there else "Double-click a folder to open it."))

    def send(self):
        s = self.session()
        if self._problem() or not s.conn.is_connected:
            self._update()
            return
        files = self.files
        if len(files) == 1 and self._name() != os.path.basename(files[0]):
            # the upload takes the file's own name
            renamed = os.path.join(tempfile.mkdtemp(prefix="nodehop_send_"), self._name())
            try:
                shutil.copy2(files[0], renamed)
            except OSError as e:
                self.note.setText(f"Could not rename the file: {e}")
                return
            files = [renamed]
        self.window_.session_tabs.setCurrentWidget(s.workspace)
        self.window_._handle_upload(files, self.folder, s)
        self.accept()

    def done(self, result):
        self._timer.stop()
        self._req += 1
        super().done(result)
