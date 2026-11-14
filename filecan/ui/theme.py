"""
NodeHop design system.

Colors follow the logo (neutral zinc surfaces + rose/red accent). The stylesheet is
generated from a palette so light and dark themes always stay consistent.
Widgets can look up the active palette through ``theme.current()`` and listen
to ``theme.manager.changed`` to re-tint icons.
"""
from datetime import date
from typing import Dict, Optional

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication

LIGHT: Dict[str, str] = {
    "name": "light",
    "bg": "#f4f4f5",
    "surface": "#ffffff",
    "surface_alt": "#fafafa",
    "surface_hover": "#f1f1f3",
    "border": "#e4e4e7",
    "border_strong": "#d4d4d8",
    "text": "#18181b",
    "text_muted": "#71717a",
    "text_faint": "#a1a1aa",
    "accent": "#e11d48",
    "accent_hover": "#be123c",
    "accent_soft": "#ffe4e6",
    "accent_text": "#ffffff",
    "selection": "#ffe4e6",
    "selection_text": "#881337",
    "success": "#16a34a",
    "success_soft": "#dcfce7",
    "warning": "#d97706",
    "warning_soft": "#fef3c7",
    "danger": "#b91c1c",
    "danger_soft": "#fee2e2",
    "console_bg": "#18181b",
    "console_text": "#e4e4e7",
}

DARK: Dict[str, str] = {
    "name": "dark",
    "bg": "#0f0f11",
    "surface": "#18181b",
    "surface_alt": "#1f1f23",
    "surface_hover": "#27272a",
    "border": "#27272a",
    "border_strong": "#3f3f46",
    "text": "#e4e4e7",
    "text_muted": "#a1a1aa",
    "text_faint": "#71717a",
    "accent": "#fb7185",
    "accent_hover": "#fda4af",
    "accent_soft": "#3b0d18",
    "accent_text": "#1f0509",
    "selection": "#4c1424",
    "selection_text": "#ffe4e6",
    "success": "#4ade80",
    "success_soft": "#0f2e1d",
    "warning": "#fbbf24",
    "warning_soft": "#33260a",
    "danger": "#f87171",
    "danger_soft": "#3a1414",
    "console_bg": "#09090b",
    "console_text": "#d4d4d8",
}

# Accent presets: (label, light overrides, dark overrides). The rest of the
# palette (surfaces, text, status colors) comes from LIGHT / DARK.
_ACCENT_KEYS = ("accent", "accent_hover", "accent_soft", "accent_text", "selection", "selection_text")


def _accent(label, light, dark):
    return label, dict(zip(_ACCENT_KEYS, light)), dict(zip(_ACCENT_KEYS, dark))


ACCENTS = {
    "red": _accent("Red", ("#e11d48", "#be123c", "#ffe4e6", "#ffffff", "#ffe4e6", "#881337"),
                   ("#fb7185", "#fda4af", "#3b0d18", "#1f0509", "#4c1424", "#ffe4e6")),
    "orange": _accent("Orange", ("#ea580c", "#c2410c", "#ffedd5", "#ffffff", "#ffedd5", "#7c2d12"),
                      ("#fb923c", "#fdba74", "#3a1a08", "#1c0a02", "#4a2210", "#ffedd5")),
    "amber": _accent("Amber", ("#d97706", "#b45309", "#fef3c7", "#ffffff", "#fef3c7", "#78350f"),
                     ("#fbbf24", "#fcd34d", "#33260a", "#1f1402", "#45330c", "#fef3c7")),
    "green": _accent("Green", ("#059669", "#047857", "#d1fae5", "#ffffff", "#d1fae5", "#064e3b"),
                     ("#34d399", "#6ee7b7", "#0b2e22", "#022c22", "#0f3d2e", "#d1fae5")),
    "teal": _accent("Teal", ("#0d9488", "#0f766e", "#ccfbf1", "#ffffff", "#ccfbf1", "#134e4a"),
                    ("#2dd4bf", "#5eead4", "#0a2e2b", "#042f2e", "#0e3d39", "#ccfbf1")),
    "blue": _accent("Blue", ("#0284c7", "#0369a1", "#e0f2fe", "#ffffff", "#e0f2fe", "#0c4a6e"),
                    ("#38bdf8", "#7dd3fc", "#0c2a40", "#04131f", "#123a5a", "#e0f2fe")),
    "indigo": _accent("Indigo", ("#4f46e5", "#4338ca", "#e0e7ff", "#ffffff", "#e0e7ff", "#312e81"),
                      ("#818cf8", "#a5b4fc", "#1c1b4b", "#0b0a2a", "#27265e", "#e0e7ff")),
    "violet": _accent("Violet", ("#7c3aed", "#6d28d9", "#ede9fe", "#ffffff", "#ede9fe", "#4c1d95"),
                      ("#a78bfa", "#c4b5fd", "#24163f", "#12082a", "#311d55", "#ede9fe")),
    "pink": _accent("Pink", ("#db2777", "#be185d", "#fce7f3", "#ffffff", "#fce7f3", "#831843"),
                    ("#f472b6", "#f9a8d4", "#3a0f26", "#1f0514", "#4c1431", "#fce7f3")),
    "graphite": _accent("Graphite", ("#3f3f46", "#27272a", "#e4e4e7", "#ffffff", "#e4e4e7", "#18181b"),
                        ("#d4d4d8", "#e4e4e7", "#2a2a2e", "#18181b", "#3f3f46", "#fafafa")),
}
DEFAULT_ACCENT = "red"

# Accent setting "daily" (the default) shows another accent each day, in this order; the
# order alternates warm and cool hues so consecutive days look clearly different.
DAILY_ACCENT = "daily"
DAILY_ACCENTS = ("red", "blue", "amber", "violet", "green", "pink", "teal", "orange", "indigo")


def daily_accent(day: Optional[date] = None) -> str:
    """Today's accent for "Different every day"."""
    return DAILY_ACCENTS[(day or date.today()).toordinal() % len(DAILY_ACCENTS)]


def resolve_accent(setting: Optional[str]) -> str:
    """The accent preset a saved "accent" setting stands for today ("daily" resolved)."""
    if setting == DAILY_ACCENT:
        return daily_accent()
    return setting if setting in ACCENTS else DEFAULT_ACCENT


def make_palette(mode: str, accent: str = DEFAULT_ACCENT) -> Dict[str, str]:
    base = DARK if mode == "dark" else LIGHT
    _, light, dark = ACCENTS.get(accent, ACCENTS[DEFAULT_ACCENT])
    pal = dict(base)
    pal.update(dark if mode == "dark" else light)
    pal["accent_name"] = accent if accent in ACCENTS else DEFAULT_ACCENT
    return pal

FONT_STACK = '"Inter", "Segoe UI Variable", "Segoe UI", "Cantarell", "Noto Sans", "Ubuntu", sans-serif'
MONO_STACK = '"JetBrains Mono", "Fira Code", "Cascadia Code", "DejaVu Sans Mono", monospace'


def build_qss(p: Dict[str, str]) -> str:
    return f"""
QMainWindow, QDialog {{
    background-color: {p['bg']};
    color: {p['text']};
}}
QWidget {{
    color: {p['text']};
}}
QToolTip {{
    background-color: {p['text']};
    color: {p['surface']};
    border: none;
    border-radius: 6px;
    padding: 5px 8px;
}}

/* ---------- Menu ---------- */
QMenuBar {{
    background-color: {p['surface']};
    border-bottom: 1px solid {p['border']};
    padding: 2px 6px;
}}
QMenuBar::item {{
    background: transparent;
    padding: 5px 10px;
    border-radius: 6px;
    color: {p['text_muted']};
}}
QMenuBar::item:selected {{
    background-color: {p['surface_hover']};
    color: {p['text']};
}}
QMenu {{
    background-color: {p['surface']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 28px 7px 12px;
    border-radius: 6px;
    color: {p['text']};
}}
QMenu::item:selected {{
    background-color: {p['accent_soft']};
    color: {p['text']};
}}
QMenu::item:disabled {{
    color: {p['text_faint']};
}}
QMenu::separator {{
    height: 1px;
    background: {p['border']};
    margin: 5px 6px;
}}
QMenu::icon {{
    padding-left: 8px;
}}

/* ---------- Header / cards ---------- */
QFrame#appHeader {{
    background-color: {p['surface']};
    border-bottom: 1px solid {p['border']};
}}
QLabel#brandTitle {{
    font-size: 16px;
    font-weight: 700;
    color: {p['text']};
}}
QLabel#brandSubtitle {{
    font-size: 11px;
    color: {p['text_faint']};
}}
QFrame#card {{
    background-color: {p['surface']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QFrame#paneHeader {{
    background-color: transparent;
    border: none;
    border-bottom: 1px solid {p['border']};
}}
QLabel#paneTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {p['text']};
}}
QLabel#paneSubtitle {{
    font-size: 12px;
    color: {p['text_muted']};
}}
QLabel#mutedLabel {{
    color: {p['text_muted']};
}}
QLabel#fieldLabel {{
    color: {p['text_muted']};
    font-size: 11px;
    font-weight: 600;
}}
QLabel#hintBox {{
    background-color: {p['accent_soft']};
    color: {p['text']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 10px 12px;
}}
QLabel#emptyState {{
    color: {p['text_faint']};
    font-size: 13px;
}}
QLabel#pill {{
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 12px;
    font-weight: 600;
    background-color: {p['surface_hover']};
    color: {p['text_muted']};
}}
QLabel#pill[state="ok"] {{
    background-color: {p['success_soft']};
    color: {p['success']};
}}
QLabel#pill[state="busy"] {{
    background-color: {p['warning_soft']};
    color: {p['warning']};
}}
QLabel#pill[state="error"] {{
    background-color: {p['danger_soft']};
    color: {p['danger']};
}}
QLabel#badge {{
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
    background-color: {p['accent_soft']};
    color: {p['accent']};
}}

/* ---------- Inputs ---------- */
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
    background-color: {p['surface']};
    border: 1px solid {p['border_strong']};
    border-radius: 8px;
    padding: 6px 10px;
    color: {p['text']};
    selection-background-color: {p['accent']};
    selection-color: {p['accent_text']};
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{
    border-color: {p['text_faint']};
}}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {p['accent']};
}}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
    background-color: {p['surface_alt']};
    color: {p['text_faint']};
    border-color: {p['border']};
}}
QLineEdit#pathEdit {{
    background-color: {p['surface_alt']};
    border: 1px solid {p['border']};
    font-family: {MONO_STACK};
    font-size: 12px;
    padding: 5px 10px;
}}
QLineEdit#pathEdit:focus {{
    background-color: {p['surface']};
    border-color: {p['accent']};
}}
QFrame#toast {{
    background-color: {p['surface']};
    border: 1px solid {p['border_strong']};
    border-left: 3px solid {p['accent']};
    border-radius: 10px;
}}
QFrame#toast[level="success"] {{ border-left-color: {p['success']}; }}
QFrame#toast[level="warning"] {{ border-left-color: {p['warning']}; }}
QFrame#toast[level="error"] {{ border-left-color: {p['danger']}; }}
QLabel#toastTitle {{
    color: {p['text']};
    font-weight: 600;
    font-size: 13px;
}}
QLabel#toastBody {{
    color: {p['text_muted']};
    font-size: 12px;
}}
QPushButton#toastAction {{
    background-color: {p['accent']};
    color: {p['accent_text']};
    border: none;
    border-radius: 6px;
    padding: 4px 12px;
    font-weight: 600;
}}
QPushButton#toastAction:hover {{
    background-color: {p['accent_hover']};
}}
QFrame#notifPopup {{
    background-color: {p['surface']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
}}
QLabel#notifHeader {{
    color: {p['text']};
    font-weight: 600;
    font-size: 14px;
}}
QPushButton#notifClear {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    padding: 3px 8px;
    border-radius: 6px;
}}
QPushButton#notifClear:hover {{
    background-color: {p['surface_hover']};
    color: {p['text']};
}}
QPushButton#notifClear:disabled {{
    color: {p['text_faint']};
}}
QScrollArea#notifScroll, QWidget#notifBody {{
    background: transparent;
}}
QFrame#notifRow {{
    background-color: {p['surface_alt']};
    border: 1px solid {p['border']};
    border-radius: 8px;
}}
QFrame#notifRow[unread="true"] {{
    background-color: {p['accent_soft']};
    border-color: {p['accent']};
}}
QLabel#notifTime {{
    color: {p['text_faint']};
    font-size: 11px;
}}
QLabel#notifEmpty {{
    color: {p['text_faint']};
}}
QFrame#crumbBar {{
    background-color: {p['surface_alt']};
    border: 1px solid {p['border']};
    border-radius: 8px;
}}
QFrame#crumbBar:hover {{
    border-color: {p['text_faint']};
}}
QScrollArea#crumbScroll, QWidget#crumbInner {{
    background: transparent;
}}
QToolButton#crumbBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 2px 6px;
    color: {p['text_muted']};
    font-size: 12px;
}}
QToolButton#crumbBtn[trail="true"] {{
    color: {p['text_faint']};
}}
QToolButton#crumbBtn[current="true"] {{
    color: {p['text']};
    font-weight: 600;
}}
QToolButton#crumbBtn:hover {{
    background-color: {p['surface_hover']};
    border-color: {p['border']};
    color: {p['text']};
}}
QToolButton#crumbBtn:pressed {{
    background-color: {p['border']};
}}
QLabel#crumbSep {{
    color: {p['text_faint']};
    padding: 0px 1px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    width: 0px;
    border: none;
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background-color: {p['surface']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    selection-background-color: {p['accent_soft']};
    selection-color: {p['text']};
    padding: 4px;
    outline: 0;
}}
QCheckBox {{
    spacing: 8px;
    color: {p['text']};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid {p['border_strong']};
    background-color: {p['surface']};
}}
QCheckBox::indicator:hover {{
    border-color: {p['accent']};
}}
QCheckBox::indicator:checked {{
    background-color: {p['accent']};
    border-color: {p['accent']};
    image: url(__CHECK_ICON__);
}}

/* ---------- Buttons ---------- */
QPushButton, QToolButton {{
    background-color: {p['surface']};
    color: {p['text']};
    border: 1px solid {p['border_strong']};
    border-radius: 8px;
    padding: 6px 14px;
    font-weight: 600;
}}
QPushButton:hover, QToolButton:hover {{
    background-color: {p['surface_hover']};
}}
QPushButton:pressed, QToolButton:pressed {{
    background-color: {p['border']};
}}
QPushButton:disabled, QToolButton:disabled {{
    color: {p['text_faint']};
    background-color: {p['surface_alt']};
    border-color: {p['border']};
}}
QPushButton:checked {{
    background-color: {p['accent_soft']};
    border-color: {p['accent']};
    color: {p['accent']};
}}
QPushButton#primaryBtn {{
    background-color: {p['accent']};
    color: {p['accent_text']};
    border: 1px solid {p['accent']};
}}
QPushButton#primaryBtn:hover {{
    background-color: {p['accent_hover']};
    border-color: {p['accent_hover']};
}}
QPushButton#primaryBtn:disabled {{
    background-color: {p['border_strong']};
    border-color: {p['border_strong']};
    color: {p['surface']};
}}
QPushButton#dangerBtn {{
    background-color: {p['surface']};
    color: {p['danger']};
    border: 1px solid {p['border_strong']};
}}
QPushButton#dangerBtn:hover {{
    background-color: {p['danger_soft']};
    border-color: {p['danger']};
}}
QPushButton#ghostBtn, QToolButton#ghostBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {p['text_muted']};
    padding: 5px 10px;
}}
QPushButton#ghostBtn:hover, QToolButton#ghostBtn:hover {{
    background-color: {p['surface_hover']};
    color: {p['text']};
}}
QPushButton#ghostBtn:checked {{
    background-color: {p['accent_soft']};
    color: {p['accent']};
}}
QToolButton#iconBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 4px;
}}
QToolButton#iconBtn:hover {{
    background-color: {p['surface_hover']};
    border-color: {p['border']};
}}
QToolButton#iconBtn:pressed {{
    background-color: {p['border']};
}}
QToolButton#iconBtn:disabled {{
    background-color: transparent;
    border-color: transparent;
}}
QToolButton::menu-indicator {{
    image: none;
    width: 0px;
}}

/* ---------- Tables / lists ---------- */
QTableView, QTableWidget, QTreeView, QListView, QListWidget {{
    background-color: {p['surface']};
    alternate-background-color: {p['surface_alt']};
    border: none;
    gridline-color: transparent;
    color: {p['text']};
    selection-background-color: {p['selection']};
    selection-color: {p['selection_text']};
    outline: 0;
}}
QTableView::item, QTableWidget::item {{
    padding: 0px 8px;
    border: none;
}}
QTableView::item:hover, QTableWidget::item:hover {{
    background-color: {p['surface_hover']};
}}
QTableView::item:selected, QTableWidget::item:selected {{
    background-color: {p['selection']};
    color: {p['selection_text']};
}}
QListWidget {{
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 4px;
}}
QListWidget::item {{
    padding: 8px 10px;
    border-radius: 7px;
    margin: 1px 0px;
}}
QListWidget::item:hover {{
    background-color: {p['surface_hover']};
}}
QListWidget::item:selected {{
    background-color: {p['accent_soft']};
    color: {p['text']};
}}
QHeaderView {{
    background-color: {p['surface']};
    border: none;
}}
QHeaderView::section {{
    background-color: {p['surface']};
    color: {p['text_muted']};
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid {p['border']};
    font-size: 11px;
    font-weight: 700;
}}
QHeaderView::section:hover {{
    color: {p['text']};
}}
QTableCornerButton::section {{
    background-color: {p['surface']};
    border: none;
}}

/* ---------- Tabs ---------- */
QTabWidget::pane {{
    border: none;
    background-color: transparent;
}}
QTabBar {{
    qproperty-drawBase: 0;
}}
QTabBar::tab {{
    background-color: transparent;
    color: {p['text_muted']};
    padding: 8px 14px;
    margin-right: 4px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}}
QTabBar::tab:selected {{
    color: {p['accent']};
    border-bottom: 2px solid {p['accent']};
}}
QTabBar::tab:hover:!selected {{
    color: {p['text']};
}}
/* Connection tabs above the remote pane */
QTabWidget#sessionTabs QTabBar::close-button {{
    image: url(__CLOSE_ICON__);
    subcontrol-position: right;
    border-radius: 4px;
    padding: 2px;
    margin-left: 4px;
}}
QTabWidget#sessionTabs QTabBar::close-button:hover {{
    image: url(__CLOSE_ICON_HOVER__);
    background-color: {p['danger_soft']};
}}
QToolButton#newTabBtn {{
    border: none;
    border-radius: 6px;
    padding: 4px;
    margin: 2px 4px;
    background: transparent;
}}
QToolButton#newTabBtn:hover {{
    background-color: {p['surface_hover']};
}}

/* ---------- Group boxes ---------- */
QGroupBox {{
    border: 1px solid {p['border']};
    border-radius: 10px;
    margin-top: 14px;
    padding: 14px 10px 10px 10px;
    font-weight: 700;
    color: {p['text_muted']};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 4px;
}}
QGroupBox:disabled {{
    color: {p['text_faint']};
}}

/* ---------- Progress ---------- */
QProgressBar {{
    background-color: {p['surface_hover']};
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background-color: {p['accent']};
    border-radius: 4px;
}}

/* ---------- Splitter ---------- */
QSplitter::handle {{
    background-color: transparent;
}}
QSplitter::handle:horizontal {{
    width: 8px;
}}
QSplitter::handle:vertical {{
    height: 8px;
}}

/* ---------- Scrollbars ---------- */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background-color: {p['border_strong']};
    border-radius: 3px;
    min-height: 28px;
    min-width: 28px;
}}
QScrollBar::handle:hover {{
    background-color: {p['text_faint']};
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0px;
    height: 0px;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
}}

/* ---------- Status bar ---------- */
QStatusBar {{
    background-color: {p['surface']};
    border-top: 1px solid {p['border']};
    color: {p['text_muted']};
    min-height: 26px;
}}
QStatusBar::item {{
    border: none;
}}
QStatusBar QLabel {{
    color: {p['text_muted']};
}}

/* ---------- Console / log ---------- */
QTextEdit#console, QPlainTextEdit#console {{
    background-color: {p['console_bg']};
    color: {p['console_text']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    font-family: {MONO_STACK};
    font-size: 12px;
    padding: 8px;
}}
QTextEdit#logView {{
    background-color: {p['surface']};
    border: none;
    font-family: {MONO_STACK};
    font-size: 12px;
    padding: 6px;
}}
QPlainTextEdit#codeEditor {{
    background-color: {p['surface']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    font-family: {MONO_STACK};
    padding: 0px;
}}
QMessageBox QLabel {{
    color: {p['text']};
}}
"""


def app_font() -> QFont:
    """The UI font. Set once on the application instead of a ``* { font }`` stylesheet rule,
    which made Qt re-apply and propagate the font to every widget on each theme change."""
    font = QFont()
    font.setFamilies([f.strip().strip('"') for f in FONT_STACK.split(",") if f.strip() != "sans-serif"])
    font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setPixelSize(13)
    return font


def build_palette(p: Dict[str, str]) -> QPalette:
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: p["bg"],
        QPalette.ColorRole.WindowText: p["text"],
        QPalette.ColorRole.Base: p["surface"],
        QPalette.ColorRole.AlternateBase: p["surface_alt"],
        QPalette.ColorRole.Text: p["text"],
        QPalette.ColorRole.Button: p["surface"],
        QPalette.ColorRole.ButtonText: p["text"],
        QPalette.ColorRole.Highlight: p["accent"],
        QPalette.ColorRole.HighlightedText: p["accent_text"],
        QPalette.ColorRole.ToolTipBase: p["text"],
        QPalette.ColorRole.ToolTipText: p["surface"],
        QPalette.ColorRole.PlaceholderText: p["text_faint"],
        QPalette.ColorRole.Link: p["accent"],
        QPalette.ColorRole.Mid: p["border"],
        QPalette.ColorRole.Midlight: p["surface_hover"],
        QPalette.ColorRole.Dark: p["border_strong"],
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(p["text_faint"]))
    return pal


class ThemeManager(QObject):
    changed = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self.palette: Dict[str, str] = make_palette("light")
        self._font_set = False

    def apply(self, name: str, accent: str = None):
        """Apply light/dark mode; ``accent`` defaults to the current accent preset."""
        from filecan.ui import icons  # local import to avoid cycles
        self.palette = make_palette(name, accent or self.palette.get("accent_name", DEFAULT_ACCENT))
        app = QApplication.instance()
        if app is None:
            self.changed.emit(self.palette)
            return
        # A new stylesheet re-polishes every widget, and each file table would re-measure its
        # auto-sized columns over all rows every time: hold them until everything is restyled.
        from filecan.ui.file_table import FileTable  # local import to avoid cycles
        tables = [w for w in app.allWidgets() if isinstance(w, FileTable)]
        for t in tables:
            t.hold_auto_resize()
        # No intermediate repaints while hundreds of widgets are re-polished one by one
        frozen = [w for w in app.topLevelWidgets() if w.isVisible() and w.updatesEnabled()]
        for w in frozen:
            w.setUpdatesEnabled(False)
        try:
            if not self._font_set:
                app.setFont(app_font())
                self._font_set = True
            app.setPalette(build_palette(self.palette))
            check_path = icons.write_check_icon(self.palette["accent_text"])
            qss = build_qss(self.palette).replace("__CHECK_ICON__", check_path)
            qss = qss.replace("__CLOSE_ICON_HOVER__", icons.write_icon_file("x", self.palette["danger"], 2.4))
            qss = qss.replace("__CLOSE_ICON__", icons.write_icon_file("x", self.palette["text_faint"], 2.4))
            app.setStyleSheet(qss)
            self.changed.emit(self.palette)
        finally:
            for t in tables:
                t.release_auto_resize()
            for w in frozen:
                w.setUpdatesEnabled(True)


manager = ThemeManager()


def current() -> Dict[str, str]:
    return manager.palette


# Backwards compatibility for older imports
LIGHT_THEME_QSS = build_qss(LIGHT)
DARK_THEME_QSS = build_qss(DARK)
