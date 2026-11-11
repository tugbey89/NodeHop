import os
import csv
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QLineEdit,
    QScrollArea, QWidget, QMessageBox, QApplication
)
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QPixmap, QImage, QKeySequence, QShortcut

from filecan.utils.formatters import format_size

class ImagePreviewDialog(QDialog):
    """
    Image Quick Look dialog for instant previewing of PNG, JPG, SVG, BMP images
    (both remote and local) without manual download.
    """
    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.is_remote = is_remote
        self.conn = sftp_conn
        self.filename = os.path.basename(file_path.rstrip("/")) or file_path
        self.scale_factor = 1.0
        self.original_pixmap = QPixmap()

        prefix = "[Remote]" if is_remote else "[Local]"
        self.setWindowTitle(f"👁 {prefix} {self.filename} - Image Preview")
        self.resize(800, 600)

        self._init_ui()
        self._load_image()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Header
        top_bar = QHBoxLayout()
        self.lbl_info = QLabel(f"<b>{self.filename}</b> - Loading...")
        top_bar.addWidget(self.lbl_info, 1)

        btn_zoom_in = QPushButton("🔍 +")
        btn_zoom_in.setFixedWidth(36)
        btn_zoom_in.clicked.connect(self._zoom_in)
        top_bar.addWidget(btn_zoom_in)

        btn_zoom_out = QPushButton("🔍 -")
        btn_zoom_out.setFixedWidth(36)
        btn_zoom_out.clicked.connect(self._zoom_out)
        top_bar.addWidget(btn_zoom_out)

        btn_fit = QPushButton("Fit")
        btn_fit.clicked.connect(self._fit_to_window)
        top_bar.addWidget(btn_fit)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        top_bar.addWidget(btn_close)

        layout.addLayout(top_bar)

        # Scroll Area for image
        self.scroll_area = QScrollArea()
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll_area.setStyleSheet("background-color: #1e1e24;")

        self.lbl_image = QLabel()
        self.lbl_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll_area.setWidget(self.lbl_image)
        layout.addWidget(self.scroll_area)

        # Shortcuts
        QShortcut(QKeySequence("Space"), self, activated=self.accept)
        QShortcut(QKeySequence("Escape"), self, activated=self.accept)

    def _load_image(self):
        try:
            if self.is_remote:
                if not self.conn or not self.conn.is_connected:
                    raise RuntimeError("Remote server is not connected.")
                with self.conn._lock:
                    with self.conn.sftp.open(self.file_path, "rb") as f:
                        raw_data = f.read()
                image = QImage.fromData(raw_data)
                self.original_pixmap = QPixmap.fromImage(image)
                file_size = len(raw_data)
            else:
                self.original_pixmap = QPixmap(self.file_path)
                file_size = os.path.getsize(self.file_path)

            if self.original_pixmap.isNull():
                self.lbl_info.setText(f"<b>{self.filename}</b> - <span style='color: red;'>Failed to decode image</span>")
                return

            w = self.original_pixmap.width()
            h = self.original_pixmap.height()
            self.lbl_info.setText(f"<b>{self.filename}</b> ({w}x{h} px, {format_size(file_size)})")
            self._fit_to_window()

        except Exception as e:
            self.lbl_info.setText(f"<b>{self.filename}</b> - <span style='color: red;'>Error: {e}</span>")

    def _fit_to_window(self):
        if self.original_pixmap.isNull():
            return
        area_size = self.scroll_area.viewport().size()
        scaled = self.original_pixmap.scaled(
            area_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        self.lbl_image.setPixmap(scaled)
        self.lbl_image.resize(scaled.size())
        self.scale_factor = scaled.width() / self.original_pixmap.width() if self.original_pixmap.width() > 0 else 1.0

    def _zoom_in(self):
        self._apply_zoom(1.25)

    def _zoom_out(self):
        self._apply_zoom(0.8)

    def _apply_zoom(self, factor):
        if self.original_pixmap.isNull():
            return
        self.scale_factor = max(0.1, min(5.0, self.scale_factor * factor))
        new_size = self.original_pixmap.size() * self.scale_factor
        scaled = self.original_pixmap.scaled(
            new_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        self.lbl_image.setPixmap(scaled)
        self.lbl_image.resize(scaled.size())


class DataTableDialog(QDialog):
    """
    Spreadsheet / Tabular Data viewer for CSV, TSV, and whitespace-delimited scientific data files.
    """
    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.is_remote = is_remote
        self.conn = sftp_conn
        self.filename = os.path.basename(file_path.rstrip("/")) or file_path
        self.all_rows = []

        prefix = "[Remote]" if is_remote else "[Local]"
        self.setWindowTitle(f"📊 {prefix} {self.filename} - Data Table")
        self.resize(900, 600)

        self._init_ui()
        self._load_data()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Header with Search & Filter
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel("<b>Filter rows:</b>"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search in table...")
        self.search_input.textChanged.connect(self._filter_table)
        top_bar.addWidget(self.search_input, 1)

        self.lbl_stats = QLabel("Loading...")
        top_bar.addWidget(self.lbl_stats)

        btn_copy = QPushButton("Copy Selected")
        btn_copy.clicked.connect(self._copy_selected)
        top_bar.addWidget(btn_copy)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        top_bar.addWidget(btn_close)

        layout.addLayout(top_bar)

        # Table
        self.table = QTableWidget()
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)

    def _load_data(self):
        try:
            if self.is_remote:
                if not self.conn or not self.conn.is_connected:
                    raise RuntimeError("Remote server is not connected.")
                with self.conn._lock:
                    with self.conn.sftp.open(self.file_path, "rb") as f:
                        raw = f.read(5 * 1024 * 1024) # read first 5MB
                text = raw.decode("utf-8", errors="replace")
            else:
                with open(self.file_path, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read(5 * 1024 * 1024)

            lines = [l.strip() for l in text.splitlines() if l.strip()]
            if not lines:
                self.lbl_stats.setText("Empty file")
                return

            # Detect delimiter
            sample = "\n".join(lines[:10])
            delim = ","
            if "\t" in lines[0]:
                delim = "\t"
            elif ";" in lines[0] and lines[0].count(";") > lines[0].count(","):
                delim = ";"
            elif "," in lines[0]:
                delim = ","
            else:
                # Whitespace separated (e.g. scientific column data)
                delim = None

            parsed_rows = []
            for line in lines[:5000]: # Up to 5000 rows for smooth UI
                if delim is None:
                    row = line.split()
                else:
                    reader = csv.reader([line], delimiter=delim)
                    row = next(reader, [])
                parsed_rows.append(row)

            self.all_rows = parsed_rows
            self._populate_table(self.all_rows)

        except Exception as e:
            self.lbl_stats.setText(f"<span style='color: red;'>Error: {e}</span>")

    def _populate_table(self, rows):
        if not rows:
            return

        header = rows[0]
        data = rows[1:]

        self.table.setSortingEnabled(False)
        self.table.setColumnCount(len(header))
        self.table.setRowCount(len(data))
        self.table.setHorizontalHeaderLabels([str(h) for h in header])

        for r_idx, row in enumerate(data):
            for c_idx, val in enumerate(row):
                if c_idx < len(header):
                    item = QTableWidgetItem(str(val))
                    # Attempt numeric sort
                    try:
                        fval = float(val)
                        item.setData(Qt.ItemDataRole.UserRole, fval)
                    except ValueError:
                        pass
                    self.table.setItem(r_idx, c_idx, item)

        self.table.setSortingEnabled(True)
        self.lbl_stats.setText(f"{len(data)} rows, {len(header)} cols")

    def _filter_table(self, text):
        query = text.lower()
        for r in range(self.table.rowCount()):
            row_visible = False
            for c in range(self.table.columnCount()):
                item = self.table.item(r, c)
                if item and query in item.text().lower():
                    row_visible = True
                    break
            self.table.setRowHidden(r, not row_visible)

    def _copy_selected(self):
        selected = self.table.selectedItems()
        if not selected:
            return
        text = "\t".join(i.text() for i in selected)
        QApplication.clipboard().setText(text)
