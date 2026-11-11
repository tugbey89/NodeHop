LIGHT_THEME_QSS = """
/* Filecan Modern Light Theme */
QMainWindow, QDialog {
    background-color: #f8f9fa;
    color: #212529;
}

QWidget {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
    color: #212529;
}

/* ToolBar & QuickConnect */
QToolBar {
    background-color: #ffffff;
    border-bottom: 1px solid #dee2e6;
    spacing: 6px;
    padding: 4px 8px;
}

QLabel {
    color: #495057;
}

QLineEdit {
    background-color: #ffffff;
    border: 1px solid #ced4da;
    border-radius: 4px;
    padding: 5px 8px;
    color: #212529;
    selection-background-color: #0d6efd;
    selection-color: #ffffff;
}

QLineEdit:focus {
    border: 1px solid #0d6efd;
    background-color: #ffffff;
}

QPushButton {
    background-color: #ffffff;
    color: #212529;
    border: 1px solid #ced4da;
    border-radius: 4px;
    padding: 5px 12px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #e9ecef;
    border-color: #adb5bd;
}

QPushButton:pressed {
    background-color: #0d6efd;
    color: #ffffff;
    border-color: #0d6efd;
}

QPushButton#primaryBtn {
    background-color: #0d6efd;
    color: #ffffff;
    border: 1px solid #0b5ed7;
    font-weight: 600;
}

QPushButton#primaryBtn:hover {
    background-color: #0b5ed7;
}

QPushButton#dangerBtn {
    background-color: #dc3545;
    color: #ffffff;
    border: 1px solid #b02a37;
}

QPushButton#dangerBtn:hover {
    background-color: #bb2d3b;
}

/* Splitter */
QSplitter::handle {
    background-color: #dee2e6;
}

QSplitter::handle:horizontal {
    width: 3px;
}

QSplitter::handle:vertical {
    height: 3px;
}

/* Tables and Trees */
QTableWidget, QTableView, QTreeView {
    background-color: #ffffff;
    alternate-background-color: #f8f9fa;
    border: 1px solid #dee2e6;
    gridline-color: #e9ecef;
    color: #212529;
    selection-background-color: #cfe2ff;
    selection-color: #084298;
}

QHeaderView::section {
    background-color: #f1f3f5;
    color: #495057;
    padding: 5px;
    border: none;
    border-right: 1px solid #dee2e6;
    border-bottom: 1px solid #dee2e6;
    font-weight: 600;
}

/* Tabs */
QTabWidget::pane {
    border: 1px solid #dee2e6;
    background-color: #ffffff;
}

QTabBar::tab {
    background-color: #e9ecef;
    color: #495057;
    padding: 7px 14px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 2px;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #0d6efd;
    font-weight: bold;
    border-top: 2px solid #0d6efd;
}

QTabBar::tab:hover:!selected {
    background-color: #dee2e6;
    color: #212529;
}

/* Progress Bar */
QProgressBar {
    border: 1px solid #ced4da;
    border-radius: 4px;
    text-align: center;
    background-color: #e9ecef;
    color: #212529;
    font-size: 11px;
}

QProgressBar::chunk {
    background-color: #198754;
    border-radius: 3px;
}

/* ScrollBars */
QScrollBar:vertical {
    border: none;
    background-color: #f8f9fa;
    width: 10px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background-color: #ced4da;
    min-height: 20px;
    border-radius: 5px;
}

QScrollBar::handle:vertical:hover {
    background-color: #adb5bd;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QScrollBar:horizontal {
    border: none;
    background-color: #f8f9fa;
    height: 10px;
    margin: 0px;
}

QScrollBar::handle:horizontal {
    background-color: #ced4da;
    min-width: 20px;
    border-radius: 5px;
}

QScrollBar::handle:horizontal:hover {
    background-color: #adb5bd;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}

/* Menu & Status Bar */
QMenuBar {
    background-color: #ffffff;
    border-bottom: 1px solid #dee2e6;
    color: #212529;
}

QMenuBar::item:selected {
    background-color: #e9ecef;
}

QMenu {
    background-color: #ffffff;
    border: 1px solid #ced4da;
    color: #212529;
    padding: 4px;
}

QMenu::item {
    padding: 6px 20px;
    border-radius: 3px;
}

QMenu::item:selected {
    background-color: #0d6efd;
    color: #ffffff;
}

QStatusBar {
    background-color: #ffffff;
    border-top: 1px solid #dee2e6;
    color: #6c757d;
}

/* GroupBox */
QGroupBox {
    border: 1px solid #ced4da;
    border-radius: 5px;
    margin-top: 12px;
    padding-top: 14px;
    font-weight: bold;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 5px;
    color: #0d6efd;
}

/* CheckBox */
QCheckBox {
    spacing: 7px;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid #ced4da;
    border-radius: 3px;
    background-color: #ffffff;
}

QCheckBox::indicator:checked {
    background-color: #0d6efd;
    border-color: #0d6efd;
}

QListWidget {
    background-color: #ffffff;
    border: 1px solid #dee2e6;
    color: #212529;
}

QListWidget::item:selected {
    background-color: #cfe2ff;
    color: #084298;
}
"""

DARK_THEME_QSS = """
/* Filecan Modern Dark Theme */
QMainWindow, QDialog {
    background-color: #1e1e24;
    color: #e0e0e0;
}

QWidget {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
    color: #e0e0e0;
}

/* ToolBar & QuickConnect */
QToolBar {
    background-color: #25252d;
    border-bottom: 1px solid #33333d;
    spacing: 6px;
    padding: 4px 8px;
}

QLabel {
    color: #cccccc;
}

QLineEdit {
    background-color: #2b2b36;
    border: 1px solid #3f3f4e;
    border-radius: 4px;
    padding: 5px 8px;
    color: #ffffff;
    selection-background-color: #2979ff;
}

QLineEdit:focus {
    border: 1px solid #2979ff;
    background-color: #32323f;
}

QPushButton {
    background-color: #353542;
    color: #ffffff;
    border: 1px solid #4a4a5a;
    border-radius: 4px;
    padding: 5px 12px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #434354;
    border-color: #5c5c6e;
}

QPushButton:pressed {
    background-color: #2979ff;
    border-color: #2979ff;
}

QPushButton#primaryBtn {
    background-color: #1976d2;
    border: 1px solid #2196f3;
    font-weight: 600;
}

QPushButton#primaryBtn:hover {
    background-color: #2196f3;
}

QPushButton#dangerBtn {
    background-color: #c62828;
    border: 1px solid #e53935;
}

QPushButton#dangerBtn:hover {
    background-color: #e53935;
}

/* Splitter */
QSplitter::handle {
    background-color: #33333d;
}

QSplitter::handle:horizontal {
    width: 3px;
}

QSplitter::handle:vertical {
    height: 3px;
}

/* Tables and Trees */
QTableWidget, QTableView, QTreeView {
    background-color: #1e1e24;
    alternate-background-color: #23232b;
    border: 1px solid #33333d;
    gridline-color: #2b2b36;
    color: #e0e0e0;
    selection-background-color: #2a3b5c;
    selection-color: #ffffff;
}

QHeaderView::section {
    background-color: #282832;
    color: #b0b0c0;
    padding: 5px;
    border: none;
    border-right: 1px solid #33333d;
    border-bottom: 1px solid #33333d;
    font-weight: 600;
}

/* Tabs */
QTabWidget::pane {
    border: 1px solid #33333d;
    background-color: #1e1e24;
}

QTabBar::tab {
    background-color: #25252d;
    color: #a0a0b0;
    padding: 7px 14px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 2px;
}

QTabBar::tab:selected {
    background-color: #1e1e24;
    color: #2979ff;
    font-weight: bold;
    border-top: 2px solid #2979ff;
}

QTabBar::tab:hover:!selected {
    background-color: #2e2e38;
    color: #e0e0e0;
}

/* Progress Bar */
QProgressBar {
    border: 1px solid #3f3f4e;
    border-radius: 4px;
    text-align: center;
    background-color: #282832;
    color: #ffffff;
    font-size: 11px;
}

QProgressBar::chunk {
    background-color: #00c853;
    border-radius: 3px;
}

/* ScrollBars */
QScrollBar:vertical {
    border: none;
    background-color: #1e1e24;
    width: 10px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background-color: #3f3f4e;
    min-height: 20px;
    border-radius: 5px;
}

QScrollBar::handle:vertical:hover {
    background-color: #55556a;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QScrollBar:horizontal {
    border: none;
    background-color: #1e1e24;
    height: 10px;
    margin: 0px;
}

QScrollBar::handle:horizontal {
    background-color: #3f3f4e;
    min-width: 20px;
    border-radius: 5px;
}

QScrollBar::handle:horizontal:hover {
    background-color: #55556a;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}

/* Menu & Status Bar */
QMenuBar {
    background-color: #25252d;
    border-bottom: 1px solid #33333d;
    color: #e0e0e0;
}

QMenuBar::item:selected {
    background-color: #353542;
}

QMenu {
    background-color: #25252d;
    border: 1px solid #3f3f4e;
    color: #e0e0e0;
    padding: 4px;
}

QMenu::item {
    padding: 6px 20px;
    border-radius: 3px;
}

QMenu::item:selected {
    background-color: #2979ff;
    color: #ffffff;
}

QStatusBar {
    background-color: #25252d;
    border-top: 1px solid #33333d;
    color: #a0a0b0;
}

/* GroupBox */
QGroupBox {
    border: 1px solid #3a3a48;
    border-radius: 5px;
    margin-top: 12px;
    padding-top: 14px;
    font-weight: bold;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 5px;
    color: #2979ff;
}

/* CheckBox */
QCheckBox {
    spacing: 7px;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid #4a4a5a;
    border-radius: 3px;
    background-color: #2b2b36;
}

QCheckBox::indicator:checked {
    background-color: #2979ff;
    border-color: #2979ff;
}

QListWidget {
    background-color: #1e1e24;
    border: 1px solid #33333d;
    color: #e0e0e0;
}

QListWidget::item:selected {
    background-color: #2a3b5c;
    color: #ffffff;
}
"""
