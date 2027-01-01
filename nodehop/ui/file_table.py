"""
Shared building blocks for the local and remote file browser panes:
- FileTable: sortable file list with drag & drop between panes
- BrowserPane: card with header, path bar, file table, empty state and footer
"""
import json
import os
import posixpath
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

from PyQt6.QtCore import (
    QAbstractTableModel, QItemSelection, QItemSelectionModel, QMimeData, QModelIndex, QSize, Qt, QTimer,
    QUrl, pyqtSignal
)
from PyQt6.QtGui import QColor, QDrag, QFont, QIcon, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMenu, QMessageBox, QStackedWidget, QTableView, QToolButton,
    QVBoxLayout, QWidget
)
from PyQt6.QtCore import QMimeDatabase

from nodehop import latix, structure_viewer
from nodehop.output_values import kind_by_name
from nodehop.ui import icons, theme
from nodehop.ui.async_utils import call_later, run_async
from nodehop.ui.path_bar import PathBar
from nodehop.utils.formatters import format_ago, format_size, format_time

MIME_REMOTE = "application/x-nodehop-remote"
MIME_LOCAL = "application/x-nodehop-local"
MIME_HOST = "application/x-nodehop-host"  # files dragged from another computer shown on the left
MIME_REMOTE_ORIGIN = "application/x-nodehop-remote-origin"  # which server copied remote entries
MIME_GNOME_COPIED = "x-special/gnome-copied-files"  # what Nautilus, Nemo and Caja paste from

ENTRY_ROLE = Qt.ItemDataRole.UserRole

_mime_db = QMimeDatabase()
_type_icon_cache: Dict[str, QIcon] = {}
_MAX_TYPE_ICON_CACHE = 512


def file_type_icon(name: str, is_dir: bool) -> QIcon:
    pal = theme.current()
    if is_dir:
        return icons.icon("folder", pal["accent"])
    ext = os.path.splitext(name)[1].lower()
    key = f"{pal['name']}:{ext}"
    cached = _type_icon_cache.get(key)
    if cached is not None:
        return cached
    ic = QIcon()
    if ext:
        mt = _mime_db.mimeTypeForFile(name, QMimeDatabase.MatchMode.MatchExtension)
        ic = QIcon.fromTheme(mt.iconName())
        if ic.isNull():
            ic = QIcon.fromTheme(mt.genericIconName())
    if ic.isNull():
        ic = icons.icon("file", pal["text_faint"])
    if len(_type_icon_cache) >= _MAX_TYPE_ICON_CACHE:
        _type_icon_cache.clear()
    _type_icon_cache[key] = ic
    return ic


def clear_icon_cache():
    _type_icon_cache.clear()


def make_icon_button(icon_name: str, tooltip: str, callback=None) -> QToolButton:
    btn = QToolButton()
    btn.setObjectName("iconBtn")
    btn.setProperty("iconName", icon_name)
    btn.setIcon(icons.icon(icon_name))
    btn.setIconSize(QSize(17, 17))
    btn.setToolTip(tooltip)
    btn.setAutoRaise(True)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback:
        btn.clicked.connect(callback)
    return btn


def retint_buttons(root: QWidget):
    """Re-applies themed icons to every button that declared an ``iconName``."""
    from PyQt6.QtWidgets import QAbstractButton
    for btn in root.findChildren(QAbstractButton):
        name = btn.property("iconName")
        if name:
            color_key = btn.property("iconColor") or "text_muted"
            btn.setIcon(icons.icon(name, theme.current()[color_key]))


class PinnedParentRow(QFrame):
    """
    Fixed/pinned parent directory row ('..') that stays permanently at the top of the table,
    right below the column headers, even when the user scrolls down through hundreds of files.
    """
    activated = pyqtSignal()
    files_dropped = pyqtSignal(object, str)

    def __init__(self, parent_table: 'FileTable'):
        super().__init__(parent_table)
        self.table = parent_table
        self.setObjectName("pinnedParentRow")
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(8)

        self.icon_label = QLabel()
        self.name_label = QLabel("..")
        self.name_label.setStyleSheet("font-weight: 600; font-size: 13px;")

        layout.addWidget(self.icon_label)
        layout.addWidget(self.name_label)
        layout.addStretch()

        self.hint_label = QLabel("Parent directory")
        self.hint_label.setObjectName("mutedLabel")
        layout.addWidget(self.hint_label)

        self.hide()
        self._update_theme()
        # A bound method (not a lambda): Qt drops the connection when this row is
        # deleted, e.g. when its connection tab is closed.
        theme.manager.changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, _palette):
        self._update_theme()

    def _update_theme(self):
        pal = theme.current()
        self.icon_label.setPixmap(icons.pixmap("corner-up", pal["text_faint"], 16))
        self.setStyleSheet(f"""
            QFrame#pinnedParentRow {{
                background-color: {pal["surface"]};
                border-bottom: 1px solid {pal["border"]};
            }}
            QFrame#pinnedParentRow:hover {{
                background-color: {pal["surface_hover"]};
            }}
            QFrame#pinnedParentRow[dropHover="true"] {{
                background-color: {pal["accent_soft"]};
                border: 1px solid {pal["accent"]};
            }}
        """)

    def _set_drop_hover(self, hovering: bool):
        if bool(self.property("dropHover")) == hovering:
            return
        self.setProperty("dropHover", hovering)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _drop_action(self, md: QMimeData) -> Optional[Qt.DropAction]:
        if not self.table.parent_entry:
            return None
        return self.table.drop_action_for(md, self.table.parent_entry["path"])

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()

    def dragEnterEvent(self, event):
        action = self._drop_action(event.mimeData())
        if action is not None:
            self._set_drop_hover(True)
            event.setDropAction(action)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        action = self._drop_action(event.mimeData())
        if action is not None:
            self._set_drop_hover(True)
            event.setDropAction(action)
            event.accept()
        else:
            self._set_drop_hover(False)
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_drop_hover(False)
        event.accept()

    def dropEvent(self, event):
        self._set_drop_hover(False)
        action = self._drop_action(event.mimeData())
        if self.table.parent_entry and action is not None:
            event.setDropAction(action)
            event.accept()
            self.files_dropped.emit(event.mimeData(), self.table.parent_entry["path"])
        else:
            event.ignore()


PINNED_ROW_H = 30


class _PinnedRowHeader(QHeaderView):
    """Column header that is ``extra`` px taller than normal; the pinned ".." row sits
    in that extra strip. Letting QTableView itself reserve the space (instead of
    changing the viewport margins after it) keeps its layout and scroll range
    consistent; adjusting the margins fought QTableView's own layout pass and could
    loop until the window stopped responding."""

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.extra = 0

    def sizeHint(self):
        s = super().sizeHint()
        s.setHeight(s.height() + self.extra)
        return s

    def paintSection(self, painter, rect, logical_index):
        if self.extra:
            rect = rect.adjusted(0, 0, 0, -self.extra)  # labels stay in the normal header strip
        super().paintSection(painter, rect, logical_index)


class FileTableModel(QAbstractTableModel):
    """Rows of a FileTable. Cell texts, icons and colors are produced when a row is painted,
    so a folder with tens of thousands of files no longer creates an item object per cell."""

    def __init__(self, columns: List[str], parent=None):
        super().__init__(parent)
        self.columns = columns
        self.rows: List[Dict[str, Any]] = []
        self.cell_fn = None  # callable(entry, column, role) -> value, set by the pane
        self.muted = QColor(theme.current()["text_muted"])

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section].upper()
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        entry = self.rows[index.row()]
        if role == ENTRY_ROLE:
            return entry
        col = index.column()
        if role == Qt.ItemDataRole.ForegroundRole:
            return self.muted if col > 0 else None
        if self.cell_fn is None:
            return entry.get("name") if (role == Qt.ItemDataRole.DisplayRole and col == 0) else None
        return self.cell_fn(entry, col, role)

    def set_rows(self, rows: List[Dict[str, Any]]):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def restyle(self, muted: QColor):
        """Theme changed: repaint with the new colors and icons (no rows are rebuilt)."""
        self.muted = muted
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.columns) - 1))


COLUMN_WIDTHS_SETTING = "column_widths"  # {"Name|Size|...": {"Size": 90, ...}} dragged widths
_save_timer: Optional[QTimer] = None


def _schedule_settings_save():
    """Several drags in a row (or the moves of one drag) give one write of the settings."""
    global _save_timer
    if _save_timer is None:
        from nodehop.config import ConfigManager
        _save_timer = QTimer()
        _save_timer.setSingleShot(True)
        _save_timer.setInterval(600)
        _save_timer.timeout.connect(lambda: ConfigManager.shared().save_settings())
    _save_timer.start()


class FileTable(QTableView):
    """File list with folders-first sorting, '..' pinned on top and drag & drop."""
    activated_entry = pyqtSignal(dict)  # double-click / Enter
    copy_requested = pyqtSignal()  # Ctrl+C
    paste_requested = pyqtSignal()  # Ctrl+V
    files_dropped = pyqtSignal(object, str)  # QMimeData, target dir ('' = current dir)
    itemSelectionChanged = pyqtSignal()

    def __init__(self, columns: List[str], accept_formats: List[str], own_format: str, parent=None,
                 posix: bool = False):
        super().__init__(parent)
        self.accept_formats = accept_formats
        self.own_format = own_format
        self.posix = posix
        self.entries: List[Dict[str, Any]] = []
        self.parent_entry: Optional[Dict[str, Any]] = None
        self._sort_col = 0
        self._sort_desc = False
        self.drag_payload_fn = None  # callable(entries) -> QMimeData
        self.own_origin_fn = None  # optional callable() -> str (guards cross-window remote drags)
        self._hidden_rows: set = set()
        self._drop_target_row: int = -1
        self._drag_scroll_dir: int = 0
        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(50)
        self._drag_scroll_timer.timeout.connect(self._on_drag_scroll_tick)

        self._model = FileTableModel(columns, self)
        self.setModel(self._model)
        self.selectionModel().selectionChanged.connect(lambda *_: self.itemSelectionChanged.emit())

        self._pin_header = _PinnedRowHeader(self)
        self.setHorizontalHeader(self._pin_header)
        hdr = self.horizontalHeader()
        hdr.setSectionsClickable(True)
        # Every column can be dragged. Widths are set by fit_columns(): a column fits its
        # contents until the user drags it, and Name takes the room that is left.
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(False)
        self._auto_hold = 0
        self._laying_out = False
        self._widths_key = "|".join(columns)  # local and remote tables have their own widths
        self._user_widths: Dict[int, int] = self._load_user_widths()
        hdr.sectionResized.connect(self._on_section_resized)
        hdr.sectionHandleDoubleClicked.connect(self.reset_column_width)
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._show_header_menu)
        # When the pane is narrow the file name comes first: other columns are hidden in
        # this order (middle ones such as Permissions / Type, then Modified, then Size)
        last = len(columns) - 1
        self._drop_order = [c for c in range(2, last)] + ([last] if last > 1 else []) + ([1] if last >= 1 else [])
        self._col_want: Optional[Dict[int, int]] = None  # measured column widths, None = measure again
        # Columns are measured on a sample of rows (plus the visible ones), not all of them
        hdr.setResizeContentsPrecision(200)
        self.verticalHeader().setResizeContentsPrecision(200)
        hdr.setSortIndicatorShown(True)
        hdr.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        hdr.setHighlightSections(False)
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hdr.sectionClicked.connect(self._on_header_clicked)

        vh = self.verticalHeader()
        vh.setVisible(False)
        vh.setDefaultSectionSize(30)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)

        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setIconSize(QSize(18, 18))
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setDropIndicatorShown(True)

        self.doubleClicked.connect(lambda idx: self._on_double_clicked(idx.row(), idx.column()))

        # Permanent pinned parent row in the bottom strip of the (taller) header
        self.pinned_parent_row = PinnedParentRow(self)
        self.pinned_parent_row.activated.connect(self._on_pinned_activated)
        self.pinned_parent_row.files_dropped.connect(self.files_dropped)

    # QTableWidget-style helpers the panes and tests use
    def rowCount(self) -> int:
        return self._model.rowCount()

    def columnCount(self) -> int:
        return self._model.columnCount()

    def currentRow(self) -> int:
        idx = self.currentIndex()
        return idx.row() if idx.isValid() else -1

    def set_cell_fn(self, fn):
        self._model.cell_fn = fn

    def _on_pinned_activated(self):
        if self.parent_entry:
            self.activated_entry.emit(self.parent_entry)

    def updateGeometries(self):
        super().updateGeometries()
        row = getattr(self, "pinned_parent_row", None)
        if row is None:
            return
        if self.parent_entry and self._pin_header.extra:
            hh = self._pin_header
            g = hh.geometry()
            row.setGeometry(g.x(), g.y() + g.height() - hh.extra, g.width(), hh.extra)
            row.show()
            row.raise_()
        else:
            row.hide()

    def _set_pinned_row_visible(self, visible: bool):
        extra = PINNED_ROW_H if visible else 0
        if self._pin_header.extra != extra:
            self._pin_header.extra = extra
            self._pin_header.updateGeometry()
            self.updateGeometries()

    # ----------------------------------------------------------- column sizing
    # Measuring columns reads many rows. While rows are replaced, or while a new application
    # stylesheet re-polishes every widget (theme / accent change), the layout could be asked
    # for many times: hold the columns at their current width meanwhile and measure once at
    # the end.
    def hold_auto_resize(self):
        self._auto_hold += 1

    def release_auto_resize(self):
        if self._auto_hold == 0:
            return
        self._auto_hold -= 1
        if self._auto_hold == 0:
            self.fit_columns()

    MIN_COLUMN_WIDTH = 36

    def _min_width(self) -> int:
        return max(self.MIN_COLUMN_WIDTH, self.horizontalHeader().minimumSectionSize())

    def _on_section_resized(self, col: int, old: int, new: int):
        """The user dragged the right edge of ``col``. The next shown column gives or takes the
        difference, like a splitter: the edge stays under the mouse and the others keep their
        place. Both keep their widths from now on (also after a restart)."""
        if self._laying_out or new == old or self.isColumnHidden(col):
            return
        self._user_widths[col] = new
        nxt = next((c for c in range(col + 1, self.columnCount()) if not self.isColumnHidden(c)), None)
        if nxt is not None:
            hdr = self.horizontalHeader()
            width = max(self._min_width(), hdr.sectionSize(nxt) - (new - old))
            self._laying_out = True
            try:
                hdr.resizeSection(nxt, width)
            finally:
                self._laying_out = False
            self._user_widths[nxt] = width
        self._save_user_widths()

    def reset_column_width(self, col: int):
        """Double-click on a column edge: the column fits its contents again."""
        if self._user_widths.pop(col, None) is not None:
            self._save_user_widths()
        self.fit_columns()

    def reset_column_widths(self):
        self._user_widths.clear()
        self._save_user_widths()
        self.fit_columns()

    def _show_header_menu(self, pos):
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        act = menu.addAction("Fit columns to contents", self.reset_column_widths)
        act.setEnabled(bool(self._user_widths))
        act.setToolTip("Undo the widths you dragged (double-click a column edge for one column)")
        menu.exec(self.horizontalHeader().mapToGlobal(pos))

    def _load_user_widths(self) -> Dict[int, int]:
        from nodehop.config import ConfigManager
        saved = ConfigManager.shared().settings.get(COLUMN_WIDTHS_SETTING, {}).get(self._widths_key, {})
        names = self._model.columns
        out = {}
        for name, width in saved.items() if isinstance(saved, dict) else ():
            if name in names and isinstance(width, int) and width > 0:
                out[names.index(name)] = max(self._min_width(), width)
        return out

    def _save_user_widths(self):
        from nodehop.config import ConfigManager
        cfg = ConfigManager.shared()
        widths = dict(cfg.settings.get(COLUMN_WIDTHS_SETTING) or {})
        names = self._model.columns
        mine = {names[c]: w for c, w in sorted(self._user_widths.items())}
        if mine:
            widths[self._widths_key] = mine
        else:
            widths.pop(self._widths_key, None)
        if widths != cfg.settings.get(COLUMN_WIDTHS_SETTING):
            cfg.settings[COLUMN_WIDTHS_SETTING] = widths
            _schedule_settings_save()

    def _column_wants(self) -> Dict[int, int]:
        """Width each column needs for its contents (a sample of rows, like ResizeToContents).
        Hidden columns are measured too, so they come back once there is room again."""
        if self._col_want is None:
            hdr = self.horizontalHeader()
            self._col_want = {c: max(hdr.sectionSizeHint(c), self.sizeHintForColumn(c))
                              for c in range(self.columnCount())}
        return self._col_want

    def fit_columns(self):
        """Size the columns: a dragged column keeps its width, the others fit their contents and
        Name takes the room left (or, when the user sized Name, the last column does). When the
        name would be cut short, the less important columns are hidden."""
        if self._auto_hold or not self.isVisible():
            return
        avail = self.viewport().width()
        if avail <= 0:
            return
        want = self._column_wants()
        width = {c: self._user_widths.get(c, want.get(c, 0)) for c in range(self.columnCount())}
        fm = self.fontMetrics()
        # The name column asks for its full width, but no more than about 30 characters
        name_cap = fm.averageCharWidth() * 30 + self.iconSize().width() + 16
        name_need = self._user_widths.get(0) or min(want.get(0, 0), name_cap)
        shown = [c for c in range(1, self.columnCount())]
        for c in self._drop_order:
            if name_need + sum(width[s] for s in shown) <= avail:
                break
            shown.remove(c)
        hdr = self.horizontalHeader()
        self._laying_out = True
        try:
            for c in range(1, self.columnCount()):
                hide = c not in shown
                if self.isColumnHidden(c) != hide:
                    self.setColumnHidden(c, hide)
            others = sum(width[c] for c in shown)
            if 0 in self._user_widths:
                name_w = self._user_widths[0]
                if shown and name_w + others < avail:  # the last column takes the room left
                    width[shown[-1]] += avail - name_w - others
            else:
                name_w = max(avail - others, min(name_need, avail), self._min_width())
            width[0] = name_w
            for c in [0] + shown:
                if hdr.sectionSize(c) != width[c]:
                    hdr.resizeSection(c, width[c])
        finally:
            self._laying_out = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_columns()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_columns()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (event.Type.FontChange, event.Type.StyleChange):
            self._col_want = None
            self.fit_columns()

    # ----------------------------------------------------------- population
    def set_entries(self, entries: List[Dict[str, Any]], parent_entry: Optional[Dict[str, Any]],
                    row_builder=None, preserve_selection: bool = True):
        """``row_builder`` is accepted for compatibility; cells come from ``set_cell_fn``."""
        self.entries = list(entries)
        self._signature = None
        self.parent_entry = parent_entry
        self._set_pinned_row_visible(parent_entry is not None)
        self._repopulate(preserve_selection=preserve_selection)

    def entries_signature(self) -> frozenset:
        """listing_signature() of the shown entries, worked out once per listing (auto-refresh
        compares against it every few seconds)."""
        if getattr(self, "_signature", None) is None:
            self._signature = listing_signature(self.entries)
        return self._signature

    def _sorted_entries(self) -> List[Dict[str, Any]]:
        col = self._sort_col
        last = self.columnCount() - 1

        if col == 1:
            def key(e):
                if e["is_dir"]:  # folders: by their calculated size, the others after them
                    return e.get("_dir_size", -1)
                return e.get("size", 0) or 0
        elif col == last:
            key = shown_mtime
        elif col == 0:
            def key(e):  # (search results of the same name: by folder)
                return e["name"].lower(), e.get("_where", "").lower()
        else:
            ck = "_col%d" % col

            def key(e):
                return str(e.get(ck, "")).lower()

        dirs = sorted([e for e in self.entries if e["is_dir"]], key=key, reverse=self._sort_desc)
        files = sorted([e for e in self.entries if not e["is_dir"]], key=key, reverse=self._sort_desc)
        return dirs + files

    def _repopulate(self, preserve_selection: bool = True):
        if preserve_selection:
            # By path: search results may hold many files of the same name
            selected_names = {entry_id(e) for e in self.selected_entries()}
            cur = self.entry_at_row(self.currentRow())
            current_name = entry_id(cur) if cur else None
        else:
            selected_names = set()
            current_name = None
        rows = self._sorted_entries()
        self.hold_auto_resize()
        try:
            self._set_drop_target_row(-1)
            self._clear_hidden_rows()
            self._model.set_rows(rows)
            self._col_want = None
            if selected_names or current_name is not None:
                # One range per run of consecutive selected rows: selecting row by row is
                # quadratic in Qt (a refresh with 20 000 selected files took 12 s)
                sel = QItemSelection()
                last_col = self.columnCount() - 1
                current_row = -1
                run_start = -1
                for r, entry in enumerate(rows):
                    name = entry_id(entry)
                    if name in selected_names:
                        if run_start < 0:
                            run_start = r
                    elif run_start >= 0:
                        sel.select(self._model.index(run_start, 0), self._model.index(r - 1, last_col))
                        run_start = -1
                    if name == current_name:
                        current_row = r
                if run_start >= 0:
                    sel.select(self._model.index(run_start, 0), self._model.index(len(rows) - 1, last_col))
                sm = self.selectionModel()
                if current_row >= 0:
                    sm.setCurrentIndex(self._model.index(current_row, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
                if not sel.isEmpty():
                    sm.select(sel, QItemSelectionModel.SelectionFlag.Select)
        finally:
            self.release_auto_resize()
        self.updateGeometries()

    def retint_rows(self, icon_fn=None, muted: Optional[QColor] = None):
        """Re-apply theme-dependent icons and the muted text color (repaint only)."""
        self.hold_auto_resize()
        self._col_want = None
        try:
            self._model.restyle(muted if muted is not None else QColor(theme.current()["text_muted"]))
        finally:
            self.release_auto_resize()

    def _on_header_clicked(self, col: int):
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = False
        self.horizontalHeader().setSortIndicator(
            col, Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder)
        self._repopulate()
        self.rows_resorted()

    def rows_resorted(self):
        """Hook: rows moved (sorting); the pane re-applies its filter."""

    # ----------------------------------------------------------- filtering (row hiding)
    def set_row_hidden_fast(self, row: int, hidden: bool):
        """Hide/show a row, touching the view only when the state really changes."""
        if hidden == (row in self._hidden_rows):
            return
        if hidden:
            self._hidden_rows.add(row)
        else:
            self._hidden_rows.discard(row)
        self.setRowHidden(row, hidden)

    def _clear_hidden_rows(self):
        if not self._hidden_rows:
            return
        # Without this Qt looks for what to repaint after every single row (0.8 s for 50 000)
        updates = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            for r in self._hidden_rows:
                if r < self.rowCount():
                    self.setRowHidden(r, False)
        finally:
            self.setUpdatesEnabled(updates)
        self._hidden_rows.clear()

    def visible_row_count(self) -> int:
        return self.rowCount() - len(self._hidden_rows)

    # ----------------------------------------------------------- selection
    def entry_at_row(self, row: int) -> Optional[Dict[str, Any]]:
        if 0 <= row < len(self._model.rows):
            return self._model.rows[row]
        return None

    def selectAll(self):
        """Select only visible rows when a quick filter is active (never hidden rows)."""
        if not self._hidden_rows:
            super().selectAll()
            return
        sm = self.selectionModel()
        if sm is None:
            return
        nrows = self.rowCount()
        last_col = self.columnCount() - 1
        sel = QItemSelection()
        run_start = -1
        for r in range(nrows):
            if r not in self._hidden_rows:
                if run_start < 0:
                    run_start = r
            elif run_start >= 0:
                sel.select(self._model.index(run_start, 0), self._model.index(r - 1, last_col))
                run_start = -1
        if run_start >= 0:
            sel.select(self._model.index(run_start, 0), self._model.index(nrows - 1, last_col))
        sm.select(sel, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def selected_entries(self) -> List[Dict[str, Any]]:
        # Walk the selection ranges (rows are always selected whole): selectedRows() checks
        # every cell of every row, which is slow with thousands of selected files.
        # Always exclude rows currently hidden by the quick filter to prevent acting on hidden files.
        rows = set()
        for rng in self.selectionModel().selection():
            rows.update(range(rng.top(), rng.bottom() + 1))
        if self._hidden_rows:
            rows.difference_update(self._hidden_rows)
        out = []
        for r in sorted(rows):
            e = self.entry_at_row(r)
            if e and e.get("name") != "..":
                out.append(e)
        return out

    def _on_double_clicked(self, row: int, _col: int):
        e = self.entry_at_row(row)
        if e:
            self.activated_entry.emit(e)

    def keyPressEvent(self, event):
        # QAbstractItemView claims Ctrl+C itself (it would copy the cell text).
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_requested.emit()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste_requested.emit()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            e = self.entry_at_row(self.currentRow())
            if e:
                self.activated_entry.emit(e)
                return
        super().keyPressEvent(event)

    # ----------------------------------------------------------- drag & drop
    def _set_drop_target_row(self, row: int):
        if self._drop_target_row != row:
            self._drop_target_row = row
            self.viewport().update()

    def _stop_drag_scroll(self):
        self._drag_scroll_dir = 0
        if self._drag_scroll_timer.isActive():
            self._drag_scroll_timer.stop()

    def _update_drag_scroll(self, y: float):
        vh = self.viewport().height()
        margin = 28
        if 0 <= y < margin:
            self._drag_scroll_dir = -1
        elif vh - margin < y <= vh:
            self._drag_scroll_dir = 1
        else:
            self._stop_drag_scroll()
            return
        if not self._drag_scroll_timer.isActive():
            self._drag_scroll_timer.start()

    def _on_drag_scroll_tick(self):
        if not self._drag_scroll_dir:
            self._stop_drag_scroll()
            return
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + self._drag_scroll_dir * 24)

    def hideEvent(self, event):
        self._stop_drag_scroll()
        self._set_drop_target_row(-1)
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        row = self._drop_target_row
        if 0 <= row < self.rowCount() and not self.isRowHidden(row):
            y = self.rowViewportPosition(row)
            h = self.rowHeight(row)
            w = self.viewport().width()
            if h > 0 and y + h > 0 and y < self.viewport().height():
                painter = QPainter(self.viewport())
                pal = theme.current()
                fill = QColor(pal["accent"])
                fill.setAlpha(38)
                painter.fillRect(1, y, w - 2, h, fill)
                painter.setPen(QColor(pal["accent"]))
                painter.drawRect(1, y, w - 3, h - 1)
                painter.end()

    def startDrag(self, supported_actions):
        entries = self.selected_entries()
        if not entries or not self.drag_payload_fn:
            return
        drag = QDrag(self)
        drag.setMimeData(self.drag_payload_fn(entries))
        idx = self.currentIndex()
        icon = self._model.data(self._model.index(idx.row(), 0), Qt.ItemDataRole.DecorationRole) \
            if idx.isValid() else None
        if isinstance(icon, QIcon) and not icon.isNull():
            drag.setPixmap(icon.pixmap(24, 24))
        drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, Qt.DropAction.CopyAction)

    def _accepts_foreign(self, md: QMimeData) -> bool:
        if md.hasFormat(self.own_format):
            return False
        return any(md.hasFormat(f) for f in self.accept_formats)

    def _accepts(self, md: QMimeData) -> bool:
        return self._accepts_foreign(md)

    def _own_drag_paths(self, md: QMimeData) -> List[str]:
        if self.own_format == MIME_LOCAL:
            return urls_to_paths(md)
        return [e["path"] for e in decode_entries(md.data(self.own_format)) if e.get("path")]

    def _is_own_drag(self, md: QMimeData) -> bool:
        if not md.hasFormat(self.own_format):
            return False
        if self.own_origin_fn is not None and md.hasFormat(MIME_REMOTE_ORIGIN):
            origin = bytes(md.data(MIME_REMOTE_ORIGIN)).decode("utf-8", "replace")
            if origin and origin != self.own_origin_fn():
                return False
        return bool(self._own_drag_paths(md))

    def _can_move_own_to(self, md: QMimeData, target_dir: str) -> bool:
        if not target_dir or not self._is_own_drag(md):
            return False
        paths = self._own_drag_paths(md)
        if not paths:
            return False
        if self.posix:
            tgt = posixpath.normpath(target_dir.rstrip("/") or "/")
            for p in paths:
                src = posixpath.normpath(p.rstrip("/") or "/")
                if src == "/" or tgt == src or tgt.startswith(src + "/"):
                    return False
                if posixpath.dirname(src) == tgt:
                    return False
            return True
        tgt = os.path.normcase(os.path.normpath(target_dir))
        tgt_cmp = tgt.rstrip(os.sep)
        for p in paths:
            src = os.path.normcase(os.path.normpath(p))
            src_cmp = src.rstrip(os.sep)
            if os.path.dirname(src) == src or tgt_cmp == src_cmp or tgt_cmp.startswith(src_cmp + os.sep):
                return False
            if os.path.normcase(os.path.normpath(os.path.dirname(src))) == tgt:
                return False
        return True

    def drop_action_for(self, md: QMimeData, target_dir: str) -> Optional[Qt.DropAction]:
        """Returns CopyAction for foreign drags, MoveAction for valid same-pane moves into
        ``target_dir``, or None if dropping onto ``target_dir`` is not allowed."""
        if self._accepts_foreign(md):
            return Qt.DropAction.CopyAction
        if target_dir and self._can_move_own_to(md, target_dir):
            return Qt.DropAction.MoveAction
        return None

    def _folder_at_pos(self, pos):
        row = self.rowAt(int(pos.y()))
        e = self.entry_at_row(row) if row >= 0 else None
        if e and e["is_dir"] and e["name"] != "..":
            return row, e["path"]
        return -1, ""

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if self._accepts_foreign(md):
            row, target = self._folder_at_pos(event.position())
            self._set_drop_target_row(row if target else -1)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        elif self._is_own_drag(md):
            # Must accept dragEnterEvent so Qt keeps delivering dragMoveEvent across rows
            row, target = self._folder_at_pos(event.position())
            if target and self._can_move_own_to(md, target):
                self._set_drop_target_row(row)
                event.setDropAction(Qt.DropAction.MoveAction)
            else:
                self._set_drop_target_row(-1)
                event.setDropAction(Qt.DropAction.IgnoreAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        md = event.mimeData()
        pos = event.position()
        row, target = self._folder_at_pos(pos)
        if self._accepts_foreign(md):
            self._update_drag_scroll(pos.y())
            self._set_drop_target_row(row if target else -1)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        elif self._is_own_drag(md):
            self._update_drag_scroll(pos.y())
            if target and self._can_move_own_to(md, target):
                self._set_drop_target_row(row)
                event.setDropAction(Qt.DropAction.MoveAction)
                event.accept()
            else:
                self._set_drop_target_row(-1)
                event.ignore()
        else:
            self._stop_drag_scroll()
            self._set_drop_target_row(-1)
            event.ignore()

    def dragLeaveEvent(self, event):
        self._stop_drag_scroll()
        self._set_drop_target_row(-1)
        event.accept()

    def dropEvent(self, event):
        self._stop_drag_scroll()
        self._set_drop_target_row(-1)
        md = event.mimeData()
        _row, target = self._folder_at_pos(event.position())
        action = self.drop_action_for(md, target)
        if action is None:
            event.ignore()
            return
        event.setDropAction(action)
        event.accept()
        self.files_dropped.emit(md, target)


AUTO_REFRESH_MS = 4000
MAX_SEARCH_RESULTS = 5000  # a search stops there: nobody reads more, and the list stays quick


def entry_id(entry: Dict[str, Any]) -> str:
    return entry.get("path") or entry["name"]


def without_nested(paths: List[str], sep: str = "/") -> List[str]:
    """``paths`` without those inside another one of them. Search results can hold a folder and
    also a file in it; deleting or moving the folder takes the file along."""
    chosen = {p.rstrip(sep) for p in paths}

    def inside(path: str) -> bool:
        parent = path.rstrip(sep)
        while sep in parent:
            parent = parent.rpartition(sep)[0]
            if parent in chosen:
                return True
        return False

    return [p for p in paths if not inside(p)]


def repeated_names(names: List[str]) -> List[str]:
    """Names that occur more than once (files of different folders, chosen in search results)."""
    seen, repeated = set(), []
    for n in names:
        if n in seen and n not in repeated:
            repeated.append(n)
        seen.add(n)
    return repeated


SAME_NAMES_TEXT = ("Several of the selected items have the same name:\n\n{names}\n\nIn one folder they would "
                   "replace each other, so nothing was done. Send them one at a time to different folders, or "
                   "send the folders they are in.")


class _Search:
    """One running search in subfolders. The worker thread adds what it finds; the pane picks
    it up on the GUI thread (BrowserPane._on_search_tick)."""

    def __init__(self, root: str, query: str, again: bool):
        self.root = root
        self.query = query
        self.again = again  # repeats a finished search: its results stay until this one is done
        self.cancel = threading.Event()
        self.found: List[Dict[str, Any]] = []  # only appended to, by the worker
        self.shown = 0
        self.full = False
        self.done = False
        self.partial = False  # some folders could not be read
        self.error = ""

    def add(self, entries: List[Dict[str, Any]]) -> bool:
        """False: enough, stop searching."""
        room = MAX_SEARCH_RESULTS - len(self.found)
        self.found.extend(entries[:room])
        self.full = self.full or len(entries) > room
        return not self.full and not self.cancel.is_set()


def shown_mtime(entry: Dict[str, Any]) -> float:
    """The time in the Modified column. The file system changes a folder's own time only when
    something directly in it is added, removed or renamed; once the folder is measured, the
    newest change anywhere inside counts too ("_newest", see BrowserPane._attach_dir_sizes)."""
    return max(entry.get("mtime", 0) or 0, entry.get("_newest", 0) or 0)


def listing_signature(entries: List[Dict[str, Any]]) -> frozenset:
    """What a refresh would show: names, kinds, sizes and modification times."""
    return frozenset((e.get("name"), bool(e.get("is_dir")), int(e.get("size") or 0), int(e.get("mtime") or 0))
                     for e in entries if e.get("name") != "..")


class BrowserPane(QFrame):
    """Card-styled pane: header, path bar, file table / empty state and a footer summary."""
    status_message_requested = pyqtSignal(str)
    path_changed = pyqtSignal(str)

    COLUMNS = ["Name", "Size", "Type", "Modified"]
    POSIX_PATHS = False  # remote panes always use '/' paths
    SEARCH_DELAY_MS = 300  # typing goes on: do not start a search for every letter

    def __init__(self, title: str, icon_name: str, accept_formats: List[str], own_format: str, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.current_path = ""
        self._populated_path: Optional[str] = None
        self._reveal_name: Optional[str] = None  # select + scroll to this entry after the next refresh
        # Scroll position of each folder above the current one: coming back out of a subfolder
        # shows the list where it was left (folders that are not above the current one are forgotten)
        self._scroll_memory: Dict[str, int] = {}
        # What a selected folder holds, counted in the background: path -> (folders, files) or None
        self._dir_counts: Dict[str, Optional[tuple]] = {}
        self._dir_count_gen = 0
        self._dir_count_busy = False
        self._dir_count_wanted: Optional[str] = None
        self._dir_count_timer = QTimer(self)
        self._dir_count_timer.setSingleShot(True)
        self._dir_count_timer.setInterval(120)  # arrowing through folders asks only for the last one
        self._dir_count_timer.timeout.connect(self._start_dir_count)
        # Folder sizes, calculated only when asked (a whole folder tree has to be read):
        # path key -> {"bytes", "partial", "approx", "error", "mtime" (the folder's then), "newest", "at"}
        self._dir_sizes: Dict[str, Dict[str, Any]] = {}
        self._dir_size_pending: set = set()
        self._dir_size_cancels: List[threading.Event] = []
        self._dir_size_gen = 0
        # Auto-refresh: each pane checks its folder and redraws only when the listing changed
        self.auto_refresh = False
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(AUTO_REFRESH_MS)
        self._auto_timer.timeout.connect(self._on_auto_refresh_timer)
        self.show_hidden = False
        # Search in subfolders (Ctrl+F): the list of the open folder is narrowed at once, then
        # replaced by what is found at any depth
        self._search: Optional[_Search] = None  # the running or last one
        self._search_folder: Optional[str] = None  # selected folder to search in; None: the open one
        self._search_whole = False  # search the open folder although a folder is selected
        self._results: Optional[List[Dict[str, Any]]] = None  # shown instead of the listing
        self._listing: List[Dict[str, Any]] = []  # the listing meanwhile
        self._listing_scroll = 0
        self._listing_stale = False
        self._search_delay = QTimer(self)
        self._search_delay.setSingleShot(True)
        self._search_delay.setInterval(self.SEARCH_DELAY_MS)
        self._search_delay.timeout.connect(self._start_search)
        self._search_tick = QTimer(self)
        self._search_tick.setInterval(200)
        self._search_tick.timeout.connect(self._on_search_tick)
        self.bookmark_kind = "local"
        self._open_editors: List[QWidget] = []
        # The tab's TransferWorker: long file operations are listed next to transfers
        self.op_tracker = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        header = QFrame()
        header.setObjectName("paneHeader")
        hl = QVBoxLayout(header)
        hl.setContentsMargins(14, 12, 12, 10)
        hl.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.icon_label = QLabel()
        self._icon_name = icon_name
        self.title_label = QLabel(title)
        self.title_label.setObjectName("paneTitle")
        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("paneSubtitle")
        top.addWidget(self.icon_label)
        top.addWidget(self.title_label)
        top.addWidget(self.subtitle_label)
        top.addStretch()
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(2)
        self.btn_filter_toggle = make_icon_button("search", "Search here and in all subfolders (Ctrl+F)", self._toggle_filter_bar)
        self.actions_layout.addWidget(self.btn_filter_toggle)
        top.addLayout(self.actions_layout)
        hl.addLayout(top)

        pathrow = QHBoxLayout()
        pathrow.setSpacing(4)
        self.btn_up = make_icon_button("arrow-up", "Parent folder (Backspace)", self.go_up)
        self.btn_home = make_icon_button("home", "Home folder", self.go_home)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("pathEdit")
        self.path_edit.setPlaceholderText("Path…")
        self.path_edit.returnPressed.connect(self._on_path_entered)
        self.btn_bookmark = make_icon_button("bookmark", "Bookmarks & Favorites (Ctrl+B)", self.show_bookmarks_menu)
        self.btn_refresh = make_icon_button("refresh", "Refresh (F5)", self.refresh)
        pathrow.addWidget(self.btn_up)
        pathrow.addWidget(self.btn_home)
        self.path_bar = PathBar(self.path_edit, posix=self.POSIX_PATHS, home_fn=self.home_path,
                                accepts_drop=lambda md: self.table._accepts(md),
                                drop_action=lambda md, folder: self.table.drop_action_for(md, folder))
        self.path_bar.navigate_requested.connect(self._on_crumb_clicked)
        self.path_bar.files_dropped.connect(lambda md, folder: self._on_files_dropped(md, folder))
        pathrow.addWidget(self.path_bar, 1)
        pathrow.addWidget(self.btn_bookmark)
        pathrow.addWidget(self.btn_refresh)
        self.path_row = pathrow
        hl.addLayout(pathrow)

        # Search row (Ctrl+F)
        self.filter_container = QWidget()
        fl = QHBoxLayout(self.filter_container)
        fl.setContentsMargins(0, 2, 0, 0)
        fl.setSpacing(4)
        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("filterEdit")
        self.filter_edit.setPlaceholderText("Search by name, subfolders too (Esc to close)…")
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(100)
        self._filter_timer.timeout.connect(lambda: self._apply_filter(self.filter_edit.text()))
        self.filter_edit.textChanged.connect(self._on_filter_text_changed)
        self.btn_close_filter = make_icon_button("x", "Close search (Esc)", self._hide_filter_bar)
        self.btn_search_scope = QToolButton()  # which folder is searched
        self.btn_search_scope.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_search_scope.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_search_scope.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_search_scope.clicked.connect(self._toggle_search_scope)
        fl.addWidget(self.filter_edit, 1)
        fl.addWidget(self.btn_search_scope)
        fl.addWidget(self.btn_close_filter)
        self.filter_container.setVisible(False)
        hl.addWidget(self.filter_container)

        root.addWidget(header)

        # Body
        self.stack = QStackedWidget()
        self.table = FileTable(self.COLUMNS, accept_formats, own_format, posix=self.POSIX_PATHS)
        self.table.activated_entry.connect(self._on_entry_activated)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.itemSelectionChanged.connect(self._update_footer)
        self.table.itemSelectionChanged.connect(self._pick_search_folder)
        self.table.files_dropped.connect(self._on_files_dropped)
        self.table.drag_payload_fn = self._make_drag_payload
        self.table.set_cell_fn(self.cell_data)
        self.table.rows_resorted = lambda: self._apply_filter(self.filter_edit.text())
        self._italic_font = QFont()
        self._italic_font.setItalic(True)
        self.table.copy_requested.connect(self.copy_selected)
        self.table.paste_requested.connect(self.paste_clipboard)

        self.empty_widget = QWidget()
        el = QVBoxLayout(self.empty_widget)
        el.addStretch()
        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label = QLabel("")
        self.empty_label.setObjectName("emptyState")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        el.addWidget(self.empty_icon)
        el.addWidget(self.empty_label)
        el.addStretch()

        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty_widget)
        root.addWidget(self.stack, 1)

        # Footer
        footer = QHBoxLayout()
        footer.setContentsMargins(14, 6, 14, 8)
        self.footer_label = QLabel("")
        self.footer_label.setObjectName("mutedLabel")
        self.busy_label = QLabel("")
        self.busy_label.setObjectName("mutedLabel")
        footer.addWidget(self.footer_label)
        footer.addStretch()
        footer.addWidget(self.busy_label)
        root.addLayout(footer)

        # Pane-local shortcuts (only active when focus is inside this pane)
        self._shortcut("Backspace", self.go_up, self.table)
        self._shortcut("Delete", lambda: self._delete_selected(), self.table)
        self._shortcut("F2", lambda: self._rename_selected(), self.table)
        self._shortcut("F4", lambda: self._edit_selected())
        self._shortcut("Ctrl+E", lambda: self._edit_selected())
        self._shortcut("Ctrl+Shift+N", lambda: self.create_folder())
        self._shortcut("Ctrl+Alt+N", lambda: self.create_file())
        self._shortcut("Alt+Up", self.go_up)
        self._shortcut("Space", self._on_space_pressed, self.table)
        # Ctrl+B: from anywhere in the window, see _BookmarkKey in main_window
        self._shortcut("Ctrl+F", self._toggle_filter_bar)
        self._shortcut("Ctrl+Shift+L", self.path_bar.start_edit)
        self._shortcut("Escape", self._hide_filter_bar, self.filter_edit)

        theme.manager.changed.connect(self._on_theme_changed)
        self._on_theme_changed(theme.current())

    def _shortcut(self, seq: str, fn, target: Optional[QWidget] = None):
        sc = QShortcut(QKeySequence(seq), target or self)
        sc.setContext(Qt.ShortcutContext.WidgetShortcut if target else Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc.activated.connect(fn)
        return sc

    def _toggle_filter_bar(self):
        vis = not self.filter_container.isVisible()
        self.filter_container.setVisible(vis)
        if vis:
            self._pick_search_folder()
            self.filter_edit.setFocus()
            self.filter_edit.selectAll()
        else:
            self.filter_edit.clear()
            self.table.setFocus()

    def _hide_filter_bar(self):
        self.filter_container.setVisible(False)
        self.filter_edit.clear()
        self.table.setFocus()

    def _on_filter_text_changed(self, text: str):
        query = text.strip().lower()
        if self._search is None or self._search.query != query or not query:
            self._stop_search()
            if query:
                if self._results is None and self.search_root() != self.current_path:
                    self._show_results([])  # the open folder's own files are not searched
                self._search_delay.start()
            else:
                self._leave_results()
        if self.table.rowCount() <= 500:
            self._filter_timer.stop()
            self._apply_filter(text)
        else:
            self._filter_timer.start()

    def _apply_filter(self, text: str):
        query = text.strip().lower()
        table = self.table
        table.setUpdatesEnabled(False)
        try:
            for r in range(table.rowCount()):
                entry = table.entry_at_row(r)
                if not entry:
                    continue
                if query:
                    lname = entry.get("_lname")
                    if lname is None:
                        lname = entry["_lname"] = entry["name"].lower()
                    table.set_row_hidden_fast(r, query not in lname)
                else:
                    table.set_row_hidden_fast(r, False)
            # Clear selection on newly hidden rows so visual selection matches selected_entries()
            if table._hidden_rows:
                sm = table.selectionModel()
                if sm is not None and sm.hasSelection():
                    last_col = table.columnCount() - 1
                    desel = QItemSelection()
                    for rng in sm.selection():
                        for r in range(rng.top(), rng.bottom() + 1):
                            if r in table._hidden_rows:
                                desel.select(table._model.index(r, 0), table._model.index(r, last_col))
                    if not desel.isEmpty():
                        sm.select(desel, QItemSelectionModel.SelectionFlag.Deselect)
        finally:
            table.setUpdatesEnabled(True)
        self._update_footer()

    # ----------------------------------------------------------- search in subfolders
    def search_tree(self, root: str, query: str, on_found, cancel: threading.Event) -> bool:
        """Finds everything at any depth inside ``root`` whose name contains ``query`` (lower
        case), on a worker thread. ``on_found`` gets the entries in groups and returns False to
        stop. True: some folders could not be read. SizeCancelled or any return once ``cancel``
        is set (implemented per pane)."""
        raise NotImplementedError

    def can_search(self) -> bool:
        return bool(self.current_path)

    def _search_query(self) -> str:
        return self.filter_edit.text().strip().lower()

    def search_root(self) -> str:
        """The folder searched with everything in it: the selected one, else the open one."""
        return self.current_path if self._search_whole or not self._search_folder else self._search_folder

    def _folder_label(self, path: str) -> str:
        return (posixpath if self.POSIX_PATHS else os.path).basename(path.rstrip("/" + os.sep)) or path

    def _pick_search_folder(self):
        """Search in the folder selected now; not while a search is shown (there, selecting a
        result must not change what is searched)."""
        if self._search_query() or not self.filter_container.isVisibleTo(self):
            return
        sel = self.table.selected_entries()
        self._search_folder = sel[0]["path"] if len(sel) == 1 and sel[0]["is_dir"] else None
        self._search_whole = False
        self._update_search_scope()

    def _update_search_scope(self):
        name = self._folder_label(self.search_root())
        shown = name if len(name) <= 24 else name[:23] + "…"
        self.btn_search_scope.setText("in " + shown.replace("&", "&&"))
        tip = f"Searches in this folder and all its subfolders:\n{self.search_root()}"
        if self._search_folder:
            other = self._search_folder if self._search_whole else self.current_path
            tip += f"\n\nClick to search in '{self._folder_label(other)}' instead."
        else:
            tip += "\n\nSelect a folder in the list to search only in that one."
        self.btn_search_scope.setToolTip(tip)

    def _toggle_search_scope(self):
        if not self._search_folder:
            self.status_message_requested.emit("Select a folder in the list first to search only in that one.")
            return
        self._search_whole = not self._search_whole
        self._update_search_scope()
        self._stop_search()
        self._leave_results()
        self._on_filter_text_changed(self.filter_edit.text())

    def _start_search(self, again: bool = False):
        query = self._search_query()
        if not query or not self.can_search():
            return
        self._stop_search()
        job = self._search = _Search(self.search_root(), query, again)

        def finish(partial, error: str = ""):
            job.done, job.partial, job.error = True, bool(partial), error
            if job is self._search:
                self._on_search_tick()

        run_async(self.search_tree, job.root, query, job.add, job.cancel, on_result=finish,
                  on_error=lambda msg: finish(False, msg), owner=self, dedicated=True)
        self._search_tick.start()
        self._update_footer()

    def stop_search(self):
        """The tab is closed: do not go on reading folders."""
        self._stop_search()

    def _stop_search(self):
        self._search_delay.stop()
        self._search_tick.stop()
        if self._search is not None:
            self._search.cancel.set()
            self._search = None

    def _on_search_tick(self):
        job = self._search
        if job is None:
            self._search_tick.stop()
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton or QApplication.activePopupWidget() is not None:
            self._search_tick.start()  # do not move rows under a drag or an open menu
            return
        count = len(job.found)
        if job.done:
            self._search_tick.stop()
            self._show_results(job.found[:count])
            if job.error:
                self.status_message_requested.emit(f"Search in {job.root}: {job.error}")
        elif count > job.shown and not job.again:
            self._show_results(job.found[:count])
        job.shown = count

    def _show_results(self, entries: List[Dict[str, Any]]):
        bar = self.table.verticalScrollBar()
        scroll = bar.value()
        if self._results is None:
            self._listing, self._listing_scroll = self.table.entries, scroll
        self._results = entries
        for e in entries:
            if "_where" not in e:
                e["_where"] = self._where_text(e["path"])
        self._replace_rows(entries, scroll)

    def _where_text(self, path: str) -> str:
        """Folder of a result as seen from the searched one ("" when directly in it)."""
        root = self.search_root()
        if self.POSIX_PATHS:
            rel = posixpath.relpath(posixpath.dirname(path), root)
        else:
            rel = os.path.relpath(os.path.dirname(path), root)
        return "" if rel == "." else rel

    def _replace_rows(self, entries: List[Dict[str, Any]], scroll: int):
        self._attach_dir_sizes(entries)
        self.table.set_entries(entries, self.table.parent_entry)
        self.table.updateGeometries()
        self.table.verticalScrollBar().setValue(scroll)
        self._apply_filter(self.filter_edit.text())

    def _leave_results(self):
        """Back to the listing of the open folder."""
        if self._results is None:
            return
        self._results = None
        listing, self._listing = self._listing, []
        self._replace_rows(listing, self._listing_scroll)
        if self._listing_stale:
            self._listing_stale = False
            self.refresh()

    def _forget_search(self):
        """Another folder is shown (or none): close the search without showing the old listing."""
        self._stop_search()
        self._results, self._listing, self._listing_stale = None, [], False
        self._search_folder, self._search_whole = None, False
        had_focus = self.filter_edit.hasFocus()
        if self.filter_edit.text():
            self.filter_edit.blockSignals(True)
            self.filter_edit.clear()
            self.filter_edit.blockSignals(False)
            self.filter_container.setVisible(False)
            if had_focus:
                self.table.setFocus()
        self._update_search_scope()

    def _search_note(self) -> str:
        """What the footer adds during a search."""
        job = self._search
        if self._results is None:
            shown = f"{self.table.visible_row_count()}/{len(self.table.entries)} visible"
            return f"  (filter: {shown}{', searching subfolders…' if self._search_running() else ''})"
        text = f"  (found in '{self._folder_label(self.search_root())}' and its subfolders"
        if self._search_running():
            text += ", searching…"
        elif job is not None:
            if job.error:
                text += ", search failed"
            if job.full:
                text += f", only the first {MAX_SEARCH_RESULTS} are shown"
            if job.partial:
                text += ", some folders could not be read"
        return text + ")"

    def _search_running(self) -> bool:
        return self._search_delay.isActive() or (self._search is not None and not self._search.done)

    def folder_entries(self) -> List[Dict[str, Any]]:
        """What is in the open folder, also while search results are shown instead."""
        return self.table.entries if self._results is None else self._listing

    def show_in_folder(self, entry: Dict[str, Any]):
        """Open the folder a search result is in and select it there."""
        folder = (posixpath if self.POSIX_PATHS else os.path).dirname(entry["path"])
        self._hide_filter_bar()
        self._reveal_name = entry["name"]
        self.navigate_to(folder)

    def bookmark_site(self) -> str:
        """Whose bookmarks this pane shows: "" = this computer's (see RemotePane)."""
        return ""

    def show_bookmarks_menu(self):
        from nodehop.config import ConfigManager
        cfg = ConfigManager.shared()
        kind, site = self.bookmark_kind, self.bookmark_site()
        bookmarks = cfg.get_bookmarks(kind, site)
        shared = cfg.get_shared_remote_bookmarks(site) if kind == "remote" else []
        muted = theme.current()["text_muted"]

        menu = QMenu(self)
        act_add = menu.addAction(icons.icon("bookmark", theme.current()["accent"]), "⭐ Bookmark current folder")
        act_add.triggered.connect(self._add_current_bookmark)
        menu.addSeparator()

        def add_items(items):
            for b in items:
                path = b.get("path", "")
                act = menu.addAction(icons.icon("folder", muted), b.get("name", path))
                act.setToolTip(path)
                act.triggered.connect(lambda _, p=path: self.navigate_to(p))

        if site and bookmarks:
            menu.addSection(site)
        add_items(bookmarks)
        if shared:
            menu.addSection("All servers (saved earlier)")
            add_items(shared)
        if bookmarks or shared:
            menu.addSeparator()
            remove_menu = menu.addMenu(icons.icon("trash", muted), "Remove bookmark")
            for b in bookmarks + shared:
                path = b.get("path", "")
                act = remove_menu.addAction(b.get("name", path))
                act.setToolTip(path)
                act.triggered.connect(lambda _, p=path: self._remove_bookmark(p))
            act_clear = menu.addAction("Clear all bookmarks")
            act_clear.triggered.connect(self._clear_all_bookmarks)
        else:
            act_empty = menu.addAction("No bookmarks yet")
            act_empty.setEnabled(False)

        menu.exec(self.btn_bookmark.mapToGlobal(self.btn_bookmark.rect().bottomLeft()))

    def _add_current_bookmark(self):
        if not self.current_path:
            return
        from PyQt6.QtWidgets import QInputDialog
        default_name = os.path.basename(self.current_path.rstrip(os.sep + "/")) or self.current_path
        name, ok = QInputDialog.getText(self, "Add Bookmark", "Bookmark Name:", text=default_name)
        if ok and name.strip():
            from nodehop.config import ConfigManager
            ConfigManager.shared().add_bookmark(self.bookmark_kind, self.current_path, name.strip(),
                                                site=self.bookmark_site())
            self.status_message_requested.emit(f"Bookmarked: {name.strip()} ({self.current_path})")

    def _remove_bookmark(self, path: str):
        from nodehop.config import ConfigManager
        ConfigManager.shared().remove_bookmark(self.bookmark_kind, path, site=self.bookmark_site())
        self.status_message_requested.emit(f"Bookmark removed: {path}")

    def _clear_all_bookmarks(self):
        from PyQt6.QtWidgets import QMessageBox
        site = self.bookmark_site()
        text = f"Remove all bookmarks of {site}?" if site else "Remove all bookmarks of this pane?"
        if self.bookmark_kind == "remote" and site:
            text += "\n\nBookmarks saved earlier for all servers are removed too."
        if QMessageBox.question(self, "Bookmarks", text,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        from nodehop.config import ConfigManager
        ConfigManager.shared().clear_bookmarks(self.bookmark_kind, site)
        self.status_message_requested.emit("Bookmarks cleared.")

    def _on_space_pressed(self):
        sel = self.table.selected_entries()
        if len(sel) == 1 and not sel[0].get("is_dir"):
            self.open_quick_look(sel[0])

    def open_quick_look(self, entry: Dict[str, Any]):
        pass

    def _on_theme_changed(self, pal):
        clear_icon_cache()
        self.icon_label.setPixmap(icons.pixmap(self._icon_name, pal["accent"], 18))
        self.empty_icon.setPixmap(icons.pixmap(self._icon_name, pal["text_faint"], 40))
        retint_buttons(self)
        # Only icons and muted text colors depend on the theme: recolor the existing rows
        # instead of rebuilding them (rebuilding every tab's tables made theme changes slow).
        self.table.retint_rows(self.row_icon, QColor(pal["text_muted"]))

    # ----------------------------------------------------------- helpers
    def show_empty(self, text: str):
        self.empty_label.setText(text)
        self.stack.setCurrentWidget(self.empty_widget)

    def show_table(self):
        self.stack.setCurrentWidget(self.table)

    def set_busy(self, text: str = ""):
        self.busy_label.setText(text)

    # ------------------------------------------------------------- operations in the transfer list
    @staticmethod
    def op_label(names: List[str]) -> str:
        if len(names) == 1:
            return names[0]
        return f"{len(names)} items: " + ", ".join(names[:3]) + ("…" if len(names) > 3 else "")

    def op_begin(self, kind: str, label: str, detail: str = "") -> Optional[str]:
        """Lists a compress / extract / delete / copy in the Transfers tab as running."""
        if self.op_tracker is None:
            return None
        try:
            return self.op_tracker.start_operation(kind, label, self.current_path, detail)
        except Exception:  # noqa: BLE001 - the list is a convenience; never block the operation
            return None

    def op_end(self, op_id: Optional[str], error: Optional[str] = None):
        if op_id and self.op_tracker is not None:
            try:
                self.op_tracker.finish_operation(op_id, error)
            except Exception:  # noqa: BLE001
                pass

    def _update_footer(self):
        entries = self.table.entries
        sel = self.table.selected_entries()
        if sel:
            # folders count once their size was calculated
            sel_size = sum(e.get("_dir_size", 0) if e["is_dir"] else e.get("size", 0) for e in sel)
            text = f"{len(sel)} selected"
            if sel_size:
                text += f" · {format_size(sel_size)}"
            if len(sel) == 1 and sel[0]["is_dir"] and sel[0]["name"] != "..":
                text += self._dir_count_text(sel[0]["path"])
        else:
            n_dirs = sum(1 for e in entries if e["is_dir"])
            n_files = len(entries) - n_dirs
            total = sum(e.get("size", 0) or 0 for e in entries if not e["is_dir"])
            text = f"{n_dirs} folders · {n_files} files"
            if total:
                text += f" · {format_size(total)}"

        if self._search_query():
            text += self._search_note()

        self.footer_label.setText(text)

    # ----------------------------------------------------------- what a selected folder holds
    def count_dir_entries(self, path: str) -> tuple:
        """(folders, files) directly inside ``path``; runs on a worker thread (per pane)."""
        raise NotImplementedError

    def _dir_count_text(self, path: str) -> str:
        if path not in self._dir_counts:
            self._dir_count_wanted = path
            self._dir_count_timer.start()
            return ""
        counts = self._dir_counts[path]
        if counts is None:
            return " · contents unreadable"
        n_dirs, n_files = counts
        return (f" · inside: {n_dirs} folder{'' if n_dirs == 1 else 's'}, "
                f"{n_files} file{'' if n_files == 1 else 's'}")

    def _start_dir_count(self):
        path = self._dir_count_wanted
        if not path or path in self._dir_counts or self._dir_count_busy:
            return
        self._dir_count_busy = True
        gen = self._dir_count_gen

        def finish(counts):
            self._dir_count_busy = False
            if gen == self._dir_count_gen:
                self._dir_counts[path] = counts
            self._update_footer()  # shows it if still selected, or asks for the folder selected now

        run_async(self.count_dir_entries, path, on_result=finish, on_error=lambda _msg: finish(None), owner=self)

    def _forget_dir_counts(self):
        self._dir_count_gen += 1
        self._dir_counts.clear()

    # ----------------------------------------------------------- remembered scroll positions
    def _path_key(self, path: str) -> str:
        if self.POSIX_PATHS:
            return path.rstrip("/") or "/"
        return os.path.normcase(os.path.normpath(path))

    def _child_on_way_to(self, folder: str, path: str) -> Optional[str]:
        """Name of the entry of ``folder`` that ``path`` is in (or is); None if it is not inside."""
        f, p = self._path_key(folder), self._path_key(path)
        sep = "/" if self.POSIX_PATHS else os.sep
        prefix = f if f.endswith(sep) else f + sep
        if p == f or not p.startswith(prefix):
            return None
        return p[len(prefix):].split(sep, 1)[0] or None

    def _remember_scroll(self, left_path: Optional[str], scroll: int, new_path: str):
        if left_path:
            self._scroll_memory[self._path_key(left_path)] = scroll
        new_key = self._path_key(new_path)
        self._scroll_memory = {k: v for k, v in self._scroll_memory.items()
                               if k == new_key or self._child_on_way_to(k, new_key) is not None}

    def _select_name(self, name: str) -> bool:
        for row in range(self.table.rowCount()):
            e = self.table.entry_at_row(row)
            if e and e.get("name") == name:
                self.table.clearSelection()
                self.table.selectRow(row)
                return True
        return False

    def cell_data(self, entry: Dict[str, Any], col: int, role):
        """What the table shows for ``entry`` in column ``col`` (asked only for painted rows)."""
        R = Qt.ItemDataRole
        if role == R.DisplayRole:
            if col == 0:
                where = entry.get("_where")  # a search result from a subfolder
                return f"{entry['name']}  —  {where}" if where else entry["name"]
            if col == 1:
                if entry["is_dir"]:
                    return self._dir_size_text(entry)
                txt = entry.get("_size_s")
                if txt is None:
                    txt = entry["_size_s"] = format_size(entry.get("size", 0))
                return txt
            if col == len(self.COLUMNS) - 1:
                if entry["name"] == "..":
                    return ""
                txt = entry.get("_mtime_s")
                if txt is None:
                    txt = entry["_mtime_s"] = format_time(shown_mtime(entry))
                return txt
            return entry.get("_col%d" % col, "")
        if col == 0:
            if role == R.DecorationRole:
                return self.row_icon(entry)
            if role == R.ToolTipRole:
                path = entry.get("path", "")
                return f"{path} (symbolic link)" if entry.get("is_link") else path
            if role == R.FontRole and entry.get("is_link"):
                return self._italic_font
        elif col == 1 and role == R.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        elif col == 1 and role == R.ToolTipRole and entry["is_dir"]:
            return self._dir_size_tip(entry) or None
        elif col == len(self.COLUMNS) - 1 and role == R.ToolTipRole and entry["is_dir"]:
            return self._dir_mtime_tip(entry) or None
        return None

    # ----------------------------------------------------------- folder sizes (on request)
    DIR_SIZE_HOW = "Calculating…"

    def compute_dir_sizes(self, paths: List[str], cancel: threading.Event) -> Optional[Dict[str, Dict[str, Any]]]:
        """path -> {"bytes", "partial", "approx", "error", "newest" (time of the newest change
        inside, if known)} for each folder, on a worker thread; None when ``cancel`` was set
        (implemented per pane)."""
        raise NotImplementedError

    def calculate_dir_sizes(self, entries: List[Dict[str, Any]]):
        """Measure the folders among ``entries`` in the background; the Size column shows them
        and the Modified column the newest change inside."""
        folders = [e for e in entries if e.get("is_dir") and e.get("name") != ".."
                   and self._path_key(e["path"]) not in self._dir_size_pending]
        if not folders:
            return
        paths = [e["path"] for e in folders]
        mtimes = {e["path"]: e.get("mtime") for e in folders}  # to notice a change later
        keys = {p: self._path_key(p) for p in paths}
        self._dir_size_pending.update(keys.values())
        cancel = threading.Event()
        self._dir_size_cancels.append(cancel)
        gen = self._dir_size_gen
        started = time.monotonic()
        started_wall = time.time()
        what = f"'{folders[0]['name']}'" if len(folders) == 1 else f"{len(folders)} folders"
        self.status_message_requested.emit(f"Calculating the size of {what}…")
        self._dir_sizes_changed()

        def finish(results: Optional[Dict[str, Dict[str, Any]]], error: str = ""):
            if cancel in self._dir_size_cancels:
                self._dir_size_cancels.remove(cancel)
            if gen != self._dir_size_gen:
                return  # disconnected meanwhile: these belong to another server
            self._dir_size_pending.difference_update(keys.values())
            now = time.time()
            failed = 0
            for p, res in (results or {}).items():
                if res.get("bytes") is None and not res.get("child"):
                    failed += 1
                # subfolders (measured on the way) have no listed mtime: "since" tells their changes
                self._dir_sizes[keys.get(p, self._path_key(p))] = dict(
                    res, mtime=None if res.get("child") else mtimes.get(p),
                    since=res.get("since") or started_wall, at=now)
            self._dir_sizes_changed()
            took = time.monotonic() - started
            if error:
                self.status_message_requested.emit(f"Folder size: {error}")
            elif results is None:
                self.status_message_requested.emit(f"Stopped calculating the size of {what}.")
            elif failed:
                self.status_message_requested.emit(
                    f"Size of {what}: {failed} could not be calculated (hover the Size cell for why).")
            elif len(folders) == 1:
                b = results.get(paths[0], {}).get("bytes") or 0
                self.status_message_requested.emit(f"'{folders[0]['name']}' holds {format_size(b)} "
                                                   f"(took {took:.1f} s)")
            else:
                self.status_message_requested.emit(f"Calculated the size of {what} (took {took:.1f} s)")

        run_async(self.compute_dir_sizes, paths, cancel, on_result=finish,
                  on_error=lambda msg: finish({}, msg), owner=self, dedicated=True)

    def stop_dir_sizes(self):
        for ev in self._dir_size_cancels:
            ev.set()

    def reset_dir_sizes(self):
        """Forget all sizes and drop running calculations (e.g. disconnected from the server)."""
        self.stop_dir_sizes()
        self._dir_size_gen += 1
        self._dir_size_cancels.clear()
        self._dir_size_pending.clear()
        self._dir_sizes.clear()

    def _attach_dir_sizes(self, entries: List[Dict[str, Any]]):
        """Copy known sizes and newest changes onto the folder entries (sorting and the footer
        read them there)."""
        for e in entries:
            if e.get("is_dir"):
                info = self._dir_sizes.get(self._path_key(e["path"]))
                if info and info.get("bytes") is not None:
                    e["_dir_size"] = info["bytes"]
                else:
                    e.pop("_dir_size", None)
                if info and info.get("newest") is not None:
                    e["_newest"] = info["newest"]
                else:
                    e.pop("_newest", None)
                e.pop("_mtime_s", None)  # the cached text of the Modified cell

    def _dir_sizes_changed(self):
        self._attach_dir_sizes(self.table.entries)
        if self.table._sort_col in (1, self.table.columnCount() - 1):  # Size, Modified
            self.table._repopulate()
            self.table.rows_resorted()
        else:
            self.table.retint_rows()  # repaints the cells (and re-fits the Size column)
        self._update_footer()

    def _dir_size_state(self, entry: Dict[str, Any]):
        """(info or None, pending, stale) for a folder entry."""
        if entry.get("name") == ".." or not entry.get("path"):
            return None, False, False
        key = self._path_key(entry["path"])
        info = self._dir_sizes.get(key)
        stale = False
        if info and info.get("mtime") is not None:  # measured itself: its mtime then and now
            stale = int(entry.get("mtime") or 0) != int(info["mtime"] or 0)
        elif info and info.get("since") is not None:  # measured as a subfolder: changed since then?
            stale = (entry.get("mtime") or 0) >= info["since"]
        return info, key in self._dir_size_pending, stale

    def _dir_size_text(self, entry: Dict[str, Any]) -> str:
        info, pending, stale = self._dir_size_state(entry)
        if pending:
            return "calculating…"
        if not info:
            return ""
        if info.get("bytes") is None:
            return "?"
        # "~": the folder changed since (may be out of date); "≥": some of it was unreadable
        prefix = "~ " if stale else ("≥ " if info.get("partial") else "")
        return prefix + format_size(info["bytes"])

    def _dir_size_tip(self, entry: Dict[str, Any]) -> str:
        info, pending, stale = self._dir_size_state(entry)
        if pending:
            return self.DIR_SIZE_HOW
        if not info:
            return ""
        ago = format_ago(time.time() - info.get("at", time.time()))
        if info.get("bytes") is None:
            return f"Could not calculate the size ({ago}):\n{info.get('error') or 'unknown error'}"
        lines = [f"{info['bytes']:,} bytes, calculated {ago}."]
        if info.get("partial"):
            lines.append("Some subfolders could not be read, so the folder holds at least this much.")
        if info.get("approx"):
            lines.append("Disk usage as reported by the server (its du cannot count exact bytes).")
        if stale:
            lines.append("The folder has changed since then, so this may be out of date.")
        lines.append("Files growing inside it are not noticed. Right-click → Calculate folder size to update.")
        return "\n".join(lines)

    def _dir_mtime_tip(self, entry: Dict[str, Any]) -> str:
        info = self._dir_size_state(entry)[0]
        if not info or info.get("newest") is None:
            return ""
        ago = format_ago(time.time() - info.get("at", time.time()))
        lines = [f"Newest change anywhere inside: {format_time(info['newest'])} (looked {ago}).",
                 f"The folder's own date: {format_time(entry.get('mtime', 0))}."]
        if info.get("partial"):
            lines.append("Some subfolders could not be read; there may be newer changes in them.")
        lines.append("Right-click → Calculate folder size to look again.")
        return "\n".join(lines)

    def add_selected_size_action(self, menu: QMenu, selected: List[Dict[str, Any]]):
        folders = [e for e in selected if e.get("is_dir") and e.get("name") != ".."]
        if folders:
            text = "Calculate folder size" if len(folders) == 1 else f"Calculate size of {len(folders)} folders"
            self.add_menu_action(menu, text, "info", lambda: self.calculate_dir_sizes(folders))

    # ----------------------------------------------------------- analysis of calculations
    def add_analysis_action(self, menu: QMenu, selected: List[Dict[str, Any]]):
        """Plots the values inside output files: of the selected file, or of a folder's calculation."""
        if not selected:
            self.add_menu_action(menu, "Analyze this folder", "chart", lambda: self.open_analysis(self.current_path, True))
        elif len(selected) == 1 and selected[0].get("name") != "..":
            e = selected[0]
            if e["is_dir"]:
                self.add_menu_action(menu, "Analyze folder", "chart", lambda: self.open_analysis(e["path"], True))
            elif kind_by_name(e["name"]):
                self.add_menu_action(menu, "Analyze (plot values)", "chart", lambda: self.open_analysis(e["path"], False))

    def open_analysis(self, path: str, is_dir: bool):
        """Implemented per pane."""

    # ----------------------------------------------------------- structures in the 3D viewer
    def add_structure_viewer_action(self, menu: QMenu, selected: List[Dict[str, Any]]):
        """Only for structure files, and only when the viewer is installed on this computer."""
        self.add_latix_action(menu, selected)
        self.add_compare_structures_action(menu, selected)
        if not selected or len(selected) > structure_viewer.MAX_FILES:
            return
        if any(e["is_dir"] or not self.is_structure(e) for e in selected):
            return
        viewer = structure_viewer.find_viewer()
        if viewer:
            what = "Open" if len(selected) == 1 else f"Open {len(selected)} files"
            self.add_menu_action(menu, f"{what} in {structure_viewer.NAME}", "external",
                                 lambda: self.open_in_structure_viewer(viewer, selected))
            if len(selected) == 1:
                self.add_menu_action(menu, f"Follow live in {structure_viewer.NAME}", "refresh",
                                     lambda: self.open_in_structure_viewer(viewer, selected, live=True))

    def is_structure(self, entry: Dict[str, Any]) -> bool:
        """By its name; a file without a telling name may be one all the same."""
        return structure_viewer.is_structure_name(entry["name"]) or (
            structure_viewer.may_be_structure(entry["name"]) and self.holds_structure(entry["path"]))

    def holds_structure(self, path: str) -> bool:
        """On a server the file is looked at only when it is opened: a menu must not wait for the network."""
        return True

    def add_latix_action(self, menu: QMenu, selected: List[Dict[str, Any]]):
        """An OUTCAR or a vasprun.xml: Latix chooses the analysis window that fits the run."""
        if len(selected) != 1 or selected[0]["is_dir"] or not latix.is_run_output(selected[0]["name"]):
            return
        command = latix.find()
        if command:
            self.add_menu_action(menu, f"Analyse in {latix.NAME}", "chart",
                                 lambda: self.analyse_in_latix(command, selected[0]))

    def analyse_in_latix(self, command: List[str], entry: Dict[str, Any]):
        """Implemented per pane."""

    def start_latix(self, command: List[str], file: str, source: str = "", server: str = ""):
        try:
            latix.start(command, file, source, server)
        except OSError as e:
            QMessageBox.warning(self, latix.NAME, f"Could not start {latix.NAME}:\n{e}")
            return
        self.status_message_requested.emit(f"Opening {os.path.basename(file)} in {latix.NAME}…")

    def add_compare_structures_action(self, menu: QMenu, selected: List[Dict[str, Any]]):
        """Several structure files, or several folders with a calculation each: side by side in the viewer."""
        if not 2 <= len(selected) <= structure_viewer.MAX_COMPARED:
            return
        if any(not e["is_dir"] and not self.is_structure(e) for e in selected):
            return
        viewer = structure_viewer.find_viewer()
        if viewer:
            self.add_menu_action(menu, f"Compare {len(selected)} structures in {structure_viewer.NAME}", "columns",
                                 lambda: self.open_in_structure_viewer(viewer, selected, compare=True))

    def open_in_structure_viewer(self, viewer: str, entries: List[Dict[str, Any]], live: bool = False,
                                 compare: bool = False):
        """Implemented per pane. ``live``: the viewer shows every new state of the file (a running calculation).
        ``compare``: side by side; a folder stands for the CONTCAR or POSCAR in it."""

    def start_structure_viewer(self, viewer: str, files: List[str], sources: Sequence[str] = (),
                               live: bool = False, server: str = "", compare: bool = False):
        try:
            structure_viewer.start(viewer, files, sources, live=live, server=server, compare=compare)
        except OSError as e:
            QMessageBox.warning(self, structure_viewer.NAME, f"Could not start {structure_viewer.NAME}:\n{e}")
            return
        name = os.path.basename(files[0]) if len(files) == 1 else f"{len(files)} files"
        self.status_message_requested.emit(f"{'Comparing' if compare else 'Following' if live else 'Opening'} {name} in {structure_viewer.NAME}…")

    def add_folder_size_actions(self, menu: QMenu):
        folders = [e for e in self.table.entries if e.get("is_dir")]
        if folders:
            self.add_menu_action(menu, "Calculate sizes of all folders here", "info",
                                 lambda: self.calculate_dir_sizes(folders))
        if self._dir_size_cancels:
            self.add_menu_action(menu, "Stop calculating sizes", "x", self.stop_dir_sizes)

    def build_row(self, entry: Dict[str, Any]):
        """Kept for callers of the old item-based API; the table no longer needs it."""
        return None

    @staticmethod
    def row_icon(entry: Dict[str, Any]) -> QIcon:
        if entry["name"] == "..":
            return icons.icon("corner-up", theme.current()["text_faint"])
        return file_type_icon(entry["name"], entry["is_dir"])

    def populate(self, entries: List[Dict[str, Any]], parent_path: Optional[str]):
        parent_entry = None
        if parent_path:
            parent_entry = {"name": "..", "path": parent_path, "is_dir": True, "size": 0, "mtime": 0}
        same_folder = self._populated_path == self.current_path
        old_scroll = self.table.verticalScrollBar().value()
        if same_folder and self._results is not None:
            # Search results are shown: keep them, and look again for what changed
            self._listing, self._listing_stale, self._reveal_name = entries, False, None
            self._forget_dir_counts()
            self._start_search(again=self._search is not None and self._search.done)
            return
        if not same_folder:
            if self._results is not None:
                old_scroll = self._listing_scroll
            self._forget_search()
        came_from = None
        remembered = None
        if not same_folder:
            if self._populated_path:
                # back out of a subfolder: select the folder we were in
                came_from = self._child_on_way_to(self.current_path, self._populated_path)
                if came_from and not self.POSIX_PATHS:  # (the key is lower-case on Windows)
                    came_from = next((e["name"] for e in entries
                                      if os.path.normcase(e["name"]) == came_from), came_from)
            self._remember_scroll(self._populated_path, old_scroll, self.current_path)
            remembered = self._scroll_memory.get(self._path_key(self.current_path))
        self._forget_dir_counts()  # a re-listing may mean folders changed
        self._attach_dir_sizes(entries)
        self.table.set_entries(entries, parent_entry, preserve_selection=same_folder)
        if self.filter_edit.text().strip():
            self._apply_filter(self.filter_edit.text())
        self.table.updateGeometries()  # size the scroll range for the new rows before scrolling
        reveal, self._reveal_name = self._reveal_name, None
        bar = self.table.verticalScrollBar()
        if reveal and self.reveal_entry(reveal):
            # Row heights are laid out lazily; scroll again once the view has settled
            call_later(self, 0, lambda name=reveal: self.reveal_entry(name))
        elif same_folder:
            # A refresh of the same folder keeps the scroll position instead of jumping to the top
            bar.setValue(old_scroll)
        elif remembered is not None:
            # Back in a folder we went down from: the list stays where it was left
            if came_from:
                self._select_name(came_from)
            bar.setValue(remembered)
            call_later(self, 0, lambda v=remembered, path=self.current_path:
                       path == self.current_path and bar.setValue(v))
        elif came_from and self.reveal_entry(came_from):
            call_later(self, 0, lambda name=came_from: self.reveal_entry(name))
        else:
            self.table.scrollToTop()
        self._populated_path = self.current_path
        self.show_table()
        self._update_footer()

    # ----------------------------------------------------------- auto-refresh
    def set_auto_refresh(self, enabled: bool):
        self.auto_refresh = bool(enabled)
        if self.auto_refresh:
            self._auto_timer.start()
        else:
            self._auto_timer.stop()

    def _user_is_interacting(self) -> bool:
        """Do not redraw under the user: mouse held (drag, rubber band), menu or editor open."""
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return True
        if QApplication.activePopupWidget() is not None:
            return True
        return self.path_edit.hasFocus()  # typing a path: do not overwrite it

    def _on_auto_refresh_timer(self):
        if not self.auto_refresh or not self.isVisible() or not self.current_path:
            return
        if self._results is not None:
            self._listing_stale = True
            return
        if self._user_is_interacting():
            return
        self.auto_refresh_tick()

    def auto_refresh_tick(self):
        """Re-read the folder and redraw it if something changed (implemented per pane)."""

    def apply_listing_if_changed(self, entries: List[Dict[str, Any]], parent_path: Optional[str]) -> bool:
        if self._results is not None:
            self._listing_stale = True  # not every few seconds: a search reads a whole folder tree
            return False
        if self._user_is_interacting():
            return False
        if listing_signature(entries) == self.table.entries_signature():
            return False
        self.populate(entries, parent_path)
        return True

    def show_file(self, path: str):
        """Opens the file's folder and selects it there."""
        mod = posixpath if self.POSIX_PATHS else os.path
        self._reveal_name = mod.basename(path)
        self.navigate_to(mod.dirname(path) or path)

    def reveal_entry(self, name: str) -> bool:
        """Select the entry called ``name`` and scroll it into view."""
        for row in range(self.table.rowCount()):
            e = self.table.entry_at_row(row)
            if e and e.get("name") == name:
                self.table.clearSelection()
                self.table.selectRow(row)
                self.table.scrollTo(self.table.model().index(row, 0))
                return True
        return False

    def home_path(self) -> Optional[str]:
        """Folder shown as "Home" in the breadcrumb bar (None: show the path from the root)."""
        return None

    def _on_crumb_clicked(self, path: str):
        if path != self.current_path:
            self.navigate_to(path)
        else:
            self.refresh()

    def _on_path_entered(self):
        p = self.path_edit.text().strip()
        if p:
            self.navigate_to(p)

    def _on_entry_activated(self, entry: Dict[str, Any]):
        if entry["is_dir"]:
            self.navigate_to(entry["path"])
        else:
            self.on_file_activated(entry)

    def _show_context_menu(self, pos):
        menu = QMenu(self)
        selected = self.table.selected_entries()
        if self._results is not None and len(selected) == 1:
            self.add_menu_action(menu, "Show in its folder", "folder", lambda: self.show_in_folder(selected[0]))
            menu.addSeparator()
        self.build_context_menu(menu, selected)
        if not menu.isEmpty():
            menu.exec(self.table.viewport().mapToGlobal(pos))

    def add_menu_action(self, menu: QMenu, text: str, icon_name: Optional[str], fn, shortcut: str = "",
                        danger: bool = False):
        act = menu.addAction(text)
        if icon_name:
            color = theme.current()["danger"] if danger else theme.current()["text_muted"]
            act.setIcon(icons.icon(icon_name, color))
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
            act.setShortcutVisibleInContextMenu(True)
        act.triggered.connect(fn)
        return act

    # ----------------------------------------------------------- clipboard
    def copy_selected(self):
        sel = self.table.selected_entries()
        if not sel:
            self.status_message_requested.emit("Select files or folders to copy.")
            return
        QApplication.clipboard().setMimeData(self.make_clipboard_payload(sel))
        what = sel[0]["name"] if len(sel) == 1 else f"{len(sel)} items"
        self.status_message_requested.emit(f"Copied {what}. Press Ctrl+V in a folder to paste.")

    def add_clipboard_actions(self, menu: QMenu, selected: List[Dict[str, Any]]):
        if selected:
            self.add_menu_action(menu, "Copy", "copy", self.copy_selected, "Ctrl+C")
        act = self.add_menu_action(menu, "Paste", "import", self.paste_clipboard, "Ctrl+V")
        act.setEnabled(self.can_paste(QApplication.clipboard().mimeData()))

    def make_clipboard_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        return self._make_drag_payload(entries)

    def can_paste(self, md: Optional[QMimeData]) -> bool:
        return False

    def paste_clipboard(self):
        pass

    def _delete_selected(self):
        sel = self.table.selected_entries()
        if sel:
            self.delete_entries(sel)

    def _rename_selected(self):
        sel = self.table.selected_entries()
        if len(sel) == 1:
            self.rename_entry(sel[0])

    def _edit_selected(self):
        sel = self.table.selected_entries()
        if len(sel) == 1 and not sel[0]["is_dir"]:
            self.open_file_editor(sel[0]["path"])

    def _track_editor(self, editor: QWidget):
        self._open_editors.append(editor)
        editor.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        editor.destroyed.connect(lambda *_: self._open_editors.remove(editor) if editor in self._open_editors else None)

    # ----------------------------------------------------------- to override
    def navigate_to(self, path: str):
        raise NotImplementedError

    def refresh(self):
        raise NotImplementedError

    def go_up(self):
        raise NotImplementedError

    def go_home(self):
        raise NotImplementedError

    def on_file_activated(self, entry: Dict[str, Any]):
        pass

    def build_context_menu(self, menu: QMenu, selected: List[Dict[str, Any]]):
        pass

    def delete_entries(self, entries: List[Dict[str, Any]]):
        pass

    def rename_entry(self, entry: Dict[str, Any]):
        pass

    def create_folder(self):
        pass

    def create_file(self):
        pass

    def open_file_editor(self, path: str):
        pass

    def _make_drag_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        return QMimeData()

    def _on_files_dropped(self, md: QMimeData, target: str):
        pass

    def warn_same_names(self, title: str, names: List[str]):
        """Search results chosen from several folders: one would replace the other."""
        shown = ", ".join(names[:5]) + ("…" if len(names) > 5 else "")
        QMessageBox.warning(self, title, SAME_NAMES_TEXT.format(names=shown))

    def confirm_move_conflicts(self, conflict_names: List[str], total_count: int, dest_dir: str) -> str:
        """Ask what to do when moving items whose names already exist in ``dest_dir``.
        Returns 'replace', 'skip', or 'cancel'."""
        dest_name = (posixpath.basename(dest_dir.rstrip("/")) if self.POSIX_PATHS
                     else os.path.basename(dest_dir.rstrip(os.sep + "/"))) or dest_dir
        if len(conflict_names) == 1:
            msg = f"'{conflict_names[0]}' already exists in '{dest_name}'.\n\nReplace the existing item?"
        else:
            shown = ", ".join(conflict_names[:5]) + ("…" if len(conflict_names) > 5 else "")
            msg = (f"{len(conflict_names)} item(s) already exist in '{dest_name}':\n\n"
                   f"{shown}\n\nReplace the existing items?")
        box = QMessageBox(QMessageBox.Icon.Question, "Move", msg, parent=self)
        btn_replace = box.addButton("Replace", QMessageBox.ButtonRole.DestructiveRole)
        btn_skip = None
        if len(conflict_names) < total_count:
            btn_skip = box.addButton("Skip existing", QMessageBox.ButtonRole.AcceptRole)
        btn_cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_replace:
            return "replace"
        if btn_skip is not None and clicked is btn_skip:
            return "skip"
        return "cancel"


def encode_entries(entries: List[Dict[str, Any]]) -> bytes:
    clean = [{k: v for k, v in e.items() if not k.startswith("_")} for e in entries]
    return json.dumps(clean).encode("utf-8")


def decode_entries(data: bytes) -> List[Dict[str, Any]]:
    try:
        out = json.loads(bytes(data).decode("utf-8"))
        return [e for e in out if isinstance(e, dict) and "path" in e]
    except Exception:
        return []


def urls_to_paths(md: QMimeData) -> List[str]:
    paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and u.toLocalFile()]
    if not paths and md.hasFormat(MIME_GNOME_COPIED):
        # "copy\nfile:///a\nfile:///b" (some file managers put no text/uri-list next to it)
        lines = bytes(md.data(MIME_GNOME_COPIED)).decode("utf-8", "replace").splitlines()[1:]
        paths = [QUrl(l).toLocalFile() for l in lines if l.startswith("file://")]
    return [p for p in paths if p]


def paths_to_urls(paths: List[str]) -> List[QUrl]:
    return [QUrl.fromLocalFile(p) for p in paths]
