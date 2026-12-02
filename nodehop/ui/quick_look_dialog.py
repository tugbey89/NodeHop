import csv
import html
import math
from collections import Counter
import os
import posixpath
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QLineEdit,
    QScrollArea, QWidget, QMessageBox, QApplication, QAbstractItemView
)
from PyQt6.QtCore import Qt, QSize, QTimer
from PyQt6.QtGui import QPixmap, QImage, QKeySequence, QShortcut

from nodehop.ui.async_utils import call_later, run_async
from nodehop.utils.formatters import format_size

MAX_PREVIEW_BYTES = 64 * 1024 * 1024  # images larger than this are not previewed
MAX_ZOOM_SIDE = 8192  # cap zoomed pixmap dimensions to avoid multi-GB allocations


def _read_remote(conn, path: str, limit: int, reject_if_larger: bool = False) -> bytes:
    """Reads up to ``limit`` bytes on a dedicated SFTP session (worker thread only)."""
    if not conn or not conn.is_connected:
        raise RuntimeError("Remote server is not connected.")
    sftp = conn.acquire_sftp()
    if sftp is None:
        raise RuntimeError("Could not open an SFTP session.")
    broken = False
    try:
        file_size = None
        try:
            st = sftp.stat(path)
            if isinstance(getattr(st, "st_size", None), int):
                file_size = st.st_size
        except Exception:
            pass
        if reject_if_larger and file_size is not None and file_size > limit:
            raise RuntimeError(
                f"File is too large to preview ({format_size(file_size)}; limit {format_size(limit)})."
            )
        with sftp.open(path, "rb") as f:
            prefetch_size = min(file_size, limit) if (file_size is not None and file_size > 0) else limit
            try:
                f.prefetch(prefetch_size, max_concurrent_requests=32)
            except TypeError:
                f.prefetch(prefetch_size)
            return f.read(limit)
    except Exception:
        broken = not conn.check_alive()
        raise
    finally:
        conn.release_sftp(sftp, broken=broken)


def _read_local(path: str, limit: int, reject_if_larger: bool = False) -> bytes:
    if reject_if_larger:
        try:
            size = os.path.getsize(path)
            if size > limit:
                raise RuntimeError(
                    f"File is too large to preview ({format_size(size)}; limit {format_size(limit)})."
                )
        except OSError:
            pass
    with open(path, "rb") as f:
        return f.read(limit)

class ImagePreviewDialog(QDialog):
    """
    Image Quick Look dialog for instant previewing of PNG, JPG, SVG, BMP images
    (both remote and local) without manual download.
    """
    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None):
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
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
        self.lbl_info = QLabel(f"<b>{html.escape(self.filename)}</b> - Loading...")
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
        """Reads and decodes the image on a worker thread; the window stays responsive meanwhile."""
        self._needs_fit_on_show = False

        def work():
            if self.is_remote:
                raw = _read_remote(self.conn, self.file_path, MAX_PREVIEW_BYTES, reject_if_larger=True)
            else:
                raw = _read_local(self.file_path, MAX_PREVIEW_BYTES, reject_if_larger=True)
            img = QImage.fromData(raw)
            return img, len(raw)

        run_async(work, on_result=self._on_image_decoded, on_error=self._on_load_error, owner=self)

    def _on_load_error(self, msg: str):
        self.lbl_info.setText(
            f"<b>{html.escape(self.filename)}</b> - <span style='color: red;'>Error: {html.escape(msg)}</span>"
        )

    def _on_image_decoded(self, res):
        image, nbytes = res
        self.original_pixmap = QPixmap.fromImage(image)
        if self.original_pixmap.isNull():
            self.lbl_info.setText(
                f"<b>{html.escape(self.filename)}</b> - <span style='color: red;'>Failed to decode image</span>"
            )
            return
        w = self.original_pixmap.width()
        h = self.original_pixmap.height()
        self.lbl_info.setText(f"<b>{html.escape(self.filename)}</b> ({w}x{h} px, {format_size(nbytes)})")
        if self.isVisible():
            self._fit_to_window()
        else:
            self._needs_fit_on_show = True

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_needs_fit_on_show", False):
            self._needs_fit_on_show = False
            call_later(self, 0, self._fit_to_window)

    def _fit_to_window(self):
        if self.original_pixmap.isNull():
            return
        area_size = self.scroll_area.viewport().size()
        if area_size.width() <= 1 or area_size.height() <= 1:
            return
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
        max_dim = max(1, self.original_pixmap.width(), self.original_pixmap.height())
        max_scale = min(5.0, max(1.0, MAX_ZOOM_SIDE / max_dim))
        self.scale_factor = max(0.1, min(max_scale, self.scale_factor * factor))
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
    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None, on_not_tabular=None):
        """The dialog shows itself once the file is parsed. If the file is not tabular
        (a log that happens to end in .dat, say), it calls on_not_tabular(file_path)
        instead and deletes itself without ever appearing."""
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
        self.file_path = file_path
        self.is_remote = is_remote
        self.conn = sftp_conn
        self.on_not_tabular = on_not_tabular
        if is_remote:
            self.filename = posixpath.basename(file_path.rstrip("/")) or file_path
        else:
            self.filename = os.path.basename(file_path.rstrip(os.sep + "/")) or file_path
        self.all_rows = []
        self.header = []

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
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(lambda: self._filter_table(self.search_input.text()))
        self.search_input.textChanged.connect(self._on_filter_text_changed)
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
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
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

        def done(parsed):
            if parsed is None and self.on_not_tabular is not None:
                self.on_not_tabular(self.file_path)
                self.deleteLater()
                return
            self.show()
            if not parsed:
                self.lbl_stats.setText("Empty file" if parsed == () else "Not a table")
                return
            self.header, self.all_rows = parsed
            self._populate_table(self.header, self.all_rows)

        def failed(msg):
            self.show()
            self.lbl_stats.setText(f"<span style='color: red;'>Error: {html.escape(msg)}</span>")

        run_async(work, on_result=done, on_error=failed, owner=self)

    COMMENT_PREFIXES = ("#", "%", "!", "//")
    MAX_ROWS = 5000  # keeps the UI smooth

    @staticmethod
    def _split(line: str, delim):
        if delim is None:
            return line.split()
        return [c.strip() for c in next(csv.reader([line], delimiter=delim), [])]

    @classmethod
    def _parse(cls, text: str):
        """Returns (header, rows), () for an empty file, or None when the text is not tabular.

        Comment lines (#, %, !, //) are skipped; the last one right before the data is
        used as the header when it has the right number of fields. The delimiter is
        the one that splits most lines into the same number (>= 2) of fields.
        """
        header_comment = None
        data = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.startswith(cls.COMMENT_PREFIXES):
                if not data:
                    header_comment = line.lstrip("#%!/ ").strip()
                continue
            data.append(line)
            if len(data) > cls.MAX_ROWS:
                break
        if not data:
            return ()

        sample = data[:200]
        best = None  # (score, ncols, delim)
        for delim in ("\t", ",", ";", None):
            if delim is not None and not any(delim in l for l in sample):
                continue
            counts = Counter(len(cls._split(l, delim)) for l in sample)
            ncols, hits = counts.most_common(1)[0]
            if ncols < 2:
                continue
            score = hits / len(sample)
            if best is None or score > best[0]:
                best = (score, ncols, delim)
        if best is None or best[0] < 0.8:
            return None
        _score, ncols, delim = best

        rows = [cls._split(l, delim) for l in data[:cls.MAX_ROWS + 1]]
        first = rows[0]

        def numeric(cell):
            try:
                float(cell)
                return True
            except ValueError:
                return False

        if len(first) == ncols and not any(numeric(c) for c in first) and len(rows) > 1:
            header, rows = first, rows[1:]
        elif header_comment and len(cls._split(header_comment, delim)) == ncols:
            header = cls._split(header_comment, delim)
        else:
            header = [f"Col {i + 1}" for i in range(ncols)]
        width = max(len(header), max(len(r) for r in rows))
        header = header + [f"Col {i + 1}" for i in range(len(header), width)]
        return header, rows[:cls.MAX_ROWS]

    def _populate_table(self, header, data):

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

    def _on_filter_text_changed(self, text: str):
        if self.table.rowCount() <= 300:
            self._filter_table(text)
        else:
            self._filter_timer.start()

    def _filter_table(self, text):
        query = text.lower()
        self.table.setUpdatesEnabled(False)
        try:
            nrows = self.table.rowCount()
            ncols = self.table.columnCount()
            if not query:
                for r in range(nrows):
                    self.table.setRowHidden(r, False)
                return
            for r in range(nrows):
                row_visible = False
                for c in range(ncols):
                    item = self.table.item(r, c)
                    if item and query in item.text().lower():
                        row_visible = True
                        break
                self.table.setRowHidden(r, not row_visible)
        finally:
            self.table.setUpdatesEnabled(True)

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
