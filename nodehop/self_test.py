"""
``main.py --self-test``: starts the window with throw-away settings, loads the terminal page and
quits. Exit code 0 = fine. Used to check packages on systems nobody sits in front of.
"""
import sys
import time

from PyQt6.QtCore import QT_VERSION_STR, QUrl
from PyQt6.QtWidgets import QApplication


def _spin(until, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not until() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.02)
    return bool(until())


def run() -> int:
    from nodehop import config, vault
    from nodehop.ui import brand, embedded_terminal, main_window
    print(f"NodeHop {main_window.APP_VERSION}, Python {sys.version.split()[0]}, Qt {QT_VERSION_STR}, {sys.platform}")
    print("password vault:", [type(b).__module__ for b in vault._os_backends()] or "none")

    # Nothing of the user is read or written
    vault.vault._backends, vault.vault.problem = [], "self-test"
    config.parse_filezilla_sites = lambda: []
    brand.update_launcher_icon = lambda *a, **k: None
    config.ConfigManager.shared().settings.update(onboarding_tutorial_seen=True, check_updates_on_startup=False)
    config.ConfigManager.shared().save_settings()

    window = main_window.MainWindow()
    window.show()
    ok = _spin(window.isVisible, 5)
    print("window:", "ok" if ok else "FAILED")
    if not (brand.BRAND_DIR / "icon.svg").is_file():
        print("assets: FAILED")
        ok = False

    if not embedded_terminal.WEBENGINE_AVAILABLE:
        print("terminal page: no QtWebEngine, FAILED")
        ok = False
    else:
        from PyQt6.QtWebEngineWidgets import QWebEngineView
        view, state = QWebEngineView(), {}
        view.loadFinished.connect(lambda loaded: state.setdefault("loaded", loaded))
        view.load(QUrl.fromLocalFile(str(embedded_terminal.ASSETS_DIR / "index.html")))
        _spin(lambda: "loaded" in state, 60)
        view.page().runJavaScript("typeof Terminal + typeof QWebChannel", lambda r: state.setdefault("js", r))
        _spin(lambda: "js" in state, 20)
        good = state.get("loaded") and state.get("js") == "functionfunction"
        print("terminal page:", "ok" if good else f"FAILED {state}")
        ok = ok and bool(good)
        view.deleteLater()
    window.close()
    _spin(lambda: False, 0.5)
    return 0 if ok else 1
