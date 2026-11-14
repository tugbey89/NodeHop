import csv
import math
import os
import posixpath
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QLineEdit,
    QScrollArea, QWidget, QMessageBox, QApplication
)
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QPixmap, QImage, QKeySequence, QShortcut

from filecan.ui.async_utils import run_async
from filecan.utils.formatters import format_size

MAX_PREVIEW_BYTES = 64 * 1024 * 1024  # images larger than this are not previewed


def _read_remote(conn, path: str, limit: int) -> bytes:
    """Reads up to ``limit`` bytes on a dedicated SFTP session (worker thread only)."""
    if not conn or not conn.is_connected:
        raise RuntimeError("Remote server is not connected.")
    sftp = conn.acquire_sftp()
    if sftp is None:
        raise RuntimeError("Could not open an SFTP session.")
    broken = False
    try:
        with sftp.open(path, "rb") as f:
            f.prefetch()
            return f.read(limit)
    except Exception:
        broken = True
        raise
    finally:
        conn.release_sftp(sftp, broken=broken)


def _read_local(path: str, limit: int) -> bytes:
    with open(path, "rb") as f:
        return f.read(limit)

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
        if is_remote:
            self.filename = posixpath.basename(file_path.rstrip("/")) or file_path
        else:
            self.filename = os.path.basename(file_path.rstrip(os.sep + "/")) or file_path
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
        """Reads the file on a worker thread; the window stays responsive meanwhile."""
        if self.is_remote:
            run_async(_read_remote, self.conn, self.file_path, MAX_PREVIEW_BYTES,
                      on_result=self._on_image_data, on_error=self._on_load_error, owner=self)
        else:
            run_async(_read_local, self.file_path, MAX_PREVIEW_BYTES,
                      on_result=self._on_image_data, on_error=self._on_load_error, owner=self)

    def _on_load_error(self, msg: str):
        self.lbl_info.setText(f"<b>{self.filename}</b> - <span style='color: red;'>Error: {msg}</span>")

    def _on_image_data(self, raw_data: bytes):
        image = QImage.fromData(raw_data)
        self.original_pixmap = QPixmap.fromImage(image)
        if self.original_pixmap.isNull():
            self.lbl_info.setText(f"<b>{self.filename}</b> - <span style='color: red;'>Failed to decode image</span>")
            return
        w = self.original_pixmap.width()
        h = self.original_pixmap.height()
        self.lbl_info.setText(f"<b>{self.filename}</b> ({w}x{h} px, {format_size(len(raw_data))})")
        self._fit_to_window()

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


class _SortableTableItem(QTableWidgetItem):
    """Table item that sorts finite numeric values numerically while preserving display text."""

    def __lt__(self, other: "QTableWidgetItem") -> bool:
        a = self.data(Qt.ItemDataRole.UserRole)
        b = other.data(Qt.ItemDataRole.UserRole)
        key_a = (0, a) if isinstance(a, float) else (1, self.text())
        key_b = (0, b) if isinstance(b, float) else (1, other.text())
        return key_a < key_b


class DataTableDialog(QDialog):
    """
    Spreadsheet / Tabular Data viewer for CSV, TSV, and whitespace-delimited scientific data files.
    """
    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.is_remote = is_remote
        self.conn = sftp_conn
        if is_remote:
            self.filename = posixpath.basename(file_path.rstrip("/")) or file_path
        else:
            self.filename = os.path.basename(file_path.rstrip(os.sep + "/")) or file_path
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
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setResizeContentsPrecision(300)  # measure a sample of rows only
        layout.addWidget(self.table)

    def _load_data(self):
        """Reads and parses the file on a worker thread; the window stays responsive meanwhile."""
        if self.is_remote:
            reader = lambda: _read_remote(self.conn, self.file_path, 5 * 1024 * 1024)
        else:
            reader = lambda: _read_local(self.file_path, 5 * 1024 * 1024)

        def work():
            return self._parse(reader().decode("utf-8", errors="replace"))

        def done(rows):
            if not rows:
                self.lbl_stats.setText("Empty file")
                return
            self.all_rows = rows
            self._populate_table(self.all_rows)

        def failed(msg):
            self.lbl_stats.setText(f"<span style='color: red;'>Error: {msg}</span>")

        run_async(work, on_result=done, on_error=failed, owner=self)

    @staticmethod
    def _parse(text: str):
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        if not lines:
            return []

        # Detect delimiter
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
        for line in lines[:5000]:  # Up to 5000 rows for smooth UI
            if delim is None:
                row = line.split()
            else:
                row = next(csv.reader([line], delimiter=delim), [])
            parsed_rows.append(row)
        return parsed_rows

    def _populate_table(self, rows):
        if not rows:
            return

        header = rows[0]
        data = rows[1:]

        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        self.table.setColumnCount(len(header))
        self.table.setRowCount(len(data))
        self.table.setHorizontalHeaderLabels([str(h) for h in header])

        for r_idx, row in enumerate(data):
            for c_idx, val in enumerate(row):
                if c_idx < len(header):
                    item = _SortableTableItem(str(val))
                    # Attempt numeric sort (only finite floats preserve strict weak ordering)
                    try:
                        fval = float(val)
                        if math.isfinite(fval):
                            item.setData(Qt.ItemDataRole.UserRole, fval)
                    except ValueError:
                        pass
                    self.table.setItem(r_idx, c_idx, item)

        self.table.setSortingEnabled(True)
        self.table.setUpdatesEnabled(True)
        self.table.resizeColumnsToContents()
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
        by_row = {}
        for item in selected:
            by_row.setdefault(item.row(), []).append((item.column(), item.text()))
        lines = [
            "\t".join(text for _col, text in sorted(cells))
            for _row, cells in sorted(by_row.items())
        ]
        QApplication.clipboard().setText("\n".join(lines))
