import html

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTextEdit, QVBoxLayout
)

from nodehop.ui import icons, theme
from nodehop.ui.async_utils import run_async

QUICK_COMMANDS = [
    ("My jobs", "squeue -u $USER", "list"),
    ("Partitions", "sinfo", "server"),
    ("GPUs", "nvidia-smi", "cpu"),
    ("Disk", "df -h", "folder"),
    ("Quota", "quota -s 2>/dev/null || lfs quota -h -u $USER $HOME 2>/dev/null", "info"),
]


class HpcToolsDialog(QDialog):
    """
    Runs HPC/SLURM commands (squeue, sinfo, nvidia-smi, df -h, sbatch…) on the
    connected cluster over the existing SSH / jump connection.
    """

    def __init__(self, sftp_connection, parent=None):
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
        self.conn = sftp_connection
        self._server = self._current_server()
        self._running = False
        self._history = []
        self._hist_idx = 0
        host, _port, user = self._server
        where = f"{user}@{host}" if user else host
        self.setWindowTitle(f"HPC & SLURM console - {where}" if where else "HPC & SLURM console")
        self.resize(860, 540)
        self._init_ui()

    def _current_server(self):
        info = getattr(self.conn, "current_site_info", None) or {}
        return info.get("host") or "", info.get("port"), info.get("username") or ""

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        title = QLabel("Cluster console")
        title.setObjectName("paneTitle")
        sub = QLabel("Commands run on the connected cluster through the current SSH session.")
        sub.setObjectName("mutedLabel")
        layout.addWidget(title)
        layout.addWidget(sub)

        pal = theme.current()
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        self.quick_buttons = []
        for label, cmd, icon_name in QUICK_COMMANDS:
            b = QPushButton(label)
            b.setIcon(icons.icon(icon_name, pal["text_muted"]))
            b.setToolTip(cmd)
            b.clicked.connect(lambda _=False, c=cmd: self.run_command(c))
            top_bar.addWidget(b)
            self.quick_buttons.append(b)
        top_bar.addStretch()
        btn_clear = QPushButton("Clear")
        btn_clear.setObjectName("ghostBtn")
        btn_clear.clicked.connect(lambda: self.output_text.clear())
        top_bar.addWidget(btn_clear)
        layout.addLayout(top_bar)

        self.output_text = QTextEdit()
        self.output_text.setObjectName("console")
        self.output_text.setReadOnly(True)
        self.output_text.document().setMaximumBlockCount(20000)
        layout.addWidget(self.output_text, 1)

        cmd_bar = QHBoxLayout()
        cmd_bar.setSpacing(6)
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Command, e.g. sbatch job.sh · scancel 12345 · ls -la /scratch   (↑/↓ history)")
        self.cmd_input.returnPressed.connect(self._run_custom)
        self.cmd_input.installEventFilter(self)
        cmd_bar.addWidget(self.cmd_input, 1)
        self.btn_run = QPushButton("Run")
        self.btn_run.setObjectName("primaryBtn")
        self.btn_run.setIcon(icons.icon("terminal", pal["accent_text"]))
        self.btn_run.clicked.connect(self._run_custom)
        cmd_bar.addWidget(self.btn_run)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        cmd_bar.addWidget(btn_close)
        layout.addLayout(cmd_bar)
        self.cmd_input.setFocus()

    def eventFilter(self, obj, event):
        from PyQt6.QtCore import QEvent
        if obj is self.cmd_input and event.type() == QEvent.Type.KeyPress and self._history:
            if event.key() == Qt.Key.Key_Up:
                self._hist_idx = max(0, self._hist_idx - 1)
                self.cmd_input.setText(self._history[self._hist_idx])
                return True
            if event.key() == Qt.Key.Key_Down:
                self._hist_idx = min(len(self._history), self._hist_idx + 1)
                self.cmd_input.setText(self._history[self._hist_idx] if self._hist_idx < len(self._history) else "")
                return True
        return super().eventFilter(obj, event)

    def _run_custom(self):
        if self._running:
            return
        cmd = self.cmd_input.text().strip()
        if cmd:
            if not self._history or self._history[-1] != cmd:
                self._history.append(cmd)
            self._hist_idx = len(self._history)
            self.cmd_input.clear()
            self.run_command(cmd)

    def _append_html(self, s: str):
        self.output_text.moveCursor(QTextCursor.MoveOperation.End)
        self.output_text.insertHtml(s)
        self.output_text.moveCursor(QTextCursor.MoveOperation.End)

    def _set_running(self, running: bool):
        self._running = running
        self.cmd_input.setEnabled(not running)
        self.btn_run.setEnabled(not running)
        for b in self.quick_buttons:
            b.setEnabled(not running)

    def run_command(self, cmd: str):
        if self._running:
            return
        if not self.conn.is_connected:
            QMessageBox.warning(self, "No connection", "Connect to a cluster to run commands.")
            return
        # The console stays open while the tab can be connected elsewhere
        if self._current_server() != self._server:
            QMessageBox.warning(self, "Different server",
                                "The tab is now connected to another server. Open the console again to run commands there.")
            return
        pal = theme.current()
        self._append_html(f"<br><span style='color:{pal['accent']}; font-weight:600'>$ {html.escape(cmd)}</span><br>")
        self._set_running(True)
        run_async(self.conn.exec_command, cmd, 60,
                  on_result=lambda res: self._on_command_finished(*res),
                  on_error=lambda msg: self._on_command_finished(-1, "", msg),
                  owner=self)

    def _on_command_finished(self, code: int, stdout: str, stderr: str):
        self._set_running(False)
        pal = theme.current()
        if stdout:
            self._append_html(f"<pre style='margin:0'>{html.escape(stdout.rstrip())}</pre>")
        if stderr:
            self._append_html(f"<pre style='margin:0; color:{pal['danger']}'>{html.escape(stderr.rstrip())}</pre>")
        if code != 0:
            self._append_html(f"<span style='color:{pal['warning']}'>[exit code {code}]</span><br>")
        if not stdout and not stderr and code == 0:
            self._append_html(f"<span style='color:{pal['text_faint']}'>(no output)</span><br>")
        self.cmd_input.setFocus()
