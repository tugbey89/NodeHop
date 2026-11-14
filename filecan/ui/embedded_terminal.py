import codecs
import os
import re
import json
import shlex
import subprocess
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QStackedWidget, QTextEdit, QMessageBox, QApplication, QMenu
)
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal, QObject, pyqtSlot, QUrl, QUrlQuery
from PyQt6.QtGui import QActionGroup, QColor, QFontDatabase, QIcon, QPixmap

try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWebEngineCore import QWebEngineSettings
    from PyQt6.QtWebChannel import QWebChannel
    WEBENGINE_AVAILABLE = True
except ImportError:
    WEBENGINE_AVAILABLE = False

from filecan.ui import icons, theme
from filecan.ui.async_utils import run_async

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


# Terminal colour schemes: key -> (menu label, background, text). The page holds the full
# 16-colour palettes. "auto" (the default) follows NodeHop's light/dark mode; any other
# choice keeps the terminal in those colours whatever the app theme is (setting
# "terminal_theme").
TERM_SCHEMES = {
    "auto": ("Follow app theme", None, None),
    "light": ("Light (GNOME)", "#ffffff", "#171421"),
    "dark": ("Dark (GNOME)", "#1e1e1e", "#d0cfcc"),
    "ubuntu": ("Ubuntu aubergine", "#300a24", "#ffffff"),
    "solarized_light": ("Solarized light", "#fdf6e3", "#657b83"),
    "solarized_dark": ("Solarized dark", "#002b36", "#839496"),
}
_system_font_cache: Optional[tuple] = None


class _SchemeNotifier(QObject):
    changed = pyqtSignal(str)  # the chosen setting ("auto", "light", ...)


scheme_notifier = _SchemeNotifier()


def terminal_scheme_setting() -> str:
    from filecan.config import ConfigManager
    cfg = ConfigManager._shared  # never create one here (tests, early start)
    key = (cfg.settings.get("terminal_theme") if cfg is not None else None) or "auto"
    return key if key in TERM_SCHEMES else "auto"


def set_terminal_scheme(key: str):
    """Choose the terminal colours for every terminal and remember the choice."""
    if key not in TERM_SCHEMES:
        return
    from filecan.config import ConfigManager
    cfg = ConfigManager.shared()
    cfg.settings["terminal_theme"] = key
    cfg.save_settings()
    scheme_notifier.changed.emit(key)


def _term_scheme() -> str:
    """The colour scheme terminals show now ("auto" resolved)."""
    key = terminal_scheme_setting()
    if key == "auto":
        return "dark" if theme.current().get("name") == "dark" else "light"
    return key


def _term_colors() -> tuple:
    _label, bg, fg = TERM_SCHEMES[_term_scheme()]
    return bg, fg


def fill_scheme_menu(menu: QMenu):
    """Fill ``menu`` with the colour schemes, the current one checked (call on aboutToShow)."""
    menu.clear()
    group = QActionGroup(menu)
    current = terminal_scheme_setting()
    for key, (label, bg, _fg) in TERM_SCHEMES.items():
        act = menu.addAction(label)
        act.setCheckable(True)
        act.setChecked(key == current)
        group.addAction(act)
        if bg:
            pix = QPixmap(14, 14)
            pix.fill(QColor(bg))
            act.setIcon(QIcon(pix))
        act.triggered.connect(lambda _=False, k=key: set_terminal_scheme(k))
        if key == "auto":
            menu.addSeparator()  # below: fixed schemes


def system_mono_font() -> tuple:
    """(family, size in CSS px) of the desktop's monospace font, the one GNOME Terminal
    uses with "system font": e.g. 'Ubuntu Sans Mono 13' -> ('Ubuntu Sans Mono', 17.3)."""
    global _system_font_cache
    if _system_font_cache is not None:
        return _system_font_cache
    family, pt, scale = "", 0.0, 1.0
    try:
        name = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "monospace-font-name"],
                              capture_output=True, text=True, timeout=2).stdout.strip().strip("'")
        m = re.match(r"^(.*?)\s+(\d+(?:\.\d+)?)$", name)
        if m:
            family, pt = m.group(1).strip(), float(m.group(2))
        out = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "text-scaling-factor"],
                             capture_output=True, text=True, timeout=2).stdout.strip()
        scale = float(out) if out else 1.0
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    if not family or pt <= 0:
        f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        family, pt = f.family(), (f.pointSizeF() if f.pointSizeF() > 0 else 11.0)
    # GNOME sizes are points at 96 dpi; the page works in CSS px (1/96 inch)
    px = round(pt * 96 / 72 * (scale if 0.5 <= scale <= 3 else 1.0), 1)
    _system_font_cache = (family, px)
    return _system_font_cache


_live_readers = set()


class TerminalReaderThread(QThread):
    """Background thread reading raw PTY data from SSH channel."""
    data_received = pyqtSignal(str)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel
        self.is_running = True
        # keeps a UTF-8 character split across two reads intact
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def run(self):
        while self.is_running and self.channel and not self.channel.closed:
            try:
                if self.channel.recv_ready():
                    # Drain what has arrived and send it as one piece: one JS call per 4 KB
                    # packet flooded the GUI thread on large outputs (cat, logs, builds)
                    data = self.channel.recv(65536)
                    if not data:
                        break
                    chunks, size = [data], len(data)
                    deadline = time.monotonic() + 0.03
                    while size < 1024 * 1024 and time.monotonic() < deadline:
                        if self.channel.recv_ready():
                            more = self.channel.recv(65536)
                            if not more:
                                break
                            chunks.append(more)
                            size += len(more)
                        else:
                            time.sleep(0.005)
                    self.data_received.emit(self._decoder.decode(b"".join(chunks)))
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
    def __init__(self, sftp_connection, parent=None, side: str = "Remote"):
        super().__init__(parent)
        self.conn = sftp_connection
        self.side = side  # pane this terminal belongs to: "Remote" (right) or "Left" (other computer)
        self.remote_pane = None  # the pane of the same computer in this tab (set by Session)
        self._starting = False
        self._pending_dir: Optional[str] = None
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
        self.top_bar = top_bar  # TerminalSwitcher puts its "which computer" switch first

        self.lbl_status = QLabel("💻 <b>SSH Terminal:</b> Disconnected")
        top_bar.addWidget(self.lbl_status)

        top_bar.addStretch()

        self.btn_connect_term = QPushButton("▶ Start Shell")
        self.btn_connect_term.clicked.connect(lambda: self.start_shell())
        top_bar.addWidget(self.btn_connect_term)

        side = self.side
        self.btn_cd_remote = QPushButton(f"📁 cd to {side} Folder")
        self.btn_cd_remote.setToolTip(f"Change this terminal's directory to the folder shown in the {side} pane")
        self.btn_cd_remote.clicked.connect(self.cd_to_remote_folder)
        top_bar.addWidget(self.btn_cd_remote)

        self.btn_sync_remote = QPushButton(f"📂 Open Path in {side}")
        self.btn_sync_remote.setIcon(icons.icon("compass"))
        self.btn_sync_remote.setToolTip(f"Open this terminal's active working directory in the {side} pane"
                                        + (" (Ctrl+G)" if side == "Remote" else ""))
        self.btn_sync_remote.clicked.connect(self._open_path_in_remote)
        top_bar.addWidget(self.btn_sync_remote)

        self.btn_colors = QPushButton("🎨 Colors")
        self.btn_colors.setToolTip("Terminal colours, independent of the NodeHop theme")
        colors_menu = QMenu(self.btn_colors)
        colors_menu.aboutToShow.connect(lambda m=colors_menu: fill_scheme_menu(m))
        self.btn_colors.setMenu(colors_menu)
        top_bar.addWidget(self.btn_colors)

        self.btn_clear = QPushButton("Clear")
        self.btn_clear.clicked.connect(self.clear_screen)
        top_bar.addWidget(self.btn_clear)

        self.btn_open_external = QPushButton("🖥️ Open in Desktop Terminal")
        self.btn_open_external.setToolTip("Open this session in your desktop terminal emulator (gnome-terminal)")
        self.btn_open_external.clicked.connect(self._open_desktop_terminal)
        top_bar.addWidget(self.btn_open_external)

        layout.addLayout(top_bar)

        # Terminal body. The xterm.js view (a whole Chromium instance) is created only when
        # this terminal is first shown: every connection tab has a terminal, and keeping
        # hidden Chromium views around made switching tabs slow / "Not responding".
        self._body_layout = layout
        self._page_loaded = False
        self._pending_output: list = []
        self.web_view = None
        if WEBENGINE_AVAILABLE:
            self._placeholder = QWidget()
            self._placeholder.setStyleSheet(f"background-color: {_term_colors()[0]};")
            layout.addWidget(self._placeholder, 1)
        else:
            # Fallback for environments without WebEngine
            self.fallback_edit = QTextEdit()
            self.fallback_edit.setReadOnly(True)
            self.fallback_edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            bg, fg = _term_colors()
            self.fallback_edit.setStyleSheet(f"background-color: {bg}; color: {fg};")
            layout.addWidget(self.fallback_edit, 1)
        theme.manager.changed.connect(self._on_theme_changed)  # for "Follow app theme"
        scheme_notifier.changed.connect(self._on_theme_changed)

    def start_shell(self, start_dir: Optional[str] = None):
        """Open an interactive shell. The SSH round-trips (channel, PTY, shell) run in the
        background: over a jump host they can take seconds and used to freeze the window."""
        if not self.conn or not self.conn.is_connected:
            self._write_output("\r\nPlease connect to a cluster or server first.\r\n")
            return
        if self._starting:
            if start_dir:
                self._pending_dir = start_dir  # cd there once the shell is up
            return

        self.close_shell()
        transport = self.conn.get_transport() if hasattr(self.conn, "get_transport") else None
        if transport is None:
            transport = (self.conn.ssh_client.get_transport() if self.conn.ssh_client
                         else self.conn.target_transport)
        if not transport:
            self._write_output("\r\nFailed to access SSH transport.\r\n")
            return

        self._ensure_view()
        init = "export TERM=xterm-256color; export COLORTERM=truecolor"
        start_dir = start_dir or self._remote_folder()
        if start_dir:
            init += f"; cd -- {shlex.quote(start_dir)}"
        self._starting = True
        self._pending_dir = None
        self.lbl_status.setText("💻 <b>SSH Terminal:</b> Starting shell…")
        self.btn_connect_term.setEnabled(False)

        def work():
            channel = transport.open_session(timeout=20)
            channel.get_pty(term="xterm-256color", width=120, height=32)
            channel.invoke_shell()
            channel.send(init + "\n")
            return channel

        def done(channel):
            self._starting = False
            self.btn_connect_term.setEnabled(True)
            if not self.conn.is_connected:
                channel.close()
                return
            self.channel = channel
            self.reader_thread = TerminalReaderThread(self.channel)
            self.reader_thread.data_received.connect(self._on_data_received)
            self.reader_thread.start()

            info = self.conn.current_site_info or {}
            host, user = info.get("host", "remote"), info.get("username", "")
            label = f"{user}@{host}" if user else host
            self.lbl_status.setText(f"💻 <b>SSH Terminal:</b> Connected to {label}")
            self.lbl_status.setStyleSheet("color: #2e7d32;")
            self.btn_connect_term.setText("🔄 Restart Shell")
            if self._pending_dir:
                self.open_in_folder(self._pending_dir)
                self._pending_dir = None
            self._fit_terminal()  # report the real size to the PTY

        def failed(msg):
            self._starting = False
            self.btn_connect_term.setEnabled(True)
            self.lbl_status.setText("💻 <b>SSH Terminal:</b> Disconnected")
            self._write_output(f"\r\nError launching shell: {msg}\r\n")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _remote_folder(self) -> str:
        """Folder currently shown in the Remote pane, else the site's Remote directory."""
        pane = self.remote_pane if self.remote_pane is not None else getattr(self.window(), "remote_pane", None)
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
        reader, self.reader_thread = self.reader_thread, None
        if reader:
            try:
                reader.data_received.disconnect(self._on_data_received)
            except (TypeError, RuntimeError):
                pass
            reader.stop()
            # Never wait here (that froze the window); keep the QThread object alive until its
            # thread ended, a QThread collected while running aborts the application.
            _live_readers.add(reader)
            reader.finished.connect(lambda r=reader: _live_readers.discard(r))
            if reader.isFinished():
                _live_readers.discard(reader)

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

    def _ensure_view(self):
        """Create the xterm.js view on first use."""
        if not WEBENGINE_AVAILABLE or self.web_view is not None:
            return
        mode = _term_scheme()
        bg = _term_colors()[0]
        self.web_view = QWebEngineView()
        self.web_view.setStyleSheet(f"background-color: {bg};")
        self.web_view.page().setBackgroundColor(QColor(bg))  # no flash of another colour
        self.bridge = PyBridge(self)
        self.channel_web = QWebChannel()
        self.channel_web.registerObject("pyBridge", self.bridge)
        self.web_view.page().setWebChannel(self.channel_web)
        self.web_view.loadFinished.connect(self._on_page_loaded)
        family, size = system_mono_font()
        url = QUrl.fromLocalFile(str(ASSETS_DIR / "index.html"))
        query = QUrlQuery()
        query.addQueryItem("theme", mode)
        query.addQueryItem("font", family)
        query.addQueryItem("size", str(size))
        url.setQuery(query)
        self.web_view.load(url)
        self._body_layout.replaceWidget(self._placeholder, self.web_view)
        self._placeholder.deleteLater()

    def _on_theme_changed(self, _pal=None):
        """Show the chosen colour scheme (or the app's light/dark mode with "Follow app theme")."""
        mode = _term_scheme()
        bg, fg = _term_colors()
        if self.web_view is not None:
            self.web_view.setStyleSheet(f"background-color: {bg};")
            self.web_view.page().setBackgroundColor(QColor(bg))
            if self._page_loaded:
                self.web_view.page().runJavaScript(f"window.setTerminalTheme && window.setTerminalTheme('{mode}');")
        elif getattr(self, "_placeholder", None) is not None:
            try:
                self._placeholder.setStyleSheet(f"background-color: {bg};")
            except RuntimeError:
                pass
        if getattr(self, "fallback_edit", None) is not None:
            self.fallback_edit.setStyleSheet(f"background-color: {bg}; color: {fg};")

    def _on_page_loaded(self, ok: bool):
        self._page_loaded = bool(ok)
        pending, self._pending_output = self._pending_output, []
        for text in pending:
            self._write_output(text)
        self._fit_terminal()

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_view()

    def _write_output(self, text: str):
        if WEBENGINE_AVAILABLE and (self.web_view is None or not self._page_loaded):
            self._pending_output.append(text)  # shown once the terminal page has loaded
            return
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
        if self.web_view and self._page_loaded:
            self.web_view.page().runJavaScript("reportSize && reportSize();")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_terminal()

    def _open_path_in_remote(self):
        pane = self.remote_pane if self.remote_pane is not None else getattr(self.window(), "remote_pane", None)
        if pane is not None:
            pane.sync_with_terminal_path()
        else:
            QMessageBox.information(self, "Remote Browser", "Please connect to a cluster or server first.")

    def _open_desktop_terminal(self):
        pane = self.remote_pane if self.remote_pane is not None else getattr(self.window(), "remote_pane", None)
        if pane is not None:
            pane.open_ssh_terminal_here()
        else:
            QMessageBox.information(self, "Desktop Terminal", "Please connect to a cluster or server first.")


class TerminalSwitcher(QWidget):
    """
    The "SSH Terminal" tab: one shell on the server (right side) and, while the left side
    shows another computer, a second shell on that computer. Both keep running; a switch at
    the start of the terminal's header picks the one shown. The switch is only there while
    there is a second computer to choose.
    """

    def __init__(self, server_conn, parent=None):
        super().__init__(parent)
        self.right = EmbeddedTerminalWidget(server_conn, self, side="Remote")
        self.left: Optional[EmbeddedTerminalWidget] = None  # created by set_left_connection()
        self._left_name = ""
        self._right_name = ""
        self._switches = []  # (right button, left button) in each terminal's header
        self.stack = QStackedWidget()
        self.stack.addWidget(self.right)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)
        self._add_switch(self.right)

    # ------------------------------------------------------------ setup
    def set_left_connection(self, host_conn, host_pane):
        """The other computer's connection and pane (the left side of the tab)."""
        self.left = EmbeddedTerminalWidget(host_conn, self, side="Left")
        self.left.remote_pane = host_pane
        self.stack.addWidget(self.left)
        self._add_switch(self.left)
        self.set_left_available(False)

    def _add_switch(self, term: EmbeddedTerminalWidget):
        box = QWidget()
        box.setObjectName("termSwitch")
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 8, 0)
        bl.setSpacing(0)
        b_left = QPushButton()
        b_right = QPushButton()
        for b, which in ((b_left, "left"), (b_right, "right")):
            b.setCheckable(True)
            b.setAutoExclusive(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, w=which: self.show_side(w))
            bl.addWidget(b)
        b_left.setToolTip("Shell on the computer shown on the left side")
        b_right.setToolTip("Shell on the server shown on the right side")
        term.top_bar.insertWidget(0, box)
        self._switches.append((box, b_left, b_right))

    # ------------------------------------------------------------ state
    @property
    def current(self) -> EmbeddedTerminalWidget:
        return self.stack.currentWidget()

    @property
    def showing_left(self) -> bool:
        return self.left is not None and self.current is self.left

    def set_names(self, right: str = None, left: str = None):
        if right is not None:
            self._right_name = right
        if left is not None:
            self._left_name = left
        self._update_switches()

    def set_left_available(self, available: bool, name: str = ""):
        """Show the switch while the left side is another (connected) computer. When it goes
        away, its shell is closed and the server's terminal is shown again."""
        if name:
            self._left_name = name
        self._left_available = bool(available and self.left is not None)
        if not self._left_available:
            if self.left is not None:
                self.left.close_shell()
            self.stack.setCurrentWidget(self.right)
        self._update_switches()

    def show_side(self, which: str):
        """Show the server's ("right") or the other computer's ("left") terminal; starts its
        shell when none is running yet."""
        term = self.left if (which == "left" and getattr(self, "_left_available", False)) else self.right
        self.stack.setCurrentWidget(term)
        self._update_switches()
        if term.conn is not None and term.conn.is_connected and not (term.channel and not term.channel.closed):
            term.start_shell()

    def _update_switches(self):
        avail = getattr(self, "_left_available", False)
        left_on = self.showing_left
        for box, b_left, b_right in self._switches:
            box.setVisible(avail)
            b_left.setText(f"⬅ {self._left_name or 'Left'}")
            b_right.setText(f"{self._right_name or 'Server'} ➡")
            b_left.setChecked(left_on)
            b_right.setChecked(not left_on)
