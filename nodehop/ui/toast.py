"""
In-window notifications ("toasts"): small cards stacked in the bottom-right corner of the
main window, with a title, a message, an optional action button and a close button.
They hide themselves after a timeout unless they are sticky (timeout 0).

Every toast is also kept in a notification history (saved across restarts), shown by
``NotificationHistoryPopup`` from the bell button in the header.
"""
import json
import time
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QScrollArea, QToolButton,
    QVBoxLayout, QWidget
)
from PyQt6.QtGui import QColor

from nodehop.config import CONFIG_DIR, _atomic_write_json
from nodehop.ui import icons, theme

MARGIN = 16
SPACING = 8
WIDTH = 380
MAX_VISIBLE = 4
HISTORY_FILE = CONFIG_DIR / "notification_history.json"
MAX_HISTORY = 300


def _level_style(level: str):
    pal = theme.current()
    color = {"success": pal["success"], "warning": pal["warning"], "error": pal["danger"]}.get(level, pal["accent"])
    icon_name = {"success": "check", "warning": "alert", "error": "alert"}.get(level, "info")
    return color, icon_name


class Toast(QFrame):
    def __init__(self, manager: "ToastManager", title: str, message: str, level: str,
                 action_text: str, action: Optional[Callable[[], None]], timeout_ms: int):
        super().__init__(manager.host)
        self.manager = manager
        self.setObjectName("toast")
        self.setProperty("level", level)
        self.setFixedWidth(WIDTH)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 70))
        self.setGraphicsEffect(shadow)

        pal = theme.current()
        color, icon_name = _level_style(level)

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 10, 8, 10)
        root.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(icons.pixmap(icon_name, color, 18))
        ic.setAlignment(Qt.AlignmentFlag.AlignTop)
        root.addWidget(ic)

        col = QVBoxLayout()
        col.setSpacing(4)
        t = QLabel(title)
        t.setObjectName("toastTitle")
        t.setWordWrap(True)
        col.addWidget(t)
        m = QLabel(message)
        m.setObjectName("toastBody")
        m.setWordWrap(True)
        m.setTextFormat(Qt.TextFormat.PlainText)
        m.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(m)
        if action is not None:
            row = QHBoxLayout()
            row.addStretch()
            btn = QPushButton(action_text or "Show")
            btn.setObjectName("toastAction")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda: (self.dismiss(), action()))
            row.addWidget(btn)
            col.addLayout(row)
        root.addLayout(col, 1)

        close = QToolButton()
        close.setObjectName("iconBtn")
        close.setIcon(icons.icon("x", pal["text_muted"]))
        close.setIconSize(QSize(14, 14))
        close.setAutoRaise(True)
        close.setToolTip("Dismiss")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.dismiss)
        root.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self._timeout = timeout_ms
        if timeout_ms > 0:
            self._timer.start(timeout_ms)

    # Hovering keeps the toast open, so it does not vanish while being read
    def enterEvent(self, event):
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._timeout > 0:
            self._timer.start(max(3000, self._timeout // 2))
        super().leaveEvent(event)

    def dismiss(self):
        self.manager._remove(self)


class ToastManager(QObject):
    history_changed = pyqtSignal()

    def __init__(self, host: QWidget, history_file=HISTORY_FILE):
        super().__init__(host)
        self.host = host
        self.toasts: List[Toast] = []
        self.history_file = history_file
        # Oldest first: {"time", "title", "message", "level", "read"}
        self.history: List[Dict[str, Any]] = self._load_history()
        # Action buttons only work during this run (callables are not saved): id(entry) -> (text, action)
        self._actions: Dict[int, tuple] = {}
        host.installEventFilter(self)

    # ------------------------------------------------------------------ history
    def _load_history(self) -> List[Dict[str, Any]]:
        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        out = []
        for e in data[-MAX_HISTORY:]:
            if isinstance(e, dict) and e.get("title"):
                try:
                    ts = float(e.get("time") or 0)
                except (TypeError, ValueError):
                    ts = 0.0
                out.append({"time": ts, "title": str(e["title"]),
                            "message": str(e.get("message") or ""), "level": str(e.get("level") or "info"),
                            "read": bool(e.get("read", True))})
        return out

    def _save_history(self):
        try:
            _atomic_write_json(self.history_file, self.history[-MAX_HISTORY:])
        except Exception:
            pass

    def _record(self, title: str, message: str, level: str, action_text: str,
                action: Optional[Callable[[], None]]):
        entry = {"time": time.time(), "title": title, "message": message, "level": level, "read": False}
        self.history.append(entry)
        if action is not None:
            self._actions[id(entry)] = (action_text or "Show", action)
        while len(self.history) > MAX_HISTORY:
            self._actions.pop(id(self.history.pop(0)), None)
        self._save_history()
        self.history_changed.emit()

    def action_for(self, entry: Dict[str, Any]):
        return self._actions.get(id(entry))

    @property
    def unread_count(self) -> int:
        return sum(1 for e in self.history if not e.get("read"))

    def mark_all_read(self):
        if any(not e.get("read") for e in self.history):
            for e in self.history:
                e["read"] = True
            self._save_history()
            self.history_changed.emit()

    def clear_history(self):
        self.history.clear()
        self._actions.clear()
        self._save_history()
        self.history_changed.emit()

    # ------------------------------------------------------------------ toasts
    def show(self, title: str, message: str, level: str = "info", action_text: str = "",
             action: Optional[Callable[[], None]] = None, timeout_ms: int = 9000,
             record: bool = True) -> Toast:
        if record:
            self._record(title, message, level, action_text, action)
        toast = Toast(self, title, message, level, action_text, action, timeout_ms)
        self.toasts.append(toast)
        while len(self.toasts) > MAX_VISIBLE:
            self._remove(self.toasts[0], relayout=False)
        toast.adjustSize()
        toast.show()
        toast.raise_()
        self._layout()
        return toast

    def _remove(self, toast: Toast, relayout: bool = True):
        if toast in self.toasts:
            self.toasts.remove(toast)
            toast.hide()
            toast.deleteLater()
        if relayout:
            self._layout()

    def _layout(self):
        """Newest at the bottom, older ones stacked above it."""
        x = self.host.width() - WIDTH - MARGIN
        y = self.host.height() - MARGIN
        sb = getattr(self.host, "statusBar", None)
        if callable(sb) and sb() is not None and sb().isVisible():
            y -= sb().height()
        for toast in reversed(self.toasts):
            h = toast.sizeHint().height()
            y -= h
            toast.setGeometry(max(MARGIN, x), max(MARGIN, y), WIDTH, h)
            toast.raise_()
            y -= SPACING

    def eventFilter(self, obj, event):
        if obj is getattr(self, "host", None) and event.type() == QEvent.Type.Resize and self.toasts:
            self._layout()
        return False


def _when(ts: float) -> str:
    if not ts:
        return ""
    delta = time.time() - ts
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)} min ago"
    lt, now = time.localtime(ts), time.localtime()
    if lt.tm_yday == now.tm_yday and lt.tm_year == now.tm_year:
        return time.strftime("%H:%M", lt)
    if delta < 6 * 86400:
        return time.strftime("%a %H:%M", lt)
    return time.strftime("%d %b %Y %H:%M", lt)


class NotificationHistoryPopup(QFrame):
    """Drop-down list of past notifications (newest first), opened from the header's bell."""

    def __init__(self, manager: ToastManager, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Popup)
        self.manager = manager
        self.setObjectName("notifPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFixedWidth(WIDTH + 40)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(14, 10, 10, 8)
        title = QLabel("Notifications")
        title.setObjectName("notifHeader")
        head.addWidget(title)
        head.addStretch()
        self.btn_clear = QPushButton("Clear all")
        self.btn_clear.setObjectName("notifClear")
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self._clear)
        head.addWidget(self.btn_clear)
        root.addLayout(head)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("notifScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)
        self._fill()

    def _fill(self):
        body = QWidget()
        body.setObjectName("notifBody")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(8, 0, 8, 8)
        lay.setSpacing(6)
        entries = list(reversed(self.manager.history))
        self.btn_clear.setEnabled(bool(entries))
        if not entries:
            empty = QLabel("No notifications yet")
            empty.setObjectName("notifEmpty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(90)
            lay.addWidget(empty)
        for e in entries:
            lay.addWidget(self._row(e))
        lay.addStretch()
        self.scroll.setWidget(body)
        body.adjustSize()
        self.setFixedHeight(min(520, max(140, body.sizeHint().height() + 48)))

    def _row(self, e: Dict[str, Any]) -> QFrame:
        pal = theme.current()
        color, icon_name = _level_style(e.get("level", "info"))
        row = QFrame()
        row.setObjectName("notifRow")
        row.setProperty("unread", not e.get("read"))
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 8, 10, 8)
        h.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(icons.pixmap(icon_name, color, 16))
        ic.setAlignment(Qt.AlignmentFlag.AlignTop)
        h.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        t = QLabel(e["title"])
        t.setObjectName("toastTitle")
        t.setWordWrap(True)
        top.addWidget(t, 1)
        when = QLabel(_when(e.get("time", 0)))
        when.setObjectName("notifTime")
        when.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.get("time", 0))))
        top.addWidget(when, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(top)
        if e.get("message"):
            m = QLabel(e["message"])
            m.setObjectName("toastBody")
            m.setWordWrap(True)
            m.setTextFormat(Qt.TextFormat.PlainText)
            m.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            col.addWidget(m)
        act = self.manager.action_for(e)
        if act is not None:
            text, fn = act
            r = QHBoxLayout()
            r.addStretch()
            b = QPushButton(text)
            b.setObjectName("toastAction")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, fn=fn: (self.close(), fn()))
            r.addWidget(b)
            col.addLayout(r)
        h.addLayout(col, 1)
        return row

    def _clear(self):
        self.manager.clear_history()
        self._fill()

    def popup_below(self, anchor: QWidget):
        """Opens right-aligned under the anchor button, kept on screen."""
        self.adjustSize()
        pos = anchor.mapToGlobal(QPoint(anchor.width() - self.width(), anchor.height() + 4))
        screen = anchor.screen().availableGeometry() if anchor.screen() else None
        if screen is not None:
            pos.setX(max(screen.left() + 8, min(pos.x(), screen.right() - self.width() - 8)))
            pos.setY(max(screen.top() + 8, min(pos.y(), screen.bottom() - self.height() - 8)))
        self.move(pos)
        self.show()
