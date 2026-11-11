"""
Shared building blocks for the local and remote file browser panes:
- FileTable: sortable file list with drag & drop between panes
- BrowserPane: card with header, path bar, file table, empty state and footer
"""
import json
import os
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QMimeData, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMenu, QStackedWidget, QTableWidget, QTableWidgetItem, QToolButton,
    QVBoxLayout, QWidget
)
from PyQt6.QtCore import QMimeDatabase

from filecan.ui import icons, theme
from filecan.utils.formatters import format_size, format_time

MIME_REMOTE = "application/x-nodehop-remote"
MIME_LOCAL = "application/x-nodehop-local"

ENTRY_ROLE = Qt.ItemDataRole.UserRole

_mime_db = QMimeDatabase()
_type_icon_cache: Dict[str, QIcon] = {}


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


class FileTable(QTableWidget):
    """File list with folders-first sorting, '..' pinned on top and drag & drop."""
    activated_entry = pyqtSignal(dict)  # double-click / Enter
    files_dropped = pyqtSignal(object, str)  # QMimeData, target dir ('' = current dir)

    def __init__(self, columns: List[str], accept_formats: List[str], own_format: str, parent=None):
        super().__init__(parent)
        self.accept_formats = accept_formats
        self.own_format = own_format
        self.entries: List[Dict[str, Any]] = []
        self.parent_entry: Optional[Dict[str, Any]] = None
        self._sort_col = 0
        self._sort_desc = False
        self.drag_payload_fn = None  # callable(entries) -> QMimeData

        self.setColumnCount(len(columns))
        self.setHorizontalHeaderLabels([c.upper() for c in columns])
        hdr = self.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, len(columns)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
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

        self.cellDoubleClicked.connect(self._on_double_clicked)

    # ----------------------------------------------------------- population
    def set_entries(self, entries: List[Dict[str, Any]], parent_entry: Optional[Dict[str, Any]],
                    row_builder):
        self.entries = list(entries)
        self.parent_entry = parent_entry
        self._row_builder = row_builder
        self._repopulate()

    def _sorted_entries(self) -> List[Dict[str, Any]]:
        col = self._sort_col

        def key(e):
            if col == 1:
                k = e.get("size", 0) if not e["is_dir"] else -1
            elif col == self.columnCount() - 1:
                k = e.get("mtime", 0) or 0
            elif col == 0:
                k = e["name"].lower()
            else:
                k = str(e.get("_col%d" % col, "")).lower()
            return k

        dirs = sorted([e for e in self.entries if e["is_dir"]], key=key, reverse=self._sort_desc)
        files = sorted([e for e in self.entries if not e["is_dir"]], key=key, reverse=self._sort_desc)
        return dirs + files

    def _repopulate(self):
        selected_names = {e["name"] for e in self.selected_entries()}
        rows = ([self.parent_entry] if self.parent_entry else []) + self._sorted_entries()
        self.setUpdatesEnabled(False)
        self.setSortingEnabled(False)
        self.clearContents()
        self.setRowCount(len(rows))
        for r, entry in enumerate(rows):
            cells = self._row_builder(entry)
            for c, item in enumerate(cells):
                if c == 0:
                    item.setData(ENTRY_ROLE, entry)
                self.setItem(r, c, item)
            if entry["name"] in selected_names:
                self.selectRow(r)
        self.setUpdatesEnabled(True)

    def _on_header_clicked(self, col: int):
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = False
        self.horizontalHeader().setSortIndicator(
            col, Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder)
        self._repopulate()

    # ----------------------------------------------------------- selection
    def entry_at_row(self, row: int) -> Optional[Dict[str, Any]]:
        item = self.item(row, 0)
        return item.data(ENTRY_ROLE) if item else None

    def selected_entries(self) -> List[Dict[str, Any]]:
        rows = sorted({idx.row() for idx in self.selectedIndexes()})
        out = []
        for r in rows:
            e = self.entry_at_row(r)
            if e and e.get("name") != "..":
                out.append(e)
        return out

    def _on_double_clicked(self, row: int, _col: int):
        e = self.entry_at_row(row)
        if e:
            self.activated_entry.emit(e)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            e = self.entry_at_row(self.currentRow())
            if e:
                self.activated_entry.emit(e)
                return
        super().keyPressEvent(event)

    # ----------------------------------------------------------- drag & drop
    def mimeTypes(self):
        return self.accept_formats

    def mimeData(self, items):
        entries = self.selected_entries()
        if not entries or not self.drag_payload_fn:
            return QMimeData()
        return self.drag_payload_fn(entries)

    def supportedDropActions(self):
        return Qt.DropAction.CopyAction

    def _accepts(self, md: QMimeData) -> bool:
        if md.hasFormat(self.own_format):
            return False  # dropped onto itself
        return any(md.hasFormat(f) for f in self.accept_formats)

    def dragEnterEvent(self, event):
        if self._accepts(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._accepts(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        md = event.mimeData()
        if not self._accepts(md):
            event.ignore()
            return
        target = ""
        row = self.rowAt(int(event.position().y()))
        e = self.entry_at_row(row) if row >= 0 else None
        if e and e["is_dir"] and e["name"] != "..":
            target = e["path"]
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.files_dropped.emit(md, target)


class BrowserPane(QFrame):
    """Card-styled pane: header, path bar, file table / empty state and a footer summary."""
    status_message_requested = pyqtSignal(str)
    path_changed = pyqtSignal(str)

    COLUMNS = ["Name", "Size", "Type", "Modified"]

    def __init__(self, title: str, icon_name: str, accept_formats: List[str], own_format: str, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.current_path = ""
        self.show_hidden = False
        self._open_editors: List[QWidget] = []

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
        self.btn_refresh = make_icon_button("refresh", "Refresh (F5)", self.refresh)
        pathrow.addWidget(self.btn_up)
        pathrow.addWidget(self.btn_home)
        pathrow.addWidget(self.path_edit, 1)
        pathrow.addWidget(self.btn_refresh)
        self.path_row = pathrow
        hl.addLayout(pathrow)
        root.addWidget(header)

        # Body
        self.stack = QStackedWidget()
        self.table = FileTable(self.COLUMNS, accept_formats, own_format)
        self.table.activated_entry.connect(self._on_entry_activated)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.itemSelectionChanged.connect(self._update_footer)
        self.table.files_dropped.connect(self._on_files_dropped)
        self.table.drag_payload_fn = self._make_drag_payload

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
        self._shortcut("Alt+Up", self.go_up)

        theme.manager.changed.connect(self._on_theme_changed)
        self._on_theme_changed(theme.current())

    def _shortcut(self, seq: str, fn, target: Optional[QWidget] = None):
        sc = QShortcut(QKeySequence(seq), target or self)
        sc.setContext(Qt.ShortcutContext.WidgetShortcut if target else Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc.activated.connect(fn)
        return sc

    def _on_theme_changed(self, pal):
        clear_icon_cache()
        self.icon_label.setPixmap(icons.pixmap(self._icon_name, pal["accent"], 18))
        self.empty_icon.setPixmap(icons.pixmap(self._icon_name, pal["text_faint"], 40))
        retint_buttons(self)
        if self.table.entries or self.table.parent_entry:
            self.table._repopulate()

    # ----------------------------------------------------------- helpers
    def show_empty(self, text: str):
        self.empty_label.setText(text)
        self.stack.setCurrentWidget(self.empty_widget)

    def show_table(self):
        self.stack.setCurrentWidget(self.table)

    def set_busy(self, text: str = ""):
        self.busy_label.setText(text)

    def _update_footer(self):
        entries = self.table.entries
        n_dirs = sum(1 for e in entries if e["is_dir"])
        n_files = len(entries) - n_dirs
        total = sum(e.get("size", 0) for e in entries if not e["is_dir"])
        sel = self.table.selected_entries()
        if sel:
            sel_size = sum(e.get("size", 0) for e in sel if not e["is_dir"])
            text = f"{len(sel)} selected"
            if sel_size:
                text += f" · {format_size(sel_size)}"
        else:
            text = f"{n_dirs} folders · {n_files} files"
            if total:
                text += f" · {format_size(total)}"
        self.footer_label.setText(text)

    def build_row(self, entry: Dict[str, Any]) -> List[QTableWidgetItem]:
        is_dir = entry["is_dir"]
        name_item = QTableWidgetItem(entry["name"])
        if entry["name"] == "..":
            name_item.setIcon(icons.icon("corner-up", theme.current()["text_faint"]))
        else:
            name_item.setIcon(file_type_icon(entry["name"], is_dir))
        if entry.get("is_link"):
            name_item.setToolTip(f"{entry['path']} (symbolic link)")
            f = name_item.font()
            f.setItalic(True)
            name_item.setFont(f)
        else:
            name_item.setToolTip(entry.get("path", ""))

        size_item = QTableWidgetItem("" if is_dir else format_size(entry.get("size", 0)))
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        type_item = QTableWidgetItem(entry.get("_col2", ""))
        mtime_item = QTableWidgetItem(format_time(entry.get("mtime", 0)) if entry["name"] != ".." else "")
        muted = theme.current()["text_muted"]
        from PyQt6.QtGui import QColor
        for it in (size_item, type_item, mtime_item):
            it.setForeground(QColor(muted))
        return [name_item, size_item, type_item, mtime_item]

    def populate(self, entries: List[Dict[str, Any]], parent_path: Optional[str]):
        parent_entry = None
        if parent_path:
            parent_entry = {"name": "..", "path": parent_path, "is_dir": True, "size": 0, "mtime": 0}
        self.table.set_entries(entries, parent_entry, self.build_row)
        self.table.scrollToTop()
        self.show_table()
        self._update_footer()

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
        self.build_context_menu(menu, self.table.selected_entries())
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

    def open_file_editor(self, path: str):
        pass

    def _make_drag_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        return QMimeData()

    def _on_files_dropped(self, md: QMimeData, target: str):
        pass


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
    return [u.toLocalFile() for u in md.urls() if u.isLocalFile() and u.toLocalFile()]


def paths_to_urls(paths: List[str]) -> List[QUrl]:
    return [QUrl.fromLocalFile(p) for p in paths]
