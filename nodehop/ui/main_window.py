import gc
import os
import posixpath
import re
import stat
import time
import weakref
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QByteArray, QEvent, QObject, QRectF, Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QColor, QIcon, QKeySequence, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu,
    QMessageBox, QPushButton, QSizePolicy, QStatusBar, QTabWidget, QToolButton, QVBoxLayout,
    QWidget
)

from nodehop.config import ConfigManager
from nodehop.sftp_engine import SftpConnection
from nodehop.transfer_manager import local_name_for
from nodehop.ui import auth_prompt, brand, icons, theme
from nodehop.ui.async_utils import run_async, wait_for_all
from nodehop.ui.file_table import make_icon_button, repeated_names, retint_buttons
from nodehop.ui.session import Session
from nodehop.ui.toast import NotificationHistoryPopup, ToastManager
from nodehop.ui.onboarding_tour import OnboardingTour
from nodehop.ui.site_manager_dialog import SiteManagerDialog
from nodehop.ui.slurm_dialog import HpcToolsDialog

APP_VERSION = "1.6.0"
BASE_DIR = Path(__file__).resolve().parents[2]


class _BookmarkKey(QObject):
    """Ctrl+B opens the bookmarks of the pane in use from anywhere in the window (the pane
    with the focus, else the one used last, else the server's), not only while a pane has
    the focus. Inside the terminal Ctrl+B stays the shell's (cursor back / tmux)."""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.window = window
        self._last_pane = None
        app = QApplication.instance()
        app.installEventFilter(self)
        app.focusChanged.connect(self._on_focus)

    @staticmethod
    def _pane_of(w):
        from nodehop.ui.file_table import BrowserPane
        while w is not None and not isinstance(w, BrowserPane):
            w = w.parentWidget()
        return w

    @staticmethod
    def _in_terminal(w) -> bool:
        from nodehop.ui.embedded_terminal import EmbeddedTerminalWidget
        while w is not None:
            if isinstance(w, EmbeddedTerminalWidget):
                return True
            w = w.parentWidget()
        return False

    def _on_focus(self, _old, new):
        pane = self._pane_of(new)
        if pane is not None:
            self._last_pane = pane

    def eventFilter(self, obj, event):
        if (event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_B
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier
                and isinstance(obj, QWidget) and obj.window() is self.window
                and not self._in_terminal(obj)):
            self.show_menu(obj)
            return True
        return False

    def show_menu(self, focus=None):
        s = self.window.session
        panes = (s.left_pane, s.remote_pane)
        pane = self._pane_of(focus)
        if pane not in panes:
            pane = self._last_pane if self._last_pane in panes else None
        if pane is None:
            pane = s.remote_pane if s.conn.is_connected else s.left_pane
        pane.show_bookmarks_menu()


BRAND_LOGO_SIZE = 40  # header logo, px


def _swatch_icon(color: str, size: int = 16) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    """
    Main NodeHop window:
    - Header with shortcuts to the Site Manager / HPC tools / notifications / theme
    - Local file card plus one remote tab per connection (several servers at once)
    - Each tab has its own transfer queue, activity log, SSH terminal and SLURM jobs
    - Connection watchdog with automatic reconnect, per tab
    """

    def __init__(self):
        super().__init__()
        self.cfg = ConfigManager()
        self.sessions: List[Session] = []
        auth_prompt.install()  # 2FA / verification-code questions from SSH servers

        self.setWindowTitle("NodeHop")
        self.resize(1320, 860)
        self.setMinimumSize(980, 620)

        self._init_menu()
        self._init_header()
        self._init_central_ui()
        self._init_statusbar()
        self._connect_signals()
        self._bookmark_key = _BookmarkKey(self)
        self._prepare_gl_surface()
        self.toasts = ToastManager(self)
        self.toasts.history_changed.connect(self._update_bell)
        self._update_bell()
        self.onboarding_tour = OnboardingTour(self, on_mark_seen=self.mark_tutorial_seen)


        # Folder changes are saved once browsing pauses, not on every click (each save is
        # an fsync'ed write of the settings file)
        self._settings_save_timer = QTimer(self, singleShot=True, interval=1500)
        self._settings_save_timer.timeout.connect(self.cfg.save_settings)

        # Connection watchdog
        self._watchdog = QTimer(self, interval=4000)
        self._watchdog.timeout.connect(self._check_connection)
        self._watchdog.start()

        theme.manager.changed.connect(self._on_theme_changed)
        theme.manager.palette = theme.make_palette("light", theme.resolve_accent(self.cfg.settings.get("accent")))
        self.set_theme(self.cfg.settings.get("theme", "light"), save=False)
        # "Different every day" accent: switch colours at midnight while NodeHop runs
        self._accent_day_timer = QTimer(self, interval=60_000)
        self._accent_day_timer.timeout.connect(self._check_daily_accent)
        self._accent_day_timer.start()
        # Dock / app grid: today's colour, and the current icon design after an update
        QTimer.singleShot(0, brand.update_launcher_icon)
        self._restore_window_state()
        # Saved sites marked "Open at startup" connect by themselves, each in its own tab
        self._password_notices: set = set()
        QTimer.singleShot(250, self._open_startup_sites)
        QTimer.singleShot(1500, self._check_password_storage)
        self._set_status("idle", "Not connected")
        # Quietly look for a newer NodeHop on GitHub once the window has settled
        self._update_busy = False
        self._restart_after_close = False
        if self.cfg.settings.get("check_updates_on_startup", True):
            QTimer.singleShot(8000, lambda: self.check_for_updates(silent=True))
        self._schedule_first_run_tutorial()

    def _prepare_gl_surface(self):
        """Open the window with the GPU surface the SSH Terminal will need. The terminal's
        xterm.js view (QtWebEngine) is created on first use; adding the first such view to a
        window already on screen made Qt destroy and recreate the whole window (it vanished
        and came back). A hidden 1x1 widget of the same kind settles the surface up front.

        QtWebEngine draws through a QQuickWidget, which uses Direct3D on Windows, Metal on
        macOS and OpenGL on Linux. An OpenGL anchor only matched Linux, so on Windows the
        window was still recreated; a QQuickWidget anchor matches on every system. Loading
        it starts no Chromium."""
        from nodehop.ui.embedded_terminal import WEBENGINE_AVAILABLE
        if not WEBENGINE_AVAILABLE:
            return
        # Python 3.10 crashed when it collected garbage while this module was being loaded
        collecting = gc.isenabled()
        gc.disable()
        try:
            from PyQt6.QtQuickWidgets import QQuickWidget as AnchorWidget
        except ImportError:
            try:
                from PyQt6.QtOpenGLWidgets import QOpenGLWidget as AnchorWidget
            except ImportError:
                return
        finally:
            if collecting:
                gc.enable()
        self._gl_anchor = AnchorWidget(self)
        self._gl_anchor.setFixedSize(1, 1)
        self._gl_anchor.hide()

    # ================================================================== sessions (tabs)
    @property
    def session(self) -> Session:
        """The connection tab currently shown."""
        w = self.session_tabs.currentWidget()
        for s in self.sessions:
            if s.workspace is w:
                return s
        return self.sessions[0]

    @property
    def local_pane(self):
        return self.session.local_pane

    @property
    def h_splitter(self):
        return self.session.h_splitter

    @property
    def v_splitter(self):
        return self.session.v_splitter

    @property
    def conn(self):
        return self.session.conn

    @property
    def remote_pane(self):
        return self.session.remote_pane

    @property
    def transfer_worker(self):
        return self.session.worker

    @property
    def transfer_widget(self):
        return self.session.transfer_widget

    def _new_session(self, activate: bool = True) -> Session:
        # A new tab starts in the local folder of the tab being looked at (or the last one used)
        start = self.session.local_pane.current_path if self.sessions else \
            self.cfg.settings.get("last_local_dir", str(Path.home()))
        if self.sessions:
            self._save_window_state()  # new tab inherits the current pane sizes
        s = Session(self.cfg.settings, self, local_start=start)
        lp, rp, tw = s.local_pane, s.remote_pane, s.transfer_widget
        lp.upload_requested.connect(lambda paths, target, s=s: self._handle_upload(paths, target, s))
        lp.download_drop_requested.connect(lambda entries, target, s=s: self._handle_download(entries, target, s))
        lp.path_changed.connect(self._on_local_path_changed)
        lp.status_message_requested.connect(lambda msg, s=s: self._show_status_message(msg, s))
        rp.download_requested.connect(lambda entries, target, s=s: self._handle_download(entries, target, s))
        rp.upload_drop_requested.connect(lambda paths, target, s=s: self._handle_upload(paths, target, s))
        rp.connection_problem.connect(lambda _msg: self._check_connection())
        rp.status_message_requested.connect(lambda msg, s=s: self._show_status_message(msg, s))
        s.worker.task_completed.connect(lambda task_id, s=s: self._on_transfer_task_completed(task_id, s))
        # Left side can show another computer instead of this one
        hp = s.host_pane
        btn_other = make_icon_button("plug", "Use another computer on this side (over SSH)…")
        btn_other.clicked.connect(lambda _=False, s=s, b=btn_other: self._show_host_menu(s, b))
        lp.btn_other_host = btn_other
        lp.actions_layout.addWidget(btn_other)
        btn_switch = make_icon_button("plug", "Switch to a different computer…")
        btn_switch.clicked.connect(lambda _=False, s=s, b=btn_switch: self._show_host_menu(s, b))
        hp.actions_layout.insertWidget(hp.actions_layout.indexOf(hp.btn_back_local), btn_switch)
        hp.back_to_local_requested.connect(lambda s=s: self.use_this_computer(s))
        hp.download_requested.connect(lambda entries, target, s=s: self._handle_relay("push", entries, target, s))
        hp.peer_copy_requested.connect(lambda entries, target, s=s: self._handle_relay("pull", entries, target, s))
        rp.peer_copy_requested.connect(lambda entries, target, s=s: self._handle_relay("push", entries, target, s))
        hp.upload_drop_requested.connect(lambda _p, _t, s=s: self._show_status_message(
            "Files from this computer can't go to the other computer. Switch the left side back to this "
            "computer to upload them.", s))
        hp.connection_problem.connect(lambda _msg: self._check_connection())
        hp.status_message_requested.connect(lambda msg, s=s: self._show_status_message(msg, s))
        if tw.slurm_box is not None:
            # SLURM Jobs of the server (right) and of the left side's computer
            for side in ("right", "left"):
                mon = tw.slurm_box.monitor(side)
                mon.open_folder_requested.connect(lambda p, s=s, d=side: self._open_job_folder(p, s, d))
                mon.analyze_folder_requested.connect(
                    lambda p, s=s, d=side: self._job_side(s, d)[1].open_analysis(p, True))
                mon.open_terminal_requested.connect(lambda p, s=s, d=side: self._open_job_in_terminal(p, s, d))
                mon.open_desktop_terminal_requested.connect(
                    lambda p, s=s, d=side: self._open_job_in_desktop_terminal(p, s, d))
                mon.away_report_requested.connect(
                    lambda t, m, lvl, s=s, d=side: self._on_slurm_notification(t, m, lvl, s, sticky=True, side=d))
                mon.job_finished_notification.connect(
                    lambda t, m, lvl, s=s, d=side: self._on_slurm_notification(t, m, lvl, s, side=d))
                mon.job_started_notification.connect(
                    lambda t, m, lvl, s=s, d=side: self._on_slurm_notification(t, m, lvl, s, side=d))
        if tw.process_box is not None:
            # Processes of the server (right), the left side's computer and this computer
            for side in ("right", "left", "local"):
                mon = tw.process_box.monitor(side)
                mon.open_folder_requested.connect(lambda p, s=s, d=side: self._open_process_folder(p, s, d))
                mon.open_terminal_requested.connect(lambda p, s=s, d=side: self._open_process_terminal(p, s, d))
                mon.process_ended.connect(
                    lambda t, m, lvl, s=s, d=side: self._on_process_notification(t, m, lvl, s, d))
        self.sessions.append(s)
        idx = self.session_tabs.addTab(s.workspace, s.tab_title())
        self._update_tab(s)
        if activate:
            self.session_tabs.setCurrentIndex(idx)
        return s

    def new_connection_tab(self):
        """Empty tab: the next connect (header or Site Manager) uses it."""
        current = self.session
        if not current.is_busy:
            return  # the current tab is already free
        self._new_session()

    def _update_tab(self, s: Session):
        box = s.transfer_widget.terminal_box
        if box is not None:
            # SSH Terminal: switch between the server and the left-side computer while it is used
            site = s.site or {}
            left = s.host_site or {}
            box.set_names(right=site.get("name") or site.get("host") or "Server")
            box.set_left_available(s.uses_host and bool(left),
                                   left.get("name") or left.get("host") or s.host_pane.title_label.text())
        jobs = s.transfer_widget.slurm_box
        if jobs is not None:
            # SLURM Jobs: the left computer's list runs while it is connected on the left side
            site, left = s.site or {}, s.host_site or {}
            jobs.set_names(right=site.get("name") or site.get("host") or "Server",
                           left=left.get("name") or left.get("host"))
            jobs.set_left_available(s.uses_host and bool(left) and s.host_conn.is_connected and not s.host_connecting)
        procs = s.transfer_widget.process_box
        if procs is not None:
            # Processes: the left switch shows the other computer while it is connected there,
            # else this computer
            site, left = s.site or {}, s.host_site or {}
            procs.set_names(right=site.get("name") or site.get("host") or "Server",
                            left=left.get("name") or left.get("host"))
            procs.set_left_available(s.uses_host and bool(left) and s.host_conn.is_connected and not s.host_connecting)
        idx = self.session_tabs.indexOf(s.workspace)
        if idx < 0:
            return
        pal = theme.current()
        color = {"ok": pal["success"], "busy": pal["warning"], "error": pal["danger"]}.get(s.status[0], pal["text_faint"])
        self.session_tabs.setTabText(idx, s.tab_title())
        self.session_tabs.setTabIcon(idx, icons.icon("server", color, 16))
        tip = s.status[1] + (f" — {s.status[2]}" if s.status[2] else "")
        self.session_tabs.setTabToolTip(idx, tip)

    def _on_session_changed(self, _index: int):
        if not self.sessions or self.session_tabs.currentWidget() is None:
            return
        s = self.session
        self.lbl_quota.setText(s.quota_text)
        self._show_session_status(s)
        self._update_header_buttons()

    def _update_header_buttons(self):
        s = self.session
        waiting = not s.conn.is_connected and s.site is not None  # between two reconnect attempts
        live = s.connecting or s.conn.is_connected or waiting
        self.btn_quick_disconnect.setVisible(live)
        self.btn_quick_disconnect.setText("Cancel" if s.connecting or waiting else "Disconnect")
        self.act_disconnect.setEnabled(live)

    def close_session_tab(self, index: int):
        w = self.session_tabs.widget(index)
        s = next((x for x in self.sessions if x.workspace is w), None)
        if s is None:
            return
        active = s.worker.active_count()
        if active and QMessageBox.question(
                self, "Close tab",
                f"{active} transfer(s) in '{s.tab_title()}' are still running or queued. Close anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        s.gen += 1  # ignore a connection attempt that is still running
        s.connecting = False
        if self._bookmark_key._last_pane in (s.local_pane, s.remote_pane, s.host_pane):
            self._bookmark_key._last_pane = None
        s.shutdown()
        self.sessions.remove(s)
        if len(self.sessions) == 0:
            self._new_session()  # keep one (empty) workspace
        self.session_tabs.removeTab(self.session_tabs.indexOf(s.workspace))
        s.workspace.deleteLater()
        self._on_session_changed(self.session_tabs.currentIndex())

    def close_current_tab(self):
        self.close_session_tab(self.session_tabs.currentIndex())

    # ================================================================== UI setup
    def _init_menu(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("&File")
        act_sites = QAction("Site Manager…", self)
        act_sites.setShortcut(QKeySequence("Ctrl+S"))
        act_sites.triggered.connect(self.open_site_manager)
        file_menu.addAction(act_sites)
        act_startup = QAction("Startup connections…", self)
        act_startup.triggered.connect(self.open_startup_sites)
        file_menu.addAction(act_startup)

        act_new_tab = QAction("New connection tab", self)
        act_new_tab.setShortcut(QKeySequence("Ctrl+Shift+T"))
        act_new_tab.triggered.connect(self.new_connection_tab)
        file_menu.addAction(act_new_tab)
        act_close_tab = QAction("Close tab", self)
        act_close_tab.setShortcut(QKeySequence("Ctrl+W"))
        act_close_tab.triggered.connect(self.close_current_tab)
        file_menu.addAction(act_close_tab)

        self.act_disconnect = QAction("Disconnect", self)
        self.act_disconnect.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self.act_disconnect.triggered.connect(self.disconnect_session)
        self.act_disconnect.setEnabled(False)
        file_menu.addAction(self.act_disconnect)

        file_menu.addSeparator()
        act_exit = QAction("Quit", self)
        act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        act_exit.triggered.connect(self.close)
        file_menu.addAction(act_exit)

        view_menu = menubar.addMenu("&View")
        self.view_menu = view_menu
        self.act_hidden = QAction("Show hidden files", self, checkable=True)
        self.act_hidden.setShortcut(QKeySequence("Ctrl+H"))
        self.act_hidden.setChecked(bool(self.cfg.settings.get("show_hidden_files", False)))
        self.act_hidden.toggled.connect(self._toggle_hidden_files)
        view_menu.addAction(self.act_hidden)

        self.act_auto_refresh = QAction("Auto-refresh folders", self, checkable=True)
        self.act_auto_refresh.setToolTip("Update both panes by themselves when files are added, removed or changed")
        self.act_auto_refresh.setChecked(bool(self.cfg.settings.get("auto_refresh", True)))
        self.act_auto_refresh.toggled.connect(self._toggle_auto_refresh)
        view_menu.addAction(self.act_auto_refresh)

        act_refresh_all = QAction("Refresh both panes", self)
        act_refresh_all.setShortcut(QKeySequence("F5"))
        act_refresh_all.triggered.connect(self._refresh_all)
        view_menu.addAction(act_refresh_all)

        view_menu.addSeparator()
        theme_group = QActionGroup(self)
        self.act_light_theme = QAction("Light theme", self, checkable=True)
        self.act_dark_theme = QAction("Dark theme", self, checkable=True)
        for a in (self.act_light_theme, self.act_dark_theme):
            theme_group.addAction(a)
            view_menu.addAction(a)
        self.act_light_theme.triggered.connect(lambda: self.set_theme("light"))
        self.act_dark_theme.triggered.connect(lambda: self.set_theme("dark"))

        accent_menu = view_menu.addMenu("Accent color")
        accent_group = QActionGroup(self)
        self.accent_actions = {}
        self.act_daily_accent = QAction("Different every day", self, checkable=True)
        self.act_daily_accent.triggered.connect(lambda: self.set_accent(theme.DAILY_ACCENT))
        accent_group.addAction(self.act_daily_accent)
        accent_menu.addAction(self.act_daily_accent)
        accent_menu.addSeparator()  # below: fixed colours
        accent_menu.aboutToShow.connect(self._update_daily_accent_action)
        self.accent_actions[theme.DAILY_ACCENT] = self.act_daily_accent
        for key, (label, light, _dark) in theme.ACCENTS.items():
            act = QAction(_swatch_icon(light["accent"]), label, self, checkable=True)
            act.triggered.connect(lambda _=False, k=key: self.set_accent(k))
            accent_group.addAction(act)
            accent_menu.addAction(act)
            self.accent_actions[key] = act

        # Terminal colours are chosen on their own (also the "Colors" button in the terminal)
        from nodehop.ui.embedded_terminal import fill_font_menu, fill_scheme_menu
        term_colors_menu = view_menu.addMenu("Terminal colors")
        term_colors_menu.aboutToShow.connect(lambda m=term_colors_menu: fill_scheme_menu(m))
        term_font_menu = view_menu.addMenu("Terminal text size")
        term_font_menu.aboutToShow.connect(lambda m=term_font_menu: fill_font_menu(m))

        tools_menu = menubar.addMenu("&Tools")
        act_hpc = QAction("HPC && SLURM console…", self)
        act_hpc.setShortcut(QKeySequence("Ctrl+T"))
        act_hpc.triggered.connect(self.open_hpc_dialog)
        tools_menu.addAction(act_hpc)
        tools_menu.addSeparator()
        self.act_direct_copy = QAction("Copy directly between servers when possible", self, checkable=True)
        self.act_direct_copy.setToolTip(
            "When the left side shows another computer: let the two servers send files to each other "
            "with your SSH agent forwarded, instead of streaming them through this computer")
        self.act_direct_copy.setChecked(bool(self.cfg.settings.get("direct_server_copy", True)))
        self.act_direct_copy.toggled.connect(self._toggle_direct_copy)
        tools_menu.addAction(self.act_direct_copy)
        tools_menu.addSeparator()
        act_sync_remote = QAction("Remote: jump to terminal folder", self)
        act_sync_remote.setShortcut(QKeySequence("Ctrl+G"))
        act_sync_remote.triggered.connect(lambda: self.remote_pane.sync_with_terminal_path())
        tools_menu.addAction(act_sync_remote)
        act_sync_local = QAction("Local: jump to file manager folder", self)
        act_sync_local.setShortcut(QKeySequence("Ctrl+L"))
        act_sync_local.triggered.connect(lambda: self.local_pane.sync_with_open_folder())
        tools_menu.addAction(act_sync_local)

        help_menu = menubar.addMenu("&Help")
        self.act_tutorial = QAction("Interactive &Tutorial", self)
        self.act_tutorial.setShortcut(QKeySequence("F1"))
        self.act_tutorial.setToolTip("Guided hands-on tour of NodeHop's features and shortcuts (F1)")
        self.act_tutorial.triggered.connect(self.start_onboarding_tutorial)
        help_menu.addAction(self.act_tutorial)
        act_guide = QAction("Cluster && jump host guide", self)
        act_guide.triggered.connect(self._show_guide)
        help_menu.addAction(act_guide)
        help_menu.addSeparator()
        self.act_check_updates = QAction("Check for updates…", self)
        self.act_check_updates.setToolTip("Download the latest NodeHop from GitHub and restart")
        self.act_check_updates.triggered.connect(lambda: self.check_for_updates(silent=False))
        help_menu.addAction(self.act_check_updates)
        self.act_auto_update_check = QAction("Check for updates at startup", self, checkable=True)
        self.act_auto_update_check.setChecked(bool(self.cfg.settings.get("check_updates_on_startup", True)))
        self.act_auto_update_check.toggled.connect(self._toggle_auto_update_check)
        help_menu.addAction(self.act_auto_update_check)
        help_menu.addSeparator()
        act_about = QAction("About NodeHop", self)
        act_about.triggered.connect(self._show_about)
        help_menu.addAction(act_about)

    def _init_header(self):
        self.header = QFrame()
        self.header.setObjectName("appHeader")
        outer = QVBoxLayout(self.header)
        outer.setContentsMargins(16, 10, 16, 10)
        outer.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)

        # Logo + wordmark, recolored with the accent color (click: About)
        self.brand_box = QWidget()
        self.brand_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self.brand_box.setToolTip("About NodeHop")
        bb = QHBoxLayout(self.brand_box)
        bb.setContentsMargins(0, 0, 0, 0)
        bb.setSpacing(8)
        self.brand_logo = QLabel()
        self.brand_logo.setFixedSize(BRAND_LOGO_SIZE, BRAND_LOGO_SIZE)
        self.brand_name = QLabel()
        self.brand_name.setObjectName("brandTitle")
        self.brand_name.setTextFormat(Qt.TextFormat.RichText)
        bb.addWidget(self.brand_logo)
        bb.addWidget(self.brand_name)
        self.brand_box.mousePressEvent = lambda _e: self._show_about()
        self._update_brand(theme.current())
        row.addWidget(self.brand_box)
        row.addSpacing(10)

        # Site Manager primary shortcut button
        self.btn_site_manager = QPushButton("Site Manager")
        self.btn_site_manager.setObjectName("primaryBtn")
        self.btn_site_manager.setProperty("iconName", "server")
        self.btn_site_manager.setProperty("iconColor", "accent_text")
        self.btn_site_manager.setIcon(icons.icon("server", theme.current()["accent_text"]))
        self.btn_site_manager.setToolTip("Open Site Manager & Saved Clusters (Ctrl+S)")
        self.btn_site_manager.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_site_manager.clicked.connect(self.open_site_manager)
        self.btn_sites = self.btn_site_manager  # alias for backwards compatibility
        row.addWidget(self.btn_site_manager)
        row.addSpacing(12)

        row.addStretch()

        self.btn_quick_disconnect = QPushButton("Disconnect")
        self.btn_quick_disconnect.setObjectName("dangerBtn")
        self.btn_quick_disconnect.setProperty("iconName", "unplug")
        self.btn_quick_disconnect.setProperty("iconColor", "danger")
        self.btn_quick_disconnect.clicked.connect(self.disconnect_session)
        self.btn_quick_disconnect.setVisible(False)
        row.addWidget(self.btn_quick_disconnect)

        for b in (self.brand_box, self.btn_site_manager, self.btn_quick_disconnect):
            b.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        sep = QFrame()
        sep.setFixedWidth(1)
        sep.setFixedHeight(24)
        sep.setObjectName("vsep")
        row.addSpacing(4)
        row.addWidget(sep)
        row.addSpacing(4)

        self.btn_hpc = make_icon_button("cpu", "HPC & SLURM console (Ctrl+T)", self.open_hpc_dialog)
        row.addWidget(self.btn_hpc)
        self.btn_notifications = make_icon_button("bell", "Notification history", self.show_notification_history)
        self.btn_notifications.setProperty("iconName", "")  # tinted (with unread badge) by _update_bell
        row.addWidget(self.btn_notifications)
        self.btn_theme = make_icon_button("moon", "Toggle light / dark theme", self._toggle_theme)
        row.addWidget(self.btn_theme)
        outer.addLayout(row)

        # Put the header above the central area (below the menu bar)
        self._header_holder = self.header

    def _init_central_ui(self):
        central = QWidget()
        main_vbox = QVBoxLayout(central)
        main_vbox.setContentsMargins(0, 0, 0, 0)
        main_vbox.setSpacing(0)
        main_vbox.addWidget(self._header_holder)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(12, 10, 12, 8)

        # One tab per connection; each tab is a complete workspace (local + remote + bottom panel)
        self.session_tabs = QTabWidget()
        self.session_tabs.setObjectName("sessionTabs")
        self.session_tabs.setDocumentMode(True)
        self.session_tabs.setTabsClosable(True)
        self.session_tabs.setMovable(True)
        self.session_tabs.tabCloseRequested.connect(self.close_session_tab)
        self.btn_new_tab = QToolButton()
        self.btn_new_tab.setObjectName("newTabBtn")
        self.btn_new_tab.setProperty("iconName", "plus")
        self.btn_new_tab.setIcon(icons.icon("plus"))
        self.btn_new_tab.setToolTip("New connection tab (Ctrl+Shift+T)")
        self.btn_new_tab.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_tab.clicked.connect(self.new_connection_tab)
        self.session_tabs.setCornerWidget(self.btn_new_tab, Qt.Corner.TopRightCorner)
        self._new_session()
        self.session_tabs.currentChanged.connect(self._on_session_changed)

        bl.addWidget(self.session_tabs)
        main_vbox.addWidget(body, 1)
        self.setCentralWidget(central)

    def _init_statusbar(self):
        self.statusbar = QStatusBar()
        self.statusbar.setSizeGripEnabled(False)
        self.setStatusBar(self.statusbar)
        self.status_pill = QLabel("")
        self.status_pill.setObjectName("pill")
        self.status_detail = QLabel("")
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(10, 0, 0, 0)
        hl.setSpacing(10)
        hl.addWidget(self.status_pill)
        hl.addWidget(self.status_detail)
        self.statusbar.addWidget(holder)
        
        self.lbl_quota = QLabel("")
        self.lbl_quota.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_quota.setToolTip("Click to inspect remote disk quota (refresh)")
        self.lbl_quota.mousePressEvent = lambda e: (
            self.check_remote_quota(show_dialog=True) if e.button() == Qt.MouseButton.LeftButton else None
        )
        self.statusbar.addPermanentWidget(self.lbl_quota)

        ver = QLabel(f"v{APP_VERSION}  ")
        self.statusbar.addPermanentWidget(ver)

    def _connect_signals(self):
        # Every pane belongs to a tab and is wired in _new_session()
        pass

    # ================================================================== theme
    def set_theme(self, theme_name: str, save: bool = True):
        theme_name = "dark" if theme_name == "dark" else "light"
        if save:
            self.cfg.settings["theme"] = theme_name
            self.cfg.save_settings()
        theme.manager.apply(theme_name)
        self.act_light_theme.setChecked(theme_name == "light")
        self.act_dark_theme.setChecked(theme_name == "dark")
        self._check_accent_action()

    def _accent_setting(self) -> str:
        key = self.cfg.settings.get("accent")
        return key if key == theme.DAILY_ACCENT or key in theme.ACCENTS else theme.DEFAULT_ACCENT

    def _check_accent_action(self):
        act = self.accent_actions.get(self._accent_setting())
        if act:
            act.setChecked(True)

    def _update_daily_accent_action(self):
        today = theme.daily_accent()
        label, light, _dark = theme.ACCENTS[today]
        self.act_daily_accent.setText(f"Different every day  (today: {label})")
        self.act_daily_accent.setIcon(_swatch_icon(light["accent"]))

    def set_accent(self, accent: str):
        if accent != theme.DAILY_ACCENT and accent not in theme.ACCENTS:
            return
        self.cfg.settings["accent"] = accent
        self.cfg.save_settings()
        theme.manager.apply(theme.current()["name"], theme.resolve_accent(accent))
        self._check_accent_action()
        brand.update_launcher_icon()  # the icon pinned to the dock / in the app grid

    def _check_daily_accent(self):
        """With "Different every day", move to the new day's colour once the date changes."""
        if self._accent_setting() != theme.DAILY_ACCENT:
            return
        today = theme.daily_accent()
        if theme.current().get("accent_name") != today:
            theme.manager.apply(theme.current()["name"], today)
            brand.update_launcher_icon()

    def _toggle_theme(self):
        self.set_theme("light" if theme.current()["name"] == "dark" else "dark")

    def _update_brand(self, pal):
        dpr = self.devicePixelRatioF() if self.isVisible() else 2.0
        self.brand_logo.setPixmap(brand.logo_pixmap(BRAND_LOGO_SIZE, "small", pal, dpr))
        self.brand_name.setText(brand.wordmark_html(pal))
        icon = brand.app_icon(pal)
        self.setWindowIcon(icon)
        app = QApplication.instance()
        if app is not None:
            app.setWindowIcon(icon)  # title bar / taskbar follow the accent too

    def _on_theme_changed(self, pal):
        self._update_brand(pal)
        self.btn_theme.setProperty("iconName", "sun" if pal["name"] == "dark" else "moon")
        retint_buttons(self.header)
        if hasattr(self, "toasts"):
            self._update_bell()
        sep = self.header.findChild(QFrame, "vsep")
        if sep:
            sep.setStyleSheet(f"background-color: {pal['border']};")
        # re-apply pill colors
        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)
        for s in getattr(self, "sessions", []):
            self._update_tab(s)
        if hasattr(self, "btn_new_tab"):
            self.btn_new_tab.setIcon(icons.icon("plus", pal["text_muted"]))

    # ================================================================== status
    def _set_status(self, state: str, text: str, detail: str = "", s: Optional[Session] = None):
        """Record a tab's connection state (idle | busy | ok | error); show it if the tab is active."""
        s = s or self.session
        s.status = (state, text, detail)
        self._update_tab(s)
        if s is self.session:
            self._show_session_status(s)
            self._update_header_buttons()

    def _show_session_status(self, s: Session):
        state, text, detail = s.status
        dot = {"ok": "●", "busy": "◌", "error": "●", "idle": "○"}.get(state, "○")
        self.status_pill.setText(f"{dot}  {text}")
        self.status_pill.setProperty("state", state)
        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)
        self.status_detail.setText(detail)
        title = "NodeHop"
        if state == "ok" and detail:
            title = f"{detail} — NodeHop"
        self.setWindowTitle(title)

    @staticmethod
    def _job_side(s: Session, side: str):
        """(connection, pane) of the computer a SLURM job runs on: the server (right) or the
        left side's computer."""
        if side == "left":
            return s.host_conn, s.host_pane
        return s.conn, s.remote_pane

    def _open_job_folder(self, path: str, s: Session, side: str = "right"):
        """SLURM Jobs -> "Go to Job Folder": show the job's working directory in that side's pane."""
        conn, pane = self._job_side(s, side)
        if not conn.is_connected:
            return
        pane.navigate_to(path)
        s.transfer_widget.log_message("INFO", f"Opened job folder: {path}")

    def _open_job_in_terminal(self, path: str, s: Session, side: str = "right"):
        """SLURM Jobs -> built-in SSH Terminal (of that job's computer) in the job's working directory."""
        box = s.transfer_widget.terminal_box
        conn, _pane = self._job_side(s, side)
        if box is None or not conn.is_connected:
            return
        term = box.left if side == "left" else box.right
        if term is None or (side == "left" and box.left_term is not term):
            return
        term.open_in_folder(path)  # start/cd first, so switching tabs does not start a second shell
        box.stack.setCurrentWidget(term)
        box.set_names()
        s.transfer_widget.tabs.setCurrentWidget(box)
        s.transfer_widget.log_message("INFO", f"SSH Terminal: {path}")

    def _open_job_in_desktop_terminal(self, path: str, s: Session, side: str = "right"):
        """SLURM Jobs -> desktop terminal with an SSH session in the job's working directory."""
        conn, pane = self._job_side(s, side)
        if not conn.is_connected:
            return
        pane.open_ssh_terminal_here(path)

    def _open_process_folder(self, path: str, s: Session, side: str):
        """Processes -> "Go to Folder": show the process's working folder in its side's pane."""
        if side == "local":
            if s.uses_host:
                self._show_status_message(
                    "That folder is on this computer: switch the left side back to this computer to see it.", s)
                return
            s.local_pane.navigate_to(path)
        else:
            conn, pane = self._job_side(s, side)
            if not conn.is_connected:
                return
            pane.navigate_to(path)
        s.transfer_widget.log_message("INFO", f"Opened process folder: {path}")

    def _open_process_terminal(self, path: str, s: Session, side: str):
        """Processes -> built-in terminal (of that process's computer) in its working folder."""
        box = s.transfer_widget.terminal_box
        if box is None:
            return
        if side == "local":
            term = box.local
            if term is None or box.left_term is not term:
                self._show_status_message(
                    "That folder is on this computer: switch the left side back to this computer first.", s)
                return
        elif side == "left":
            term = box.left
            if term is None or box.left_term is not term or not s.host_conn.is_connected:
                return
        else:
            term = box.right
            if not s.conn.is_connected:
                return
        term.open_in_folder(path)
        box.stack.setCurrentWidget(term)
        box.set_names()
        s.transfer_widget.tabs.setCurrentWidget(box)
        s.transfer_widget.log_message("INFO", f"Terminal: {path}")

    def _on_process_notification(self, title: str, message: str, level: str, s: Session, side: str):
        """A watched script ended: shown inside the window (and in that tab's Activity log)."""
        if s.closed:
            return
        if side == "local":
            where = "This computer"
        else:
            site = (s.host_site if side == "left" else s.site) or {}
            where = site.get("name") or site.get("host") or ("Left" if side == "left" else "Server")
        title = f"{where}: {title}"
        s.transfer_widget.log_message("INFO", f"{title} — {message.replace(chr(10), ' | ')}")
        s_ref = weakref.ref(s)

        def show_processes(s_ref=s_ref):
            sess = s_ref()
            if sess is None or sess.closed or sess not in self.sessions:
                return
            self.session_tabs.setCurrentWidget(sess.workspace)
            tw = sess.transfer_widget
            if tw.process_box is not None:
                tw.process_box.show_side("right" if side == "right" else "left")
                tw.tabs.setCurrentWidget(tw.process_box)

        self.toasts.show(title, message, level=level, action_text="Show processes", action=show_processes,
                         timeout_ms=12000)

    def _on_slurm_notification(self, title: str, message: str, level: str, s: Session, sticky: bool = False,
                               side: str = "right"):
        """SLURM job news, shown inside the window (and in that tab's Activity log)."""
        if s.closed:
            return
        box = s.transfer_widget.slurm_box
        if box is not None and box.left_active:
            # jobs of two computers in this tab: say which one
            site = (s.host_site if side == "left" else s.site) or {}
            title = f"{site.get('name') or site.get('host') or ('Left' if side == 'left' else 'Server')}: {title}"
        elif len(self.sessions) > 1:
            title = f"{s.tab_title()}: {title}"
        log_level = {"success": "SUCCESS", "error": "WARNING"}.get(level, "INFO")
        s.transfer_widget.log_message(log_level, f"{title} — {message.replace(chr(10), ' | ')}")

        s_ref = weakref.ref(s)

        def show_jobs(s_ref=s_ref):
            sess = s_ref()
            if sess is None or sess.closed or sess not in self.sessions:
                return
            self.session_tabs.setCurrentWidget(sess.workspace)
            tw = sess.transfer_widget
            if tw.slurm_box is not None:
                tw.slurm_box.show_side(side)
                tw.tabs.setCurrentWidget(tw.slurm_box)

        self.toasts.show(title, message, level=level, action_text="Show jobs", action=show_jobs,
                         timeout_ms=0 if sticky else 12000)

    # ================================================================== notification history
    def _update_bell(self):
        """Bell icon in the header; an accent dot marks unread notifications (count in the tooltip)."""
        pal = theme.current()
        n = self.toasts.unread_count
        size = 17
        if not n:
            self.btn_notifications.setIcon(icons.icon("bell", pal["text_muted"]))
            self.btn_notifications.setToolTip("Notification history")
            return
        dpr = self.devicePixelRatioF() if self.isVisible() else 2.0
        pm = QPixmap(int(size * dpr), int(size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, icons.pixmap("bell", pal["text"], size))
        d = 7
        p.setPen(QColor(pal["surface"]))
        p.setBrush(QColor(pal["accent"]))
        p.drawEllipse(QRectF(size - d - 0.5, 0.5, d, d))
        p.end()
        self.btn_notifications.setIcon(QIcon(pm))
        self.btn_notifications.setToolTip(f"Notification history — {n} new")

    def show_notification_history(self):
        popup = NotificationHistoryPopup(self.toasts, self)
        popup.popup_below(self.btn_notifications)
        self.toasts.mark_all_read()  # rows were drawn highlighted; the badge goes away

    def _show_status_message(self, message: str, s: Optional[Session] = None):
        s = s or self.session
        if s is self.session:
            self.statusbar.showMessage(message, 6000)
        s.transfer_widget.log_message("INFO", message)

    # ================================================================== view helpers
    def _toggle_auto_refresh(self, checked: bool):
        for s in self.sessions:
            s.local_pane.set_auto_refresh(checked)
            s.host_pane.set_auto_refresh(checked)
            s.remote_pane.set_auto_refresh(checked)
        self.cfg.settings["auto_refresh"] = bool(checked)
        self.cfg.save_settings()

    def _toggle_direct_copy(self, checked: bool):
        for s in self.sessions:
            s.worker.direct_enabled = bool(checked)
            s.worker.direct_routes.forget()  # check again when turned back on
        self.cfg.settings["direct_server_copy"] = bool(checked)
        self.cfg.save_settings()

    def _toggle_hidden_files(self, checked: bool):
        for s in self.sessions:
            s.local_pane.show_hidden = checked
            s.remote_pane.show_hidden = checked
            s.host_pane.show_hidden = checked
            if s is not self.session:
                s.local_pane.refresh()
                s.host_pane.refresh()
                if s.conn.is_connected:
                    s.remote_pane.refresh()
        self.cfg.settings["show_hidden_files"] = checked
        self.cfg.save_settings()
        self._refresh_all()

    def _refresh_all(self):
        self.session.left_pane.refresh()
        if self.conn.is_connected:
            self.remote_pane.refresh()

    def _on_local_path_changed(self, new_path: str):
        self.cfg.settings["last_local_dir"] = new_path
        if hasattr(self, "_settings_save_timer"):
            self._settings_save_timer.start()
        else:  # first navigation while the window is being built
            self.cfg.save_settings()

    # ================================================================== dialogs
    def open_site_manager(self):
        dlg = SiteManagerDialog(self.cfg, self)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.connect_requested and dlg.target_site_to_connect:
                self.connect_to_site(dlg.target_site_to_connect)
        finally:
            dlg.deleteLater()
        self._check_password_storage()

    def _check_password_storage(self):
        """Says so (once per window) when passwords are not in the OS password vault."""
        kind = self.cfg.password_storage_problem()
        if not kind or kind in self._password_notices:
            return
        self._password_notices.add(kind)
        if kind == "unread":
            self.toasts.show("Saved passwords not available",
                             "The password vault of this computer is locked or not answering.", "warning",
                             action_text="Try again", action=self._retry_vault, timeout_ms=30000, record=False)
        else:
            self.toasts.show("Passwords are stored unencrypted",
                             "The password vault of this computer could not be used.", "warning",
                             action_text="Choose…", action=self._choose_password_storage, timeout_ms=30000,
                             record=False)

    def _retry_vault(self):
        if self.cfg.retry_vault():
            self._show_status_message("Saved passwords are available again.")
        else:
            from nodehop.vault import vault
            QMessageBox.warning(self, "Password vault", vault.problem or "Some passwords could not be read.")

    def _choose_password_storage(self):
        from nodehop.vault import vault
        box = QMessageBox(QMessageBox.Icon.Warning, "Saved passwords", "", parent=self)
        box.setText("Passwords are saved unencrypted, in a file of your user account.")
        box.setInformativeText(
            f"{vault.problem or 'The password vault did not accept them.'}\n\n"
            "Try again: use the vault, e.g. after unlocking it or installing the package.\n"
            "Keep: go on saving them unencrypted.\n"
            "Don't save: remove them from the saved sites and all automatic backups. Sites "
            "with a password are asked for it at login; key passphrases have to be typed again. "
            "This cannot be undone.")
        btn_retry = box.addButton("Try again", QMessageBox.ButtonRole.AcceptRole)
        btn_keep = box.addButton("Keep", QMessageBox.ButtonRole.ActionRole)
        btn_never = box.addButton("Don't save", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_retry)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_retry:
            self._retry_vault()
        elif clicked is btn_keep:
            self.cfg.set_plaintext_passwords("allow")
        elif clicked is btn_never:
            self.cfg.set_plaintext_passwords("never")

    def open_startup_sites(self):
        from nodehop.ui.startup_sites_dialog import StartupSitesDialog
        dlg = StartupSitesDialog(self.cfg, self)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                n = len(dlg.selected_ids())
                self._show_status_message(f"{n} site(s) will open at startup." if n else "No sites open at startup.")
        finally:
            dlg.deleteLater()

    def _open_startup_sites(self):
        sites = [s for s in self.cfg.sites if s.get("open_at_startup")]
        for site in sites:
            # Errors stay in the tab (log + red tab icon) instead of a dialog per failed site
            self.connect_to_site(site, notify_errors=False)
        if sites:
            self.session_tabs.setCurrentIndex(0)

    def open_hpc_dialog(self):
        if not self.conn.is_connected:
            QMessageBox.information(self, "Connection required",
                                    "Connect to a cluster first to use the SLURM / HPC console.")
            return
        dlg = HpcToolsDialog(self.conn, self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.show()

    def check_remote_quota(self, show_dialog: bool = False, s: Optional[Session] = None):
        s = s or self.session
        conn = s.conn
        gen = s.gen

        def set_quota(text: str):
            s.quota_text = text
            if s is self.session:
                self.lbl_quota.setText(text)

        if not conn.is_connected:
            set_quota("")
            return

        if show_dialog and getattr(self, "_quota_dialog_busy", False):
            return
        if show_dialog:
            self._quota_dialog_busy = True

        cmd = "quota -s 2>/dev/null || lfs quota -h -u $USER $HOME 2>/dev/null || df -h \"$HOME\" 2>/dev/null"
        size_token_re = re.compile(r"^\d+(?:\.\d+)?[kmgtp]?i?b?$", re.IGNORECASE)

        def work():
            _code, out, _err = conn.exec_command(cmd, timeout=8)
            return out.strip()

        def done(out):
            if show_dialog:
                self._quota_dialog_busy = False
            if s.closed or gen != s.gen or not conn.is_connected:
                return
            if not out:
                set_quota("")
                return

            lines = [l.strip() for l in out.splitlines() if l.strip()]
            summary = "💾 Quota: Available"
            for line in reversed(lines):
                parts = line.split()
                if len(parts) >= 5 and "%" in parts[4]:
                    summary = f"💾 Disk: {parts[2]}/{parts[1]} ({parts[4]})"
                    break
                elif len(parts) >= 4 and size_token_re.match(parts[1]):
                    summary = f"💾 Quota: {parts[1]} used"
                    break
            set_quota(f"{summary}  ")

            if show_dialog:
                from PyQt6.QtWidgets import QDialog, QVBoxLayout, QTextEdit, QPushButton
                dlg = QDialog(self)
                dlg.setWindowTitle("💾 Remote Disk Quota & Usage")
                dlg.resize(600, 350)
                l = QVBoxLayout(dlg)
                t = QTextEdit()
                t.setReadOnly(True)
                t.setPlainText(out)
                t.setStyleSheet("font-family: monospace; font-size: 11px;")
                l.addWidget(t)
                b = QPushButton("Close")
                b.clicked.connect(dlg.accept)
                l.addWidget(b, 0, Qt.AlignmentFlag.AlignRight)
                try:
                    dlg.exec()
                finally:
                    dlg.deleteLater()

        def failed(_msg):
            if show_dialog:
                self._quota_dialog_busy = False

        run_async(work, on_result=done, on_error=failed, owner=self)

    # ================================================================== connection
    def connect_to_site(self, site_config: Dict[str, Any], auto: bool = False, session: Optional[Session] = None,
                        notify_errors: bool = True):
        """Connect in ``session`` (reconnects) or, for a new connection, in the current tab if it is
        free, otherwise in a new tab: existing connections stay open."""
        s = session
        if s is None:
            s = self.session
            if s.is_busy:
                s = self._new_session()
        if s.connecting:
            self._show_status_message("A connection attempt is already in progress in this tab.", s)
            return

        s.connecting = True
        s.gen += 1
        gen = s.gen
        s.user_disconnected = False
        if not auto:
            s.site = None  # becomes the active site once connected
            s.pending_site = dict(site_config)
        host = site_config.get("host", "")
        label = f"{site_config.get('username', '')}@{host}"
        if site_config.get("use_jump"):
            label += f" via {site_config.get('jump_host')}"
        self._set_status("busy", "Reconnecting…" if auto else "Connecting…", label, s)
        s.remote_pane.show_connecting(label)
        s.transfer_widget.log_message("INFO", f"Connecting to {site_config.get('name') or host} ({label})")

        cfg = dict(site_config)
        run_async(s.conn.connect, cfg,
                  on_result=lambda res: self._on_connection_finished(s, gen, res, cfg, auto, notify_errors),
                  on_error=lambda msg: self._on_connection_finished(s, gen, (False, msg), cfg, auto, notify_errors),
                  owner=self)

    def _on_connection_finished(self, s: Session, gen: int, result, site_config: Dict[str, Any], auto: bool,
                                notify_errors: bool = True):
        success, message = result
        if s.closed or gen != s.gen:
            # Tab closed or attempt cancelled meanwhile: drop the result
            if success and (s.closed or (not s.connecting and s.site is None)):
                s.conn.close_async()
            return
        s.connecting = False

        if success:
            s.site = site_config
            s.reconnect_attempts = s.reconnect_refusals = 0
            s.next_reconnect_at = 0.0
            host_label = f"{site_config.get('username')}@{site_config.get('host')}"
            if site_config.get("use_jump"):
                host_label += f"  ⇢ via {site_config.get('jump_host')}"
            self._set_status("ok", "Connected", host_label, s)
            s.remote_pane.set_connected_state(True, host_label)
            s.local_pane.set_remote_connected(True)
            s.transfer_widget.set_connected_state(True)
            self.check_remote_quota(show_dialog=False, s=s)

            target_dir = (site_config.get("remote_dir") or "").strip()
            if auto and s.remote_pane.current_path not in ("", "/"):
                target_dir = s.remote_pane.current_path
            if target_dir:
                s.remote_pane.navigate_to(target_dir)
            else:
                s.remote_pane.go_home()

            # Per-site local start folder, in this tab's own local pane (fresh connects only)
            local_dir = (site_config.get("local_dir") or "").strip()
            if local_dir and not auto:
                local_path = os.path.abspath(os.path.expanduser(local_dir))
                if os.path.isdir(local_path):
                    s.local_pane.navigate_to(local_path, quiet=True)
                else:
                    s.transfer_widget.log_message(
                        "WARNING", f"Local start folder not found, staying in the current folder: {local_path}")
            s.transfer_widget.log_message("SUCCESS", message)
            if auto:
                s.transfer_widget.log_message("INFO", "Reconnected. Resuming interrupted transfers.")
                s.worker.retry_interrupted()
            else:
                self.cfg.add_recent(site_config.get("name", host_label), site_config.get("host"))
        elif message == SftpConnection.LOGIN_CANCELLED:
            # The user closed the 2FA / code prompt: no error box, no further reconnects.
            s.transfer_widget.log_message("WARNING", "Login cancelled.")
            if auto:
                s.worker.cancel_all()
            s.site = None
            s.user_disconnected = True
            self._apply_disconnected_ui("Not connected", "Login cancelled", s=s)
            self._update_tab(s)
        else:
            wait = None
            if auto:
                s.reconnect_attempts, s.reconnect_refusals, wait = self._after_failed_reconnect(
                    s.reconnect_attempts, s.reconnect_refusals, message)
                s.next_reconnect_at = time.monotonic() + wait
            self._set_status("error", "Connection failed",
                             f"{message} (trying again in {wait} s)" if wait else message, s)
            s.remote_pane.set_connected_state(False)
            s.local_pane.set_remote_connected(False)
            s.transfer_widget.set_connected_state(False)
            s.quota_text = ""
            if s is self.session:
                self.lbl_quota.setText("")
            s.transfer_widget.log_message("ERROR", f"Connection failed: {message}")
            if wait:
                s.transfer_widget.log_message("INFO", f"Trying again in {wait} s. Queued transfers are kept.")
            if not auto:
                s.site = None
                if not notify_errors:
                    s.pending_site = dict(site_config)  # keep the site name on the (red) tab
                self._update_tab(s)
            if not auto and notify_errors:
                QMessageBox.critical(self, "Connection error",
                                     f"Could not connect to {site_config.get('name') or site_config.get('host')}:"
                                     f"\n\n{message}")

    def disconnect_session(self, s: Optional[Session] = None):
        s = s if isinstance(s, Session) else self.session
        if not s.connecting and not s.conn.is_connected and s.site is None:
            return  # (with a site: waiting for the next reconnect attempt, which this ends)
        active = s.worker.active_count()
        if active and QMessageBox.question(
                self, "Disconnect", f"{active} transfer(s) are still running or queued. Disconnect anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if s.connecting:
            # Cancel the pending attempt: ignore its result when it arrives
            s.gen += 1
            s.connecting = False
            s.user_disconnected = True
            s.site = None
            s.worker.cancel_all()  # kept for the reconnect; must not run on the next server
            self._apply_disconnected_ui("Not connected", "Connection attempt cancelled", s=s)
            s.transfer_widget.log_message("WARNING", "Connection attempt cancelled.")
            return
        s.user_disconnected = True
        s.site = None
        s.worker.cancel_all()
        s.conn.close_async()
        self._apply_disconnected_ui("Not connected", "", s=s)
        s.transfer_widget.log_message("INFO", "Disconnected.")

    def _apply_disconnected_ui(self, status: str, detail: str, state: str = "idle", s: Optional[Session] = None):
        s = s or self.session
        s.remote_pane.set_connected_state(False)
        s.transfer_widget.set_connected_state(False)
        s.quota_text = ""
        s.local_pane.set_remote_connected(False)
        if s is self.session:
            self.lbl_quota.setText("")
        self._set_status(state, status, detail, s)

    # Seconds to wait before each automatic reconnect: about 10 minutes in all, so a short Wi-Fi
    # drop or a laptop waking up does not cost the transfer queue
    RECONNECT_WAITS = (0, 5, 10, 20, 30) + (60,) * 9
    RECONNECT_REFUSALS = 3  # wrong password / host key: stop early (servers lock accounts out)

    def _after_failed_reconnect(self, attempts: int, refusals: int, message: str) -> Tuple[int, int, int]:
        """(attempts, refusals, seconds until the next attempt) after an automatic one failed."""
        if message.startswith(("Authentication failed", "SSH host key verification failed")):
            refusals += 1
            if refusals >= self.RECONNECT_REFUSALS:
                return len(self.RECONNECT_WAITS), refusals, 0  # the watchdog gives up next
        if attempts >= len(self.RECONNECT_WAITS):
            return attempts, refusals, 0
        return attempts, refusals, self.RECONNECT_WAITS[attempts]

    def _check_connection(self):
        """Watchdog: detects dropped connections in every tab and reconnects automatically."""
        for s in list(self.sessions):
            self._check_host_connection(s)
            if s.connecting or s.user_disconnected or s.site is None or s.closed:
                continue
            if s.conn.check_alive():
                continue
            if time.monotonic() < s.next_reconnect_at:
                continue
            s.reconnect_attempts += 1
            if s.reconnect_attempts > len(self.RECONNECT_WAITS):
                s.transfer_widget.log_message("ERROR", "Connection lost and automatic reconnect failed.")
                site = s.site
                s.site = None
                s.reconnect_attempts = s.reconnect_refusals = 0
                # Cancel queued transfers so a future connection in this tab never runs them against another server
                s.worker.cancel_all()
                self._apply_disconnected_ui("Disconnected", f"Lost connection to {site.get('host')}", "error", s=s)
                continue
            s.transfer_widget.log_message(
                "WARNING", f"Connection lost — reconnecting (attempt {s.reconnect_attempts}/"
                           f"{len(self.RECONNECT_WAITS)})…")
            self.connect_to_site(s.site, auto=True, session=s)

    # ================================================================== other computer on the left
    def _show_host_menu(self, s: Session, anchor: QWidget):
        """Menu of the laptop-side button: pick a saved site to show on the left instead of this computer."""
        menu = QMenu(self)
        title = menu.addAction("Show another computer here:")
        title.setEnabled(False)
        sites = [x for x in self.cfg.sites if x.get("host")]
        for site in sites:
            label = site.get("name") or site.get("host")
            act = menu.addAction(icons.icon("laptop", theme.current()["text_muted"]), label)
            act.setToolTip(f"{site.get('username', '')}@{site.get('host', '')}")
            act.triggered.connect(lambda _=False, site=site, s=s: self.connect_host(site, s))
        if not sites:
            none = menu.addAction("(no saved sites yet)")
            none.setEnabled(False)
        menu.addSeparator()
        act_sm = menu.addAction(icons.icon("server", theme.current()["text_muted"]), "Choose in Site Manager…")
        act_sm.triggered.connect(lambda _=False, s=s: self._pick_host_in_site_manager(s))
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _pick_host_in_site_manager(self, s: Session):
        dlg = SiteManagerDialog(self.cfg, self)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.connect_requested and dlg.target_site_to_connect:
                self.connect_host(dlg.target_site_to_connect, s)
        finally:
            dlg.deleteLater()
        self._check_password_storage()

    @staticmethod
    def _cancel_relay_tasks(s: Session):
        with s.worker._lock:
            relay_ids = [t.id for t in s.worker.tasks.values()
                         if t.type in ("push", "pull") and t.status in ("Queued", "Running")]
        for tid in relay_ids:
            s.worker.cancel_task(tid)

    def connect_host(self, site_config: Dict[str, Any], s: Session, auto: bool = False):
        """Show ``site_config``'s computer on the left side of tab ``s`` instead of this computer."""
        if s.closed:
            return
        if s.host_connecting and not auto:
            self._show_status_message("Already connecting to the other computer.", s)
            return
        if not auto and s.uses_host and s.host_conn.is_connected:
            if s.worker.active_count() and QMessageBox.question(
                    self, "Switch computer",
                    "Transfers are still running or queued in this tab. Switch the left side anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            self._cancel_relay_tasks(s)
            s.host_conn.close_async()
        elif not auto and s.host_site is not None and any(
                s.host_site.get(k) != site_config.get(k) for k in ("host", "port", "username")):
            self._cancel_relay_tasks(s)  # waiting for the lost computer: never run them on another one
        s.host_connecting = True
        s.host_gen += 1
        gen = s.host_gen
        if not auto:
            s.host_site = None
            s.host_reconnect_attempts = s.host_reconnect_refusals = 0
            s.host_next_reconnect_at = 0.0
        cfg = dict(site_config)
        label = f"{cfg.get('username', '')}@{cfg.get('host', '')}"
        if cfg.get("use_jump"):
            label += f" via {cfg.get('jump_host')}"
        name = cfg.get("name") or cfg.get("host") or "Other computer"
        hp = s.host_pane
        hp.set_site_name(name)
        if not auto:
            hp.set_connected_state(False)
        hp.show_connecting(label)
        s.left_stack.setCurrentWidget(hp)
        self._update_left_side_ui(s)
        s.transfer_widget.log_message("INFO", f"{'Reconnecting' if auto else 'Connecting'} left side to "
                                              f"{name} ({label})")

        def finished(res):
            ok, message = res
            if s.closed or gen != s.host_gen:
                if ok and (s.closed or (not s.host_connecting and s.host_site is None)):
                    s.host_conn.close_async()  # cancelled or closed meanwhile
                return
            s.host_connecting = False
            if ok:
                s.host_site = cfg
                s.host_reconnect_attempts = s.host_reconnect_refusals = 0
                s.host_next_reconnect_at = 0.0
                hp.set_connected_state(True, label)
                target = (cfg.get("remote_dir") or "").strip()
                if auto and hp.current_path not in ("", "/"):
                    target = hp.current_path
                if target:
                    hp.navigate_to(target)
                else:
                    hp.go_home()
                s.transfer_widget.log_message("SUCCESS", f"Left side: {message}")
                if auto:
                    s.worker.retry_interrupted()
                self._update_left_side_ui(s)
                s.worker._wake.set()  # copies waiting for this side can start
                return
            if message == SftpConnection.LOGIN_CANCELLED:
                s.transfer_widget.log_message("WARNING", f"Left side: login to {name} cancelled.")
                s.host_site = None
                self.use_this_computer(s, confirm=False)
                return
            s.transfer_widget.log_message("ERROR", f"Left side: could not connect to {name}: {message}")
            if auto:  # the watchdog tries again (or gives up)
                s.host_reconnect_attempts, s.host_reconnect_refusals, wait = self._after_failed_reconnect(
                    s.host_reconnect_attempts, s.host_reconnect_refusals, message)
                s.host_next_reconnect_at = time.monotonic() + wait
                return
            s.host_site = None
            self.use_this_computer(s, confirm=False)
            QMessageBox.critical(self, "Connection error", f"Could not connect to {name}:\n\n{message}")

        run_async(s.host_conn.connect, cfg, on_result=finished,
                  on_error=lambda msg: finished((False, msg)), owner=self)

    def use_this_computer(self, s: Session, confirm: bool = True):
        """Left side back to this computer; closes the connection to the other one."""
        with s.worker._lock:  # transfer threads add tasks meanwhile
            relays = [t for t in s.worker.tasks.values()
                      if t.type in ("push", "pull") and t.status in ("Queued", "Running")]
        if confirm and relays and QMessageBox.question(
                self, "Back to this computer",
                f"{len(relays)} copy job(s) with the other computer are still running or queued. Stop them?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        for t in relays:
            s.worker.cancel_task(t.id)
        was = s.host_site
        s.host_gen += 1
        s.host_connecting = False
        s.host_site = None
        s.host_conn.close_async()
        s.host_pane.set_connected_state(False)
        s.left_stack.setCurrentWidget(s.local_pane)
        s.local_pane.refresh()
        self._update_left_side_ui(s)
        if was:
            s.transfer_widget.log_message("INFO", "Left side is this computer again.")

    def _update_left_side_ui(self, s: Session):
        host = s.uses_host
        rp = s.remote_pane
        if host:
            name = (s.host_site or {}).get("name") or s.host_pane.title_label.text()
            rp.btn_download.setToolTip(f"Copy selected to {name} on the left")
        else:
            rp.btn_download.setToolTip(rp.SEND_TIP)
        self._update_tab(s)

    def _check_host_connection(self, s: Session):
        """Watchdog part for the left-side computer: reconnect when its link drops."""
        if s.closed or s.host_connecting or s.host_site is None or not s.uses_host:
            return
        if s.host_conn.check_alive():
            return
        if time.monotonic() < s.host_next_reconnect_at:
            return
        s.host_reconnect_attempts += 1
        if s.host_reconnect_attempts > len(self.RECONNECT_WAITS):
            name = s.host_site.get("name") or s.host_site.get("host")
            s.transfer_widget.log_message("ERROR", f"Lost the connection to {name} (left side).")
            self._cancel_relay_tasks(s)
            s.host_site = None
            s.host_pane.set_connected_state(False)
            s.host_pane.show_empty(f"Lost the connection to {name}\n\n"
                                   "Pick it again with the plug button above, or go back to this computer.")
            self._update_tab(s)
            return
        s.transfer_widget.log_message(
            "WARNING", f"Left side connection lost — reconnecting (attempt {s.host_reconnect_attempts}/"
                       f"{len(self.RECONNECT_WAITS)})…")
        self.connect_host(s.host_site, s, auto=True)

    # ================================================================== transfers
    def receive_files(self, files: List[str], show: Optional[List[str]] = None):
        """From now on takes what other programs hand over (``nodehop --send``, ``--show``); ``files`` and ``show``:
        those of this start."""
        from nodehop import handoff
        later = lambda place, server: QTimer.singleShot(0, lambda: self.show_place(place, server))  # noqa: E731
        self._receiver = handoff.Receiver(self.offer_upload, self, later)
        if show:
            later(*show)
        if files:
            QTimer.singleShot(0, lambda: self.offer_upload(files))

    def _come_forward(self):
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_place(self, place: str, server: str = ""):
        """Shows a file in its folder: here, or on a server that is connected. Another program asked for it
        (``nodehop --show``), so nothing is connected without a question."""
        from nodehop import places
        self._come_forward()
        found = places.split_place(place, on_server=bool(server))
        if found is None:
            return
        name, path = found
        if not name:
            s = next((s for s in [self.session, *self.sessions] if not s.uses_host), None) or self._new_session()
            self.session_tabs.setCurrentWidget(s.workspace)
            s.local_pane.show_file(path)
            return
        machine = places.parse_server(server) if server else None
        sides = []  # the tab being looked at first; a server can be on either side
        for s in sorted(self.sessions, key=lambda s: s is not self.session):
            sides.append((s, s.conn, s.remote_pane, s.site))
            if s.uses_host:
                sides.append((s, s.host_conn, s.host_pane, s.host_site))
        sides = [x for x in sides if x[1].is_connected and not x[0].closed]
        hit = None
        # by the machine; if no one is known by it (an address here, a name there), by the site's name
        for how in ([machine, None] if machine else [None]):
            hit = next((x for x in sides if places.is_site(x[3], name, how)), None)
            site = None if hit else next((x for x in self.cfg.sites if places.is_site(x, name, how)), None)
            if hit or site:
                break
        if hit is None and site is not None:
            if QMessageBox.question(
                    self, "Show folder", f"{site.get('name') or name} is not connected. Connect and open this folder?\n\n"
                                         f"{posixpath.dirname(path)}") == QMessageBox.StandardButton.Yes:
                self.connect_to_site({**site, "remote_dir": posixpath.dirname(path)})
            return
        if hit is None and sides:
            labels = [f"{i + 1}. {places.name_of(x[3] or {})}" for i, x in enumerate(sides)]
            chosen, ok = QInputDialog.getItem(
                self, "Show folder", f"No connection is known as {name}{f' ({server})' if server else ''}.\n"
                                     f"Open {posixpath.dirname(path)} on:", labels, 0, False)
            if ok:
                hit = sides[labels.index(chosen)]
        elif hit is None:
            QMessageBox.information(self, "Show folder",
                                    f"Connect to {server or name} first, then open the folder again:\n\n{posixpath.dirname(path)}")
        if hit is not None:
            self.session_tabs.setCurrentWidget(hit[0].workspace)
            hit[2].show_file(path)

    def offer_upload(self, files: List[str]):
        """Asks where to put the files; nothing is uploaded before the user presses Send."""
        if not files:
            return
        from nodehop.ui.send_dialog import SendDialog
        self._come_forward()
        dlg = SendDialog(self, files)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _handle_upload(self, local_paths: List[str], target_remote_dir: str, s: Optional[Session] = None):
        s = s or self.session
        if not s.conn.is_connected:
            QMessageBox.warning(self, "Not connected", "Connect to a server before uploading files.")
            return
        dest_dir = target_remote_dir or s.remote_pane.current_path
        entries = []
        for p in local_paths:
            if not os.path.exists(p):
                s.transfer_widget.log_message("WARNING", f"Skipped missing file: {p}")
                continue
            is_dir = os.path.isdir(p)
            try:
                size = 0 if is_dir else os.path.getsize(p)
            except OSError:
                size = 0
            entries.append({"name": os.path.basename(p.rstrip(os.sep + "/")), "path": p,
                            "is_dir": is_dir, "size": size})
        if entries:
            self._send_after_check("upload", entries, dest_dir, s, s.conn, s.remote_pane)

    LIST_FROM = 100  # more items than this: list the folder once instead of asking for each name

    def _send_after_check(self, kind: str, entries: List[Dict[str, Any]], dest_dir: str, s: Session,
                          conn, pane: QWidget):
        """Queues ``entries`` for the remote folder ``dest_dir`` on ``conn``, after asking about
        those that already exist there (looked up in the background)."""
        def server():
            info = conn.current_site_info or {}
            return info.get("host"), info.get("port"), info.get("username")

        before = server()
        title = "Download" if kind == "pull" else "Upload"
        same = repeated_names([posixpath.basename(str(e.get("name") or e["path"]).rstrip("/")) for e in entries])
        if same:
            pane.warn_same_names(title, same)
            return

        def preflight():
            named = [(e, (e.get("name") or posixpath.basename(str(e.get("path", "")).rstrip("/"))).strip("/"))
                     for e in entries]
            named = [(e, name) for e, name in named if name]
            if len(named) > self.LIST_FROM:
                _real, listing = conn.list_dir_resolved(dest_dir, show_hidden=True)
                there = {x["name"]: bool(x["is_dir"]) for x in listing}
                return [(e, name, there[name]) for e, name in named if name in there]
            found = []
            for e, name in named:
                st = conn.lstat(posixpath.join(dest_dir, name))
                if st is not None:
                    found.append((e, name, stat.S_ISDIR(getattr(st, "st_mode", None) or 0)))
            return found

        def done(conflicts):
            if s.closed:
                return
            if (not s.conn.is_connected or not conn.is_connected or server() != before
                    or (kind != "upload" and not s.uses_host)):
                s.transfer_widget.log_message(
                    "WARNING", f"{title} not started: the connection changed while checking the destination.")
                return
            selected = entries
            if conflicts:
                extra = {} if kind == "pull" else {"title": title}
                choice = self._confirm_download_conflicts(
                    conflicts, len(entries), dest_dir, posix_dest=True, **extra)
                if choice == "cancel":
                    return
                if choice == "skip":
                    conflict_paths = {e["path"] for e, _, _ in conflicts}
                    selected = [e for e in entries if e["path"] not in conflict_paths]
            for entry in selected:
                s.worker.add_transfer(kind, entry["path"], dest_dir,
                                      is_dir=bool(entry.get("is_dir")), size=int(entry.get("size") or 0))
            if selected:
                s.transfer_widget.tabs.setCurrentIndex(0)

        def failed(msg):
            if not s.closed:
                QMessageBox.warning(self, title, f"Could not check destination folder:\n{msg}")

        run_async(preflight, on_result=done, on_error=failed, owner=pane)

    def _confirm_download_conflicts(
        self,
        conflicts: List[tuple],
        total_count: int,
        dest_dir: str,
        posix_dest: bool = False,
        title: str = "Download",
    ) -> str:
        """Warn when files or folders to download (or upload) already exist in ``dest_dir``.
        Each conflict is ``(entry, name, existing_is_dir)``.
        Returns ``'overwrite'``, ``'skip'``, or ``'cancel'``."""
        dest_name = (
            posixpath.basename(dest_dir.rstrip("/")) if posix_dest
            else os.path.basename(dest_dir.rstrip(os.sep + "/"))
        ) or dest_dir
        if len(conflicts) == 1:
            entry, name, existing_is_dir = conflicts[0]
            incoming_is_dir = bool(entry.get("is_dir"))
            if existing_is_dir and incoming_is_dir:
                msg = (f"The folder '{name}' already exists in '{dest_name}'.\n\n"
                       "Merge into it and overwrite any matching files inside?")
            elif not existing_is_dir and not incoming_is_dir:
                msg = f"The file '{name}' already exists in '{dest_name}'.\n\nOverwrite the existing file?"
            else:
                existing_kind = "folder" if existing_is_dir else "file"
                msg = (f"A {existing_kind} named '{name}' already exists in '{dest_name}'.\n\n"
                       f"Continue {title.lower()}ing anyway?")
        else:
            labels = [
                f"{name}/" if (existing_is_dir or entry.get("is_dir")) else name
                for entry, name, existing_is_dir in conflicts
            ]
            shown = ", ".join(labels[:5]) + ("…" if len(labels) > 5 else "")
            all_dirs = all(existing_is_dir and bool(entry.get("is_dir")) for entry, _, existing_is_dir in conflicts)
            all_files = all(
                not existing_is_dir and not bool(entry.get("is_dir")) for entry, _, existing_is_dir in conflicts
            )
            if all_dirs:
                question = "Merge into the existing folders and overwrite any matching files?"
            elif all_files:
                question = "Overwrite the existing files?"
            else:
                question = "Overwrite existing files and merge into existing folders?"
            msg = (f"{len(conflicts)} item(s) already exist in '{dest_name}':\n\n"
                   f"{shown}\n\n{question}")

        box = QMessageBox(QMessageBox.Icon.Warning, title, msg, parent=self)
        btn_overwrite = box.addButton("Overwrite", QMessageBox.ButtonRole.DestructiveRole)
        btn_skip = None
        if len(conflicts) < total_count:
            btn_skip = box.addButton("Skip existing", QMessageBox.ButtonRole.AcceptRole)
        btn_cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_overwrite:
            return "overwrite"
        if btn_skip is not None and clicked is btn_skip:
            return "skip"
        return "cancel"

    def _handle_download(self, remote_entries: List[Dict[str, Any]], target_local_dir: str,
                         s: Optional[Session] = None):
        s = s or self.session
        if not remote_entries:
            return
        if s.uses_host:
            # The left side is another computer: copy there instead of to this one
            self._handle_relay("pull", remote_entries, target_local_dir, s)
            return
        if not s.conn.is_connected:
            QMessageBox.warning(self, "Not connected", "Connect to a server before downloading files.")
            return
        dest_dir = target_local_dir or s.local_pane.current_path
        if not os.access(dest_dir, os.W_OK):
            QMessageBox.warning(self, "Download", f"The local folder is not writable:\n{dest_dir}")
            return
        same = repeated_names([os.path.normcase(local_name_for(e["path"])) for e in remote_entries])
        if same:
            s.local_pane.warn_same_names("Download", same)
            return
        conflicts = []
        for entry in remote_entries:
            name = (entry.get("name") or posixpath.basename(str(entry.get("path", "")).rstrip("/"))).strip("/")
            if not name:
                continue
            target_path = os.path.join(dest_dir, local_name_for(name))
            if os.path.lexists(target_path):
                conflicts.append((entry, name, os.path.isdir(target_path)))
        entries_to_download = list(remote_entries)
        if conflicts:
            choice = self._confirm_download_conflicts(conflicts, len(remote_entries), dest_dir)
            if choice == "cancel":
                return
            if choice == "skip":
                conflict_paths = {e["path"] for e, _, _ in conflicts}
                entries_to_download = [e for e in remote_entries if e["path"] not in conflict_paths]
                if not entries_to_download:
                    return
        for entry in entries_to_download:
            s.worker.add_transfer("download", entry["path"], dest_dir,
                                  is_dir=bool(entry.get("is_dir")), size=int(entry.get("size") or 0))
        s.transfer_widget.tabs.setCurrentIndex(0)

    def _handle_relay(self, kind: str, entries: List[Dict[str, Any]], target_dir: str, s: Session):
        """Copy between the two remote sides of a tab, streamed through this computer.
        ``push``: left computer -> server; ``pull``: server -> left computer."""
        if not entries:
            return
        if not s.conn.is_connected:
            QMessageBox.warning(self, "Not connected", "Connect to a server on the right side first.")
            return
        if not s.uses_host or not s.host_conn.is_connected:
            QMessageBox.warning(self, "Not connected", "The other computer on the left side is not connected.")
            return
        dest_pane = s.remote_pane if kind == "push" else s.host_pane
        dest_dir = target_dir or dest_pane.current_path

        self._send_after_check(kind, list(entries), dest_dir, s,
                               s.conn if kind == "push" else s.host_conn, dest_pane)

    def _on_transfer_task_completed(self, task_id: str, s: Session):
        if s.closed:
            return
        with s.worker._lock:
            task = s.worker.tasks.get(task_id)
        if not task:
            return
        if task.type in ("upload", "push"):
            s.refresh_remote_timer.start()
        elif task.type == "pull":
            s.refresh_host_timer.start()
        else:
            s.refresh_local_timer.start()

    # ================================================================== help & tutorial
    def is_tutorial_seen(self) -> bool:
        return bool(self.cfg.settings.get("onboarding_tutorial_seen", False))

    def mark_tutorial_seen(self):
        if not self.cfg.settings.get("onboarding_tutorial_seen", False):
            self.cfg.settings["onboarding_tutorial_seen"] = True
            self.cfg.save_settings()

    def start_onboarding_tutorial(self):
        """Starts or replays the 13-step interactive hands-on tutorial (Help -> Interactive Tutorial, F1)."""
        self.onboarding_tour.start(0)

    def _schedule_first_run_tutorial(self):
        if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if not self.is_tutorial_seen():
            QTimer.singleShot(1600, self._maybe_prompt_first_run_tutorial)

    def _maybe_prompt_first_run_tutorial(self):
        if not self.is_tutorial_seen() and self.isVisible():
            self.onboarding_tour.prompt_first_run()

    def _show_guide(self):
        msg = (
            "<h3>Clusters &amp; jump hosts</h3>"
            "<p>If a cluster is only reachable from inside an institution network, NodeHop can hop through "
            "an intermediate computer (bastion / lab PC). Files stream through the tunnel and are never "
            "stored on the intermediate machine.</p>"
            "<ol>"
            "<li><b>Private mesh VPN (recommended):</b> set up the same VPN on the lab PC and on this computer. "
            "Use the lab PC's VPN address as <b>Jump host</b> and the cluster's internal "
            "address as <b>Host</b>.</li>"
            "<li><b>Direct (TRUBA / UHeM via VPN):</b> leave the jump host off and connect directly.</li>"
            "<li><b>Drag &amp; drop:</b> drag files between the two panes (or from your file manager) "
            "to transfer them.</li>"
            "<li><b>Edit in place:</b> select a file and press <b>F4</b> to edit it without downloading.</li>"
            "<li><b>Terminal sync:</b> press <b>Ctrl+G</b> to jump to the folder of your open SSH terminal.</li>"
            "</ol>"
        )
        QMessageBox.information(self, "Guide", msg)

    def _show_about(self):
        QMessageBox.about(
            self, "About NodeHop",
            f"<h3>NodeHop {APP_VERSION}</h3>"
            "<p>HPC &amp; multi-hop SFTP file transfer client.</p>"
            "<ul>"
            "<li>Dual-pane browser with drag &amp; drop</li>"
            "<li>SSH jump host (ProxyJump) support</li>"
            "<li>In-place editor for local and remote files</li>"
            "<li>Background transfer queue with retry, progress and ETA</li>"
            "<li>Automatic reconnect when the connection drops</li>"
            "<li>SLURM / GPU / disk console</li>"
            "</ul>"
            "<p>Free software under the GNU GPL, version 3 or later, without any warranty. See the "
            "LICENSE and THIRD_PARTY_NOTICES.md files.</p>"
        )

    # ================================================================== self-update
    def _toggle_auto_update_check(self, checked: bool):
        self.cfg.settings["check_updates_on_startup"] = bool(checked)
        self.cfg.save_settings()

    def check_for_updates(self, silent: bool = False):
        """Looks on GitHub for new commits. ``silent``: startup check, only speaks up
        (as a toast) when an update can actually be installed."""
        if self._update_busy:
            return
        from nodehop import updater
        self._update_busy = True
        self.act_check_updates.setEnabled(False)
        if not silent:
            self.statusBar().showMessage("Checking GitHub for updates…")

        def done(st):
            self._update_busy = False
            self.act_check_updates.setEnabled(True)
            if not silent:
                self.statusBar().clearMessage()
            self._on_update_status(st, silent)

        def failed(msg):
            done(updater.UpdateStatus(updater.ERROR, f"Could not check for updates:\n{msg}"))

        run_async(updater.check, on_result=done, on_error=failed, owner=self)

    def _on_update_status(self, st, silent: bool):
        from nodehop import updater
        if st.state == updater.AVAILABLE and not st.dirty_files:
            if silent:
                self.toasts.show("Update available", st.message, "info",
                                 action_text="Update…", action=lambda: self._confirm_update(st),
                                 timeout_ms=20000)
            else:
                self._confirm_update(st)
            return
        if silent:
            return  # never nag at startup about errors, missing git, local edits, …
        if st.state == updater.UP_TO_DATE:
            QMessageBox.information(self, "Check for updates", st.message)
        elif st.state == updater.AVAILABLE:  # but local edits block it
            files = "\n".join(f"  {f}" for f in st.dirty_files[:10])
            QMessageBox.warning(
                self, "Check for updates",
                f"{st.message}\n\nThese files were changed in this copy, so NodeHop will not "
                f"update itself (your changes would be at risk):\n{files}\n\n"
                "Commit or undo those changes, then try again.")
        else:
            QMessageBox.warning(self, "Check for updates", st.message)

    def _confirm_update(self, st):
        active = sum(x.worker.active_count() for x in self.sessions)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Update NodeHop")
        text = f"{st.message}\n\nDownload the update and restart NodeHop now?"
        if active:
            text += f"\n\n{active} transfer(s) are still running or queued and will be cancelled."
        box.setText(text)
        if st.commits:
            box.setDetailedText("What's new:\n\n" + "\n".join(st.commits))
        btn_go = box.addButton("Update and restart", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_go)
        box.exec()
        if box.clickedButton() is btn_go:
            self._apply_update()

    def _apply_update(self):
        if self._update_busy:
            return
        from nodehop import updater
        self._update_busy = True
        self.act_check_updates.setEnabled(False)
        self.statusBar().showMessage("Downloading update from GitHub…")

        def done(res):
            self._update_busy = False
            self.act_check_updates.setEnabled(True)
            self.statusBar().clearMessage()
            msg = "NodeHop was updated. It will now restart."
            if res.requirements_changed:
                msg += ("\n\nThe update also changed requirements.txt. If NodeHop does not start, run:\n"
                        "  pip install -r requirements.txt")
            QMessageBox.information(self, "Update NodeHop", msg)
            self._restart_after_close = True
            # Transfers were already confirmed in the update dialog: don't ask a second time
            self._skip_quit_confirm = True
            if not self.close():
                self._restart_after_close = False
                self._skip_quit_confirm = False

        def failed(msg):
            self._update_busy = False
            self.act_check_updates.setEnabled(True)
            self.statusBar().clearMessage()
            QMessageBox.warning(self, "Update NodeHop", f"The update could not be installed. "
                                f"Nothing was changed.\n\n{msg}")

        run_async(updater.apply, on_result=done, on_error=failed, owner=self)

    # ================================================================== window state
    def _restore_window_state(self):
        try:
            geo = self.cfg.settings.get("window_geometry")
            if geo:
                self.restoreGeometry(QByteArray.fromBase64(geo.encode("ascii")))
            # Pane sizes are restored by each tab (Session) from the same settings
        except Exception:
            pass

    def _save_window_state(self):
        try:
            self.cfg.settings["window_geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
            self.cfg.settings["h_splitter"] = bytes(self.h_splitter.saveState().toBase64()).decode("ascii")
            self.cfg.settings["v_splitter"] = bytes(self.v_splitter.saveState().toBase64()).decode("ascii")
            self.cfg.save_settings()
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_min_width_set", False):
            # Never narrower than the connect bar needs with the logo mark only (no clipped buttons).
            # Measured once shown, when styles and fonts are final.
            self._min_width_set = True
            shown = self.brand_name.isVisible()
            self.brand_name.setVisible(False)
            need = self.header.minimumSizeHint().width()
            self.brand_name.setVisible(shown)
            self.setMinimumWidth(max(980, need))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "brand_name"):
            # Narrow window: keep just the logo mark so the connect bar fits
            self.brand_name.setVisible(self.width() >= 1180)

    def closeEvent(self, event):
        active = sum(x.worker.active_count() for x in self.sessions)
        if active and not getattr(self, "_skip_quit_confirm", False):
            reply = QMessageBox.question(
                self, "Quit NodeHop",
                f"{active} transfer(s) are still running or queued.\nQuit anyway and cancel them?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._watchdog.stop()
        self._settings_save_timer.stop()
        if getattr(self, "_receiver", None) is not None:
            self._receiver.close()
        if hasattr(self, "onboarding_tour"):
            self.onboarding_tour.stop(mark_seen=False)
        self._save_window_state()  # also writes any pending settings
        for x in self.sessions:
            x.shutdown()
        # Stream threads (Live Log, SSH terminal) notice a stop within ~0.2 s; let them end
        # before Python tears down their QThread objects
        from nodehop.ui import embedded_terminal, live_log_dialog
        threads = list(live_log_dialog._live_workers) + list(embedded_terminal._live_readers)
        for w in list(live_log_dialog._live_workers):
            w.stop()
        for t in threads:
            t.wait(500)
        wait_for_all(1500)
        hwnd = getattr(self, "_win_taskbar_hwnd", None)
        if hwnd:
            from nodehop.utils import win_taskbar
            win_taskbar.clear_window_taskbar_properties(hwnd)
            self._win_taskbar_hwnd = None
        super().closeEvent(event)
        if getattr(self, "_restart_after_close", False):
            self._restart_after_close = False
            try:
                from nodehop import updater
                updater.spawn_relaunch()
            except OSError as e:
                QMessageBox.warning(None, "Update NodeHop",
                                    f"NodeHop was updated but could not restart itself:\n{e}\n\n"
                                    "Please start it again by hand.")
