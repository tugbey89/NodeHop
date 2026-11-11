import os
import stat
import subprocess
from pathlib import Path
from typing import Optional, List

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
    QMenu, QInputDialog, QMessageBox, QAbstractItemView, QStyle
)
from PyQt6.QtCore import Qt, pyqtSignal, QFileInfo, QUrl
from PyQt6.QtGui import QIcon, QAction, QDrag, QPixmap

from filecan.utils.formatters import format_size, format_time

class LocalPane(QWidget):
    """
    Local filesystem browser pane with path navigation, sorting,
    context menu, and drag-and-drop support.
    """
    upload_requested = pyqtSignal(list, str) # list of local paths, target remote dir
    path_changed = pyqtSignal(str)

    def __init__(self, initial_path: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.current_path = initial_path or str(Path.home())
        self.show_hidden = False
        self._init_ui()
        self.navigate_to(self.current_path)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Header bar
        header_layout = QHBoxLayout()
        header_layout.setSpacing(4)
        self.lbl_title = QLabel("💻 <b>Yerel Bilgisayar:</b>")
        self.path_edit = QLineEdit(self.current_path)
        self.path_edit.returnPressed.connect(self._on_path_entered)

        self.btn_up = QPushButton("⬆")
        self.btn_up.setToolTip("Bir Üst Dizine Git")
        self.btn_up.setFixedWidth(32)
        self.btn_up.clicked.connect(self._go_up)

        self.btn_home = QPushButton("🏠")
        self.btn_home.setToolTip("Ev Dizinine Git (~)")
        self.btn_home.setFixedWidth(32)
        self.btn_home.clicked.connect(lambda: self.navigate_to(str(Path.home())))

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

        # File Table
        self.table = QTableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Dosya Adı", "Boyut", "Tür", "Son Değiştirme"])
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

    def navigate_to(self, path: str):
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.exists(path) or not os.path.isdir(path):
            QMessageBox.warning(self, "Hata", f"Dizin bulunamadı:\n{path}")
            return

        self.current_path = path
        self.path_edit.setText(self.current_path)
        self.path_changed.emit(self.current_path)
        self.refresh()

    def refresh(self):
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)

        # Add parent folder ".." if not root
        parent_dir = os.path.dirname(self.current_path)
        if parent_dir != self.current_path:
            row = self.table.rowCount()
            self.table.insertRow(row)
            item_name = QTableWidgetItem("..")
            item_name.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogToParent))
            item_name.setData(Qt.ItemDataRole.UserRole, parent_dir)
            item_name.setData(Qt.ItemDataRole.UserRole + 1, True) # is_dir
            self.table.setItem(row, 0, item_name)
            self.table.setItem(row, 1, QTableWidgetItem("-"))
            self.table.setItem(row, 2, QTableWidgetItem("Dizin"))
            self.table.setItem(row, 3, QTableWidgetItem("-"))

        try:
            entries = os.listdir(self.current_path)
        except PermissionError:
            QMessageBox.critical(self, "Erişim Reddedildi", "Bu dizini okuma izniniz yok.")
            return
        except Exception as e:
            QMessageBox.critical(self, "Hata", f"Dizin okunamadı: {e}")
            return

        folders = []
        files = []

        for name in entries:
            if not self.show_hidden and name.startswith("."):
                continue
            full_path = os.path.join(self.current_path, name)
            is_dir = os.path.isdir(full_path)
            if is_dir:
                folders.append((name, full_path))
            else:
                files.append((name, full_path))

        folders.sort(key=lambda x: x[0].lower())
        files.sort(key=lambda x: x[0].lower())

        for name, full_path in folders + files:
            row = self.table.rowCount()
            self.table.insertRow(row)

            try:
                st = os.stat(full_path)
                size_str = "-" if os.path.isdir(full_path) else format_size(st.st_size)
                mtime_str = format_time(st.st_mtime)
            except Exception:
                size_str = "?"
                mtime_str = "?"

            is_dir = os.path.isdir(full_path)
            item_name = QTableWidgetItem(name)
            if is_dir:
                item_name.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
                type_str = "Dizin"
            else:
                item_name.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon))
                ext = os.path.splitext(name)[1].lower()
                type_str = f"{ext[1:].upper()} Dosyası" if ext else "Dosya"

            item_name.setData(Qt.ItemDataRole.UserRole, full_path)
            item_name.setData(Qt.ItemDataRole.UserRole + 1, is_dir)

            item_size = QTableWidgetItem(size_str)
            item_size.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            item_type = QTableWidgetItem(type_str)
            item_mtime = QTableWidgetItem(mtime_str)

            self.table.setItem(row, 0, item_name)
            self.table.setItem(row, 1, item_size)
            self.table.setItem(row, 2, item_type)
            self.table.setItem(row, 3, item_mtime)

        self.table.setSortingEnabled(True)

    def _on_path_entered(self):
        new_path = self.path_edit.text().strip()
        self.navigate_to(new_path)

    def _go_up(self):
        parent_dir = os.path.dirname(self.current_path)
        if parent_dir != self.current_path:
            self.navigate_to(parent_dir)

    def _on_item_double_clicked(self, row: int, col: int):
        item = self.table.item(row, 0)
        if not item:
            return
        full_path = item.data(Qt.ItemDataRole.UserRole)
        is_dir = item.data(Qt.ItemDataRole.UserRole + 1)
        if is_dir:
            self.navigate_to(full_path)
        else:
            # Double clicking a file triggers upload if remote is connected
            self.upload_requested.emit([full_path], "")

    def get_selected_paths(self) -> List[str]:
        selected_rows = set(index.row() for index in self.table.selectedIndexes())
        paths = []
        for r in selected_rows:
            item = self.table.item(r, 0)
            if item and item.text() != "..":
                p = item.data(Qt.ItemDataRole.UserRole)
                if p:
                    paths.append(p)
        return paths

    def _show_context_menu(self, pos):
        menu = QMenu(self)
        selected_paths = self.get_selected_paths()

        if selected_paths:
            act_upload = menu.addAction("⬆ Seçilenleri Karşıya Yükle (Upload)")
            act_upload.triggered.connect(lambda: self.upload_requested.emit(selected_paths, ""))
            menu.addSeparator()

            if len(selected_paths) == 1:
                act_open = menu.addAction("Aç (Sistem Uygulaması ile)")
                act_open.triggered.connect(lambda: self._open_file(selected_paths[0]))

                act_rename = menu.addAction("Yeniden Adlandır")
                act_rename.triggered.connect(lambda: self._rename_path(selected_paths[0]))

            act_delete = menu.addAction("Sil")
            act_delete.triggered.connect(lambda: self._delete_paths(selected_paths))

            act_copy_path = menu.addAction("Dosya Yolunu Kopyala")
            act_copy_path.triggered.connect(lambda: self._copy_path(selected_paths[0]))
            menu.addSeparator()

        act_mkdir = menu.addAction("📁 Yeni Klasör Oluştur")
        act_mkdir.triggered.connect(self._create_folder)

        act_refresh = menu.addAction("🔄 Yenile")
        act_refresh.triggered.connect(self.refresh)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _open_file(self, path: str):
        try:
            subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, "Açılamadı", f"Dosya açılamadı: {e}")

    def _create_folder(self):
        name, ok = QInputDialog.getText(self, "Yeni Klasör", "Klasör adı:")
        if ok and name.strip():
            new_dir = os.path.join(self.current_path, name.strip())
            try:
                os.makedirs(new_dir, exist_ok=False)
                self.refresh()
            except Exception as e:
                QMessageBox.critical(self, "Hata", f"Klasör oluşturulamadı: {e}")

    def _rename_path(self, old_path: str):
        old_name = os.path.basename(old_path)
        new_name, ok = QInputDialog.getText(self, "Yeniden Adlandır", "Yeni isim:", text=old_name)
        if ok and new_name.strip() and new_name.strip() != old_name:
            new_path = os.path.join(os.path.dirname(old_path), new_name.strip())
            try:
                os.rename(old_path, new_path)
                self.refresh()
            except Exception as e:
                QMessageBox.critical(self, "Hata", f"İsim değiştirilemedi: {e}")

    def _delete_paths(self, paths: List[str]):
        count = len(paths)
        reply = QMessageBox.question(
            self, "Silme Onayı",
            f"{count} adet öğeyi silmek istediğinizden emin misiniz?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            for p in paths:
                try:
                    if os.path.isdir(p):
                        import shutil
                        shutil.rmtree(p)
                    else:
                        os.remove(p)
                except Exception as e:
                    QMessageBox.warning(self, "Hata", f"'{os.path.basename(p)}' silinemedi: {e}")
            self.refresh()

    def _copy_path(self, path: str):
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(path)
