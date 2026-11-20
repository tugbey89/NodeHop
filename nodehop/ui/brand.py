"""
The NodeHop logo, recolored to the active accent color.

The icon (assets/brand/icon-small.svg; icon.svg adds "NodeHop" below) is a stack of
files with a ">_" prompt on a dark tile, drawn in red: #9f1239 back file, #e11d48 middle file and prompt, #fda4af
folded corner. Here those colors are swapped for the current accent so the header
logo, the window/taskbar icon and the installed launcher (app grid, dock) follow
View > Accent color, and so change every day with "Different every day". The dark
tile and the white front file stay the same in every color.
"""
import hashlib
import os
import tempfile
from pathlib import Path
from typing import Dict, Optional

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from nodehop.ui import theme

BRAND_DIR = Path(__file__).resolve().parents[2] / "assets" / "brand"
_SOURCES = {"small": "icon-small.svg", "full": "icon.svg"}  # full = with "NodeHop" under the files
_BASE_DARK, _BASE_MAIN, _BASE_LIGHT = "#9f1239", "#e11d48", "#fda4af"
_svg_cache: Dict[str, str] = {}


def _mix(color: str, other: str, t: float) -> str:
    a, b = QColor(color), QColor(other)
    return QColor(round(a.red() + (b.red() - a.red()) * t),
                  round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t)).name()


def logo_colors(palette: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Three shades of the accent: main = the light-theme accent (600), light = the
    dark-theme hover shade (300), dark = between the 600 and 900 shades (~800)."""
    pal = palette or theme.current()
    _label, light, dark = theme.ACCENTS.get(pal.get("accent_name", theme.DEFAULT_ACCENT),
                                             theme.ACCENTS[theme.DEFAULT_ACCENT])
    main = light["accent"]
    return {"main": main, "light": dark["accent_hover"], "dark": _mix(main, light["selection_text"], 0.65)}


def logo_svg(kind: str = "small", palette: Optional[Dict[str, str]] = None) -> bytes:
    name = _SOURCES[kind]
    if name not in _svg_cache:
        _svg_cache[name] = (BRAND_DIR / name).read_text(encoding="utf-8")
    c = logo_colors(palette)
    svg = (_svg_cache[name]
           .replace(_BASE_DARK, "@DARK@").replace(_BASE_MAIN, "@MAIN@").replace(_BASE_LIGHT, "@LIGHT@")
           .replace("@DARK@", c["dark"]).replace("@MAIN@", c["main"]).replace("@LIGHT@", c["light"]))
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


# ---------------------------------------------------------------- launcher / dock icon
_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
_LAUNCHER_ICON_DIR = _DATA_HOME / "icons" / "nodehop"


def update_launcher_icon(palette: Optional[Dict[str, str]] = None) -> bool:
    """Recolour the icon of the installed launcher (install_desktop.sh) to the accent, so the
    app grid and a NodeHop pinned to the dock change colour too (the dock shows the
    launcher's icon, not the window's).

    The launcher points straight at an SVG file, one per accent. With an icon *name*, GNOME
    Shell looked the new name up before its icon theme had noticed the new files and showed
    the generic gear for a few seconds; a file path is loaded at once. The shell caches the
    image per path, so the name carries a hash of the SVG: a new accent or a redesigned icon
    gets a new path and is shown at once. Returns False when no launcher is installed or it
    could not be updated."""
    desktop = _DATA_HOME / "applications" / "nodehop.desktop"
    if not desktop.is_file():
        return False
    pal = palette or theme.current()
    accent = pal.get("accent_name", theme.DEFAULT_ACCENT)
    svg = logo_svg("full", pal)
    icon_path = _LAUNCHER_ICON_DIR / f"nodehop-{accent}-{hashlib.sha1(svg).hexdigest()[:8]}.svg"
    try:
        text = desktop.read_text(encoding="utf-8")
        _LAUNCHER_ICON_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp_icon = tempfile.mkstemp(prefix=".nodehop-", suffix=".svg.tmp", dir=str(_LAUNCHER_ICON_DIR))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(svg)
            os.replace(tmp_icon, icon_path)  # the file is complete before the launcher names it
            tmp_icon = None
        finally:
            if tmp_icon:
                try:
                    os.remove(tmp_icon)
                except OSError:
                    pass

        lines = text.splitlines()
        previous = next((l[5:].strip() for l in lines if l.startswith("Icon=")), "")
        new_lines = [f"Icon={icon_path}" if l.startswith("Icon=") else l for l in lines]
        if new_lines != lines:
            fd2, tmp_desk = tempfile.mkstemp(prefix=".nodehop-", suffix=".desktop.tmp", dir=str(desktop.parent))
            try:
                with os.fdopen(fd2, "w", encoding="utf-8") as f:
                    f.write("\n".join(new_lines) + "\n")
                os.replace(tmp_desk, desktop)
                tmp_desk = None
            finally:
                if tmp_desk:
                    try:
                        os.remove(tmp_desk)
                    except OSError:
                        pass
        # Keep the icon the dock may still be showing (the previous one); drop older ones
        for old in _LAUNCHER_ICON_DIR.glob("nodehop-*.svg"):
            if old != icon_path and str(old) != previous:
                old.unlink(missing_ok=True)
    except OSError:
        return False
    return True
