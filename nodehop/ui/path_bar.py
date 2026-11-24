"""
Breadcrumb path bar: every folder of the current path is a button, so a click jumps
straight to any parent (Home › Desktop › Hesaplar › CxNy). Clicking the empty part of
the bar (or Ctrl+Shift+L) switches to a text field for typing a path; Enter or Esc
switches back. Files can also be dropped onto a segment to copy them into that folder.
When the path is longer than the bar, drag it sideways (or use the mouse wheel) to see
the folders hidden at either end.
"""
import os
import posixpath
from typing import Callable, List, Optional, Tuple

from PyQt6.QtCore import QEvent, QMimeData, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy,
    QStackedWidget, QToolButton, QWidget
)

from nodehop.ui import icons, theme


class _CrumbButton(QToolButton):
    dropped = pyqtSignal(object, str)  # QMimeData, folder

    def __init__(self, text: str, path: str, accepts: Callable[[QMimeData], bool],
                 drop_action: Optional[Callable[[QMimeData, str], Optional[Qt.DropAction]]] = None):
        super().__init__()
        self.path = path
        self._accepts = accepts
        self._drop_action = drop_action
        self.setObjectName("crumbBtn")
        self.setText(text)
        self.setToolTip(path)
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAcceptDrops(True)

    def _resolve_action(self, md: QMimeData) -> Optional[Qt.DropAction]:
        if self._drop_action is not None:
            return self._drop_action(md, self.path)
        if self._accepts(md):
            return Qt.DropAction.CopyAction
        return None

    def dragEnterEvent(self, event):
        action = self._resolve_action(event.mimeData())
        if action is not None:
            event.setDropAction(action)
            event.accept()
            self.setDown(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        action = self._resolve_action(event.mimeData())
        if action is not None:
            event.setDropAction(action)
            event.accept()
        else:
            self.setDown(False)
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setDown(False)

    def dropEvent(self, event):
        self.setDown(False)
        action = self._resolve_action(event.mimeData())
        if action is None:
            event.ignore()
            return
        event.setDropAction(action)
        event.accept()
        self.dropped.emit(event.mimeData(), self.path)


class PathBar(QStackedWidget):
    """Shows ``path_edit``'s path as clickable crumbs; swaps to ``path_edit`` for typing."""
    navigate_requested = pyqtSignal(str)
    files_dropped = pyqtSignal(object, str)

    def __init__(self, path_edit: QLineEdit, posix: bool, home_fn: Callable[[], Optional[str]],
                 accepts_drop: Callable[[QMimeData], bool], parent=None,
                 drop_action: Optional[Callable[[QMimeData, str], Optional[Qt.DropAction]]] = None):
        super().__init__(parent)
        self.path_edit = path_edit
        self.posix = posix
        self.home_fn = home_fn
        self.accepts_drop = accepts_drop
        self.drop_action = drop_action
        self._shown_path: Optional[str] = None
        self._trail: str = ""  # deepest path visited along the current branch (kept after going up)
        self._return_pending: bool = False
        self._scroll_target: int = -1
        self._follow: bool = True  # keep the current folder in view until the user scrolls by hand
        self._press_x: Optional[float] = None  # global x of a left press inside the crumbs
        self._press_scroll: int = 0
        self._dragging: bool = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        # Crumb view: a frame styled like the path field, crumbs scrolled to the right end
        self.crumb_frame = QFrame()
        self.crumb_frame.setObjectName("crumbBar")
        self.crumb_frame.setCursor(Qt.CursorShape.IBeamCursor)
        self.crumb_frame.setToolTip("Click a folder to go there · click empty space to type a path"
                                    " · drag sideways to see the rest of a long path")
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
        # The scroll range is only known once Qt has laid the crumbs out, which happens
        # after _rebuild returns: re-scroll whenever it changes
        self.scroll.horizontalScrollBar().rangeChanged.connect(self._on_range_changed)
        outer.addWidget(self.scroll, 1)

        self.addWidget(self.crumb_frame)
        self.addWidget(self.path_edit)
        self.setCurrentWidget(self.crumb_frame)

        path_edit.textChanged.connect(self._on_text_changed)
        path_edit.returnPressed.connect(self._on_return_pressed)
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
        self._return_pending = False
        self.setCurrentWidget(self.path_edit)
        self.path_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.path_edit.selectAll()

    def is_editing(self) -> bool:
        return self.currentWidget() is self.path_edit

    def _on_return_pressed(self):
        self._return_pending = False
        if not self.path_edit.text().strip():
            self.path_edit.setText(self._shown_path or "")
        self._leave_edit_soon()

    def _leave_edit(self):
        self._return_pending = False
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
            if et == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._return_pending = True
            elif et == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self._return_pending = False
                self.path_edit.setText(self._shown_path or "")
                self._leave_edit()
                return True
            elif et == QEvent.Type.FocusOut:
                # Abandoning an edit via FocusOut without Return must revert un-navigated text
                if not self._return_pending and self.path_edit.isEnabled():
                    self.path_edit.setText(self._shown_path or "")
                self._leave_edit_soon()
            return super().eventFilter(obj, event)
        if et == QEvent.Type.Resize and obj is self.scroll.viewport():
            self._follow = True
            QTimer.singleShot(0, self._scroll_to_end)
        elif et == QEvent.Type.Wheel:
            return self._on_wheel(event)
        elif et in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            return self._on_mouse(obj, event)
        return super().eventFilter(obj, event)

    # ----------------------------------------------------------- drag / wheel scrolling
    def _end_drag(self):
        was_dragging = self._dragging
        self._press_x = None
        self._dragging = False
        if was_dragging:
            QApplication.restoreOverrideCursor()

    def hideEvent(self, event):
        self._end_drag()
        super().hideEvent(event)

    def _on_mouse(self, obj, event) -> bool:
        """Drag anywhere on the crumbs to slide a long path; a click without a drag
        still opens a folder (crumb) or the text field (empty space)."""
        et = event.type()
        is_crumb = isinstance(obj, _CrumbButton)
        bar = self.scroll.horizontalScrollBar()
        if et == QEvent.Type.MouseButtonPress:
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            self._end_drag()
            self._press_x = event.globalPosition().x()
            self._press_scroll = bar.value()
            return not is_crumb  # crumbs take their own press; empty space waits for release
        if et == QEvent.Type.MouseMove:
            if self._press_x is None or not (event.buttons() & Qt.MouseButton.LeftButton):
                if self._dragging:
                    self._end_drag()
                return False
            dx = event.globalPosition().x() - self._press_x
            if not self._dragging:
                if bar.maximum() <= 0 or abs(dx) < QApplication.startDragDistance():
                    return not is_crumb
                self._dragging = True
                self._follow = False
                QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
                if is_crumb:
                    obj.setDown(False)  # a released, un-down button does not emit clicked
            bar.setValue(int(self._press_scroll - dx))
            return True  # keep the crumb from re-pressing itself under the pointer
        # release
        if event.button() != Qt.MouseButton.LeftButton or self._press_x is None:
            return False
        dragged = self._dragging
        self._end_drag()
        if dragged:
            if is_crumb:
                obj.setDown(False)
                return False  # let the button finish its release (it will not click)
            return True
        if not is_crumb:
            self.start_edit()  # plain click on the empty part of the bar
            return True
        return False

    def _on_wheel(self, event) -> bool:
        bar = self.scroll.horizontalScrollBar()
        if bar.maximum() <= 0:
            return False
        delta = event.pixelDelta()
        if not delta.isNull():
            step = delta.x() or delta.y()
        else:
            angle = event.angleDelta()
            step = (angle.x() or angle.y()) / 120 * 40
        if not step:
            return False
        self._follow = False
        bar.setValue(int(bar.value() - step))
        return True

    # ----------------------------------------------------------- crumbs
    def _on_text_changed(self, text: str):
        if not self.is_editing():
            self._rebuild(text)

    @property
    def _pathmod(self):
        return posixpath if self.posix else os.path

    @property
    def _sep(self) -> str:
        return "/" if self.posix else os.sep

    @property
    def _is_windows(self) -> bool:
        return not self.posix and getattr(self._pathmod, "__name__", "") == "ntpath"

    def _paths_equal(self, a: str, b: str) -> bool:
        return a.casefold() == b.casefold() if self._is_windows else a == b

    def _norm(self, path: str) -> str:
        return self._pathmod.normpath(path)

    def _is_ancestor_or_same(self, path: str, other: str) -> bool:
        if not path or not other:
            return False
        sep = self._sep
        a, b = self._norm(path), self._norm(other)
        if self._is_windows:
            a, b = a.casefold(), b.casefold()
        return b == a or b.startswith(a.rstrip(sep) + sep)

    def _segments(self, path: str) -> List[Tuple[str, str, Optional[str]]]:
        """(label, full path, icon name) from the root (or home) down to ``path``."""
        if not path:
            return []
        norm = self._norm(path)
        sep = self._sep
        try:
            home = self.home_fn() or ""
        except Exception:  # noqa: BLE001 - the bar must never take the window down
            home = ""
        if not isinstance(home, str) or not home:
            home = ""
        else:
            home = self._norm(home)
            home_drive, _ = self._pathmod.splitdrive(home)
            if home in (sep, home_drive, f"{home_drive}{sep}"):
                home = ""
        segs: List[Tuple[str, str, Optional[str]]] = []
        if home and self._is_ancestor_or_same(home, norm):
            segs.append(("Home", home, "home"))
            base, rest = home.rstrip(sep), norm[len(home):]
        else:
            drive, tail = self._pathmod.splitdrive(norm)
            if drive:
                segs.append((drive, f"{drive}{sep}", "server" if self.posix else "laptop"))
                base, rest = drive, tail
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
        # Restoring cursor before deleting dragged _CrumbButton avoids a stuck ClosedHandCursor
        self._end_drag()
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
        norm_path = self._norm(path) if path else ""
        cur_index = next((i for i, s in enumerate(segs) if self._paths_equal(s[1], norm_path)), len(segs) - 1)
        for i, (label, full, icon_name) in enumerate(segs):
            if i:
                sep = QLabel("/")
                sep.setObjectName("crumbSep")
                self.crumb_layout.addWidget(sep)
            btn = _CrumbButton(label, full, self.accepts_drop, self.drop_action)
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
            btn.installEventFilter(self)  # drag-to-scroll also works when starting on a crumb
            self.crumb_layout.addWidget(btn)
        self.crumb_layout.addStretch(1)
        self._scroll_target = cur_index
        self._follow = True
        QTimer.singleShot(0, self._scroll_to_end)

    def _on_range_changed(self, _lo: int, _hi: int):
        if self._follow:
            self._scroll_to_end()

    def _scroll_to_end(self):
        if not self._follow:
            return
        # Lay the crumbs out now so positions and the scroll range are current
        self.crumb_layout.activate()
        bar = self.scroll.horizontalScrollBar()
        bar.setValue(bar.maximum())  # long paths: keep the deepest folders visible
        # ...but never hide the folder we are in behind the left edge
        btns = [b for b in self.inner.findChildren(_CrumbButton) if b.parent() is self.inner]
        idx = self._scroll_target
        if 0 <= idx < len(btns):
            btn = btns[idx]
            left = btn.x() - 8
            if left < bar.value():
                bar.setValue(max(0, left))

    def _on_theme_changed(self, pal):
        for btn in self.inner.findChildren(_CrumbButton):
            name = btn.property("crumbIcon")
            if name:
                btn.setIcon(icons.icon(name, pal["text_muted"]))
