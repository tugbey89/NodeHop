import os
from pathlib import Path
from typing import Dict, Any, Optional, List

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QLabel, QLineEdit, QSpinBox, QPushButton, QCheckBox, QToolBar,
    QStatusBar, QMessageBox, QDialog, QApplication, QMenuBar, QMenu
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QIcon, QKeySequence

from filecan.config import ConfigManager
from filecan.sftp_engine import SftpConnection
from filecan.transfer_manager import TransferWorker
from filecan.ui.local_pane import LocalPane
from filecan.ui.remote_pane import RemotePane
from filecan.ui.transfer_widget import TransferWidget
from filecan.ui.site_manager_dialog import SiteManagerDialog
from filecan.ui.slurm_dialog import HpcToolsDialog
from filecan.ui.theme import DARK_THEME_QSS, LIGHT_THEME_QSS

class ConnectionWorker(QThread):
    finished_signal = pyqtSignal(bool, str, dict)

    def __init__(self, sftp_connection: SftpConnection, site_config: Dict[str, Any]):
        super().__init__()
        self.conn = sftp_connection
        self.site_config = site_config

    def run(self):
        success, msg = self.conn.connect(self.site_config)
        self.finished_signal.emit(success, msg, self.site_config)

class MainWindow(QMainWindow):
    """
    Main Filecan Application Window:
    - QuickConnect bar with Jump Host toggle
    - Dual pane (Local left, Remote right)
    - Transfer queue / session log bottom dock
    - HPC SLURM tools and Site Manager
    """
    def __init__(self):
        super().__init__()
        self.cfg = ConfigManager()
        self.conn = SftpConnection()
        self.transfer_worker = TransferWorker(self.conn)
        self.connect_worker: Optional[ConnectionWorker] = None

        self.setWindowTitle("NodeHop - HPC & Multi-Hop SFTP Client")
        self.resize(1200, 800)

        self._init_menu()
        self._init_quickconnect_bar()
        self._init_central_ui()
        self._init_statusbar()
        self._connect_signals()

        # Apply theme from settings (default light)
        curr_theme = self.cfg.settings.get("theme", "light")
        self.set_theme(curr_theme)

    def _init_menu(self):
        menubar = self.menuBar()

        # Dosya Menüsü
        file_menu = menubar.addMenu("📁 Dosya")
        act_sites = QAction("Site Yöneticisi (Sitelerim)...", self)
        act_sites.setShortcut(QKeySequence("Ctrl+S"))
        act_sites.triggered.connect(self.open_site_manager)
        file_menu.addAction(act_sites)

        act_disconnect = QAction("Bağlantıyı Kes", self)
        act_disconnect.setShortcut(QKeySequence("Ctrl+D"))
        act_disconnect.triggered.connect(self.disconnect_session)
        file_menu.addAction(act_disconnect)

        file_menu.addSeparator()
        act_exit = QAction("Çıkış", self)
        act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        act_exit.triggered.connect(self.close)
        file_menu.addAction(act_exit)

        # Görünüm Menüsü
        view_menu = menubar.addMenu("👁 Görünüm")
        self.act_hidden = QAction("Gizli Dosyaları Göster", self, checkable=True)
        self.act_hidden.setChecked(self.cfg.settings.get("show_hidden_files", False))
        self.act_hidden.toggled.connect(self._toggle_hidden_files)
        view_menu.addAction(self.act_hidden)

        act_refresh_all = QAction("Tümünü Yenile", self)
        act_refresh_all.setShortcut(QKeySequence("F5"))
        act_refresh_all.triggered.connect(self._refresh_all)
        view_menu.addAction(act_refresh_all)

        view_menu.addSeparator()
        self.theme_menu = view_menu.addMenu("🎨 Tema Seçimi")
        self.act_light_theme = QAction("Açık Tema (Light)", self, checkable=True)
        self.act_dark_theme = QAction("Koyu Tema (Dark)", self, checkable=True)
        self.act_light_theme.triggered.connect(lambda: self.set_theme("light"))
        self.act_dark_theme.triggered.connect(lambda: self.set_theme("dark"))
        self.theme_menu.addAction(self.act_light_theme)
        self.theme_menu.addAction(self.act_dark_theme)

        # Araçlar Menüsü (HPC & SLURM)
        tools_menu = menubar.addMenu("🛠 Araçlar")
        act_hpc = QAction("HPC & SLURM Komut Konsolu...", self)
        act_hpc.setShortcut(QKeySequence("Ctrl+T"))
        act_hpc.triggered.connect(self.open_hpc_dialog)
        tools_menu.addAction(act_hpc)

        # Yardım Menüsü
        help_menu = menubar.addMenu("❓ Yardım")
        act_guide = QAction("Okul Cluster & Jump Host Rehberi...", self)
        act_guide.triggered.connect(self._show_guide)
        help_menu.addAction(act_guide)

        act_about = QAction("Filecan Hakkında...", self)
        act_about.triggered.connect(self._show_about)
        help_menu.addAction(act_about)

    def _init_quickconnect_bar(self):
        toolbar = QToolBar("Hızlı Bağlantı Çubuğu")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        bar_widget = QWidget()
        vbox = QVBoxLayout(bar_widget)
        vbox.setContentsMargins(4, 2, 4, 4)
        vbox.setSpacing(4)

        # Row 1: Target Host, User, Pass, Port, Connect, Disconnect
        row1 = QHBoxLayout()
        row1.setSpacing(6)

        btn_site_mgr = QPushButton("🗂 Siteler")
        btn_site_mgr.setToolTip("Kayıtlı Siteleri Aç (Ctrl+S)")
        btn_site_mgr.clicked.connect(self.open_site_manager)
        row1.addWidget(btn_site_mgr)

        row1.addWidget(QLabel("Hedef Sunucu:"))
        self.qc_host = QLineEdit()
        self.qc_host.setPlaceholderText("172.16.0.1 veya login.uhem.itu.edu.tr")
        self.qc_host.setMinimumWidth(160)
        row1.addWidget(self.qc_host)

        row1.addWidget(QLabel("Kullanıcı:"))
        self.qc_user = QLineEdit()
        self.qc_user.setPlaceholderText("kullanici")
        self.qc_user.setMaximumWidth(120)
        row1.addWidget(self.qc_user)

        row1.addWidget(QLabel("Şifre:"))
        self.qc_pass = QLineEdit()
        self.qc_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.qc_pass.setMaximumWidth(110)
        row1.addWidget(self.qc_pass)

        row1.addWidget(QLabel("Port:"))
        self.qc_port = QSpinBox()
        self.qc_port.setRange(1, 65535)
        self.qc_port.setValue(22)
        row1.addWidget(self.qc_port)

        self.btn_quick_connect = QPushButton("⚡ Hızlı Bağlan")
        self.btn_quick_connect.setObjectName("primaryBtn")
        self.btn_quick_connect.clicked.connect(self._on_quick_connect_clicked)
        row1.addWidget(self.btn_quick_connect)

        self.btn_quick_disconnect = QPushButton("⏹ Bağlantıyı Kes")
        self.btn_quick_disconnect.setEnabled(False)
        self.btn_quick_disconnect.clicked.connect(self.disconnect_session)
        row1.addWidget(self.btn_quick_disconnect)

        self.btn_toggle_jump = QPushButton("🔀 Jump Host...")
        self.btn_toggle_jump.setCheckable(True)
        self.btn_toggle_jump.toggled.connect(self._toggle_quick_jump_bar)
        row1.addWidget(self.btn_toggle_jump)

        vbox.addLayout(row1)

        # Row 2: Collapsible Jump Host Bar
        self.jump_bar_widget = QWidget()
        row2 = QHBoxLayout(self.jump_bar_widget)
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(6)

        row2.addWidget(QLabel("<b>Ara Bilgisayar (Okul PC):</b>"))
        self.qc_jump_host = QLineEdit()
        self.qc_jump_host.setPlaceholderText("Okul PC IP / Tailscale IP (100.x.x.x)")
        self.qc_jump_host.setMinimumWidth(160)
        row2.addWidget(self.qc_jump_host)

        row2.addWidget(QLabel("Ara PC Kullanıcı:"))
        self.qc_jump_user = QLineEdit()
        self.qc_jump_user.setPlaceholderText("okul_user")
        self.qc_jump_user.setMaximumWidth(120)
        row2.addWidget(self.qc_jump_user)

        row2.addWidget(QLabel("Ara PC Şifre:"))
        self.qc_jump_pass = QLineEdit()
        self.qc_jump_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.qc_jump_pass.setMaximumWidth(110)
        row2.addWidget(self.qc_jump_pass)

        row2.addWidget(QLabel("Port:"))
        self.qc_jump_port = QSpinBox()
        self.qc_jump_port.setRange(1, 65535)
        self.qc_jump_port.setValue(22)
        row2.addWidget(self.qc_jump_port)

        row2.addStretch()
        self.jump_bar_widget.setVisible(False)
        vbox.addWidget(self.jump_bar_widget)

        toolbar.addWidget(bar_widget)

    def _init_central_ui(self):
        central = QWidget()
        main_vbox = QVBoxLayout(central)
        main_vbox.setContentsMargins(4, 4, 4, 4)

        # Vertical Splitter: Panes on top, Queue & Log on bottom
        self.v_splitter = QSplitter(Qt.Orientation.Vertical)

        # Horizontal Splitter: Local pane on left, Remote pane on right
        self.h_splitter = QSplitter(Qt.Orientation.Horizontal)

        last_dir = self.cfg.settings.get("last_local_dir", str(Path.home()))
        self.local_pane = LocalPane(initial_path=last_dir)
        self.remote_pane = RemotePane(self.conn)

        self.h_splitter.addWidget(self.local_pane)
        self.h_splitter.addWidget(self.remote_pane)
        self.h_splitter.setSizes([600, 600])

        self.transfer_widget = TransferWidget(self.transfer_worker)

        self.v_splitter.addWidget(self.h_splitter)
        self.v_splitter.addWidget(self.transfer_widget)
        self.v_splitter.setSizes([550, 250])

        main_vbox.addWidget(self.v_splitter)
        self.setCentralWidget(central)

    def _init_statusbar(self):
        self.statusbar = QStatusBar()
        self.setStatusBar(self.statusbar)

        self.status_icon = QLabel("🔴 Bağlı Değil")
        self.status_icon.setStyleSheet("color: #ff5252; font-weight: bold; margin-left: 5px;")
        self.statusbar.addWidget(self.status_icon)

        self.status_detail = QLabel("")
        self.status_detail.setStyleSheet("color: #a0a0b0; margin-left: 10px;")
        self.statusbar.addWidget(self.status_detail)

    def _connect_signals(self):
        # Transfers
        self.local_pane.upload_requested.connect(self._handle_upload)
        self.remote_pane.download_requested.connect(self._handle_download)

        # Path changes
        self.local_pane.path_changed.connect(self._on_local_path_changed)

        # Worker completion triggers pane refreshes
        self.transfer_worker.task_completed.connect(self._on_transfer_task_completed)

    def _toggle_quick_jump_bar(self, checked: bool):
        self.jump_bar_widget.setVisible(checked)
        if checked:
            self.btn_toggle_jump.setText("🔀 Jump Host: Açık")
        else:
            self.btn_toggle_jump.setText("🔀 Jump Host...")

    def _toggle_hidden_files(self, checked: bool):
        self.local_pane.show_hidden = checked
        self.remote_pane.show_hidden = checked
        self.cfg.settings["show_hidden_files"] = checked
        self.cfg.save_settings()
        self.local_pane.refresh()
        self.remote_pane.refresh()

    def set_theme(self, theme_name: str):
        self.cfg.settings["theme"] = theme_name
        self.cfg.save_settings()
        if theme_name == "light":
            self.setStyleSheet(LIGHT_THEME_QSS)
            if hasattr(self, "act_light_theme"):
                self.act_light_theme.setChecked(True)
                self.act_dark_theme.setChecked(False)
        else:
            self.setStyleSheet(DARK_THEME_QSS)
            if hasattr(self, "act_light_theme"):
                self.act_light_theme.setChecked(False)
                self.act_dark_theme.setChecked(True)

    def _refresh_all(self):
        self.local_pane.refresh()
        if self.conn.is_connected:
            self.remote_pane.refresh()

    def _on_local_path_changed(self, new_path: str):
        self.cfg.settings["last_local_dir"] = new_path
        self.cfg.save_settings()

    def open_site_manager(self):
        dlg = SiteManagerDialog(self.cfg, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.connect_requested and dlg.target_site_to_connect:
            self.connect_to_site(dlg.target_site_to_connect)

    def open_hpc_dialog(self):
        if not self.conn.is_connected:
            QMessageBox.information(
                self, "Bağlantı Gerekli",
                "SLURM / HPC araçlarını kullanmak için önce bir kümeye (Cluster) bağlanmalısınız."
            )
            return
        dlg = HpcToolsDialog(self.conn, self)
        dlg.exec()

    def _on_quick_connect_clicked(self):
        host = self.qc_host.text().strip()
        user = self.qc_user.text().strip()
        if not host or not user:
            QMessageBox.warning(self, "Eksik Bilgi", "Lütfen en azından hedef sunucu ve kullanıcı adı girin.")
            return

        use_jump = self.btn_toggle_jump.isChecked()
        site_config = {
            "name": f"Hızlı: {host}",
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

    def connect_to_site(self, site_config: Dict[str, Any]):
        self.btn_quick_connect.setEnabled(False)
        self.status_icon.setText("🟡 Bağlanıyor...")
        self.status_icon.setStyleSheet("color: #ffb74d; font-weight: bold;")
        self.status_detail.setText(f"{site_config.get('host')} sunucusuna bağlanılıyor...")

        self.transfer_widget.log_message("INFO", f"Bağlantı başlatılıyor: {site_config.get('name', site_config.get('host'))}")
        if site_config.get("use_jump"):
            self.transfer_widget.log_message("INFO", f"Jump Host kullanılıyor: {site_config.get('jump_host')}:{site_config.get('jump_port')}")

        self.connect_worker = ConnectionWorker(self.conn, site_config)
        self.connect_worker.finished_signal.connect(self._on_connection_finished)
        self.connect_worker.start()

    def _on_connection_finished(self, success: bool, message: str, site_config: Dict[str, Any]):
        self.btn_quick_connect.setEnabled(True)
        if success:
            self.status_icon.setText("🟢 Bağlandı")
            self.status_icon.setStyleSheet("color: #00e676; font-weight: bold;")

            host_label = site_config.get("host")
            if site_config.get("use_jump"):
                host_label += f" (Jump: {site_config.get('jump_host')})"
            self.status_detail.setText(f"{site_config.get('username')}@{host_label}")

            self.btn_quick_disconnect.setEnabled(True)
            self.remote_pane.set_connected_state(True, host_label)

            # Navigate to initial or home directory
            target_dir = site_config.get("remote_dir", "").strip() or self.conn.get_home_dir()
            self.remote_pane.navigate_to(target_dir)

            self.transfer_widget.log_message("SUCCESS", f"Başarıyla bağlandı: {message}")
            self.cfg.add_recent(site_config.get("name", host_label), site_config.get("host"))
        else:
            self.status_icon.setText("🔴 Bağlantı Başarısız")
            self.status_icon.setStyleSheet("color: #ff5252; font-weight: bold;")
            self.status_detail.setText(message)
            self.remote_pane.set_connected_state(False)
            self.btn_quick_disconnect.setEnabled(False)
            self.transfer_widget.log_message("ERROR", f"Bağlantı başarısız: {message}")
            QMessageBox.critical(self, "Bağlantı Hatası", f"Sunucuya bağlanılamadı:\n\n{message}")

    def disconnect_session(self):
        if self.conn.is_connected:
            self.conn.close()
            self.remote_pane.set_connected_state(False)
            self.status_icon.setText("🔴 Bağlı Değil")
            self.status_icon.setStyleSheet("color: #ff5252; font-weight: bold;")
            self.status_detail.setText("")
            self.btn_quick_disconnect.setEnabled(False)
            self.transfer_widget.log_message("INFO", "Bağlantı sonlandırıldı.")

    def _handle_upload(self, local_paths: List[str], target_remote_dir: str):
        if not self.conn.is_connected:
            QMessageBox.warning(self, "Bağlantı Yok", "Dosya yüklemek için önce bir sunucuya bağlanmalısınız.")
            return

        dest_dir = target_remote_dir or self.remote_pane.current_path
        for p in local_paths:
            is_dir = os.path.isdir(p)
            size = os.path.getsize(p) if not is_dir else 0
            self.transfer_worker.add_transfer("upload", p, dest_dir, is_dir=is_dir, size=size)

    def _handle_download(self, remote_entries: List[Dict[str, Any]], target_local_dir: str):
        dest_dir = target_local_dir or self.local_pane.current_path
        for entry in remote_entries:
            self.transfer_worker.add_transfer(
                "download",
                entry["path"],
                dest_dir,
                is_dir=entry["is_dir"],
                size=entry["size"]
            )

    @pyqtSlot(str)
    def _on_transfer_task_completed(self, task_id: str):
        task = self.transfer_worker.tasks.get(task_id)
        if task:
            if task.type == "upload":
                # Refresh remote pane if in current path
                self.remote_pane.refresh()
            else:
                # Refresh local pane
                self.local_pane.refresh()

    def _show_guide(self):
        msg = (
            "<h3>Okul Cluster'ına Evden Doğrudan Bağlanma Rehberi</h3>"
            "<p>Okul cluster'ı dışarıya kapalıysa ve labdaki PC'ye sadece AnyDesk ile girebiliyorsanız, "
            "Filecan ile transferleri tek adıma indirmenin iki harika yolu vardır:</p>"
            "<ol>"
            "<li><b>Yöntem 1: Tailscale (Tavsiye Edilen - 2 Dakika)</b><br>"
            "Okuldaki PC'ye ve kendi bilgisayarınıza ücretsiz <b>Tailscale</b> kurun. "
            "Tailscale tıpkı AnyDesk gibi güvenlik duvarını (NAT) aşar ve okuldaki PC'nize sanal bir IP (örn: <code>100.80.20.10</code>) verir.<br>"
            "Ardından Filecan Site Yöneticisinde <b>Jump Host</b> kısmına bu <code>100.x.x.x</code> IP'sini yazın. "
            "Hedef kısmına ise okul cluster'ını yazın. Artık evden tek tıkla cluster'a doğrudan FileZilla gibi dosya aktarabilirsiniz!</li>"
            "<li><b>Yöntem 2: Reverse SSH Tunnel</b><br>"
            "Okuldaki bilgisayardan ev bilgisayarınıza veya bir sunucuya reverse SSH tüneli açarak cluster portunu yönlendirebilirsiniz.</li>"
            "<li><b>Yöntem 3: Doğrudan Bağlantı (TRUBA / UHeM)</b><br>"
            "TRUBA veya UHeM gibi dışarıdan doğrudan erişime açık süper bilgisayarlara bağlanırken Jump Host kutusunu işaretlemeden "
            "doğrudan bağlanabilirsiniz.</li>"
            "</ol>"
        )
        QMessageBox.information(self, "Bağlantı Rehberi", msg)

    def _show_about(self):
        QMessageBox.about(
            self, "NodeHop Hakkında",
            "<b>NodeHop 1.0.0</b><br>"
            "HPC Kümeleri (TRUBA, UHeM, Üniversite Kümeleri) için Multi-Hop SFTP İstemcisi.<br><br>"
            "Özellikler:<br>"
            "• Yerel ve Uzak İki Panelli Dosya Yöneticisi<br>"
            "• Dahili SSH Jump Host (ProxyJump / Node-Hop) Desteği<br>"
            "• Arka Planda Çok Kanallı Dosya Transfer Kuyruğu<br>"
            "• SLURM / GPU / Disk Komut Araçları<br>"
            "• Açık / Koyu Modern Arayüz"
        )

    def closeEvent(self, event):
        self.transfer_worker.stop()
        self.conn.close()
        super().closeEvent(event)
