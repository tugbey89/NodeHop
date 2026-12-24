"""
Line charts of the values found in output files (see output_values.py), drawn with Qt only.

One panel per family (the same quantity in the same unit), one below the other; two columns when
there are many. The pointer shows the values of the nearest step.
"""
import math
from bisect import bisect_left
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QMarginsF, QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QSizePolicy, QWidget

from nodehop.output_values import AXIS_LABELS, number
from nodehop.ui import theme

# Line colors in fixed order, checked for color blindness on the light and dark surface. The
# accent color is not used: it changes every day, and a line must keep its color.
LINES = {
    "light": ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"),
    "dark": ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"),
}
PANEL_MIN_HEIGHT = 150
FEW_POINTS = 40  # up to this many points each one gets a dot


def nice_ticks(lo: float, hi: float, count: int, whole: bool = False) -> Tuple[List[float], float]:
    """Round numbers between lo and hi, about ``count`` of them, and their distance."""
    raw = (hi - lo) / max(1, count)
    if not raw > 0:
        return [lo], 1.0
    power = 10.0 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw * 0.999)
    if whole:
        step = float(max(1, math.ceil(step)))
    first = math.ceil(lo / step - 1e-9)
    out = []
    while (first + len(out)) * step <= hi + step * 1e-9 and len(out) < 100:
        out.append((first + len(out)) * step)
    return out, step


def tick_text(v: float, step: float, biggest: float) -> str:
    if abs(v) < step * 1e-9:
        return "0"
    if biggest >= 1e7 or biggest < 1e-3:
        return f"{v:.{max(0, min(12, math.floor(math.log10(biggest)) - math.floor(math.log10(step) + 1e-9)))}e}"
    decimals = max(0, -math.floor(math.log10(step) + 1e-9))
    if abs(step * 10 ** decimals - round(step * 10 ** decimals)) > 1e-6:
        decimals += 1  # 2.5, 0.25
    return f"{v:,.{decimals}f}"


def log_ticks(lo: float, hi: float) -> List[float]:
    """1, 10, 100 …; also 2 and 5 of each decade when there are few."""
    a, b = math.floor(math.log10(lo)), math.ceil(math.log10(hi))
    if b - a <= 2:
        ticks = [m * 10.0 ** e for e in range(a, b + 1) for m in (1, 2, 5)]
    else:
        every = max(1, math.ceil((b - a) / 6))
        ticks = [10.0 ** e for e in range(a, b + 1, every)]
    return [t for t in ticks if lo * 0.999 <= t <= hi * 1.001]


class _Panel:
    """Series that share a panel, and the scales of it."""

    def __init__(self, series: List[dict]):
        self.series = series
        self.axis = series[0]["axis"]
        self.log = all(s["log"] for s in series)
        self.plot = QRectF()
        self.last = True  # nothing of the same x axis below: the axis title goes here
        self.sorted = all(b >= a for s in series for a, b in zip(s["x"], s["x"][1:]))
        xs = [v for s in series for v in (min(s["x"]), max(s["x"]))]
        self.x0, self.x1 = min(xs), max(xs)
        if self.x0 == self.x1:
            self.x0, self.x1 = self.x0 - 0.5, self.x1 + 0.5
        ys = [v for s in series for v in s["y"] if math.isfinite(v) and (v > 0 or not self.log)]
        ys += [v for s in series for v, _t in s["marks"] if v > 0 or not self.log]
        lo, hi = (min(ys), max(ys)) if ys else (0.0, 1.0)
        if self.log:
            lo, hi = (lo / 1.3, hi * 1.3) if ys else (1.0, 10.0)
        else:
            pad = (hi - lo) * 0.06 or abs(hi) * 0.01 or 1.0
            lo, hi = lo - pad, hi + pad
        self.y0, self.y1 = lo, hi

    def px(self, x: float) -> float:
        return self.plot.left() + (x - self.x0) / (self.x1 - self.x0) * self.plot.width()

    def py(self, y: float) -> float:
        if self.log:
            t = math.log(y / self.y0) / math.log(self.y1 / self.y0) if y > 0 else 0.0
        else:
            t = (y - self.y0) / (self.y1 - self.y0)
        return self.plot.bottom() - t * self.plot.height()

    def lines(self, s: dict) -> List[QPolygonF]:
        """The series as pixels, broken where values are missing. Of many points in one pixel
        column only the first, lowest, highest and last are kept: it looks the same."""
        out: List[QPolygonF] = []
        cur: List[QPointF] = []
        col, box = None, []

        def flush():
            if box:
                pick = {0, len(box) - 1, min(range(len(box)), key=box.__getitem__), max(range(len(box)), key=box.__getitem__)}
                cur.extend(QPointF(at, box[i]) for i in sorted(pick))
        at = 0.0
        for x, y in zip(s["x"], s["y"]):
            if not math.isfinite(y) or (self.log and y <= 0):
                flush()
                if cur:
                    out.append(QPolygonF(cur))
                cur, col, box = [], None, []
                continue
            px = self.px(x)
            if col is not None and int(px * 2) == col:
                box.append(self.py(y))
                continue
            flush()
            col, box, at = int(px * 2), [self.py(y)], px
        flush()
        if cur:
            out.append(QPolygonF(cur))
        return out

    def nearest(self, px: float) -> Optional[float]:
        """The x of the data nearest to a pixel."""
        want = self.x0 + (px - self.plot.left()) / max(1.0, self.plot.width()) * (self.x1 - self.x0)
        best = None
        for s in self.series:
            xs = s["x"]
            if self.sorted:
                i = bisect_left(xs, want)
                near = xs[max(0, i - 1):i + 1]
            else:
                near = xs
            for x in near:
                if best is None or abs(x - want) < abs(best - want):
                    best = x
        return best


def value_at(s: dict, x: float) -> Optional[float]:
    try:
        y = s["y"][s["x"].index(x)]
    except ValueError:
        return None
    return y if y == y else None


class ValueChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.panels: List[_Panel] = []
        self.message = ""  # shown while there is nothing to draw
        self._hover: Optional[QPointF] = None
        self._picture: Optional[QPixmap] = None  # everything but the pointer's part
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 200)
        theme.manager.changed.connect(self._on_theme_changed)

    # ----------------------------------------------------------- content
    def set_series(self, series: List[dict], message: str = ""):
        """``series`` as in output_values, each with a "color": its fixed place in the color order."""
        groups: Dict[Tuple[str, str], List[dict]] = {}
        order = {"step": 0, "time": 0, "scf": 1}
        for s in sorted(series, key=lambda s: order[s["axis"]]):
            groups.setdefault((s["axis"], s["family"]), []).append(s)
        self.panels = [_Panel(g) for g in groups.values()]
        self.message = message
        rows = -(-len(self.panels) // self._columns())
        self.setMinimumHeight(max(200, rows * PANEL_MIN_HEIGHT))
        self._picture = None
        self.update()

    @property
    def series(self) -> List[dict]:
        return [s for p in self.panels for s in p.series]

    def _columns(self) -> int:
        return 2 if len(self.panels) > 4 else 1

    def _on_theme_changed(self, _pal):
        self._picture = None
        self.update()

    # ----------------------------------------------------------- drawing
    def _font(self, bold: bool = False) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return f

    @staticmethod
    def _color(s: dict, pal: Dict[str, str]) -> QColor:
        colors = LINES["dark" if pal["name"] == "dark" else "light"]
        return QColor(colors[s.get("color", 0) % len(colors)])

    def render_chart(self, p: QPainter, area: QRectF, pal: Dict[str, str]):
        """Draws all panels into ``area`` (the widget itself, or a saved picture)."""
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(area, QColor(pal["surface"]))
        if not self.panels:
            p.setFont(self._font())
            p.setPen(QColor(pal["text_muted"]))
            p.drawText(area.marginsRemoved(QMarginsF(24, 24, 24, 24)),
                       int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self.message)
            return
        cols = self._columns()
        rows = -(-len(self.panels) // cols)
        w, h = area.width() / cols, area.height() / rows
        fm = QFontMetricsF(self._font())
        ticks = {}
        left = [0.0] * cols  # one left edge per column: equal steps stand above each other
        for i, panel in enumerate(self.panels):
            ticks[i] = self._y_ticks(panel, h)
            left[i % cols] = max([left[i % cols]] + [fm.horizontalAdvance(t) for _v, t in ticks[i]])
        for i, panel in enumerate(self.panels):
            below = self.panels[i + cols] if i + cols < len(self.panels) else None
            panel.last = below is None or below.axis != panel.axis
            cell = QRectF(area.left() + (i % cols) * w, area.top() + (i // cols) * h, w, h)
            self._draw_panel(p, panel, cell, left[i % cols], ticks[i], pal)

    @staticmethod
    def _y_ticks(panel: _Panel, height: float) -> List[Tuple[float, str]]:
        if panel.log:
            return [(v, f"{v:g}") for v in log_ticks(panel.y0, panel.y1)]
        vals, step = nice_ticks(panel.y0, panel.y1, max(2, int(height / 45)))
        biggest = max(abs(panel.y0), abs(panel.y1))
        return [(v, tick_text(v, step, biggest)) for v in vals]

    def _draw_panel(self, p: QPainter, panel: _Panel, cell: QRectF, left: float,
                    y_ticks: List[Tuple[float, str]], pal: Dict[str, str]):
        font, bold = self._font(), self._font(True)
        fm = QFontMetricsF(font)
        ink, muted = QColor(pal["text"]), QColor(pal["text_muted"])
        x = cell.left() + 12
        right = cell.right() - 16
        y = cell.top() + 10
        # title of a single value, else a legend (wrapped when it is long)
        first = panel.series[0]
        unit = f" ({first['unit']})" if first["unit"] else ""
        line_h = fm.height() + 3
        if len(panel.series) == 1:
            p.setFont(bold)
            p.setPen(ink)
            p.drawText(QPointF(x, y + fm.ascent()),
                       QFontMetricsF(bold).elidedText(first["label"] + unit, Qt.TextElideMode.ElideRight, right - x))
        else:
            p.setFont(font)
            lx = x
            for s in panel.series:
                text = s["label"]
                need = 22 + fm.horizontalAdvance(text)
                if lx > x and lx + need > right:
                    lx, y = x, y + line_h
                p.setPen(QPen(self._color(s, pal), 2.5))
                p.drawLine(QPointF(lx, y + fm.height() / 2), QPointF(lx + 16, y + fm.height() / 2))
                p.setPen(ink)
                p.drawText(QPointF(lx + 22, y + fm.ascent()), text)
                lx += need + 16
            p.setPen(muted)
            p.drawText(QPointF(lx, y + fm.ascent()), first["unit"])
        top = y + line_h + 5
        bottom = cell.bottom() - (fm.height() + 8) - (fm.height() + 2 if panel.last else 0)
        plot = panel.plot = QRectF(x + left + 8, top, max(10.0, right - x - left - 8), max(10.0, bottom - top))
        # grid and numbers
        p.setFont(font)
        grid = QPen(QColor(pal["border"]), 1)
        for v, text in y_ticks:
            py = round(panel.py(v)) + 0.5
            p.setPen(grid)
            p.drawLine(QPointF(plot.left(), py), QPointF(plot.right(), py))
            p.setPen(muted)
            p.drawText(QPointF(plot.left() - 8 - fm.horizontalAdvance(text), py + fm.ascent() / 2 - 1), text)
        whole = panel.axis != "time" and all(float(v).is_integer() for v in (first["x"][0], first["x"][-1]))
        if len(first["x"]) == 1:
            marks, step = [first["x"][0]], 1.0
        else:
            marks, step = nice_ticks(panel.x0, panel.x1, max(2, int(plot.width() / 90)), whole=whole)
        for v in marks:
            text = tick_text(v, step, max(abs(panel.x0), abs(panel.x1)))
            tw = fm.horizontalAdvance(text)
            px = min(max(panel.px(v), plot.left()), plot.right())
            p.setPen(QPen(QColor(pal["border_strong"]), 1))
            p.drawLine(QPointF(px, plot.bottom()), QPointF(px, plot.bottom() + 4))
            p.setPen(muted)
            p.drawText(QPointF(min(px - tw / 2, right + 10 - tw), plot.bottom() + 6 + fm.ascent()), text)
        p.setPen(QPen(QColor(pal["border_strong"]), 1))
        p.drawLine(plot.bottomLeft(), plot.bottomRight())
        if panel.last:
            text = AXIS_LABELS[panel.axis]
            p.setPen(muted)
            p.drawText(QPointF(plot.center().x() - fm.horizontalAdvance(text) / 2, cell.bottom() - fm.descent() - 3), text)
        # reference lines, then the values
        for s in panel.series:
            for v, text in s["marks"]:
                if panel.log and v <= 0:
                    continue
                py = panel.py(v)
                p.setPen(QPen(muted, 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(plot.left(), py), QPointF(plot.right(), py))
                text = f"{text} {number(v)}"
                above = py - fm.height() > plot.top()
                p.drawText(QPointF(plot.right() - fm.horizontalAdvance(text), py - 4 if above else py + fm.ascent() + 2), text)
        p.save()
        p.setClipRect(plot.adjusted(-6, -6, 6, 6))
        for s in panel.series:
            color = self._color(s, pal)
            dots = len(s["x"]) < FEW_POINTS
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(color, 2 if len(s["x"]) < 2000 else 1.3)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            for poly in panel.lines(s):
                p.setPen(pen)
                p.drawPolyline(poly)
                if dots or len(poly) == 1:  # (a lone value between missing ones is no line)
                    p.setPen(QPen(QColor(pal["surface"]), 2))
                    p.setBrush(color)
                    for q in poly:
                        p.drawEllipse(q, 4.5, 4.5)
                    p.setBrush(Qt.BrushStyle.NoBrush)
        p.restore()
        if len(first["x"]) == 1:  # a single step: the numbers themselves
            p.setPen(ink)
            for s in panel.series:
                v = s["y"][0]
                if v == v:
                    p.drawText(QPointF(panel.px(s["x"][0]) + 10, panel.py(v) + fm.ascent() / 2 - 1),
                               f"{number(v)} {s['unit']}".rstrip())

    def paintEvent(self, _event):
        pal = theme.current()
        dpr = self.devicePixelRatioF()
        size = QSize(round(self.width() * dpr), round(self.height() * dpr))
        if self._picture is None or self._picture.size() != size:
            pm = QPixmap(size)
            pm.setDevicePixelRatio(dpr)
            pm.fill(QColor(pal["surface"]))
            painter = QPainter(pm)
            self.render_chart(painter, QRectF(self.rect()), pal)
            painter.end()
            self._picture = pm
        p = QPainter(self)
        p.drawPixmap(0, 0, self._picture)
        self._draw_hover(p, pal)
        p.end()

    # ----------------------------------------------------------- pointer
    def _hovered(self) -> Optional[Tuple[_Panel, float]]:
        if self._hover is None:
            return None
        for panel in self.panels:
            if panel.plot.adjusted(-8, -8, 8, 8).contains(self._hover):
                x = panel.nearest(self._hover.x())
                return None if x is None else (panel, x)
        return None

    def hover_text(self) -> List[str]:
        """What the pointer shows: the step, then each value."""
        hit = self._hovered()
        if hit is None:
            return []
        panel, x = hit
        out = [f"{AXIS_LABELS[panel.axis]}: {x:,.6g}" if panel.axis == "time" else f"{AXIS_LABELS[panel.axis]} {x:,.0f}"]
        for s in panel.series:
            v = value_at(s, x)
            if v is not None:
                out.append(f"{v:.8g} {s['unit']}".rstrip() + f"  {s['label']}")
        return out

    def _draw_hover(self, p: QPainter, pal: Dict[str, str]):
        hit = self._hovered()
        if hit is None:
            return
        panel, x = hit
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for other in self.panels:  # the same step in every panel
            if other.axis != panel.axis or not other.x0 <= x <= other.x1:
                continue
            px = other.px(x)
            p.setPen(QPen(QColor(pal["text_faint"]), 1))
            p.drawLine(QPointF(px, other.plot.top()), QPointF(px, other.plot.bottom()))
            for s in other.series:
                v = value_at(s, x)
                if v is not None and (v > 0 or not other.log):
                    p.setPen(QPen(QColor(pal["surface"]), 2))
                    p.setBrush(self._color(s, pal))
                    p.drawEllipse(QPointF(px, other.py(v)), 5.5, 5.5)
        lines = self.hover_text()
        font = self._font()
        fm = QFontMetricsF(font)
        shown = [s for s in panel.series if value_at(s, x) is not None]
        w = max(fm.horizontalAdvance(t) for t in lines) + 20 + (18 if len(shown) > 1 else 0)
        h = len(lines) * (fm.height() + 2) + 12
        px = panel.px(x)
        bx = px + 14 if px + 14 + w < self.width() - 4 else max(4.0, px - 14 - w)
        by = min(max(panel.plot.top() + 4, self._hover.y() - h / 2), max(4.0, self.height() - h - 4))
        p.setPen(QPen(QColor(pal["border_strong"]), 1))
        p.setBrush(QColor(pal["surface_alt"]))
        p.drawRoundedRect(QRectF(bx, by, w, h), 6, 6)
        p.setFont(font)
        ty = by + 6
        for i, text in enumerate(lines):
            tx = bx + 10
            if i and len(shown) > 1:
                p.setPen(QPen(self._color(shown[i - 1], pal), 2.5))
                p.drawLine(QPointF(tx, ty + fm.height() / 2), QPointF(tx + 12, ty + fm.height() / 2))
                tx += 18
            p.setPen(QColor(pal["text"] if i else pal["text_muted"]))
            p.drawText(QPointF(tx, ty + fm.ascent()), text)
            ty += fm.height() + 2

    def mouseMoveEvent(self, event):
        self._hover = event.position()
        self.update()

    def leaveEvent(self, event):
        self._hover = None
        self.update()
        super().leaveEvent(event)

    # ----------------------------------------------------------- file
    def save_picture(self, path: str, title: str = "") -> bool:
        """The chart as it is shown, on white, as PNG (3 × the size) or SVG."""
        pal = theme.make_palette("light")
        area = QRectF(0, 0, self.width(), self.height())
        try:
            if path.lower().endswith(".svg"):
                from PyQt6.QtSvg import QSvgGenerator
                gen = QSvgGenerator()
                gen.setFileName(path)
                gen.setTitle(title)
                gen.setSize(area.size().toSize())
                gen.setViewBox(area)
                p = QPainter()
                if not p.begin(gen):
                    return False
                self.render_chart(p, area, pal)
                return p.end()
            pm = QPixmap(area.size().toSize() * 3)
            pm.setDevicePixelRatio(3)
            pm.fill(QColor(pal["surface"]))
            p = QPainter(pm)
            self.render_chart(p, area, pal)
            p.end()
            return pm.save(path)
        finally:
            self._picture = None
            self.update()
