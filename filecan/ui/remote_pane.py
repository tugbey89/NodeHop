import os
from typing import Optional, List, Dict, Any

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
    QMenu, QInputDialog, QMessageBox, QAbstractItemView, QStyle
)
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QIcon

from filecan.utils.formatters import format_size, format_time

class RemotePane(QWidget):
    """
    Remote cluster/server filesystem browser pane with navigation,
    sorting, context menu, and download triggering.
    """
    download_requested = pyqtSignal(list, str) # list of remote dicts, target local dir
    path_changed = pyqtSignal(str)

    def __init__(self, sftp_connection, parent=None):
        super().__init__(parent)
        self.conn = sftp_connection
        self.current_path = "/"
        self.show_hidden = False
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Header
        header_layout = QHBoxLayout()
        header_layout.setSpacing(4)
        self.lbl_title = QLabel("🌐 <b>Uzak Sunucu / Cluster:</b>")
        self.path_edit = QLineEdit(self.current_path)
        self.path_edit.returnPressed.connect(self._on_path_entered)

        self.btn_up = QPushButton("⬆")
        self.btn_up.setToolTip("Bir Üst Dizine Git")
        self.btn_up.setFixedWidth(32)
        self.btn_up.clicked.connect(self._go_up)

        self.btn_home = QPushButton("🏠")
        self.btn_home.setToolTip("Ev Dizinine Git")
        self.btn_home.setFixedWidth(32)
        self.btn_home.clicked.connect(self._go_home)

        self.btn_refresh = QPushButton("🔄")
        self.btn_refresh.setToolTip("Yenile (Refresh)")
        self.btn_refresh.setFixedWidth(32)
        self.btn_refresh.clicked.connect(self.refresh)

        header_layout.addWidget(self.lbl_title)
        header_layout.addWidget(self.path_edit)
        header_layout.addWidget(self.btn_up)
        header_layout.addWidget(self.btn_home)
        header_layout.addWidget(self.btn_refresh)
        layout.addLayout(header_layout)

        # Table
        self.table = QTableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Dosya Adı", "Boyut", "İzinler", "Son Değiştirme"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.cellDoubleClicked.connect(self._on_item_double_clicked)

        layout.addWidget(self.table)

    def set_connected_state(self, is_connected: bool, host_label: str = ""):
        if is_connected:
            self.lbl_title.setText(f"🌐 <b>Uzak ({host_label}):</b>")
            self.path_edit.setEnabled(True)
            self.btn_up.setEnabled(True)
            self.btn_home.setEnabled(True)
            self.btn_refresh.setEnabled(True)
        else:
            self.lbl_title.setText("🌐 <b>Uzak Sunucu (Bağlı Değil):</b>")
            self.path_edit.setText("")
            self.table.setRowCount(0)
            self.path_edit.setEnabled(False)
            self.btn_up.setEnabled(False)
            self.btn_home.setEnabled(False)
            self.btn_refresh.setEnabled(False)

    def navigate_to(self, path: str):
        if not self.conn.is_connected:
            return
        try:
            items = self.conn.list_dir(path, show_hidden=self.show_hidden)
            self.current_path = path
            self.path_edit.setText(self.current_path)
            self.path_changed.emit(self.current_path)
            self._populate_table(items)
        except Exception as e:
            QMessageBox.warning(self, "Dizin Açılamadı", f"Uzak dizin listelenemedi:\n{e}")

    def refresh(self):
        if self.conn.is_connected:
            self.navigate_to(self.current_path)

    def _go_home(self):
        if self.conn.is_connected:
            home = self.conn.get_home_dir()
            self.navigate_to(home)

    def _go_up(self):
        if not self.conn.is_connected:
            return
        if self.current_path in ("/", ""):
            return
        parent_dir = os.path.dirname(self.current_path.rstrip("/"))
        if not parent_dir:
            parent_dir = "/"
        self.navigate_to(parent_dir)

    def _on_path_entered(self):
        p = self.path_edit.text().strip()
        if p:
            self.navigate_to(p)

    def _populate_table(self, items: List[Dict[str, Any]]):
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)

        # Parent directory item
        if self.current_path != "/":
            row = self.table.rowCount()
            self.table.insertRow(row)
            item_name = QTableWidgetItem("..")
            item_name.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogToParent))
            parent_dir = os.path.dirname(self.current_path.rstrip("/")) or "/"
            item_name.setData(Qt.ItemDataRole.UserRole, {
                "name": "..",
                "path": parent_dir,
                "is_dir": True,
                "size": 0
            })
            self.table.setItem(row, 0, item_name)
            self.table.setItem(row, 1, QTableWidgetItem("-"))
            self.table.setItem(row, 2, QTableWidgetItem("d---------"))
            self.table.setItem(row, 3, QTableWidgetItem("-"))

        for entry in items:
            row = self.table.rowCount()
            self.table.insertRow(row)

            item_name = QTableWidgetItem(entry["name"])
            if entry["is_dir"]:
                item_name.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
                size_str = "-"
            else:
                item_name.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon))
                size_str = format_size(entry["size"])

            item_name.setData(Qt.ItemDataRole.UserRole, entry)

            item_size = QTableWidgetItem(size_str)
            item_size.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            item_perms = QTableWidgetItem(entry.get("permissions", "-"))
            item_mtime = QTableWidgetItem(format_time(entry.get("mtime", 0)))

            self.table.setItem(row, 0, item_name)
            self.table.setItem(row, 1, item_size)
            self.table.setItem(row, 2, item_perms)
            self.table.setItem(row, 3, item_mtime)

        self.table.setSortingEnabled(True)

    def _on_item_double_clicked(self, row: int, col: int):
        item = self.table.item(row, 0)
        if not item:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not entry:
            return
        if entry["is_dir"]:
            self.navigate_to(entry["path"])
        else:
            # Double click file -> download
            self.download_requested.emit([entry], "")

    def get_selected_entries(self) -> List[Dict[str, Any]]:
        selected_rows = set(index.row() for index in self.table.selectedIndexes())
        entries = []
        for r in selected_rows:
            item = self.table.item(r, 0)
            if item and item.text() != "..":
                data = item.data(Qt.ItemDataRole.UserRole)
                if data:
                    entries.append(data)
        return entries

    def _show_context_menu(self, pos):
        if not self.conn.is_connected:
            return
        menu = QMenu(self)
        selected = self.get_selected_entries()

        if selected:
            act_dl = menu.addAction("⬇ Seçilenleri İndir (Download)")
            act_dl.triggered.connect(lambda: self.download_requested.emit(selected, ""))
            menu.addSeparator()

            if len(selected) == 1:
                act_rename = menu.addAction("Yeniden Adlandır")
                act_rename.triggered.connect(lambda: self._rename_entry(selected[0]))

            act_del = menu.addAction("Sil (Delete)")
            act_del.triggered.connect(lambda: self._delete_entries(selected))

            act_copy = menu.addAction("Uzak Yolu Kopyala")
            act_copy.triggered.connect(lambda: self._copy_path(selected[0]["path"]))
            menu.addSeparator()

        act_mkdir = menu.addAction("📁 Yeni Klasör Oluştur")
        act_mkdir.triggered.connect(self._create_folder)

        act_refresh = menu.addAction("🔄 Yenile")
        act_refresh.triggered.connect(self.refresh)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _create_folder(self):
        name, ok = QInputDialog.getText(self, "Yeni Klasör", "Klasör adı:")
        if ok and name.strip():
            new_path = self.current_path.rstrip("/") + "/" + name.strip()
            try:
                self.conn.mkdir(new_path)
                self.refresh()
            except Exception as e:
                QMessageBox.critical(self, "Hata", f"Klasör oluşturulamadı: {e}")

    def _rename_entry(self, entry: Dict[str, Any]):
        old_path = entry["path"]
        old_name = entry["name"]
        new_name, ok = QInputDialog.getText(self, "Yeniden Adlandır", "Yeni isim:", text=old_name)
        if ok and new_name.strip() and new_name.strip() != old_name:
            new_path = self.current_path.rstrip("/") + "/" + new_name.strip()
            try:
                self.conn.rename(old_path, new_path)
                self.refresh()
            except Exception as e:
                QMessageBox.critical(self, "Hata", f"İsim değiştirilemedi: {e}")

    def _delete_entries(self, entries: List[Dict[str, Any]]):
        reply = QMessageBox.question(
            self, "Silme Onayı",
            f"Uzak sunucudan {len(entries)} adet öğeyi silmek istediğinizden emin misiniz?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            for entry in entries:
                try:
                    if entry["is_dir"]:
                        self.conn.remove_dir_recursive(entry["path"])
                    else:
                        self.conn.remove_file(entry["path"])
                except Exception as e:
                    QMessageBox.warning(self, "Silinemedi", f"'{entry['name']}' silinemedi: {e}")
            self.refresh()

    def _copy_path(self, path: str):
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(path)
