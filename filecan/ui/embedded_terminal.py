import os
import re
import json
import shlex
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QStackedWidget, QTextEdit, QMessageBox, QApplication
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QObject, pyqtSlot, QUrl
from PyQt6.QtGui import QFontDatabase

try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWebEngineCore import QWebEngineSettings
    from PyQt6.QtWebChannel import QWebChannel
    WEBENGINE_AVAILABLE = True
except ImportError:
    WEBENGINE_AVAILABLE = False

from filecan.ui import icons, theme

ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets" / "xterm"


def _clean_ansi(text: str) -> str:
    """Removes raw ANSI and OSC escape sequences for the plain text fallback view."""
    # Strip OSC sequences (\x1b]...BEL or \x1b]...ST)
    t = re.sub(r'\x1b\][^\x07\x1b]*(\x07|\x1b\\)?', '', text)
    # Strip CSI formatting and color sequences (\x1b[...m or similar)
    t = re.sub(r'\x1b\[[0-9;?]*[a-zA-Z]', '', t)
    # Strip remaining bare ESC characters
    t = re.sub(r'\x1b.', '', t)
    return t


class TerminalReaderThread(QThread):
    """Background thread reading raw PTY data from SSH channel."""
    data_received = pyqtSignal(str)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel
        self.is_running = True

    def run(self):
        while self.is_running and self.channel and not self.channel.closed:
            try:
                if self.channel.recv_ready():
                    data = self.channel.recv(4096)
                    if data:
                        text = data.decode("utf-8", errors="replace")
                        self.data_received.emit(text)
                    else:
                        break
                elif self.channel.exit_status_ready():
                    break
                else:
                    time.sleep(0.01)
            except Exception:
                break
        self.data_received.emit("\r\n[SSH Session closed]\r\n")

    def stop(self):
        self.is_running = False


class PyBridge(QObject):
    """Bridge communicating between JavaScript xterm.js and Python paramiko SSH channel."""
    def __init__(self, widget: 'EmbeddedTerminalWidget'):
        super().__init__()
        self.widget = widget

    @pyqtSlot(str)
    def on_input(self, data: str):
        if self.widget.channel and not self.widget.channel.closed:
            try:
                self.widget.channel.send(data)
            except Exception:
                pass

    @pyqtSlot(int, int)
    def on_resize(self, cols: int, rows: int):
        if self.widget.channel and not self.widget.channel.closed:
            try:
                self.widget.channel.resize_pty(width=max(20, cols), height=max(5, rows))
            except Exception:
                pass

    @pyqtSlot()
    def paste_clipboard(self):
        cb = QApplication.clipboard()
        text = cb.text()
        if text and self.widget.channel and not self.widget.channel.closed:
            try:
                self.widget.channel.send(text)
            except Exception:
                pass


class EmbeddedTerminalWidget(QWidget):
    """
    Ubuntu GNOME-grade full-featured integrated SSH terminal powered by xterm.js
    and QWebEngineView. Provides true terminal emulation with 256 colors, syntax
    highlighting (vim, nano), command line path coloring, Tab completion, and automatic PTY resizing.
    """
    def __init__(self, sftp_connection, parent=None):
        super().__init__(parent)
        self.conn = sftp_connection
        self.channel = None
        self.reader_thread: Optional[TerminalReaderThread] = None

        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Header controls
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        self.lbl_status = QLabel("💻 <b>SSH Terminal:</b> Disconnected")
        top_bar.addWidget(self.lbl_status)

        top_bar.addStretch()

        self.btn_connect_term = QPushButton("▶ Start Shell")
        self.btn_connect_term.clicked.connect(lambda: self.start_shell())
        top_bar.addWidget(self.btn_connect_term)

        self.btn_cd_remote = QPushButton("📁 cd to Remote Folder")
        self.btn_cd_remote.setToolTip("Change this terminal's directory to the folder shown in the Remote pane")
        self.btn_cd_remote.clicked.connect(self.cd_to_remote_folder)
        top_bar.addWidget(self.btn_cd_remote)

        self.btn_sync_remote = QPushButton("📂 Open Path in Remote")
        self.btn_sync_remote.setIcon(icons.icon("compass"))
        self.btn_sync_remote.setToolTip("Open this terminal's active working directory in the Remote pane (Ctrl+G)")
        self.btn_sync_remote.clicked.connect(self._open_path_in_remote)
        top_bar.addWidget(self.btn_sync_remote)

        self.btn_clear = QPushButton("Clear")
        self.btn_clear.clicked.connect(self.clear_screen)
        top_bar.addWidget(self.btn_clear)

        self.btn_open_external = QPushButton("🖥️ Open in Desktop Terminal")
        self.btn_open_external.setToolTip("Open this session in your desktop terminal emulator (gnome-terminal)")
        self.btn_open_external.clicked.connect(self._open_desktop_terminal)
        top_bar.addWidget(self.btn_open_external)

        layout.addLayout(top_bar)

        # Terminal body
        if WEBENGINE_AVAILABLE:
            self.web_view = QWebEngineView()
            self.web_view.setStyleSheet("background-color: #300a24;")
            
            # Setup WebChannel
            self.bridge = PyBridge(self)
            self.channel_web = QWebChannel()
            self.channel_web.registerObject("pyBridge", self.bridge)
            self.web_view.page().setWebChannel(self.channel_web)

            # Load local xterm HTML
            index_path = ASSETS_DIR / "index.html"
            self.web_view.load(QUrl.fromLocalFile(str(index_path)))
            layout.addWidget(self.web_view, 1)
        else:
            # Fallback for environments without WebEngine
            self.web_view = None
            self.fallback_edit = QTextEdit()
            self.fallback_edit.setReadOnly(True)
            self.fallback_edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            self.fallback_edit.setStyleSheet("background-color: #300a24; color: #ffffff;")
            layout.addWidget(self.fallback_edit, 1)

    def start_shell(self, start_dir: Optional[str] = None):
        if not self.conn or not self.conn.is_connected:
            self._write_output("\r\nPlease connect to a cluster or server first.\r\n")
            return

        self.close_shell()

        try:
            transport = None
            if self.conn.ssh_client:
                transport = self.conn.ssh_client.get_transport()
            elif self.conn.target_transport:
                transport = self.conn.target_transport

            if not transport:
                self._write_output("\r\nFailed to access SSH transport.\r\n")
                return

            self.channel = transport.open_session()
            if not self.channel:
                self._write_output("\r\nFailed to open interactive SSH session.\r\n")
                return

            # Request PTY with default size 120x32 and xterm-256color
            self.channel.get_pty(term="xterm-256color", width=120, height=32)
            self.channel.invoke_shell()

            # Set up the environment and start in the folder shown in the Remote pane
            init = "export TERM=xterm-256color; export COLORTERM=truecolor"
            start_dir = start_dir or self._remote_folder()
            if start_dir:
                init += f"; cd -- {shlex.quote(start_dir)}"
            try:
                self.channel.send(init + "\n")
            except Exception:
                pass

            self.reader_thread = TerminalReaderThread(self.channel)
            self.reader_thread.data_received.connect(self._on_data_received)
            self.reader_thread.start()

            host = self.conn.current_site_info.get("host", "remote")
            user = self.conn.current_site_info.get("username", "")
            label = f"{user}@{host}" if user else host
            self.lbl_status.setText(f"💻 <b>SSH Terminal:</b> Connected to {label}")
            self.lbl_status.setStyleSheet("color: #2e7d32;")
            self.btn_connect_term.setText("🔄 Restart Shell")

            # Report dimensions to pty
            self._fit_terminal()

        except Exception as e:
            self._write_output(f"\r\nError launching shell: {e}\r\n")

    def _remote_folder(self) -> str:
        """Folder currently shown in the Remote pane, else the site's Remote directory."""
        win = self.window()
        pane = getattr(win, "remote_pane", None)
        path = (getattr(pane, "current_path", "") or "").strip() if pane is not None else ""
        if not path and self.conn is not None:
            path = ((getattr(self.conn, "current_site_info", None) or {}).get("remote_dir") or "").strip()
        return path

    def open_in_folder(self, path: str):
        """Show ``path`` in this terminal: cd in the running shell, or start one there."""
        if not path:
            return
        if self.channel and not self.channel.closed:
            try:
                self.channel.send(f"cd -- {shlex.quote(path)}\n")
            except Exception as e:
                self._write_output(f"\r\nCould not change directory: {e}\r\n")
        else:
            self.start_shell(start_dir=path)

    def cd_to_remote_folder(self):
        if not (self.channel and not self.channel.closed):
            self.start_shell()  # a new shell already starts in the Remote folder
            return
        path = self._remote_folder()
        if path:
            try:
                self.channel.send(f"cd -- {shlex.quote(path)}\n")
            except Exception as e:
                self._write_output(f"\r\nCould not change directory: {e}\r\n")

    def close_shell(self):
        if self.reader_thread:
            self.reader_thread.stop()
            self.reader_thread.wait(400)
            self.reader_thread = None

        if self.channel:
            try:
                self.channel.close()
            except Exception:
                pass
            self.channel = None

        self.lbl_status.setText("💻 <b>SSH Terminal:</b> Disconnected")
        self.lbl_status.setStyleSheet("color: #6c757d;")
        self.btn_connect_term.setText("▶ Start Shell")

    def _on_data_received(self, text: str):
        self._write_output(text)

    def _write_output(self, text: str):
        if self.web_view:
            js = f"window.writeToTerm && window.writeToTerm({json.dumps(text)});"
            self.web_view.page().runJavaScript(js)
        elif hasattr(self, "fallback_edit") and self.fallback_edit:
            self.fallback_edit.insertPlainText(_clean_ansi(text))

    def clear_screen(self):
        if self.web_view:
            self.web_view.page().runJavaScript("window.clearTerm && window.clearTerm();")
        elif hasattr(self, "fallback_edit") and self.fallback_edit:
            self.fallback_edit.clear()

    def _fit_terminal(self):
        if self.web_view:
            self.web_view.page().runJavaScript("reportSize && reportSize();")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_terminal()

    def _open_path_in_remote(self):
        parent_win = self.window()
        if hasattr(parent_win, "remote_pane"):
            parent_win.remote_pane.sync_with_terminal_path()
        else:
            QMessageBox.information(self, "Remote Browser", "Please connect to a cluster or server first.")

    def _open_desktop_terminal(self):
        parent_win = self.window()
        if hasattr(parent_win, "remote_pane"):
            parent_win.remote_pane.open_ssh_terminal_here()
        else:
            QMessageBox.information(self, "Desktop Terminal", "Please connect to a cluster or server first.")
