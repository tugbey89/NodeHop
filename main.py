import os
import sys
import time
import traceback

# Ensure package root is in sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMessageBox

LOG_DIR = os.path.join(os.path.expanduser("~"), ".config", "filecan")
LOG_FILE = os.path.join(LOG_DIR, "nodehop.log")


def _log_exception(text: str):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        # keep the log small
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{text}\n")
    except OSError:
        pass


_showing_error = False


def _excepthook(exc_type, exc, tb):
    """
    PyQt6 aborts the whole process on an unhandled exception inside a slot.
    Log it and show a dialog instead, so one bug never kills running transfers.
    """
    global _showing_error
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    sys.stderr.write(text)
    _log_exception(text)
    if exc_type is KeyboardInterrupt:
        QApplication.quit()
        return
    app = QApplication.instance()
    if app is None or _showing_error:
        return
    _showing_error = True
    try:
        box = QMessageBox(QMessageBox.Icon.Warning, "Unexpected error",
                          f"An unexpected error occurred:\n\n{exc_type.__name__}: {exc}\n\n"
                          f"NodeHop keeps running. Details were written to:\n{LOG_FILE}")
        box.setDetailedText(text)
        box.exec()
    finally:
        _showing_error = False


def main():
    sys.excepthook = _excepthook
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName("NodeHop")
    app.setDesktopFileName("nodehop")
    app.setOrganizationName("NodeHopApp")
    app.setStyle("Fusion")  # consistent base for the custom theme on every desktop

    icon_path = os.path.join(BASE_DIR, "assets", "icon.png")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    from filecan.ui.main_window import MainWindow
    window = MainWindow()
    window.show()

    # Let Ctrl+C in the terminal close the app
    import signal
    signal.signal(signal.SIGINT, lambda *_: window.close())
    timer = QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
