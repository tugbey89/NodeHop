"""
In-window notifications ("toasts"): small cards stacked in the bottom-right corner of the
main window, with a title, a message, an optional action button and a close button.
They hide themselves after a timeout unless they are sticky (timeout 0).
"""
from typing import Callable, List, Optional

from PyQt6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QToolButton,
    QVBoxLayout, QWidget
)
from PyQt6.QtGui import QColor

from filecan.ui import icons, theme

MARGIN = 16
SPACING = 8
WIDTH = 380
MAX_VISIBLE = 4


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
        color = {"success": pal["success"], "warning": pal["warning"], "error": pal["danger"]}.get(level, pal["accent"])
        icon_name = {"success": "check", "warning": "alert", "error": "alert"}.get(level, "info")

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
            btn.clicked.connect(lambda: (action(), self.dismiss()))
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
    def __init__(self, host: QWidget):
        super().__init__(host)
        self.host = host
        self.toasts: List[Toast] = []
        host.installEventFilter(self)

    def show(self, title: str, message: str, level: str = "info", action_text: str = "",
             action: Optional[Callable[[], None]] = None, timeout_ms: int = 9000) -> Toast:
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
        if obj is self.host and event.type() == QEvent.Type.Resize and self.toasts:
            self._layout()
        return False
