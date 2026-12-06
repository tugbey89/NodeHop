"""A header row of buttons whose texts shrink to fit: full -> short -> icon only."""
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget


class ShrinkingBar(QObject):
    """
    Keeps a header row (``bar``, a layout of ``owner``) from overlapping when ``owner`` gets
    narrow: the buttons registered with set_label() switch to their short texts, then to
    icons only, and back again as it widens. The status label (optional) keeps its room
    while the buttons have full / short texts; when even that does not fit it is hidden,
    never shown cut off. Refits by itself on resize; call fit() when other widgets in the
    row change size (e.g. are shown / hidden).
    """

    def __init__(self, owner: QWidget, bar: QHBoxLayout, status: QLabel = None):
        super().__init__(owner)
        self.owner = owner
        self.bar = bar
        self.status = status
        self.level = 0
        self._labels = {}  # widget -> (full, short, icon-only) text
        self._same_width = []  # buttons kept as wide as the widest of them
        self._fitting = False
        if status is not None:
            # never pushes the buttons together: it gets what is left
            status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            status.setMinimumWidth(0)
        # the texts shrink to fit, so they must not hold the window wide
        owner.setMinimumWidth(200)
        owner.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.owner and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.fit()
        return False

    def set_label(self, widget, full: str, short: str, tiny: str):
        """Give a button (or check box) its full / short / icon-only texts."""
        self._labels[widget] = (full, short, tiny)
        widget.setText(self._labels[widget][self.level])
        self.fit()

    def same_width(self, *widgets):
        """Keep these buttons equally sized (the widest one's width and the tallest one's
        height, with whatever texts the row has room for)."""
        self._same_width = list(widgets)
        self.fit()

    def _equalize(self):
        group = [w for w in self._same_width if w.isVisibleTo(self.owner)]
        for w in group:
            w.setMinimumSize(0, 0)  # measure each with its own text
        widest = max((w.sizeHint().width() for w in group), default=0)
        tallest = max((w.sizeHint().height() for w in group), default=0)
        for w in group:
            w.setMinimumSize(widest, tallest)

    def set_status(self, text: str, tooltip: str = None):
        if self.status is None:
            return
        self.status.setText(text)
        self.status.setToolTip(tooltip if tooltip is not None else text)
        self.fit()

    def _width(self) -> int:
        """Width the row's widgets want with their current texts (the status label takes
        whatever is left)."""
        total, n = 0, 0
        for i in range(self.bar.count()):
            item = self.bar.itemAt(i)
            w = item.widget()
            if w is not None:
                if w is self.status or not w.isVisibleTo(self.owner):
                    continue
                total += max(w.sizeHint().width(), w.minimumWidth())
                n += 1
            elif item.spacerItem() is not None:
                total += item.spacerItem().sizeHint().width()
        lay = self.owner.layout()
        m = lay.contentsMargins() if lay is not None else None
        margins = m.left() + m.right() if m is not None else 0
        return total + self.bar.spacing() * max(n - 1, 0) + margins

    def fit(self):
        if self._fitting or not self._labels:
            return
        self._fitting = True
        try:
            avail = self.owner.width()
            status_w = 0
            if self.status is not None:
                status_w = self.status.sizeHint().width() + self.bar.spacing()

            def use(level):
                for w, texts in self._labels.items():
                    w.setText(texts[level])
                self.level = level
                self._equalize()
                return self._width()

            show_status = False
            w1 = None
            for level in (0, 1):
                w = use(level)
                if level == 1:
                    w1 = w
                if w + status_w <= avail:
                    show_status = True
                    break
            else:
                if w1 is None or w1 > avail:
                    use(2)
            if self.status is not None:
                self.status.setVisible(show_status)
        finally:
            self._fitting = False
