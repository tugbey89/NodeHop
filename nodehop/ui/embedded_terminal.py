import codecs
from collections import deque
import errno
import getpass
import os
import queue
import select
import shutil
import signal
import socket
import struct
import sys
import threading

try:
    import fcntl
    import termios
    _POSIX_PTY = hasattr(os, "openpty")
except ImportError:
    fcntl = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]
    _POSIX_PTY = False

try:
    from winpty import PTY as _WinPTY  # type: ignore[import-not-found]
    _WIN_PTY = sys.platform == "win32"
except ImportError:
    _WinPTY = None
    _WIN_PTY = False
import re
import json
import math
import shlex
import subprocess
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QStackedWidget, QTextEdit, QMessageBox, QApplication, QMenu
)
from PyQt6.QtCore import Qt, QEvent, QPoint, QThread, QTimer, pyqtSignal, QObject, pyqtSlot, QUrl, QUrlQuery
from PyQt6.QtGui import QActionGroup, QColor, QFontDatabase, QIcon, QPixmap

try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWebEngineCore import QWebEngineSettings
    from PyQt6.QtWebChannel import QWebChannel
    WEBENGINE_AVAILABLE = True
except ImportError:
    WEBENGINE_AVAILABLE = False

from nodehop.ui import icons, theme
from nodehop.ui.async_utils import run_async
from nodehop.ui.shrinking_bar import ShrinkingBar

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
    from nodehop.config import ConfigManager
    cfg = ConfigManager._shared  # never create one here (tests, early start)
    key = (cfg.settings.get("terminal_theme") if cfg is not None else None) or "auto"
    return key if key in TERM_SCHEMES else "auto"


def set_terminal_scheme(key: str):
    """Choose the terminal colours for every terminal and remember the choice."""
    if key not in TERM_SCHEMES:
        return
    from nodehop.config import ConfigManager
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


# ------------------------------------------------------------------ text size
FONT_MIN_PX, FONT_MAX_PX = 8, 40  # (index.html clamps to the same range)
FONT_SETTING = "terminal_font_size"  # CSS px; missing = the desktop's monospace size


class _FontNotifier(QObject):
    changed = pyqtSignal()


font_notifier = _FontNotifier()
_font_save_pending = False


def terminal_font_px() -> float:
    """Text size of every terminal (CSS px): the chosen one, else the desktop's."""
    from nodehop.config import ConfigManager
    cfg = ConfigManager._shared  # never create one here (tests, early start)
    value = cfg.settings.get(FONT_SETTING) if cfg is not None else None
    try:
        px = float(value)
    except (TypeError, ValueError):
        return system_mono_font()[1]
    return min(FONT_MAX_PX, max(FONT_MIN_PX, px))


def set_terminal_font_px(px: Optional[float]):
    """Sets the text size of every terminal; None goes back to the desktop's size."""
    global _font_save_pending
    from nodehop.config import ConfigManager
    cfg = ConfigManager.shared()
    if px is None:
        cfg.settings.pop(FONT_SETTING, None)
    else:
        cfg.settings[FONT_SETTING] = round(min(FONT_MAX_PX, max(FONT_MIN_PX, float(px))), 1)
    font_notifier.changed.emit()
    if not _font_save_pending:  # a held key or a wheel spin: one save at the end
        _font_save_pending = True

        def save():
            global _font_save_pending
            _font_save_pending = False
            cfg.save_settings()
        QTimer.singleShot(600, save)


def step_terminal_font(step: int):
    """+1 larger, -1 smaller (whole px), 0 back to the desktop's size."""
    if step == 0:
        set_terminal_font_px(None)
        return
    cur = terminal_font_px()
    nxt = (math.floor(cur) + 1) if step > 0 else (math.ceil(cur) - 1)
    set_terminal_font_px(nxt)


def fill_font_menu(menu: QMenu):
    """Fill ``menu`` with the text size actions (call on aboutToShow)."""
    menu.clear()
    px = terminal_font_px()
    custom = _settings().get(FONT_SETTING) is not None
    head = menu.addAction(f"Text size: {px:g} px" + ("" if custom else " (desktop default)"))
    head.setEnabled(False)
    menu.addSeparator()
    act_in = menu.addAction("Larger")
    act_in.setShortcut("Ctrl++")
    act_in.setEnabled(px < FONT_MAX_PX)
    act_in.triggered.connect(lambda: step_terminal_font(1))
    act_out = menu.addAction("Smaller")
    act_out.setShortcut("Ctrl+-")
    act_out.setEnabled(px > FONT_MIN_PX)
    act_out.triggered.connect(lambda: step_terminal_font(-1))
    act_reset = menu.addAction("Default size")
    act_reset.setShortcut("Ctrl+0")
    act_reset.setEnabled(custom)
    act_reset.triggered.connect(lambda: step_terminal_font(0))
    # The keys work while the terminal has the focus; shown here as hints only
    for act in (act_in, act_out, act_reset):
        act.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)


def _settings() -> dict:
    from nodehop.config import ConfigManager
    cfg = ConfigManager._shared
    return cfg.settings if cfg is not None else {}


def system_mono_font() -> tuple:
    """(family, size in CSS px) of the desktop's monospace font, e.g. 'Ubuntu Sans Mono 13'
    on GNOME or 'Cascadia Mono' / 'Consolas' on Windows."""
    global _system_font_cache
    if _system_font_cache is not None:
        return _system_font_cache
    family, pt, scale = "", 0.0, 1.0
    if sys.platform == "win32":
        families = set(QFontDatabase.families())
        for preferred in ("Cascadia Mono", "Cascadia Code", "Consolas"):
            if preferred in families:
                family, pt = preferred, 10.5
                break
    elif sys.platform == "darwin":
        families = set(QFontDatabase.families())
        for preferred in ("SF Mono", "Menlo", "Monaco"):
            if preferred in families:
                family, pt = preferred, 12.0
                break
    elif sys.platform.startswith("linux"):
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
        if sys.platform == "win32" and pt < 10.0:
            pt = 10.5
    # Point sizes at 96 dpi -> CSS px (1/96 inch)
    px = round(pt * 96 / 72 * (scale if 0.5 <= scale <= 3 else 1.0), 1)
    _system_font_cache = (family, px)
    return _system_font_cache


_live_readers = set()


class TerminalReaderThread(QThread):
    """Background thread reading raw PTY data from SSH channel."""
    data_received = pyqtSignal(str)
    shell_exited = pyqtSignal()

    def __init__(self, channel, closed_text: str = "SSH Session closed"):
        super().__init__()
        self.channel = channel
        self.closed_text = closed_text
        self.is_running = True
        # keeps a UTF-8 character split across two reads intact
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def run(self):
        while self.is_running and self.channel and not self.channel.closed:
            try:
                if self.channel.recv_ready():
                    # Drain already-buffered bursts together so large outputs (cat, builds)
                    # don't flood the GUI thread, without adding latency to single keystrokes.
                    data = self.channel.recv(65536)
                    if not data:
                        break
                    chunks, size = [data], len(data)
                    if size >= 4096:
                        deadline = time.monotonic() + 0.025
                        while size < 1024 * 1024 and time.monotonic() < deadline:
                            if self.channel.recv_ready():
                                more = self.channel.recv(65536)
                                if not more:
                                    break
                                chunks.append(more)
                                size += len(more)
                            else:
                                time.sleep(0.002)
                    else:
                        while size < 1024 * 1024 and self.channel.recv_ready():
                            more = self.channel.recv(65536)
                            if not more:
                                break
                            chunks.append(more)
                            size += len(more)
                    self.data_received.emit(self._decoder.decode(b"".join(chunks)))
                elif self.channel.exit_status_ready():
                    break
                else:
                    self._wait_for_data(0.2)
            except Exception:
                break
        tail = self._decoder.decode(b"", final=True)
        if tail:
            self.data_received.emit(tail)
        self.data_received.emit(f"\r\n[{self.closed_text}]\r\n")
        if self.is_running:
            self.shell_exited.emit()

    def stop(self):
        self.is_running = False

    def _wait_for_data(self, timeout: float):
        """Sleeps until output arrives (or ``timeout``): an idle terminal used to wake up 100
        times a second to poll for it."""
        ch = self.channel
        if getattr(type(ch), "wait_ready", None) is not None:  # local shells (not test doubles)
            ch.wait_ready(timeout)
            return
        try:
            select.select([ch], [], [], timeout)  # paramiko channels can be selected on
        except (OSError, ValueError, TypeError):
            time.sleep(0.01)


class _ChannelWriter:
    """Dedicated background writer for a terminal channel so typing, pasting, and resizing
    never block the GUI thread and large pastes are never silently truncated."""

    def __init__(self, channel):
        self.channel = channel
        self._q: "queue.Queue" = queue.Queue()
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="nodehop-term-write", daemon=True)
        self._thread.start()

    def send(self, data: str):
        if not self._stop and data:
            self._q.put(("data", data))

    def resize(self, width: int, height: int):
        if not self._stop:
            self._q.put(("resize", (max(20, int(width)), max(5, int(height)))))

    def stop(self):
        self._stop = True
        self._q.put(("stop", None))

    def _run(self):
        ch = self.channel
        while not self._stop:
            try:
                kind, payload = self._q.get(timeout=0.5)
            except queue.Empty:
                if ch is None or ch.closed:
                    break
                continue
            if kind == "stop" or ch is None or ch.closed:
                break
            try:
                if kind == "resize":
                    w, h = payload
                    ch.resize_pty(width=w, height=h)
                elif kind == "data":
                    if hasattr(ch, "sendall"):
                        ch.sendall(payload.encode("utf-8"))
                    else:
                        ch.send(payload)
            except Exception:
                break


class _TerminalKeyGuard(QObject):
    """
    Ctrl+<letter> belongs to the shell while the terminal has the focus, as in a desktop
    terminal (Ctrl+W deletes a word, Ctrl+L clears, Ctrl+D ends input, Ctrl+R searches...),
    instead of firing the window's shortcuts with the same keys (close tab, ...). Shortcuts
    with Shift / Alt still work, and Ctrl+G ("jump to the terminal's folder") is kept for the
    window since it is meant to be pressed from the terminal.
    """
    KEEP_FOR_WINDOW = {Qt.Key.Key_G}
    _instance = None

    @classmethod
    def install(cls):
        app = QApplication.instance()
        if cls._instance is None and app is not None:
            cls._instance = cls(app)
            app.installEventFilter(cls._instance)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.ShortcutOverride and isinstance(obj, QWidget):
            if (event.modifiers() == Qt.KeyboardModifier.ControlModifier
                    and Qt.Key.Key_A.value <= event.key() <= Qt.Key.Key_Z.value
                    and event.key() not in {k.value for k in self.KEEP_FOR_WINDOW}
                    and self._in_terminal_view(obj)):
                event.accept()  # the key goes to the terminal, not to a shortcut
                return True
        return False

    @staticmethod
    def _in_terminal_view(w) -> bool:
        view = None
        while w is not None:
            if WEBENGINE_AVAILABLE and isinstance(w, QWebEngineView):
                view = w
            elif isinstance(w, EmbeddedTerminalWidget):
                return view is not None and view is w.web_view
            w = w.parentWidget()
        return False


class PyBridge(QObject):
    """Bridge communicating between JavaScript xterm.js and Python paramiko SSH channel."""
    def __init__(self, widget: 'EmbeddedTerminalWidget'):
        super().__init__()
        self.widget = widget

    @pyqtSlot(str)
    def on_input(self, data: str):
        self.widget._send_input(data)

    @pyqtSlot(int, int)
    def on_resize(self, cols: int, rows: int):
        self.widget._send_resize(cols, rows)

    @pyqtSlot()
    def paste_clipboard(self):
        cb = QApplication.clipboard()
        text = cb.text()
        if not text:
            return
        if self.widget.web_view is not None and self.widget._page_loaded:
            # Route through xterm.js term.paste() so bracketed paste mode is respected
            js = f"window.pasteToTerm && window.pasteToTerm({json.dumps(text)});"
            self.widget.web_view.page().runJavaScript(js)
        else:
            self.widget._send_input(text)

    @pyqtSlot(str)
    def copy_text(self, text: str):
        if text:
            QApplication.clipboard().setText(text)

    @pyqtSlot(int)
    def change_font_size(self, step: int):
        """Ctrl++ / Ctrl+- / Ctrl+0 or Ctrl+wheel in the terminal: +1, -1, 0 = default."""
        step_terminal_font(max(-1, min(1, int(step))))

    @pyqtSlot(int, int, str)
    def show_context_menu(self, x: int, y: int, selection: str):
        # Shown after the web channel call returns, so the page is not kept waiting on the menu
        QTimer.singleShot(0, lambda: self.widget.show_context_menu(QPoint(x, y), selection))


class EmbeddedTerminalWidget(QWidget):
    """
    Ubuntu GNOME-grade full-featured integrated SSH terminal powered by xterm.js
    and QWebEngineView. Provides true terminal emulation with 256 colors, syntax
    highlighting (vim, nano), command line path coloring, Tab completion, and automatic PTY resizing.
    """
    TITLE = "SSH Terminal"
    CLOSED_TEXT = "SSH Session closed"
    MAX_PENDING = 2 * 1024 * 1024  # output kept (characters) until the terminal page has loaded

    def __init__(self, sftp_connection, parent=None, side: str = "Remote"):
        super().__init__(parent)
        self.conn = sftp_connection
        self.side = side  # pane this terminal belongs to: "Remote" (right) or "Left" (other computer)
        self.remote_pane = None  # the pane of the same computer in this tab (set by Session)
        self._starting = False
        self._shell_gen = 0
        self._pending_dir: Optional[str] = None
        self.channel = None
        self._writer: Optional[_ChannelWriter] = None
        self.reader_thread: Optional[TerminalReaderThread] = None
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(80)
        self._fit_timer.timeout.connect(self._fit_terminal)

        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Header controls
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        self.top_bar = top_bar  # TerminalSwitcher puts its "which computer" switch first

        self.lbl_status = QLabel()
        self.header = ShrinkingBar(self, top_bar, self.lbl_status)  # texts shrink when narrow
        self._set_status("Disconnected")
        top_bar.addWidget(self.lbl_status, 1)  # (takes the free room between the buttons)
        top_bar.addStretch()  # (the free room while the status text is hidden)

        self.btn_connect_term = QPushButton()
        self.btn_connect_term.setToolTip("Start / restart the shell")
        self._set_label(self.btn_connect_term, "▶ Start Shell", "▶ Start", "▶")
        self.btn_connect_term.clicked.connect(lambda: self.start_shell())
        top_bar.addWidget(self.btn_connect_term)

        side = self.side
        self.btn_cd_remote = QPushButton()
        self._set_label(self.btn_cd_remote, f"📁 cd to {side} Folder", "📁 cd Folder", "📁")
        self.btn_cd_remote.setToolTip(f"Change this terminal's directory to the folder shown in the {side} pane")
        self.btn_cd_remote.clicked.connect(self.cd_to_remote_folder)
        top_bar.addWidget(self.btn_cd_remote)

        self.btn_sync_remote = QPushButton()
        self._set_label(self.btn_sync_remote, f"📂 Open Path in {side}", "📂 Open Path", "📂")
        self.btn_sync_remote.setIcon(icons.icon("compass"))
        self.btn_sync_remote.setToolTip(f"Open this terminal's active working directory in the {side} pane"
                                        + (" (Ctrl+G)" if side == "Remote" else ""))
        self.btn_sync_remote.clicked.connect(self._open_path_in_remote)
        top_bar.addWidget(self.btn_sync_remote)

        self.btn_colors = QPushButton()
        self._set_label(self.btn_colors, "🎨 Colors", "🎨 Colors", "🎨")
        self.btn_colors.setToolTip("Terminal colours, independent of the NodeHop theme")
        colors_menu = QMenu(self.btn_colors)
        colors_menu.aboutToShow.connect(lambda m=colors_menu: fill_scheme_menu(m))
        self.btn_colors.setMenu(colors_menu)
        top_bar.addWidget(self.btn_colors)

        self.btn_font = QPushButton()
        self._set_label(self.btn_font, "🔠 Text Size", "🔠 Size", "🔠")
        self.btn_font.setToolTip("Terminal text size (Ctrl++ / Ctrl+- / Ctrl+0, or Ctrl+mouse wheel "
                                 "in the terminal)")
        font_menu = QMenu(self.btn_font)
        font_menu.aboutToShow.connect(lambda m=font_menu: fill_font_menu(m))
        self.btn_font.setMenu(font_menu)
        top_bar.addWidget(self.btn_font)

        self.btn_clear = QPushButton()
        self.btn_clear.setToolTip("Clear the terminal screen")
        self._set_label(self.btn_clear, "Clear", "Clear", "🧹")
        self.btn_clear.clicked.connect(self.clear_screen)
        top_bar.addWidget(self.btn_clear)

        self.btn_open_external = QPushButton()
        self._set_label(self.btn_open_external, "🖥️ Open in Desktop Terminal", "🖥️ Desktop Terminal", "🖥️")
        self.btn_open_external.setToolTip("Open this session in your desktop terminal emulator")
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
        font_notifier.changed.connect(self._on_font_changed)
        self._on_font_changed()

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
        start_dir = start_dir or self._remote_folder()
        work = self._channel_opener(start_dir)
        if work is None:
            return

        self._ensure_view()
        self._starting = True
        self._pending_dir = None
        gen = self._shell_gen
        self._set_status("Starting shell…")
        self.btn_connect_term.setEnabled(False)

        def done(channel):
            if gen != self._shell_gen:
                try:
                    channel.close()
                except Exception:
                    pass
                return
            self._starting = False
            self.btn_connect_term.setEnabled(True)
            if not self.conn.is_connected:
                try:
                    channel.close()
                except Exception:
                    pass
                self._set_status("Disconnected")
                return
            self.channel = channel
            self._writer = _ChannelWriter(self.channel)
            self.reader_thread = TerminalReaderThread(self.channel, self.CLOSED_TEXT)
            self.reader_thread.data_received.connect(self._on_data_received)
            self.reader_thread.shell_exited.connect(self._on_shell_exited)
            self.reader_thread.start()

            info = self.conn.current_site_info or {}
            host, user = info.get("host", "remote"), info.get("username", "")
            label = f"{user}@{host}" if user else host
            self._set_status(f"Connected to {label}")
            self.lbl_status.setStyleSheet("color: #2e7d32;")
            self._set_label(self.btn_connect_term, "🔄 Restart Shell", "🔄 Restart", "🔄")
            if self._pending_dir:
                self.open_in_folder(self._pending_dir)
                self._pending_dir = None
            self._fit_terminal()  # report the real size to the PTY

        def failed(msg):
            if gen != self._shell_gen:
                return
            self._starting = False
            self.btn_connect_term.setEnabled(True)
            self._set_status("Disconnected")
            self._write_output(f"\r\nError launching shell: {msg}\r\n")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _channel_opener(self, start_dir: str):
        """A function (run in the background) that opens the shell channel and returns it,
        or None when it cannot be started (the reason is written to the terminal)."""
        transport = self.conn.get_transport() if hasattr(self.conn, "get_transport") else None
        if transport is None:
            transport = (self.conn.ssh_client.get_transport() if self.conn.ssh_client
                         else self.conn.target_transport)
        if not transport:
            self._write_output("\r\nFailed to access SSH transport.\r\n")
            return None
        init = "export TERM=xterm-256color; export COLORTERM=truecolor"
        if start_dir:
            init += f"; cd -- {shlex.quote(start_dir)}"

        def work():
            channel = self.conn.open_session(20, transport)
            channel.get_pty(term="xterm-256color", width=120, height=32)
            channel.invoke_shell()
            channel.send(init + "\n")
            return channel
        return work

    def _remote_folder(self) -> str:
        """Folder currently shown in the Remote pane, else the site's Remote directory."""
        pane = self.remote_pane if self.remote_pane is not None else getattr(self.window(), "remote_pane", None)
        path = (getattr(pane, "current_path", "") or "").strip() if pane is not None else ""
        if not path and self.conn is not None:
            path = ((getattr(self.conn, "current_site_info", None) or {}).get("remote_dir") or "").strip()
        return path

    def _send_input(self, data: str):
        if self._writer is not None and self.channel and not self.channel.closed:
            self._writer.send(data)

    def _send_resize(self, cols: int, rows: int):
        if self._writer is not None and self.channel and not self.channel.closed:
            self._writer.resize(cols, rows)

    def _on_shell_exited(self):
        """Called when the shell exits on its own (exit / Ctrl+D): reap process and reset UI."""
        self.close_shell()

    def open_in_folder(self, path: str):
        """Show ``path`` in this terminal: cd in the running shell, or start one there."""
        if not path:
            return
        if self.channel and not self.channel.closed:
            self._send_input(self._format_cd_command(path))
        else:
            self.start_shell(start_dir=path)

    def _format_cd_command(self, path: str) -> str:
        return f"cd -- {shlex.quote(path)}\n"

    def cd_to_remote_folder(self):
        if not (self.channel and not self.channel.closed):
            self.start_shell()  # a new shell already starts in the Remote folder
            return
        path = self._remote_folder()
        if path:
            self._send_input(self._format_cd_command(path))

    def close_shell(self):
        self._shell_gen += 1
        self._starting = False
        self._pending_dir = None
        self.btn_connect_term.setEnabled(True)
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.stop()
        reader, self.reader_thread = self.reader_thread, None
        if reader:
            try:
                reader.data_received.disconnect(self._on_data_received)
            except (TypeError, RuntimeError):
                pass
            try:
                reader.shell_exited.disconnect(self._on_shell_exited)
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

        self._set_status("Disconnected")
        self.lbl_status.setStyleSheet("color: #6c757d;")
        self._set_label(self.btn_connect_term, "▶ Start Shell", "▶ Start", "▶")

    def _on_data_received(self, text: str):
        self._write_output(text)

    def _ensure_view(self):
        """Create the xterm.js view on first use."""
        if not WEBENGINE_AVAILABLE or self.web_view is not None:
            return
        mode = _term_scheme()
        bg = _term_colors()[0]
        self.web_view = QWebEngineView()
        _TerminalKeyGuard.install()  # Ctrl+W, Ctrl+L, ... go to the shell, not to the window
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
        query.addQueryItem("size", f"{terminal_font_px():g}")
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

    def _on_font_changed(self):
        """Show the terminal text size chosen for every terminal (see set_terminal_font_px)."""
        px = terminal_font_px()
        if self.web_view is not None:
            if self._page_loaded:
                family = system_mono_font()[0]
                self.web_view.page().runJavaScript(
                    f"window.setTerminalFont && window.setTerminalFont({json.dumps(family)}, {px:g});")
        elif getattr(self, "fallback_edit", None) is not None:
            font = self.fallback_edit.font()
            font.setPixelSize(max(1, round(px)))
            self.fallback_edit.setFont(font)

    def _on_page_loaded(self, ok: bool):
        self._page_loaded = bool(ok)
        if self._page_loaded:
            self._on_theme_changed()  # re-apply in case theme changed while index.html loaded
            self._on_font_changed()  # ...or the text size
        pending, self._pending_output = self._pending_output, []
        self._pending_size = 0
        for text in pending:
            self._write_output(text)
        self._fit_terminal()

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_view()

    def _write_output(self, text: str):
        if WEBENGINE_AVAILABLE and (self.web_view is None or not self._page_loaded):
            self._pending_output.append(text)  # shown once the terminal page has loaded
            self._pending_size = getattr(self, "_pending_size", 0) + len(text)
            while self._pending_size > self.MAX_PENDING and len(self._pending_output) > 1:
                self._pending_size -= len(self._pending_output.pop(0))  # a page that never loads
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

    def show_context_menu(self, pos: QPoint, selection: str):
        """Right-click menu of the terminal, like GNOME Terminal's."""
        if self.web_view is None:
            return
        muted = theme.current()["text_muted"]
        menu = QMenu(self)
        act_copy = menu.addAction(icons.icon("copy", muted), "Copy")
        act_copy.setShortcut("Ctrl+C" if sys.platform == "darwin" else "Ctrl+Shift+C")
        act_copy.setEnabled(bool(selection))
        act_copy.triggered.connect(lambda: self.bridge.copy_text(selection))
        act_paste = menu.addAction(icons.icon("paste", muted), "Paste")
        act_paste.setShortcut("Ctrl+V" if sys.platform == "darwin" else "Ctrl+Shift+V")
        act_paste.setEnabled(bool(QApplication.clipboard().text()))
        act_paste.triggered.connect(self.bridge.paste_clipboard)
        menu.addSeparator()
        act_all = menu.addAction(icons.icon("select-all", muted), "Select All")
        act_all.triggered.connect(
            lambda: self.web_view.page().runJavaScript("window.selectAllTerm && window.selectAllTerm();"))
        act_clear = menu.addAction(icons.icon("broom", muted), "Clear")
        act_clear.triggered.connect(self.clear_screen)
        menu.addSeparator()
        size_menu = menu.addMenu("Text size")
        fill_font_menu(size_menu)
        menu.aboutToHide.connect(self._refocus_terminal)
        menu.exec(self.web_view.mapToGlobal(pos))

    def _refocus_terminal(self):
        if self.web_view is not None and self._page_loaded:
            self.web_view.setFocus()
            self.web_view.page().runJavaScript("window.focusTerm && window.focusTerm();")

    def _fit_terminal(self):
        if self.web_view and self._page_loaded and self.isVisible():
            self.web_view.page().runJavaScript("reportSize && reportSize();")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.web_view and self._page_loaded and self.isVisible():
            self._fit_timer.start()

    # ------------------------------------------------------------ header that fits
    def _set_status(self, text: str):
        self.header.set_status(f"💻 <b>{self.TITLE}:</b> {text}", f"{self.TITLE}: {text}")

    def _set_label(self, btn: QPushButton, full: str, short: str, tiny: str):
        """Full / short / icon-only texts of a header button (shown by the width)."""
        self.header.set_label(btn, full, short, tiny)

    def fit_header(self):
        self.header.fit()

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


class LocalPtyChannel:
    """A shell on this computer in a pseudo-terminal, with the bits of paramiko's Channel
    API the terminal uses (send, recv, resize_pty, ...)."""

    def __init__(self, cwd: str, cols: int = 120, rows: int = 32):
        if not _POSIX_PTY:
            raise RuntimeError("Local terminal PTY is only supported on POSIX systems (Linux/macOS).")
        default_shell = "/bin/zsh" if sys.platform == "darwin" else "/bin/bash"
        shell = os.environ.get("SHELL") or default_shell
        if not os.access(shell, os.X_OK):
            shell = "/bin/sh"
        env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor")
        # NodeHop may run from its own virtualenv: the user's shell should not
        venv = env.pop("VIRTUAL_ENV", None)
        if venv:
            env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                          if not p.startswith(venv))
            env.pop("VIRTUAL_ENV_PROMPT", None)
        for key in ("QT_QPA_PLATFORM", "QTWEBENGINE_CHROMIUM_FLAGS", "PYTHONPATH"):
            env.pop(key, None)
        master, slave = os.openpty()
        self.fd = master
        self._fd_lock = threading.Lock()
        self.closed = False
        self.resize_pty(cols, rows)
        # Own session with the PTY as controlling terminal (job control, Ctrl+C).
        # On Linux "setsid -c" does this; on macOS (no setsid binary), use os.setsid + TIOCSCTTY.
        use_setsid = bool(shutil.which("setsid"))
        cmd = ["setsid", "-c", shell] if use_setsid else [shell]

        def _attach_ctty():
            os.setsid()
            if fcntl is not None and termios is not None and hasattr(termios, "TIOCSCTTY"):
                try:
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
                except OSError:
                    pass

        popen_kwargs = dict(stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env, close_fds=True)
        if not use_setsid:
            popen_kwargs["preexec_fn"] = _attach_ctty
        try:
            self.proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception:
            os.close(master)
            raise
        finally:
            os.close(slave)

    def send(self, data: str):
        buf = data.encode("utf-8")
        while buf:
            with self._fd_lock:
                if self.closed or self.fd < 0:
                    return
                n = os.write(self.fd, buf)
            buf = buf[n:]

    def recv_ready(self) -> bool:
        with self._fd_lock:
            if self.closed or self.fd < 0:
                return False
            try:
                return bool(select.select([self.fd], [], [], 0)[0])
            except (OSError, ValueError):
                return False

    def wait_ready(self, timeout: float):
        fd = self.fd
        if self.closed or fd < 0:
            time.sleep(timeout)
            return
        try:
            select.select([fd], [], [], timeout)
        except (OSError, ValueError):
            pass  # closed meanwhile

    def recv(self, n: int) -> bytes:
        with self._fd_lock:
            if self.closed or self.fd < 0:
                return b""
            try:
                return os.read(self.fd, n)
            except OSError as e:
                if e.errno in (errno.EIO, errno.EBADF):  # the shell has exited or FD closed
                    return b""
                raise

    def exit_status_ready(self) -> bool:
        return self.proc.poll() is not None if hasattr(self, "proc") else False

    def resize_pty(self, width: int = 80, height: int = 24):
        with self._fd_lock:
            if not self.closed and self.fd >= 0 and _POSIX_PTY:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))

    def cwd(self) -> str:
        """The shell's current folder."""
        if sys.platform == "darwin":
            try:
                out = subprocess.check_output(
                    ["lsof", "-a", "-p", str(self.proc.pid), "-d", "cwd", "-Fn"],
                    text=True, encoding="utf-8", errors="replace", timeout=2,
                    stderr=subprocess.DEVNULL,
                )
                for line in out.splitlines():
                    if line.startswith("n") and len(line) > 1:
                        return line[1:]
            except (OSError, subprocess.SubprocessError):
                return ""
            return ""
        try:
            return os.readlink(f"/proc/{self.proc.pid}/cwd")
        except OSError:
            return ""

    def close(self):
        with self._fd_lock:
            if self.closed:
                return
            self.closed = True
            fd, self.fd = self.fd, -1
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        proc = self.proc
        try:
            if hasattr(os, "killpg") and hasattr(signal, "SIGHUP"):
                os.killpg(proc.pid, signal.SIGHUP)  # the shell leads its own session / process group
            else:
                proc.terminate()
        except OSError:
            pass

        def reap():  # never leave a zombie; never block the window
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    if hasattr(os, "killpg") and hasattr(signal, "SIGKILL"):
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except OSError:
                    pass
                proc.wait()
        threading.Thread(target=reap, name="nodehop-local-shell-reap", daemon=True).start()


class WinPtyChannel:
    """A Windows local shell (PowerShell / cmd) in ConPTY via pywinpty.PTY, matching the
    paramiko Channel methods the embedded terminal uses without opening loopback sockets."""

    _OSC99_RE = re.compile(r"\x1b\]9;9;([^\x07\x1b]+)(?:\x07|\x1b\\)")
    _PS_PROMPT_RE = re.compile(r"(?:^|\n)PS ([A-Za-z]:\\[^\r\n>]+)>")

    def __init__(self, cwd: str, cols: int = 120, rows: int = 32):
        if not _WIN_PTY or _WinPTY is None:
            raise RuntimeError(
                "Windows local terminal requires 'pywinpty'. Install it with: pip install pywinpty"
            )
        shell = shutil.which("pwsh") or shutil.which("powershell") or os.environ.get("COMSPEC") or "cmd.exe"
        self.is_powershell = os.path.basename(shell).lower() in ("pwsh.exe", "pwsh", "powershell.exe", "powershell")
        env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor")
        venv = env.pop("VIRTUAL_ENV", None)
        if venv:
            venv_cf = os.path.normcase(os.path.normpath(venv))
            env["PATH"] = os.pathsep.join(
                p for p in env.get("PATH", "").split(os.pathsep)
                if not os.path.normcase(os.path.normpath(p)).startswith(venv_cf)
            )
            env.pop("VIRTUAL_ENV_PROMPT", None)
        for key in ("QT_QPA_PLATFORM", "QTWEBENGINE_CHROMIUM_FLAGS", "PYTHONPATH"):
            env.pop(key, None)

        self._cwd = os.path.normpath(cwd) if cwd and os.path.isdir(cwd) else os.path.expanduser("~")
        self._lock = threading.Lock()
        self._buf: deque = deque()
        self._data_ev = threading.Event()  # set while _buf holds data (or the shell ended)
        self.closed = False
        self._eof = False

        env_block = "\0".join(f"{k}={v}" for k, v in env.items()) + "\0"
        self._pty = _WinPTY(max(20, int(cols)), max(5, int(rows)))
        if self.is_powershell:
            self._pty.spawn(shell, cwd=self._cwd, env=env_block, cmdline="-NoLogo")
        else:
            self._pty.spawn(shell, cwd=self._cwd, env=env_block)
        self._pump = threading.Thread(target=self._read_loop, name="nodehop-winpty-read", daemon=True)
        self._pump.start()

    def _read_loop(self):
        while not self.closed:
            try:
                chunk = self._pty.read(blocking=True)
            except Exception:
                break
            if chunk:
                text = chunk if isinstance(chunk, str) else chunk.decode("utf-8", errors="replace")
                self._track_cwd(text)
                raw = text.encode("utf-8", errors="replace")
                with self._lock:
                    self._buf.append(raw)
                    self._data_ev.set()
            if self._pty.iseof() or not self._pty.isalive():
                break
            if not chunk:
                time.sleep(0.01)
        self._eof = True
        self._data_ev.set()

    def _track_cwd(self, text: str):
        for m in self._OSC99_RE.finditer(text):
            cand = m.group(1).strip()
            if cand and os.path.isdir(cand):
                self._cwd = os.path.normpath(cand)
        if self.is_powershell and "PS " in text:
            clean = _clean_ansi(text).replace("\r", "")
            for m in self._PS_PROMPT_RE.finditer(clean):
                cand = m.group(1).strip()
                if cand and os.path.isdir(cand):
                    self._cwd = os.path.normpath(cand)

    def send(self, data: str):
        if self.closed or not data:
            return
        with self._lock:
            if self.closed:
                return
            self._pty.write(data)

    def sendall(self, data: bytes):
        self.send(data.decode("utf-8", errors="replace"))

    def recv_ready(self) -> bool:
        with self._lock:
            return bool(self._buf)

    def wait_ready(self, timeout: float):
        self._data_ev.wait(timeout)

    def recv(self, n: int) -> bytes:
        with self._lock:
            if not self._buf:
                return b""
            chunk = self._buf.popleft()
            if len(chunk) > n:
                self._buf.appendleft(chunk[n:])
                return chunk[:n]
            if not self._buf and not self._eof:
                self._data_ev.clear()
            return chunk

    def exit_status_ready(self) -> bool:
        if self._eof:
            return True
        try:
            return self._pty.iseof() or not self._pty.isalive()
        except Exception:
            return True

    def resize_pty(self, width: int = 80, height: int = 24):
        if self.closed:
            return
        try:
            self._pty.set_size(max(20, int(width)), max(5, int(height)))
        except Exception:
            pass

    def cwd(self) -> str:
        return self._cwd

    def close(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            self._eof = True
        pty = self._pty

        def _shutdown():
            try:
                pty.cancel_io()
            except Exception:
                pass
            try:
                if pty.isalive() and pty.pid:
                    os.kill(pty.pid, signal.SIGTERM)
            except OSError:
                pass

        threading.Thread(target=_shutdown, name="nodehop-winpty-close", daemon=True).start()


class _ThisComputer:
    """Stands in for an SSH connection in the local terminal."""
    is_connected = True

    def __init__(self):
        self.current_site_info = {"host": socket.gethostname(), "username": getpass.getuser()}


class LocalTerminalWidget(EmbeddedTerminalWidget):
    """The terminal for this computer (left side), same look and buttons as the SSH one."""
    TITLE = "Terminal"
    CLOSED_TEXT = "Shell exited"

    def __init__(self, parent=None):
        super().__init__(_ThisComputer(), parent, side="Local")
        self.btn_open_external.setToolTip("Open your desktop terminal in this shell's folder")

    def _channel_opener(self, start_dir: str):
        folder = start_dir if start_dir and os.path.isdir(start_dir) else os.path.expanduser("~")
        if sys.platform == "win32":
            return lambda: WinPtyChannel(folder)
        return lambda: LocalPtyChannel(folder)

    def _format_cd_command(self, path: str) -> str:
        ch = self.channel
        if isinstance(ch, WinPtyChannel):
            norm = os.path.normpath(path)
            if ch.is_powershell:
                escaped = norm.replace("'", "''")
                return f"Set-Location -LiteralPath '{escaped}'\r"
            return f'cd /d "{norm}"\r'
        return super()._format_cd_command(path)

    def _shell_cwd(self) -> str:
        ch = self.channel
        if isinstance(ch, (LocalPtyChannel, WinPtyChannel)) and not ch.closed:
            return ch.cwd()
        return ""

    def _open_path_in_remote(self):
        path = self._shell_cwd()
        if path and self.remote_pane is not None:
            self.remote_pane.navigate_to(path)
        elif not path:
            QMessageBox.information(self, "Terminal", "Start the shell first.")

    def _open_desktop_terminal(self):
        from nodehop.ui.local_pane import open_local_desktop_terminal
        folder = self._shell_cwd() or getattr(self.remote_pane, "current_path", "") or os.path.expanduser("~")
        if not open_local_desktop_terminal(folder):
            QMessageBox.information(self, "Terminal", "No supported terminal emulator was found.")


class TerminalSwitcher(QWidget):
    """
    The "SSH Terminal" tab: one shell on the server (right side) and, while the left side
    shows another computer, a second shell on that computer. Both keep running; a switch at
    the start of the terminal's header picks the one shown. While the left side shows this
    computer, the left choice is a local shell instead.
    """

    def __init__(self, server_conn, parent=None):
        super().__init__(parent)
        self.right = EmbeddedTerminalWidget(server_conn, self, side="Remote")
        self.left: Optional[EmbeddedTerminalWidget] = None  # created by set_left_connection()
        self.local: Optional["LocalTerminalWidget"] = None  # this computer, by set_local_pane()
        self._left_available = False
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

    def set_local_pane(self, local_pane):
        """A shell on this computer, for the left side while it shows this computer."""
        self.local = LocalTerminalWidget(self)
        self.local.remote_pane = local_pane
        self.stack.addWidget(self.local)
        self._add_switch(self.local)
        self._update_switches()

    def close_all(self):
        for term in (self.right, self.left, self.local):
            if term is not None:
                term.close_shell()

    def _add_switch(self, term: EmbeddedTerminalWidget):
        b_left = QPushButton()
        b_right = QPushButton()
        for b, which in ((b_left, "left"), (b_right, "right")):
            b.setCheckable(True)
            b.setAutoExclusive(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, w=which: self.show_side(w))
        b_left.setToolTip("Shell on the computer shown on the left side (this computer or the other one)")
        b_right.setToolTip("Shell on the server shown on the right side")
        term.top_bar.insertWidget(0, b_left)
        term.top_bar.insertWidget(1, b_right)
        term.top_bar.insertSpacing(2, 8)
        self._switches.append((b_left, b_right))

    # ------------------------------------------------------------ state
    @property
    def current(self) -> EmbeddedTerminalWidget:
        return self.stack.currentWidget()

    @property
    def left_term(self) -> Optional[EmbeddedTerminalWidget]:
        """Terminal of the computer on the left: the other computer while it is shown there,
        else this computer."""
        return self.left if self._left_available else self.local

    @property
    def showing_left(self) -> bool:
        return self.current is not self.right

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
        was = self._left_available
        self._left_available = bool(available and self.left is not None)
        if not self._left_available and self.left is not None and (was or self.left.channel):
            self.left.close_shell()
        if self._left_available != was and self.showing_left:
            self.show_side("left")  # stay on the left side: now this computer / the other one
        elif self.current is not self.right and self.current is not self.left_term:
            self.stack.setCurrentWidget(self.right)
        self._update_switches()

    def show_side(self, which: str):
        """Show the server's ("right") or the other computer's ("left") terminal; starts its
        shell when none is running yet."""
        term = (self.left_term if which == "left" else None) or self.right
        self.stack.setCurrentWidget(term)
        self._update_switches()
        if term.conn is not None and term.conn.is_connected and not (term.channel and not term.channel.closed):
            term.start_shell()

    def _update_switches(self):
        avail = self.left_term is not None
        left_on = self.showing_left
        left_name = (self._left_name or "Left") if self._left_available else "This Computer"
        for b_left, b_right in self._switches:
            b_left.setVisible(avail)
            b_right.setVisible(avail)
            b_left.setText("⬅ Left")
            b_right.setText("Right ➡")
            b_left.setToolTip(f"Shell on the left side: {left_name}")
            b_right.setToolTip(f"Shell on the right side: {self._right_name or 'Server'}")
            for b in (b_left, b_right):  # never squeezed by the other header buttons
                b.ensurePolished()
                b.setMinimumWidth(b.sizeHint().width() + 8)  # (+ room for the bold checked state)
            b_left.setChecked(left_on)
            b_right.setChecked(not left_on)
        for term in (self.right, self.left, self.local):  # the switch takes header room
            if term is not None:
                term.fit_header()
