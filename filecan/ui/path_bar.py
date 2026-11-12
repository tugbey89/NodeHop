"""
Breadcrumb path bar: every folder of the current path is a button, so a click jumps
straight to any parent (Home › Desktop › Hesaplar › CxNy). Clicking the empty part of
the bar (or Ctrl+Shift+L) switches to a text field for typing a path; Enter or Esc
switches back. Files can also be dropped onto a segment to copy them into that folder.
"""
import os
import posixpath
from typing import Callable, List, Optional, Tuple

from PyQt6.QtCore import QEvent, QMimeData, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy, QStackedWidget,
    QToolButton, QWidget
)

from filecan.ui import icons, theme


class _CrumbButton(QToolButton):
    dropped = pyqtSignal(object, str)  # QMimeData, folder

    def __init__(self, text: str, path: str, accepts: Callable[[QMimeData], bool]):
        super().__init__()
        self.path = path
        self._accepts = accepts
        self.setObjectName("crumbBtn")
        self.setText(text)
        self.setToolTip(path)
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if self._accepts(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.setDown(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setDown(False)

    def dropEvent(self, event):
        self.setDown(False)
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.dropped.emit(event.mimeData(), self.path)


class PathBar(QStackedWidget):
    """Shows ``path_edit``'s path as clickable crumbs; swaps to ``path_edit`` for typing."""
    navigate_requested = pyqtSignal(str)
    files_dropped = pyqtSignal(object, str)

    def __init__(self, path_edit: QLineEdit, posix: bool, home_fn: Callable[[], Optional[str]],
                 accepts_drop: Callable[[QMimeData], bool], parent=None):
        super().__init__(parent)
        self.path_edit = path_edit
        self.posix = posix
        self.home_fn = home_fn
        self.accepts_drop = accepts_drop
        self._shown_path: Optional[str] = None
        self._trail: str = ""  # deepest path visited along the current branch (kept after going up)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        # Crumb view: a frame styled like the path field, crumbs scrolled to the right end
        self.crumb_frame = QFrame()
        self.crumb_frame.setObjectName("crumbBar")
        self.crumb_frame.setCursor(Qt.CursorShape.IBeamCursor)
        self.crumb_frame.setToolTip("Click a folder to go there · click empty space to type a path")
        outer = QHBoxLayout(self.crumb_frame)
        outer.setContentsMargins(3, 1, 3, 1)
        outer.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("crumbScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inner = QWidget()
        self.inner.setObjectName("crumbInner")
        self.crumb_layout = QHBoxLayout(self.inner)
        self.crumb_layout.setContentsMargins(0, 0, 0, 0)
        self.crumb_layout.setSpacing(0)
        self.scroll.setWidget(self.inner)
        self.scroll.viewport().installEventFilter(self)
        self.inner.installEventFilter(self)
        self.crumb_frame.installEventFilter(self)
        outer.addWidget(self.scroll, 1)

        self.addWidget(self.crumb_frame)
        self.addWidget(self.path_edit)
        self.setCurrentWidget(self.crumb_frame)

        path_edit.textChanged.connect(self._on_text_changed)
        path_edit.returnPressed.connect(self._leave_edit_soon)
        path_edit.installEventFilter(self)
        theme.manager.changed.connect(self._on_theme_changed)

    def sizeHint(self):
        return QSize(200, self.path_edit.sizeHint().height())

    def minimumSizeHint(self):
        return QSize(60, self.path_edit.sizeHint().height())

    # ----------------------------------------------------------- edit mode
    def start_edit(self):
        if not self.path_edit.isEnabled():
            return
        self.setCurrentWidget(self.path_edit)
        self.path_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.path_edit.selectAll()

    def is_editing(self) -> bool:
        return self.currentWidget() is self.path_edit

    def _leave_edit(self):
        if not self.is_editing():
            return
        self.setCurrentWidget(self.crumb_frame)
        self._rebuild(self.path_edit.text())

    def _leave_edit_soon(self):
        # After Enter the pane navigates (and may reset the text); show crumbs afterwards
        QTimer.singleShot(0, self._leave_edit)

    def eventFilter(self, obj, event):
        et = event.type()
        if obj is self.path_edit:
            if et == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.path_edit.setText(self._shown_path or "")
                self._leave_edit()
                return True
            if et == QEvent.Type.FocusOut:
                self._leave_edit_soon()
        elif et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self.start_edit()  # empty part of the bar (crumb buttons take their own clicks)
            return True
        elif et == QEvent.Type.Resize and obj is self.scroll.viewport():
            QTimer.singleShot(0, self._scroll_to_end)
        return super().eventFilter(obj, event)

    # ----------------------------------------------------------- crumbs
    def _on_text_changed(self, text: str):
        if not self.is_editing():
            self._rebuild(text)

    def _norm(self, path: str) -> str:
        return posixpath.normpath(path) if self.posix else os.path.normpath(path)

    def _is_ancestor_or_same(self, path: str, other: str) -> bool:
        if not path or not other:
            return False
        a, b = self._norm(path), self._norm(other)
        return b == a or b.startswith(a.rstrip("/") + "/")

    def _segments(self, path: str) -> List[Tuple[str, str, Optional[str]]]:
        """(label, full path, icon name) from the root (or home) down to ``path``."""
        if not path:
            return []
        norm = self._norm(path)
        sep = "/"
        try:
            home = self.home_fn() or ""
        except Exception:  # noqa: BLE001 - the bar must never take the window down
            home = ""
        if not isinstance(home, str) or home in ("", sep):
            home = ""
        home = self._norm(home) if home else ""
        segs: List[Tuple[str, str, Optional[str]]] = []
        if home and (norm == home or norm.startswith(home + sep)):
            segs.append(("Home", home, "home"))
            base, rest = home, norm[len(home):]
        else:
            segs.append(("", sep, "server" if self.posix else "laptop"))
            base, rest = "", norm
        for part in [p for p in rest.split(sep) if p]:
            base = f"{base}{sep}{part}"
            segs.append((part, base, None))
        return segs

    def _rebuild(self, path: str):
        if path == self._shown_path:
            return
        self._shown_path = path
        while self.crumb_layout.count():
            item = self.crumb_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)  # out of the tree now; deleteLater alone leaves it findable
                w.deleteLater()
        pal = theme.current()
        # Like Nautilus: after going up, the deeper folders stay as crumbs to jump back down
        if not path or not self._is_ancestor_or_same(path, self._trail):
            self._trail = path
        segs = self._segments(self._trail)
        cur_index = next((i for i, s in enumerate(segs) if s[1] == self._norm(path)), len(segs) - 1)
        for i, (label, full, icon_name) in enumerate(segs):
            if i:
                sep = QLabel("/")
                sep.setObjectName("crumbSep")
                self.crumb_layout.addWidget(sep)
            btn = _CrumbButton(label, full, self.accepts_drop)
            btn.setProperty("current", i == cur_index)
            btn.setProperty("trail", i > cur_index)
            if icon_name:
                btn.setProperty("crumbIcon", icon_name)
                btn.setIcon(icons.icon(icon_name, pal["text_muted"]))
                btn.setIconSize(QSize(15, 15))
                if label:
                    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.clicked.connect(lambda _=False, p=full: self.navigate_requested.emit(p))
            btn.dropped.connect(self.files_dropped)
            self.crumb_layout.addWidget(btn)
        self.crumb_layout.addStretch(1)
        self._scroll_target = cur_index
        QTimer.singleShot(0, self._scroll_to_end)

    def _scroll_to_end(self):
        bar = self.scroll.horizontalScrollBar()
        bar.setValue(bar.maximum())  # long paths: keep the deepest folders visible
        # ...but never hide the folder we are in behind the left edge
        btns = [b for b in self.inner.findChildren(_CrumbButton) if b.parent() is self.inner]
        idx = getattr(self, "_scroll_target", -1)
        if 0 <= idx < len(btns):
            self.scroll.ensureWidgetVisible(btns[idx], 8, 0)

    def _on_theme_changed(self, pal):
        for btn in self.inner.findChildren(_CrumbButton):
            name = btn.property("crumbIcon")
            if name:
                btn.setIcon(icons.icon(name, pal["text_muted"]))
