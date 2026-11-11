import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QByteArray, QSize, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QAction, QActionGroup, QIntValidator, QKeySequence, QPixmap
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPushButton, QSpinBox, QSplitter, QStatusBar, QVBoxLayout, QWidget
)

from filecan.config import ConfigManager
from filecan.sftp_engine import SftpConnection
from filecan.transfer_manager import TransferWorker
from filecan.ui import icons, theme
from filecan.ui.async_utils import run_async, wait_for_all
from filecan.ui.file_table import make_icon_button, retint_buttons
from filecan.ui.widgets import PortEdit
from filecan.ui.local_pane import LocalPane
from filecan.ui.remote_pane import RemotePane
from filecan.ui.site_manager_dialog import SiteManagerDialog
from filecan.ui.slurm_dialog import HpcToolsDialog
from filecan.ui.transfer_widget import TransferWidget

APP_VERSION = "1.1.0"
BASE_DIR = Path(__file__).resolve().parents[2]


def _field(placeholder: str, width: Optional[int] = None, password: bool = False) -> QLineEdit:
    e = QLineEdit()
    e.setPlaceholderText(placeholder)
    e.setClearButtonEnabled(not password)
    if width:
        e.setFixedWidth(width)
    if password:
        e.setEchoMode(QLineEdit.EchoMode.Password)
    return e


def _port(value: int = 22) -> PortEdit:
    return PortEdit(value)


class MainWindow(QMainWindow):
    """
    Main NodeHop window:
    - Header with quick connect (optional jump host) and shortcuts to Sites / HPC tools / theme
    - Local and remote file cards side by side with drag & drop between them
    - Transfer queue + activity log card at the bottom
    - Connection watchdog with automatic reconnect
    """

    def __init__(self):
        super().__init__()
        self.cfg = ConfigManager()
        self.conn = SftpConnection()
        self.conn.keepalive_interval = int(self.cfg.settings.get("keepalive_interval", 30) or 30)
        self.transfer_worker = TransferWorker(self.conn, self.cfg.settings.get("max_concurrent_transfers", 4))

        self._connecting = False
        self._connect_gen = 0
        self._active_site: Optional[Dict[str, Any]] = None
        self._reconnect_attempts = 0
        self._user_disconnected = True

        self.setWindowTitle("NodeHop")
        self.resize(1320, 860)
        self.setMinimumSize(980, 620)

        self._init_menu()
        self._init_header()
        self._init_central_ui()
        self._init_statusbar()
        self._connect_signals()

        # Debounced pane refresh after transfers complete (avoids hundreds of listings)
        self._refresh_remote_timer = QTimer(self, singleShot=True, interval=700)
        self._refresh_remote_timer.timeout.connect(lambda: self.remote_pane.refresh())
        self._refresh_local_timer = QTimer(self, singleShot=True, interval=700)
        self._refresh_local_timer.timeout.connect(lambda: self.local_pane.refresh())

        # Connection watchdog
        self._watchdog = QTimer(self, interval=4000)
        self._watchdog.timeout.connect(self._check_connection)
        self._watchdog.start()

        theme.manager.changed.connect(self._on_theme_changed)
        self.set_theme(self.cfg.settings.get("theme", "light"), save=False)
        self._restore_window_state()
        self._set_status("idle", "Not connected")

    # ================================================================== UI setup
    def _init_menu(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("&File")
        act_sites = QAction("Site Manager…", self)
        act_sites.setShortcut(QKeySequence("Ctrl+S"))
        act_sites.triggered.connect(self.open_site_manager)
        file_menu.addAction(act_sites)

        self.act_disconnect = QAction("Disconnect", self)
        self.act_disconnect.setShortcut(QKeySequence("Ctrl+D"))
        self.act_disconnect.triggered.connect(self.disconnect_session)
        self.act_disconnect.setEnabled(False)
        file_menu.addAction(self.act_disconnect)

        file_menu.addSeparator()
        act_exit = QAction("Quit", self)
        act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        act_exit.triggered.connect(self.close)
        file_menu.addAction(act_exit)

        view_menu = menubar.addMenu("&View")
        self.act_hidden = QAction("Show hidden files", self, checkable=True)
        self.act_hidden.setShortcut(QKeySequence("Ctrl+H"))
        self.act_hidden.setChecked(bool(self.cfg.settings.get("show_hidden_files", False)))
        self.act_hidden.toggled.connect(self._toggle_hidden_files)
        view_menu.addAction(self.act_hidden)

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

        tools_menu = menubar.addMenu("&Tools")
        act_hpc = QAction("HPC && SLURM console…", self)
        act_hpc.setShortcut(QKeySequence("Ctrl+T"))
        act_hpc.triggered.connect(self.open_hpc_dialog)
        tools_menu.addAction(act_hpc)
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
        act_guide = QAction("Cluster && jump host guide", self)
        act_guide.triggered.connect(self._show_guide)
        help_menu.addAction(act_guide)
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

        # Brand
        logo = QLabel()
        icon_path = BASE_DIR / "assets" / "icon.png"
        if icon_path.exists():
            pm = QPixmap(str(icon_path))
            dpr = self.devicePixelRatioF()
            pm = pm.scaled(int(30 * dpr), int(30 * dpr), Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            logo.setPixmap(pm)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        t = QLabel("NodeHop")
        t.setObjectName("brandTitle")
        st = QLabel("HPC · SFTP · Jump host")
        st.setObjectName("brandSubtitle")
        brand.addWidget(t)
        brand.addWidget(st)
        row.addWidget(logo)
        row.addLayout(brand)
        row.addSpacing(18)

        # Quick connect
        self.qc_host = _field("Host (e.g. login.uhem.itu.edu.tr)")
        self.qc_host.setMinimumWidth(200)
        self.qc_user = _field("Username", 130)
        self.qc_pass = _field("Password", 130, password=True)
        self.qc_port = _port()
        for w in (self.qc_host, self.qc_user, self.qc_pass):
            w.returnPressed.connect(self._on_quick_connect_clicked)
        row.addWidget(self.qc_host, 1)
        row.addWidget(self.qc_user)
        row.addWidget(self.qc_pass)
        row.addWidget(self.qc_port)

        self.btn_toggle_jump = QPushButton("Jump host")
        self.btn_toggle_jump.setObjectName("ghostBtn")
        self.btn_toggle_jump.setProperty("iconName", "route")
        self.btn_toggle_jump.setCheckable(True)
        self.btn_toggle_jump.setToolTip("Connect through an intermediate host (ProxyJump / bastion)")
        self.btn_toggle_jump.toggled.connect(self._toggle_quick_jump_bar)
        row.addWidget(self.btn_toggle_jump)

        self.btn_quick_connect = QPushButton("Connect")
        self.btn_quick_connect.setObjectName("primaryBtn")
        self.btn_quick_connect.setProperty("iconName", "zap")
        self.btn_quick_connect.setProperty("iconColor", "accent_text")
        self.btn_quick_connect.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick_connect.clicked.connect(self._on_quick_connect_clicked)
        row.addWidget(self.btn_quick_connect)

        self.btn_quick_disconnect = QPushButton("Disconnect")
        self.btn_quick_disconnect.setObjectName("dangerBtn")
        self.btn_quick_disconnect.setProperty("iconName", "unplug")
        self.btn_quick_disconnect.setProperty("iconColor", "danger")
        self.btn_quick_disconnect.clicked.connect(self.disconnect_session)
        self.btn_quick_disconnect.setVisible(False)
        row.addWidget(self.btn_quick_disconnect)

        sep = QFrame()
        sep.setFixedWidth(1)
        sep.setFixedHeight(24)
        sep.setObjectName("vsep")
        row.addSpacing(4)
        row.addWidget(sep)
        row.addSpacing(4)

        self.btn_sites = QPushButton("Sites")
        self.btn_sites.setProperty("iconName", "bookmark")
        self.btn_sites.setToolTip("Site Manager (Ctrl+S)")
        self.btn_sites.clicked.connect(self.open_site_manager)
        row.addWidget(self.btn_sites)

        self.btn_hpc = make_icon_button("cpu", "HPC & SLURM console (Ctrl+T)", self.open_hpc_dialog)
        row.addWidget(self.btn_hpc)
        self.btn_theme = make_icon_button("moon", "Toggle light / dark theme", self._toggle_theme)
        row.addWidget(self.btn_theme)
        outer.addLayout(row)

        # Jump host row
        self.jump_bar_widget = QWidget()
        jr = QHBoxLayout(self.jump_bar_widget)
        jr.setContentsMargins(0, 0, 0, 0)
        jr.setSpacing(8)
        lbl = QLabel("Via jump host")
        lbl.setObjectName("fieldLabel")
        self.jump_icon = QLabel()
        jr.addSpacing(162)
        jr.addWidget(self.jump_icon)
        jr.addWidget(lbl)
        self.qc_jump_host = _field("Jump host (lab PC / Tailscale 100.x.x.x)")
        self.qc_jump_host.setMinimumWidth(200)
        self.qc_jump_user = _field("Jump user", 130)
        self.qc_jump_pass = _field("Jump password", 130, password=True)
        self.qc_jump_port = _port()
        jr.addWidget(self.qc_jump_host, 1)
        jr.addWidget(self.qc_jump_user)
        jr.addWidget(self.qc_jump_pass)
        jr.addWidget(self.qc_jump_port)
        jr.addStretch()
        self.jump_bar_widget.setVisible(False)
        outer.addWidget(self.jump_bar_widget)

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

        self.v_splitter = QSplitter(Qt.Orientation.Vertical)
        self.v_splitter.setChildrenCollapsible(False)
        self.h_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.h_splitter.setChildrenCollapsible(False)

        last_dir = self.cfg.settings.get("last_local_dir", str(Path.home()))
        self.local_pane = LocalPane(initial_path=last_dir)
        self.remote_pane = RemotePane(self.conn)
        show_hidden = bool(self.cfg.settings.get("show_hidden_files", False))
        self.local_pane.show_hidden = show_hidden
        self.remote_pane.show_hidden = show_hidden
        if show_hidden:
            self.local_pane.refresh()

        self.h_splitter.addWidget(self.local_pane)
        self.h_splitter.addWidget(self.remote_pane)
        self.h_splitter.setSizes([640, 640])

        self.transfer_widget = TransferWidget(self.transfer_worker)
        self.v_splitter.addWidget(self.h_splitter)
        self.v_splitter.addWidget(self.transfer_widget)
        self.v_splitter.setStretchFactor(0, 3)
        self.v_splitter.setStretchFactor(1, 1)
        self.v_splitter.setSizes([560, 230])

        bl.addWidget(self.v_splitter)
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
        ver = QLabel(f"v{APP_VERSION}  ")
        self.statusbar.addPermanentWidget(ver)

    def _connect_signals(self):
        self.local_pane.upload_requested.connect(self._handle_upload)
        self.local_pane.download_drop_requested.connect(self._handle_download)
        self.remote_pane.download_requested.connect(self._handle_download)
        self.remote_pane.upload_drop_requested.connect(self._handle_upload)
        self.remote_pane.connection_problem.connect(lambda msg: self._check_connection())
        self.local_pane.path_changed.connect(self._on_local_path_changed)
        self.local_pane.status_message_requested.connect(self._show_status_message)
        self.remote_pane.status_message_requested.connect(self._show_status_message)
        self.transfer_worker.task_completed.connect(self._on_transfer_task_completed)

    # ================================================================== theme
    def set_theme(self, theme_name: str, save: bool = True):
        theme_name = "dark" if theme_name == "dark" else "light"
        if save:
            self.cfg.settings["theme"] = theme_name
            self.cfg.save_settings()
        theme.manager.apply(theme_name)
        self.act_light_theme.setChecked(theme_name == "light")
        self.act_dark_theme.setChecked(theme_name == "dark")

    def _toggle_theme(self):
        self.set_theme("light" if theme.current()["name"] == "dark" else "dark")

    def _on_theme_changed(self, pal):
        self.btn_theme.setProperty("iconName", "sun" if pal["name"] == "dark" else "moon")
        retint_buttons(self.header)
        self.jump_icon.setPixmap(icons.pixmap("route", pal["text_muted"], 16))
        sep = self.header.findChild(QFrame, "vsep")
        if sep:
            sep.setStyleSheet(f"background-color: {pal['border']};")
        # re-apply pill colors
        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)

    # ================================================================== status
    def _set_status(self, state: str, text: str, detail: str = ""):
        """state: idle | busy | ok | error"""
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

    def _show_status_message(self, message: str):
        self.statusbar.showMessage(message, 6000)
        self.transfer_widget.log_message("INFO", message)

    # ================================================================== view helpers
    def _toggle_quick_jump_bar(self, checked: bool):
        self.jump_bar_widget.setVisible(checked)
        if checked:
            self.qc_jump_host.setFocus()

    def _toggle_hidden_files(self, checked: bool):
        self.local_pane.show_hidden = checked
        self.remote_pane.show_hidden = checked
        self.cfg.settings["show_hidden_files"] = checked
        self.cfg.save_settings()
        self._refresh_all()

    def _refresh_all(self):
        self.local_pane.refresh()
        if self.conn.is_connected:
            self.remote_pane.refresh()

    def _on_local_path_changed(self, new_path: str):
        self.cfg.settings["last_local_dir"] = new_path
        self.cfg.save_settings()

    # ================================================================== dialogs
    def open_site_manager(self):
        dlg = SiteManagerDialog(self.cfg, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.connect_requested and dlg.target_site_to_connect:
            self.connect_to_site(dlg.target_site_to_connect)

    def open_hpc_dialog(self):
        if not self.conn.is_connected:
            QMessageBox.information(self, "Connection required",
                                    "Connect to a cluster first to use the SLURM / HPC console.")
            return
        dlg = HpcToolsDialog(self.conn, self)
        dlg.exec()

    # ================================================================== connection
    def _on_quick_connect_clicked(self):
        host = self.qc_host.text().strip()
        user = self.qc_user.text().strip()
        if not host or not user:
            self._show_status_message("Enter at least a host and a username to connect.")
            (self.qc_host if not host else self.qc_user).setFocus()
            return
        use_jump = self.btn_toggle_jump.isChecked()
        if use_jump and (not self.qc_jump_host.text().strip() or not self.qc_jump_user.text().strip()):
            self._show_status_message("Jump host is enabled: enter the jump host and its username.")
            self.qc_jump_host.setFocus()
            return
        site_config = {
            "name": f"{user}@{host}",
            "host": host,
            "port": self.qc_port.value(),
            "username": user,
            "auth_type": "password",
            "password": self.qc_pass.text(),
            "use_jump": use_jump,
            "jump_host": self.qc_jump_host.text().strip() if use_jump else "",
            "jump_port": self.qc_jump_port.value() if use_jump else 22,
            "jump_user": self.qc_jump_user.text().strip() if use_jump else "",
            "jump_auth_type": "password",
            "jump_password": self.qc_jump_pass.text() if use_jump else "",
        }
        self.connect_to_site(site_config)

    def connect_to_site(self, site_config: Dict[str, Any], auto: bool = False):
        if self._connecting:
            self._show_status_message("A connection attempt is already in progress.")
            return
        if self.conn.is_connected and not auto:
            active = self.transfer_worker.active_count()
            msg = f"Disconnect from the current server and connect to {site_config.get('host')}?"
            if active:
                msg += f"\n\n{active} transfer(s) in progress will be interrupted."
            if QMessageBox.question(self, "Switch server", msg,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) \
                    != QMessageBox.StandardButton.Yes:
                return
            if active:
                self.transfer_worker.cancel_all()

        self._connecting = True
        self._connect_gen += 1
        gen = self._connect_gen
        self._user_disconnected = False
        self.btn_quick_connect.setEnabled(False)
        self.btn_quick_disconnect.setVisible(True)
        self.btn_quick_disconnect.setText("Cancel")

        host = site_config.get("host", "")
        label = f"{site_config.get('username', '')}@{host}"
        if site_config.get("use_jump"):
            label += f" via {site_config.get('jump_host')}"
        self._set_status("busy", "Reconnecting…" if auto else "Connecting…", label)
        self.remote_pane.show_connecting(label)
        self.transfer_widget.log_message("INFO", f"Connecting to {site_config.get('name') or host} ({label})")

        cfg = dict(site_config)
        run_async(self.conn.connect, cfg,
                  on_result=lambda res: self._on_connection_finished(gen, res, cfg, auto),
                  on_error=lambda msg: self._on_connection_finished(gen, (False, msg), cfg, auto),
                  owner=self)

    def _on_connection_finished(self, gen: int, result, site_config: Dict[str, Any], auto: bool):
        success, message = result
        if gen != self._connect_gen:
            # The user cancelled / started another attempt meanwhile. A newer attempt
            # closes the old session itself; only clean up if nothing newer is active.
            if success and not self._connecting and self._active_site is None:
                self.conn.close()
            return
        self._connecting = False
        self.btn_quick_connect.setEnabled(True)
        self.btn_quick_disconnect.setText("Disconnect")

        if success:
            self._active_site = site_config
            self._reconnect_attempts = 0
            host_label = f"{site_config.get('username')}@{site_config.get('host')}"
            if site_config.get("use_jump"):
                host_label += f"  ⇢ via {site_config.get('jump_host')}"
            self._set_status("ok", "Connected", host_label)
            self.btn_quick_disconnect.setVisible(True)
            self.act_disconnect.setEnabled(True)
            self.remote_pane.set_connected_state(True, host_label)
            self.local_pane.set_remote_connected(True)

            target_dir = (site_config.get("remote_dir") or "").strip()
            if auto and self.remote_pane.current_path not in ("", "/"):
                target_dir = self.remote_pane.current_path
            if target_dir:
                self.remote_pane.navigate_to(target_dir)
            else:
                self.remote_pane.go_home()
            self.transfer_widget.log_message("SUCCESS", message)
            if auto:
                self.transfer_widget.log_message("INFO", "Reconnected. Resuming interrupted transfers.")
                self.transfer_worker.retry_failed()
            if not auto:
                self.cfg.add_recent(site_config.get("name", host_label), site_config.get("host"))
        else:
            self._set_status("error", "Connection failed", message)
            self.btn_quick_disconnect.setVisible(False)
            self.act_disconnect.setEnabled(False)
            self.remote_pane.set_connected_state(False)
            self.local_pane.set_remote_connected(False)
            self.transfer_widget.log_message("ERROR", f"Connection failed: {message}")
            if not auto:
                self._active_site = None
                QMessageBox.critical(self, "Connection error", f"Could not connect to the server:\n\n{message}")

    def disconnect_session(self):
        if self._connecting:
            # Cancel the pending attempt: ignore its result when it arrives
            self._connect_gen += 1
            self._connecting = False
            self.btn_quick_connect.setEnabled(True)
            self.btn_quick_disconnect.setVisible(False)
            self.btn_quick_disconnect.setText("Disconnect")
            self.remote_pane.set_connected_state(False)
            self._set_status("idle", "Not connected", "Connection attempt cancelled")
            self.transfer_widget.log_message("WARNING", "Connection attempt cancelled.")
            return
        if not self.conn.is_connected:
            return
        active = self.transfer_worker.active_count()
        if active and QMessageBox.question(
                self, "Disconnect", f"{active} transfer(s) are still running or queued. Disconnect anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._user_disconnected = True
        self._active_site = None
        self.transfer_worker.cancel_all()
        self.conn.close()
        self._apply_disconnected_ui("Not connected", "")
        self.transfer_widget.log_message("INFO", "Disconnected.")

    def _apply_disconnected_ui(self, status: str, detail: str, state: str = "idle"):
        self.remote_pane.set_connected_state(False)
        self.local_pane.set_remote_connected(False)
        self.btn_quick_disconnect.setVisible(False)
        self.act_disconnect.setEnabled(False)
        self._set_status(state, status, detail)

    def _check_connection(self):
        """Watchdog: detects dropped connections and reconnects automatically (a few attempts)."""
        if self._connecting or self._user_disconnected or self._active_site is None:
            return
        if self.conn.check_alive():
            return
        self._reconnect_attempts += 1
        if self._reconnect_attempts > 3:
            self.transfer_widget.log_message("ERROR", "Connection lost and automatic reconnect failed.")
            site = self._active_site
            self._active_site = None
            self._apply_disconnected_ui("Disconnected", f"Lost connection to {site.get('host')}", "error")
            return
        self.transfer_widget.log_message(
            "WARNING", f"Connection lost — reconnecting (attempt {self._reconnect_attempts}/3)…")
        self.connect_to_site(self._active_site, auto=True)

    # ================================================================== transfers
    def _handle_upload(self, local_paths: List[str], target_remote_dir: str):
        if not self.conn.is_connected:
            QMessageBox.warning(self, "Not connected", "Connect to a server before uploading files.")
            return
        dest_dir = target_remote_dir or self.remote_pane.current_path
        for p in local_paths:
            if not os.path.exists(p):
                self.transfer_widget.log_message("WARNING", f"Skipped missing file: {p}")
                continue
            is_dir = os.path.isdir(p)
            try:
                size = 0 if is_dir else os.path.getsize(p)
            except OSError:
                size = 0
            self.transfer_worker.add_transfer("upload", p, dest_dir, is_dir=is_dir, size=size)
        self.transfer_widget.tabs.setCurrentIndex(0)

    def _handle_download(self, remote_entries: List[Dict[str, Any]], target_local_dir: str):
        if not self.conn.is_connected:
            QMessageBox.warning(self, "Not connected", "Connect to a server before downloading files.")
            return
        dest_dir = target_local_dir or self.local_pane.current_path
        if not os.access(dest_dir, os.W_OK):
            QMessageBox.warning(self, "Download", f"The local folder is not writable:\n{dest_dir}")
            return
        for entry in remote_entries:
            self.transfer_worker.add_transfer("download", entry["path"], dest_dir,
                                              is_dir=bool(entry.get("is_dir")), size=int(entry.get("size") or 0))
        self.transfer_widget.tabs.setCurrentIndex(0)

    @pyqtSlot(str)
    def _on_transfer_task_completed(self, task_id: str):
        task = self.transfer_worker.tasks.get(task_id)
        if not task:
            return
        if task.type == "upload":
            self._refresh_remote_timer.start()
        else:
            self._refresh_local_timer.start()

    # ================================================================== help
    def _show_guide(self):
        msg = (
            "<h3>Clusters &amp; jump hosts</h3>"
            "<p>If a cluster is only reachable from inside an institution network, NodeHop can hop through "
            "an intermediate computer (bastion / lab PC). Files stream through the tunnel and are never "
            "stored on the intermediate machine.</p>"
            "<ol>"
            "<li><b>Tailscale (recommended):</b> install Tailscale on the lab PC and on this computer. "
            "Use the lab PC's <code>100.x.x.x</code> address as <b>Jump host</b> and the cluster's internal "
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
        )

    # ================================================================== window state
    def _restore_window_state(self):
        try:
            geo = self.cfg.settings.get("window_geometry")
            if geo:
                self.restoreGeometry(QByteArray.fromBase64(geo.encode("ascii")))
            for key, splitter in (("h_splitter", self.h_splitter), ("v_splitter", self.v_splitter)):
                val = self.cfg.settings.get(key)
                if val:
                    splitter.restoreState(QByteArray.fromBase64(val.encode("ascii")))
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

    def closeEvent(self, event):
        active = self.transfer_worker.active_count()
        if active:
            reply = QMessageBox.question(
                self, "Quit NodeHop",
                f"{active} transfer(s) are still running or queued.\nQuit anyway and cancel them?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._watchdog.stop()
        self._save_window_state()
        self.transfer_worker.stop()
        self.conn.close()
        wait_for_all(1500)
        super().closeEvent(event)
