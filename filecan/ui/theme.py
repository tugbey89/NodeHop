"""
NodeHop design system.

Colors follow the logo (slate surfaces + sky/blue accent). The stylesheet is
generated from a palette so light and dark themes always stay consistent.
Widgets can look up the active palette through ``theme.current()`` and listen
to ``theme.manager.changed`` to re-tint icons.
"""
from typing import Dict

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

LIGHT: Dict[str, str] = {
    "name": "light",
    "bg": "#f1f5f9",
    "surface": "#ffffff",
    "surface_alt": "#f8fafc",
    "surface_hover": "#eef2f7",
    "border": "#e2e8f0",
    "border_strong": "#cbd5e1",
    "text": "#0f172a",
    "text_muted": "#64748b",
    "text_faint": "#94a3b8",
    "accent": "#0284c7",
    "accent_hover": "#0369a1",
    "accent_soft": "#e0f2fe",
    "accent_text": "#ffffff",
    "selection": "#dbeafe",
    "selection_text": "#0c4a6e",
    "success": "#16a34a",
    "success_soft": "#dcfce7",
    "warning": "#d97706",
    "warning_soft": "#fef3c7",
    "danger": "#dc2626",
    "danger_soft": "#fee2e2",
    "console_bg": "#0f172a",
    "console_text": "#e2e8f0",
}

DARK: Dict[str, str] = {
    "name": "dark",
    "bg": "#0b1120",
    "surface": "#111827",
    "surface_alt": "#162032",
    "surface_hover": "#1e293b",
    "border": "#1f2a3c",
    "border_strong": "#334155",
    "text": "#e2e8f0",
    "text_muted": "#94a3b8",
    "text_faint": "#64748b",
    "accent": "#38bdf8",
    "accent_hover": "#7dd3fc",
    "accent_soft": "#0c2a40",
    "accent_text": "#04131f",
    "selection": "#123a5a",
    "selection_text": "#e0f2fe",
    "success": "#4ade80",
    "success_soft": "#0f2e1d",
    "warning": "#fbbf24",
    "warning_soft": "#33260a",
    "danger": "#f87171",
    "danger_soft": "#3a1414",
    "console_bg": "#060a14",
    "console_text": "#cbd5e1",
}

FONT_STACK = '"Inter", "Segoe UI Variable", "Segoe UI", "Cantarell", "Noto Sans", "Ubuntu", sans-serif'
MONO_STACK = '"JetBrains Mono", "Fira Code", "Cascadia Code", "DejaVu Sans Mono", monospace'


def build_qss(p: Dict[str, str]) -> str:
    return f"""
* {{
    font-family: {FONT_STACK};
    font-size: 13px;
}}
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
        self.palette: Dict[str, str] = LIGHT

    def apply(self, name: str):
        from filecan.ui import icons  # local import to avoid cycles
        self.palette = DARK if name == "dark" else LIGHT
        app = QApplication.instance()
        if app is not None:
            app.setPalette(build_palette(self.palette))
            check_path = icons.write_check_icon(self.palette["accent_text"])
            app.setStyleSheet(build_qss(self.palette).replace("__CHECK_ICON__", check_path))
        self.changed.emit(self.palette)


manager = ThemeManager()


def current() -> Dict[str, str]:
    return manager.palette


# Backwards compatibility for older imports
LIGHT_THEME_QSS = build_qss(LIGHT)
DARK_THEME_QSS = build_qss(DARK)
