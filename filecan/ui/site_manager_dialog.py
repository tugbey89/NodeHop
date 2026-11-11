import os
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QSplitter, QListWidget,
    QListWidgetItem, QWidget, QFormLayout, QLineEdit, QSpinBox,
    QComboBox, QCheckBox, QPushButton, QLabel, QGroupBox,
    QFileDialog, QMessageBox, QTabWidget, QTextEdit
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal

from filecan.sftp_engine import SftpConnection

class ConnectionTesterThread(QThread):
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, site_data: Dict[str, Any]):
        super().__init__()
        self.site_data = site_data

    def run(self):
        conn = SftpConnection()
        success, msg = conn.connect(self.site_data)
        if success:
            try:
                # Test SFTP list
                home = conn.get_home_dir()
                items = conn.list_dir(home)
                msg += f"\n✔ SFTP Erişimi Başarılı! (Ana dizin: {home}, {len(items)} öğe)"
            except Exception as e:
                msg += f"\n⚠ SSH bağlandı ancak SFTP dizin okunamadı: {e}"
            finally:
                conn.close()
        self.finished_signal.emit(success, msg)

class SiteManagerDialog(QDialog):
    """
    Site / Profile Manager dialog supporting direct and Jump Host configurations,
    with an asynchronous connection tester.
    """
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.cfg = config_manager
        self.selected_site: Optional[Dict[str, Any]] = None
        self.test_thread: Optional[ConnectionTesterThread] = None
        self.connect_requested = False
        self.target_site_to_connect: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Site Yöneticisi (Bağlantı Profilleri & Jump Host)")
        self.resize(780, 560)
        self._init_ui()
        self._load_sites_list()

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Column: Site List and actions
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        left_layout.addWidget(QLabel("<b>Kayıtlı Siteler:</b>"))
        self.site_list = QListWidget()
        self.site_list.currentRowChanged.connect(self._on_site_selected)
        left_layout.addWidget(self.site_list)

        btn_row1 = QHBoxLayout()
        self.btn_new = QPushButton("➕ Yeni Site")
        self.btn_new.clicked.connect(self._create_new_site)
        self.btn_delete = QPushButton("🗑 Sil")
        self.btn_delete.clicked.connect(self._delete_site)
        btn_row1.addWidget(self.btn_new)
        btn_row1.addWidget(self.btn_delete)
        left_layout.addLayout(btn_row1)

        self.btn_import_fz = QPushButton("📥 FileZilla'dan Aktar")
        self.btn_import_fz.setToolTip("FileZilla'daki kayıtlı sunucuları ve şifreleri Filecan'a aktar")
        self.btn_import_fz.clicked.connect(self._import_from_filezilla)
        left_layout.addWidget(self.btn_import_fz)

        splitter.addWidget(left_widget)

        # Right Column: Details & Tabs
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()

        # Tab 1: Target Server (Cluster / Host)
        tab_general = QWidget()
        form_gen = QFormLayout(tab_general)

        self.edit_name = QLineEdit()
        self.edit_host = QLineEdit()
        self.spin_port = QSpinBox()
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(22)

        self.edit_user = QLineEdit()
        self.combo_auth = QComboBox()
        self.combo_auth.addItems(["Şifre (Password)", "SSH Anahtarı (Private Key)"])
        self.combo_auth.currentIndexChanged.connect(self._toggle_auth_fields)

        self.edit_pass = QLineEdit()
        self.edit_pass.setEchoMode(QLineEdit.EchoMode.Password)

        # Key file selection
        key_widget = QWidget()
        k_layout = QHBoxLayout(key_widget)
        k_layout.setContentsMargins(0, 0, 0, 0)
        self.edit_key = QLineEdit()
        self.btn_browse_key = QPushButton("Gözat...")
        self.btn_browse_key.clicked.connect(lambda: self._browse_file(self.edit_key))
        k_layout.addWidget(self.edit_key)
        k_layout.addWidget(self.btn_browse_key)

        self.edit_remote_dir = QLineEdit()
        self.edit_remote_dir.setPlaceholderText("/home/kullanici_adi veya boş")

        form_gen.addRow("Profil Adı:", self.edit_name)
        form_gen.addRow("Hedef Sunucu / IP:", self.edit_host)
        form_gen.addRow("SSH Port:", self.spin_port)
        form_gen.addRow("Kullanıcı Adı:", self.edit_user)
        form_gen.addRow("Giriş Türü:", self.combo_auth)
        form_gen.addRow("Şifre:", self.edit_pass)
        form_gen.addRow("SSH Anahtarı:", key_widget)
        form_gen.addRow("Başlangıç Dizini:", self.edit_remote_dir)

        self.tabs.addTab(tab_general, "🎯 Hedef Küme (Cluster / Server)")

        # Tab 2: Jump Host (ProxyJump / Bastion)
        tab_jump = QWidget()
        form_jump = QVBoxLayout(tab_jump)

        self.check_use_jump = QCheckBox("Bu hedefe Ara Bilgisayar (Jump Host / ProxyJump) üzerinden bağlan")
        self.check_use_jump.setStyleSheet("font-weight: bold; color: #2979ff;")
        self.check_use_jump.toggled.connect(self._toggle_jump_fields)
        form_jump.addWidget(self.check_use_jump)

        self.grp_jump = QGroupBox("Ara Bilgisayar (Okul PC / Bastion) Bilgileri")
        grp_layout = QFormLayout(self.grp_jump)

        self.edit_jump_host = QLineEdit()
        self.edit_jump_host.setPlaceholderText("Okuldaki PC IP'si (örn. 192.168.1.50 veya Tailscale IP'si 100.x.x.x)")
        self.spin_jump_port = QSpinBox()
        self.spin_jump_port.setRange(1, 65535)
        self.spin_jump_port.setValue(22)

        self.edit_jump_user = QLineEdit()
        self.combo_jump_auth = QComboBox()
        self.combo_jump_auth.addItems(["Şifre (Password)", "SSH Anahtarı (Private Key)"])
        self.combo_jump_auth.currentIndexChanged.connect(self._toggle_jump_auth_fields)

        self.edit_jump_pass = QLineEdit()
        self.edit_jump_pass.setEchoMode(QLineEdit.EchoMode.Password)

        jump_key_w = QWidget()
        jk_layout = QHBoxLayout(jump_key_w)
        jk_layout.setContentsMargins(0, 0, 0, 0)
        self.edit_jump_key = QLineEdit()
        self.btn_jump_key_browse = QPushButton("Gözat...")
        self.btn_jump_key_browse.clicked.connect(lambda: self._browse_file(self.edit_jump_key))
        jk_layout.addWidget(self.edit_jump_key)
        jk_layout.addWidget(self.btn_jump_key_browse)

        grp_layout.addRow("Ara PC Sunucu / IP:", self.edit_jump_host)
        grp_layout.addRow("Ara PC SSH Port:", self.spin_jump_port)
        grp_layout.addRow("Ara PC Kullanıcı:", self.edit_jump_user)
        grp_layout.addRow("Ara PC Giriş Türü:", self.combo_jump_auth)
        grp_layout.addRow("Ara PC Şifre:", self.edit_jump_pass)
        grp_layout.addRow("Ara PC SSH Anahtarı:", jump_key_w)

        form_jump.addWidget(self.grp_jump)

        # Info Box
        info_label = QLabel(
            "💡 <b>ProxyJump Nasıl Çalışır?</b><br>"
            "Evdeki bilgisayarınız önce okuldaki PC'ye güvenli bir SSH tüneli açar. "
            "Ardından o tünel üzerinden hedef Cluster'a (Truna, UHeM vb.) doğrudan bağlanır. "
            "Dosyalar ara bilgisayarda depolanmaz, doğrudan ev bilgisayarınız ile cluster arasında akar."
        )
        info_label.setWordWrap(True)
        info_label.setStyleSheet("background-color: #2b2b36; padding: 8px; border-radius: 4px; color: #a0a0b0;")
        form_jump.addWidget(info_label)
        form_jump.addStretch()

        self.tabs.addTab(tab_jump, "🔀 Jump Host (Ara Bilgisayar)")

        right_layout.addWidget(self.tabs)

        # Status & Test Output
        self.lbl_status = QLabel("")
        right_layout.addWidget(self.lbl_status)

        # Bottom buttons
        bottom_box = QHBoxLayout()
        self.btn_test = QPushButton("⚡ Bağlantıyı Test Et")
        self.btn_test.clicked.connect(self._test_connection)

        self.btn_save = QPushButton("💾 Kaydet")
        self.btn_save.clicked.connect(self._save_current_site)

        self.btn_connect = QPushButton("🚀 Bağlan")
        self.btn_connect.setObjectName("primaryBtn")
        self.btn_connect.clicked.connect(self._connect_site)

        self.btn_close = QPushButton("Kapat")
        self.btn_close.clicked.connect(self.reject)

        bottom_box.addWidget(self.btn_test)
        bottom_box.addStretch()
        bottom_box.addWidget(self.btn_save)
        bottom_box.addWidget(self.btn_connect)
        bottom_box.addWidget(self.btn_close)
        right_layout.addLayout(bottom_box)

        splitter.addWidget(right_widget)
        splitter.setSizes([220, 560])
        main_layout.addWidget(splitter)

    def _browse_file(self, target_line_edit):
        fn, _ = QFileDialog.getOpenFileName(self, "SSH Anahtarı Seç", str(Path.home() / ".ssh"))
        if fn:
            target_line_edit.setText(fn)

    def _load_sites_list(self):
        self.site_list.clear()
        for s in self.cfg.sites:
            icon_str = "🔀 " if s.get("use_jump") else "💻 "
            item = QListWidgetItem(f"{icon_str}{s.get('name', 'İsimsiz')}")
            item.setData(Qt.ItemDataRole.UserRole, s.get("id"))
            self.site_list.addItem(item)

        if self.site_list.count() > 0:
            self.site_list.setCurrentRow(0)

    def _on_site_selected(self, row: int):
        if row < 0 or row >= len(self.cfg.sites):
            self.selected_site = None
            return
        item = self.site_list.item(row)
        site_id = item.data(Qt.ItemDataRole.UserRole)
        site = self.cfg.get_site_by_id(site_id)
        if not site:
            return

        self.selected_site = site
        self.edit_name.setText(site.get("name", ""))
        self.edit_host.setText(site.get("host", ""))
        self.spin_port.setValue(site.get("port", 22))
        self.edit_user.setText(site.get("username", ""))

        auth = site.get("auth_type", "password")
        self.combo_auth.setCurrentIndex(1 if auth == "key" else 0)
        self.edit_pass.setText(site.get("password", ""))
        self.edit_key.setText(site.get("key_path", ""))
        self.edit_remote_dir.setText(site.get("remote_dir", ""))

        use_jump = site.get("use_jump", False)
        self.check_use_jump.setChecked(use_jump)
        self.edit_jump_host.setText(site.get("jump_host", ""))
        self.spin_jump_port.setValue(site.get("jump_port", 22))
        self.edit_jump_user.setText(site.get("jump_user", ""))

        j_auth = site.get("jump_auth_type", "password")
        self.combo_jump_auth.setCurrentIndex(1 if j_auth == "key" else 0)
        self.edit_jump_pass.setText(site.get("jump_password", ""))
        self.edit_jump_key.setText(site.get("jump_key_path", ""))

        self._toggle_auth_fields()
        self._toggle_jump_fields()
        self._toggle_jump_auth_fields()
        self.lbl_status.setText("")

    def _toggle_auth_fields(self):
        is_key = (self.combo_auth.currentIndex() == 1)
        self.edit_pass.setEnabled(not is_key)
        self.edit_key.setEnabled(is_key)
        self.btn_browse_key.setEnabled(is_key)

    def _toggle_jump_fields(self):
        enabled = self.check_use_jump.isChecked()
        self.grp_jump.setEnabled(enabled)

    def _toggle_jump_auth_fields(self):
        is_key = (self.combo_jump_auth.currentIndex() == 1)
        self.edit_jump_pass.setEnabled(not is_key)
        self.edit_jump_key.setEnabled(is_key)
        self.btn_jump_key_browse.setEnabled(is_key)

    def _get_form_site_data(self) -> Dict[str, Any]:
        site_id = self.selected_site.get("id") if self.selected_site else str(uuid.uuid4())[:8]
        return {
            "id": site_id,
            "name": self.edit_name.text().strip() or "Yeni Sunucu",
            "host": self.edit_host.text().strip(),
            "port": self.spin_port.value(),
            "username": self.edit_user.text().strip(),
            "auth_type": "key" if self.combo_auth.currentIndex() == 1 else "password",
            "password": self.edit_pass.text(),
            "key_path": self.edit_key.text().strip(),
            "remote_dir": self.edit_remote_dir.text().strip(),
            "use_jump": self.check_use_jump.isChecked(),
            "jump_host": self.edit_jump_host.text().strip(),
            "jump_port": self.spin_jump_port.value(),
            "jump_user": self.edit_jump_user.text().strip(),
            "jump_auth_type": "key" if self.combo_jump_auth.currentIndex() == 1 else "password",
            "jump_password": self.edit_jump_pass.text(),
            "jump_key_path": self.edit_jump_key.text().strip(),
        }

    def _save_current_site(self):
        data = self._get_form_site_data()
        self.cfg.upsert_site(data)
        curr_row = self.site_list.currentRow()
        self._load_sites_list()
        self.site_list.setCurrentRow(curr_row)
        self.lbl_status.setText("✔ Site profili kaydedildi.")
        self.lbl_status.setStyleSheet("color: #00e676;")

    def _create_new_site(self):
        new_site = {
            "id": str(uuid.uuid4())[:8],
            "name": "Yeni Bağlantı",
            "host": "",
            "port": 22,
            "username": "",
            "auth_type": "password",
            "password": "",
            "key_path": "",
            "remote_dir": "",
            "use_jump": False,
            "jump_host": "",
            "jump_port": 22,
            "jump_user": "",
            "jump_auth_type": "password",
            "jump_password": "",
            "jump_key_path": ""
        }
        self.cfg.upsert_site(new_site)
        self._load_sites_list()
        self.site_list.setCurrentRow(self.site_list.count() - 1)

    def _import_from_filezilla(self):
        from filecan.config import parse_filezilla_sites
        fz_sites = parse_filezilla_sites()
        if not fz_sites:
            QMessageBox.information(self, "Bilgi", "FileZilla sitemanager.xml dosyası bulunamadı.")
            return

        for s in fz_sites:
            self.cfg.upsert_site(s)
        self.cfg.save_sites(self.cfg.sites)
        self._load_sites_list()
        QMessageBox.information(
            self, "İçe Aktarma Başarılı",
            f"FileZilla'dan {len(fz_sites)} adet sunucu (UHeM, TRUBA vb.) başarıyla Filecan'a aktarıldı!\n"
            "Şifreleriniz ve ayarlarınız hazır."
        )

    def _delete_site(self):
        if not self.selected_site:
            return
        reply = QMessageBox.question(
            self, "Silme Onayı",
            f"'{self.selected_site.get('name')}' profilini silmek istediğinize emin misiniz?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.cfg.delete_site(self.selected_site.get("id"))
            self._load_sites_list()

    def _test_connection(self):
        data = self._get_form_site_data()
        self.lbl_status.setText("⏳ Bağlantı test ediliyor, lütfen bekleyin...")
        self.lbl_status.setStyleSheet("color: #2979ff;")
        self.btn_test.setEnabled(False)

        self.test_thread = ConnectionTesterThread(data)
        self.test_thread.finished_signal.connect(self._on_test_finished)
        self.test_thread.start()

    def _on_test_finished(self, success: bool, message: str):
        self.btn_test.setEnabled(True)
        if success:
            self.lbl_status.setText("✔ Bağlantı başarılı!")
            self.lbl_status.setStyleSheet("color: #00e676;")
            QMessageBox.information(self, "Bağlantı Başarılı", message)
        else:
            self.lbl_status.setText("❌ Bağlantı başarısız!")
            self.lbl_status.setStyleSheet("color: #ff5252;")
            QMessageBox.critical(self, "Bağlantı Hatası", message)

    def _connect_site(self):
        self._save_current_site()
        self.target_site_to_connect = self._get_form_site_data()
        self.connect_requested = True
        self.accept()
