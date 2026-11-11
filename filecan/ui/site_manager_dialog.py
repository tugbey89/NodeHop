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
from filecan.ui import icons, theme
from filecan.ui.async_utils import run_async
from filecan.ui.widgets import PortEdit

def _test_connection_job(site_data: Dict[str, Any]):
    conn = SftpConnection()
    success, msg = conn.connect(site_data)
    if success:
        try:
            home = conn.get_home_dir()
            items = conn.list_dir(home)
            msg += f"\n\nSFTP works. Home directory: {home} ({len(items)} items)"
        except Exception as e:
            msg += f"\n\nSSH connected but listing the SFTP directory failed: {e}"
        finally:
            conn.close()
    return success, msg


class SiteManagerDialog(QDialog):
    """
    Site / Profile Manager dialog supporting direct and Jump Host configurations,
    with an asynchronous connection tester.
    """
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.cfg = config_manager
        self.selected_site: Optional[Dict[str, Any]] = None
        self._testing = False
        self.connect_requested = False
        self.target_site_to_connect: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Site Manager")
        self.resize(900, 600)
        self._init_ui()
        self._load_sites_list()

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 16, 16, 16)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left Column: Site List and actions
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        lbl_sites = QLabel("Saved sites")
        lbl_sites.setObjectName("paneTitle")
        left_layout.addWidget(lbl_sites)
        self.site_filter = QLineEdit()
        self.site_filter.setPlaceholderText("Filter…")
        self.site_filter.setClearButtonEnabled(True)
        self.site_filter.textChanged.connect(self._apply_filter)
        left_layout.addWidget(self.site_filter)
        self.site_list = QListWidget()
        self.site_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.site_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.site_list.currentRowChanged.connect(self._on_site_selected)
        # Double clicking a site in the list immediately connects!
        self.site_list.itemDoubleClicked.connect(lambda item: self._connect_site())
        left_layout.addWidget(self.site_list)

        btn_row1 = QHBoxLayout()
        self.btn_new = QPushButton("New site")
        self.btn_new.setIcon(icons.icon("plus"))
        self.btn_new.clicked.connect(self._create_new_site)
        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setObjectName("dangerBtn")
        self.btn_delete.setIcon(icons.icon("trash", theme.current()["danger"]))
        self.btn_delete.clicked.connect(self._delete_site)
        btn_row1.addWidget(self.btn_new)
        btn_row1.addWidget(self.btn_delete)
        left_layout.addLayout(btn_row1)

        self.btn_import_fz = QPushButton("Import from FileZilla")
        self.btn_import_fz.setIcon(icons.icon("import"))
        self.btn_import_fz.setToolTip("Import saved sites and credentials from FileZilla")
        self.btn_import_fz.clicked.connect(self._import_from_filezilla)
        left_layout.addWidget(self.btn_import_fz)

        splitter.addWidget(left_widget)

        # Right Column: Details & Tabs
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(12, 0, 0, 0)

        self.tabs = QTabWidget()

        # Tab 1: Target Server (Cluster / Host)
        tab_general = QWidget()
        form_gen = QFormLayout(tab_general)
        form_gen.setContentsMargins(4, 14, 4, 4)
        form_gen.setVerticalSpacing(10)
        form_gen.setHorizontalSpacing(14)

        self.edit_name = QLineEdit()
        self.edit_host = QLineEdit()
        self.spin_port = PortEdit(22, 90)
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(22)

        self.edit_user = QLineEdit()
        self.combo_auth = QComboBox()
        self.combo_auth.addItems(["Password", "SSH Key (Private Key)"])
        self.combo_auth.currentIndexChanged.connect(self._toggle_auth_fields)

        self.edit_pass = QLineEdit()
        self.edit_pass.setEchoMode(QLineEdit.EchoMode.Password)

        # Key file selection with Browse and Clear buttons
        key_widget = QWidget()
        k_layout = QHBoxLayout(key_widget)
        k_layout.setContentsMargins(0, 0, 0, 0)
        k_layout.setSpacing(4)
        self.edit_key = QLineEdit()
        self.edit_key.setPlaceholderText("Path to private key (~/.ssh/id_rsa)")
        self.btn_browse_key = QPushButton("Browse…")
        self.btn_browse_key.clicked.connect(lambda: self._browse_file(self.edit_key))
        self.btn_clear_key = QPushButton("Clear")
        self.btn_clear_key.setToolTip("Remove selected SSH key")
        self.btn_clear_key.clicked.connect(lambda: self.edit_key.clear())
        k_layout.addWidget(self.edit_key)
        k_layout.addWidget(self.btn_browse_key)
        k_layout.addWidget(self.btn_clear_key)

        self.edit_remote_dir = QLineEdit()
        self.edit_remote_dir.setPlaceholderText("/home/username or leave empty")

        form_gen.addRow("Profile Name:", self.edit_name)
        form_gen.addRow("Target Host / IP:", self.edit_host)
        form_gen.addRow("SSH Port:", self.spin_port)
        form_gen.addRow("Username:", self.edit_user)
        form_gen.addRow("Logon Type:", self.combo_auth)
        form_gen.addRow("Password:", self.edit_pass)
        form_gen.addRow("SSH Key:", key_widget)
        form_gen.addRow("Initial Directory:", self.edit_remote_dir)

        self.tabs.addTab(tab_general, "Server")

        # Tab 2: Jump Host (ProxyJump / Bastion)
        tab_jump = QWidget()
        form_jump = QVBoxLayout(tab_jump)
        form_jump.setContentsMargins(4, 14, 4, 4)
        form_jump.setSpacing(10)

        self.check_use_jump = QCheckBox("Connect through Intermediate Host (Jump Host / ProxyJump)")
        self.check_use_jump.toggled.connect(self._toggle_jump_fields)
        form_jump.addWidget(self.check_use_jump)

        self.grp_jump = QGroupBox("Intermediate Host (Jump / Bastion PC) Information")
        grp_layout = QFormLayout(self.grp_jump)
        grp_layout.setVerticalSpacing(10)
        grp_layout.setHorizontalSpacing(14)

        self.edit_jump_host = QLineEdit()
        self.edit_jump_host.setPlaceholderText("Lab/Jump PC IP (e.g. 192.168.1.50 or Tailscale 100.x.x.x)")
        self.spin_jump_port = PortEdit(22, 90)
        self.spin_jump_port.setRange(1, 65535)
        self.spin_jump_port.setValue(22)

        self.edit_jump_user = QLineEdit()
        self.combo_jump_auth = QComboBox()
        self.combo_jump_auth.addItems(["Password", "SSH Key (Private Key)"])
        self.combo_jump_auth.currentIndexChanged.connect(self._toggle_jump_auth_fields)

        self.edit_jump_pass = QLineEdit()
        self.edit_jump_pass.setEchoMode(QLineEdit.EchoMode.Password)

        jump_key_w = QWidget()
        jk_layout = QHBoxLayout(jump_key_w)
        jk_layout.setContentsMargins(0, 0, 0, 0)
        jk_layout.setSpacing(4)
        self.edit_jump_key = QLineEdit()
        self.edit_jump_key.setPlaceholderText("Path to private key (~/.ssh/id_ed25519)")
        self.btn_jump_key_browse = QPushButton("Browse…")
        self.btn_jump_key_browse.clicked.connect(lambda: self._browse_file(self.edit_jump_key))
        self.btn_jump_key_clear = QPushButton("Clear")
        self.btn_jump_key_clear.clicked.connect(lambda: self.edit_jump_key.clear())
        jk_layout.addWidget(self.edit_jump_key)
        jk_layout.addWidget(self.btn_jump_key_browse)
        jk_layout.addWidget(self.btn_jump_key_clear)

        grp_layout.addRow("Jump Host / IP:", self.edit_jump_host)
        grp_layout.addRow("Jump SSH Port:", self.spin_jump_port)
        grp_layout.addRow("Jump Username:", self.edit_jump_user)
        grp_layout.addRow("Jump Logon Type:", self.combo_jump_auth)
        grp_layout.addRow("Jump Password:", self.edit_jump_pass)
        grp_layout.addRow("Jump SSH Key:", jump_key_w)

        form_jump.addWidget(self.grp_jump)

        # Info Box
        info_label = QLabel(
            "<b>How the jump host works</b><br>"
            "Your local computer establishes a secure SSH tunnel to the intermediate computer. "
            "Through that tunnel, NodeHop connects directly to the target HPC cluster. "
            "Files do not consume storage on the intermediate host; they stream directly between home and cluster."
        )
        info_label.setWordWrap(True)
        info_label.setObjectName("hintBox")
        form_jump.addWidget(info_label)
        form_jump.addStretch()

        self.tabs.addTab(tab_jump, "Jump host")

        right_layout.addWidget(self.tabs)

        # Status & Test Output
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("mutedLabel")
        self.lbl_status.setWordWrap(True)
        right_layout.addWidget(self.lbl_status)

        # Bottom buttons
        bottom_box = QHBoxLayout()
        self.btn_test = QPushButton("Test connection")
        self.btn_test.setIcon(icons.icon("zap"))
        self.btn_test.clicked.connect(self._test_connection)

        self.btn_save = QPushButton("Save")
        self.btn_save.setIcon(icons.icon("save"))
        self.btn_save.clicked.connect(self._save_current_site)

        self.btn_connect = QPushButton("Connect")
        self.btn_connect.setObjectName("primaryBtn")
        self.btn_connect.setIcon(icons.icon("plug", theme.current()["accent_text"]))
        self.btn_connect.setDefault(True)
        self.btn_connect.clicked.connect(self._connect_site)

        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.reject)

        bottom_box.addWidget(self.btn_test)
        bottom_box.addStretch()
        bottom_box.addWidget(self.btn_save)
        bottom_box.addWidget(self.btn_connect)
        bottom_box.addWidget(self.btn_close)
        right_layout.addLayout(bottom_box)

        splitter.addWidget(right_widget)
        splitter.setSizes([260, 640])
        main_layout.addWidget(splitter)

    def _browse_file(self, target_line_edit):
        fn, _ = QFileDialog.getOpenFileName(self, "Select SSH Key", str(Path.home() / ".ssh"))
        if fn:
            target_line_edit.setText(fn)

    def _load_sites_list(self):
        self.site_list.blockSignals(True)
        self.site_list.clear()
        pal = theme.current()
        for s in self.cfg.sites:
            item = QListWidgetItem(s.get("name", "Unnamed"))
            item.setIcon(icons.icon("route" if s.get("use_jump") else "server", pal["accent"]))
            sub = f"{s.get('username', '')}@{s.get('host', '')}"
            if s.get("use_jump"):
                sub += f" via {s.get('jump_host', '')}"
            item.setToolTip(sub)
            item.setData(Qt.ItemDataRole.UserRole, s.get("id"))
            self.site_list.addItem(item)
        self.site_list.blockSignals(False)
        self._apply_filter(self.site_filter.text())

        if self.site_list.count() > 0:
            self.site_list.setCurrentRow(0)

    def _on_site_selected(self, row: int):
        if row < 0 or row >= self.site_list.count():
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
        self.spin_port.setValue(int(site.get("port", 22) or 22))
        self.edit_user.setText(site.get("username", ""))

        auth = site.get("auth_type", "password")
        self.combo_auth.setCurrentIndex(1 if auth == "key" else 0)
        self.edit_pass.setText(site.get("password", ""))
        self.edit_key.setText(site.get("key_path", "") if auth == "key" else "")
        self.edit_remote_dir.setText(site.get("remote_dir", ""))

        use_jump = site.get("use_jump", False)
        self.check_use_jump.setChecked(use_jump)
        self.edit_jump_host.setText(site.get("jump_host", ""))
        self.spin_jump_port.setValue(int(site.get("jump_port", 22) or 22))
        self.edit_jump_user.setText(site.get("jump_user", ""))

        j_auth = site.get("jump_auth_type", "password")
        self.combo_jump_auth.setCurrentIndex(1 if j_auth == "key" else 0)
        self.edit_jump_pass.setText(site.get("jump_password", ""))
        self.edit_jump_key.setText(site.get("jump_key_path", "") if j_auth == "key" else "")

        self._toggle_auth_fields()
        self._toggle_jump_fields()
        self._toggle_jump_auth_fields()
        self.lbl_status.setText("")

    def _toggle_auth_fields(self):
        is_key = (self.combo_auth.currentIndex() == 1)
        self.edit_pass.setEnabled(not is_key)
        self.edit_key.setEnabled(is_key)
        self.btn_browse_key.setEnabled(is_key)
        self.btn_clear_key.setEnabled(True)
        if not is_key and self.edit_key.text():
            # If switched to password, clear any lingering key path
            self.edit_key.clear()

    def _toggle_jump_fields(self):
        enabled = self.check_use_jump.isChecked()
        self.grp_jump.setEnabled(enabled)

    def _toggle_jump_auth_fields(self):
        is_key = (self.combo_jump_auth.currentIndex() == 1)
        self.edit_jump_pass.setEnabled(not is_key)
        self.edit_jump_key.setEnabled(is_key)
        self.btn_jump_key_browse.setEnabled(is_key)
        self.btn_jump_key_clear.setEnabled(True)
        if not is_key and self.edit_jump_key.text():
            self.edit_jump_key.clear()

    def _get_form_site_data(self) -> Dict[str, Any]:
        site_id = self.selected_site.get("id") if self.selected_site else str(uuid.uuid4())[:8]
        is_key = (self.combo_auth.currentIndex() == 1)
        is_jump_key = (self.combo_jump_auth.currentIndex() == 1)
        return {
            "id": site_id,
            "name": self.edit_name.text().strip() or "New Site",
            "host": self.edit_host.text().strip(),
            "port": self.spin_port.value(),
            "username": self.edit_user.text().strip(),
            "auth_type": "key" if is_key else "password",
            "password": self.edit_pass.text(),
            "key_path": self.edit_key.text().strip() if is_key else "",
            "remote_dir": self.edit_remote_dir.text().strip(),
            "use_jump": self.check_use_jump.isChecked(),
            "jump_host": self.edit_jump_host.text().strip(),
            "jump_port": self.spin_jump_port.value(),
            "jump_user": self.edit_jump_user.text().strip(),
            "jump_auth_type": "key" if is_jump_key else "password",
            "jump_password": self.edit_jump_pass.text(),
            "jump_key_path": self.edit_jump_key.text().strip() if is_jump_key else "",
        }

    def _save_current_site(self):
        data = self._get_form_site_data()
        self.cfg.upsert_site(data)
        self._load_sites_list()
        self._select_site_id(data["id"])
        self.lbl_status.setText("Site saved.")

    def _select_site_id(self, site_id: str):
        for i in range(self.site_list.count()):
            if self.site_list.item(i).data(Qt.ItemDataRole.UserRole) == site_id:
                self.site_list.setCurrentRow(i)
                return

    def _apply_filter(self, text: str):
        t = (text or "").strip().lower()
        for i in range(self.site_list.count()):
            it = self.site_list.item(i)
            it.setHidden(bool(t) and t not in it.text().lower() and t not in (it.toolTip() or "").lower())

    def _create_new_site(self):
        new_site = {
            "id": str(uuid.uuid4())[:8],
            "name": "New Connection",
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
        self.site_filter.clear()
        self.cfg.upsert_site(new_site)
        self._load_sites_list()
        self._select_site_id(new_site["id"])
        self.edit_name.setFocus()
        self.edit_name.selectAll()

    def _import_from_filezilla(self):
        from filecan.config import parse_filezilla_sites
        fz_sites = parse_filezilla_sites()
        if not fz_sites:
            QMessageBox.information(self, "Notice", "FileZilla sitemanager.xml file was not found.")
            return

        added = updated = 0
        for fz in fz_sites:
            existing = next((x for x in self.cfg.sites
                             if x.get("host") == fz.get("host") and x.get("username") == fz.get("username")), None)
            if existing:
                if fz.get("password"):
                    existing["password"] = fz["password"]
                    existing["auth_type"] = "password"
                updated += 1
            else:
                self.cfg.sites.append(fz)
                added += 1
        self.cfg.save_sites(self.cfg.sites)
        self._load_sites_list()
        QMessageBox.information(
            self, "Import finished",
            f"FileZilla import finished: {added} new site(s), {updated} existing site(s) updated."
        )

    def _delete_site(self):
        if not self.selected_site:
            return
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Are you sure you want to delete profile '{self.selected_site.get('name')}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.cfg.delete_site(self.selected_site.get("id"))
            self._load_sites_list()

    def _test_connection(self):
        if self._testing:
            return
        data = self._get_form_site_data()
        self.lbl_status.setText("Testing connection…")
        self.btn_test.setEnabled(False)
        self._testing = True
        run_async(_test_connection_job, data,
                  on_result=lambda res: self._on_test_finished(*res),
                  on_error=lambda msg: self._on_test_finished(False, msg),
                  owner=self)

    def _on_test_finished(self, success: bool, message: str):
        self._testing = False
        self.btn_test.setEnabled(True)
        if success:
            self.lbl_status.setText("Connection successful.")
            QMessageBox.information(self, "Connection successful", message)
        else:
            self.lbl_status.setText("Connection failed.")
            QMessageBox.critical(self, "Connection error", message)

    def _connect_site(self):
        if not self.edit_host.text().strip() or not self.edit_user.text().strip():
            QMessageBox.warning(self, "Missing information", "Enter at least a host and a username.")
            return
        self._save_current_site()
        self.target_site_to_connect = self._get_form_site_data()
        self.connect_requested = True
        self.accept()
