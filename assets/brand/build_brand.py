"""
Builds the NodeHop brand assets from the sources in assets/brand/src.

Text is converted to outlines (Noto Sans Bold) so the SVGs look identical on
every machine, then PNGs are rendered for the app / launcher icon sizes:
16-32 px use the text-free icon (text is unreadable that small), 48 px and up
use the icon with "NodeHop" inside.

    .venv/bin/python assets/brand/build_brand.py
"""
import os
import re
import sys

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QImage, QPainter, QPainterPath
from PyQt6.QtSvg import QSvgRenderer

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.dirname(HERE)
FONT_FILE = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"

# Extra outline (in 1/1000 em) drawn around the glyphs to make Noto Sans Bold heavier.
EMBOLDEN = 45

SMALL_SIZES = (16, 22, 24, 32)
LARGE_SIZES = (48, 64, 128, 256, 512)

TEXT_RE = re.compile(r'<text x="([\d.]+)" y="([\d.]+)"[^>]*font-size="([\d.]+)"(?: data-embolden="(\d+)")? fill="([^"]+)">(.*?)</text>')
SPAN_RE = re.compile(r'([^<]*)<tspan fill="([^"]+)">([^<]*)</tspan>')


def _path_d(path: QPainterPath) -> str:
    out = []
    i = 0
    n = path.elementCount()
    while i < n:
        e = path.elementAt(i)
        if e.type == QPainterPath.ElementType.MoveToElement:
            out.append(f"M{e.x:.2f} {e.y:.2f}")
        elif e.type == QPainterPath.ElementType.LineToElement:
            out.append(f"L{e.x:.2f} {e.y:.2f}")
        elif e.type == QPainterPath.ElementType.CurveToElement:
            c2, end = path.elementAt(i + 1), path.elementAt(i + 2)
            out.append(f"C{e.x:.2f} {e.y:.2f} {c2.x:.2f} {c2.y:.2f} {end.x:.2f} {end.y:.2f}")
            i += 2
        i += 1
    return "".join(out) + "Z"


def outline_text(svg: str, family: str) -> str:
    """Replace each centred <text> (optionally with one trailing <tspan>) by <path>s."""

    def repl(m):
        x, y, size, fill, inner = float(m[1]), float(m[2]), float(m[3]), m[5], m[6]
        embolden = int(m[4] or EMBOLDEN)  # small icons need a heavier outline to read as bold
        sm = SPAN_RE.fullmatch(inner)
        runs = [(sm[1], fill), (sm[3], sm[2])] if sm else [(inner, fill)]
        font = QFont(family)
        font.setBold(True)
        font.setPixelSize(1000)  # lay out large for precision, then scale down
        fm = QFontMetricsF(font)
        scale = size / 1000.0
        total = fm.horizontalAdvance("".join(r[0] for r in runs)) * scale
        cx = x - total / 2
        parts = []
        for text, color in runs:
            p = QPainterPath()
            p.addText(0, 0, font, text)
            parts.append(
                f'<path transform="translate({cx:.2f},{y:.2f}) scale({scale:.5f})" fill="{color}" '
                f'stroke="{color}" stroke-width="{embolden}" stroke-linejoin="round" d="{_path_d(p)}"/>'
            )
            cx += fm.horizontalAdvance(text) * scale
        return "".join(parts)

    return TEXT_RE.sub(repl, svg)


def render_png(svg_path: str, size: int, out: str):
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(svg_path).render(p, QRectF(0, 0, size, size))
    p.end()
    img.save(out)


def main():
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # noqa: F841 (fonts need it)
    fid = QFontDatabase.addApplicationFont(FONT_FILE)
    if fid < 0:
        sys.exit(f"Could not load {FONT_FILE}")
    family = QFontDatabase.applicationFontFamilies(fid)[0]

    for name in ("icon", "icon-small", "logo-light", "logo-dark"):
        with open(os.path.join(HERE, "src", f"{name}.svg"), encoding="utf-8") as f:
            svg = outline_text(f.read(), family)
        with open(os.path.join(HERE, f"{name}.svg"), "w", encoding="utf-8") as f:
            f.write(svg)

    icons_dir = os.path.join(ASSETS, "icons")
    os.makedirs(icons_dir, exist_ok=True)
    for s in SMALL_SIZES:
        render_png(os.path.join(HERE, "icon-small.svg"), s, os.path.join(icons_dir, f"nodehop-{s}.png"))
    for s in LARGE_SIZES:
        render_png(os.path.join(HERE, "icon.svg"), s, os.path.join(icons_dir, f"nodehop-{s}.png"))

    repo_root = os.path.dirname(ASSETS)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from nodehop.utils.win_taskbar import ICO_SIZES, build_ico_from_pngs
    build_ico_from_pngs(
        [os.path.join(icons_dir, f"nodehop-{s}.png") for s in ICO_SIZES],
        os.path.join(icons_dir, "nodehop.ico"),
    )

    render_png(os.path.join(HERE, "icon.svg"), 512, os.path.join(ASSETS, "icon.png"))
    with open(os.path.join(HERE, "logo-light.svg"), encoding="utf-8") as f:
        light = f.read()
    with open(os.path.join(ASSETS, "logo.svg"), "w", encoding="utf-8") as f:
        f.write(light)
    print("Brand assets written to", ASSETS)


if __name__ == "__main__":
    main()
