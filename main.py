import os
import sys
import time
import traceback

# Ensure package root is in sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# A packaged build (PyInstaller) points the library path at its own copies; programs NodeHop
# starts (ssh, terminals, notify-send) need the system's
if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
    _orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if _orig:
        os.environ["LD_LIBRARY_PATH"] = _orig
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)

if "--self-test" in sys.argv:
    import tempfile
    os.environ["NODEHOP_CONFIG_DIR"] = tempfile.mkdtemp(prefix="nodehop_selftest_")

# QtWebEngine must be imported before any QCoreApplication / QApplication instance is created
try:
    import PyQt6.QtWebEngineWidgets
except ImportError:
    pass

# Windows: the SSH Terminal (xterm.js in QtWebEngine) is drawn by the CPU, not through
# Direct3D. With Direct3D, showing the terminal loaded the graphics card's 3D driver into
# NodeHop, which made GPU overlays (e.g. NVIDIA's "Alt+Z" one) pop up as if a game had
# started. A terminal needs no 3D. NODEHOP_GPU_TERMINAL=1 brings the Direct3D path back.
if sys.platform == "win32" and os.environ.get("NODEHOP_GPU_TERMINAL") != "1":
    try:
        from PyQt6.QtQuick import QQuickWindow, QSGRendererInterface
        QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Software)
    except ImportError:
        pass

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMessageBox

from nodehop.config import CONFIG_DIR  # stdlib-only; also moves an old ~/.config/filecan over

LOG_DIR = str(CONFIG_DIR)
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
    _log_exception(text)
    try:
        sys.stderr.write(text)
    except Exception:  # noqa: BLE001 - None under pythonw and in the Windows package
        pass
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
    if sys.platform == "win32":
        # Give NodeHop its own Windows taskbar identity/icon instead of grouping under python.exe
        from nodehop.utils import win_taskbar
        win_taskbar.set_process_app_user_model_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName("NodeHop")
    app.setDesktopFileName("nodehop")
    app.setOrganizationName("NodeHopApp")
    app.setStyle("Fusion")  # consistent base for the custom theme on every desktop

    # Every size in one QIcon so the window manager picks the text-free icon for
    # the taskbar / title bar (<= 32 px) and the "NodeHop" one for bigger sizes.
    app_icon = QIcon()
    icons_dir = os.path.join(BASE_DIR, "assets", "icons")
    for size in (16, 22, 24, 32, 48, 64, 128, 256, 512):
        png = os.path.join(icons_dir, f"nodehop-{size}.png")
        if os.path.exists(png):
            app_icon.addFile(png, QSize(size, size))
    if app_icon.isNull() and os.path.exists(os.path.join(BASE_DIR, "assets", "icon.png")):
        app_icon = QIcon(os.path.join(BASE_DIR, "assets", "icon.png"))
    app.setWindowIcon(app_icon)

    if "--self-test" in sys.argv:
        try:
            from nodehop.self_test import run
            code = run()
        except BaseException:  # noqa: B036 - report and fail; the error dialog would wait forever
            traceback.print_exc()
            code = 1
        if sys.stdout:  # None in a Windows package (no console)
            sys.stdout.flush()
        os._exit(code)

    from nodehop import handoff
    to_send = handoff.take_files(sys.argv)  # nodehop --send FILE...: from another program
    if to_send and handoff.give_to_running(to_send):
        return
    to_show = handoff.take_show(sys.argv)  # nodehop --show PLACE: a file's folder
    if to_show and handoff.give_to_running(show=to_show):
        return

    from nodehop.ui.main_window import MainWindow
    window = MainWindow()
    window.receive_files(to_send or [], to_show)
    if sys.platform == "win32" and app.platformName() == "windows":
        # Attach relaunch command, display name, icon (.ico) and explicit AppUserModelID
        # to the native HWND before showing, so pinning NodeHop to the Windows taskbar
        # keeps the NodeHop icon and launches NodeHop instead of bare pythonw.exe.
        from nodehop.utils import win_taskbar
        hwnd = int(window.winId())
        ico_path = win_taskbar.ensure_ico_file(BASE_DIR)
        relaunch_cmd = win_taskbar.resolve_relaunch_command(os.path.abspath(__file__))
        if win_taskbar.apply_window_taskbar_properties(
            hwnd,
            relaunch_command=relaunch_cmd,
            icon_path=ico_path,
        ):
            window._win_taskbar_hwnd = hwnd
    window.show()

    # If the window ever freezes, log where the GUI thread was stuck (see nodehop.log)
    from nodehop.ui import stall_watch
    window._stall_timer = stall_watch.start(_log_exception, window)

    # Let Ctrl+C in the terminal close the app
    import signal
    signal.signal(signal.SIGINT, lambda *_: window.close())
    timer = QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
