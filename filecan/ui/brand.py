"""
The NodeHop logo, recolored to the active accent color.

The brand SVGs in assets/brand are drawn in red (#e11d48 tile and arrow, with
#fda4af / #fecdd3 for the ghost trail). Here those colors are swapped for the
current accent so the header logo and the window/taskbar icon follow
View > Accent color.
"""
from pathlib import Path
from typing import Dict, Optional

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from filecan.ui import theme

BRAND_DIR = Path(__file__).resolve().parents[2] / "assets" / "brand"
_SOURCES = {"small": "icon-small.svg", "full": "icon.svg"}  # full = with "NodeHop" inside
_BASE_TILE, _BASE_TRAIL, _BASE_TRAIL_LIGHT = "#e11d48", "#fda4af", "#fecdd3"
_svg_cache: Dict[str, str] = {}


def _mix(color: str, other: str, t: float) -> str:
    a, b = QColor(color), QColor(other)
    return QColor(round(a.red() + (b.red() - a.red()) * t),
                  round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t)).name()


def logo_colors(palette: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Tile color = the accent's light-theme shade, which stays strong enough to carry
    the white file in both themes (the dark-theme accent is too pale for that)."""
    pal = palette or theme.current()
    _label, light, _dark = theme.ACCENTS.get(pal.get("accent_name", theme.DEFAULT_ACCENT),
                                              theme.ACCENTS[theme.DEFAULT_ACCENT])
    tile = light["accent"]
    return {"tile": tile, "trail": _mix(tile, "#ffffff", 0.55), "trail_light": _mix(tile, "#ffffff", 0.75)}


def logo_svg(kind: str = "small", palette: Optional[Dict[str, str]] = None) -> bytes:
    name = _SOURCES[kind]
    if name not in _svg_cache:
        _svg_cache[name] = (BRAND_DIR / name).read_text(encoding="utf-8")
    c = logo_colors(palette)
    svg = (_svg_cache[name]
           .replace(_BASE_TILE, "@TILE@").replace(_BASE_TRAIL, "@TRAIL@").replace(_BASE_TRAIL_LIGHT, "@LIGHT@")
           .replace("@TILE@", c["tile"]).replace("@TRAIL@", c["trail"]).replace("@LIGHT@", c["trail_light"]))
    return svg.encode("utf-8")


def logo_pixmap(size: int, kind: str = "small", palette: Optional[Dict[str, str]] = None,
                device_pixel_ratio: float = 1.0) -> QPixmap:
    px = max(1, round(size * device_pixel_ratio))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(logo_svg(kind, palette))).render(p, QRectF(0, 0, px, px))
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(device_pixel_ratio)
    return pm


def app_icon(palette: Optional[Dict[str, str]] = None) -> QIcon:
    """Window / taskbar icon: text-free up to 32 px, with "NodeHop" from 48 px."""
    icon = QIcon()
    for size in (16, 22, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(size, "small" if size <= 32 else "full", palette))
    return icon


def wordmark_html(palette: Optional[Dict[str, str]] = None) -> str:
    pal = palette or theme.current()
    return (f"<span style='color:{pal['text']}'>Node</span>"
            f"<span style='color:{pal['accent']}'>Hop</span>")
