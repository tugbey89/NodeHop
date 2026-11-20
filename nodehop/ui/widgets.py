from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIntValidator
from PyQt6.QtWidgets import QLineEdit


class PortEdit(QLineEdit):
    """Compact port field with a QSpinBox-like API (value / setValue / setRange)."""

    def __init__(self, value: int = 22, width: int = 64):
        super().__init__(str(value))
        self._min, self._max = 1, 65535
        self.setValidator(QIntValidator(self._min, self._max, self))
        self.setPlaceholderText("22")
        if width:
            self.setFixedWidth(width)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setToolTip("SSH port")

    def setRange(self, lo: int, hi: int):
        self._min, self._max = lo, hi
        self.setValidator(QIntValidator(lo, hi, self))

    def setValue(self, v):
        try:
            iv = int(v)
            iv = max(self._min, min(self._max, iv))
            self.setText(str(iv))
        except (TypeError, ValueError):
            self.setText("22")

    def value(self) -> int:
        try:
            v = int(self.text())
            return v if self._min <= v <= self._max else 22
        except ValueError:
            return 22
