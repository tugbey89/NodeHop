"""The real terminal page (QtWebEngine + xterm.js): text size from NodeHop, from the keys and from
Ctrl+wheel in the page (Cmd on macOS).

It needs a screen: without one (QT_QPA_PLATFORM=offscreen, or Linux without DISPLAY) the tests are
skipped, since QtWebEngine cannot start there. CI runs this file again on a screen (Xvfb on Linux)
with NODEHOP_TERMINAL_PAGE=1, which turns a skip into a failure.
"""
import os
import sys
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
if sys.platform.startswith("linux"):
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu")

import time
import unittest
from unittest.mock import MagicMock

REQUIRED = os.environ.get("NODEHOP_TERMINAL_PAGE") == "1"


def _no_screen():
    if os.environ.get("QT_QPA_PLATFORM", "") in ("offscreen", "minimal"):
        return "QT_QPA_PLATFORM=" + os.environ["QT_QPA_PLATFORM"]
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "no DISPLAY"
    return None


NO_SCREEN = _no_screen()
if not NO_SCREEN:
    from PyQt6.QtWebEngineWidgets import QWebEngineView  # noqa: F401 (before the QApplication)
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from nodehop.config import ConfigManager
    from nodehop.ui import embedded_terminal as et

# Cmd on macOS, Ctrl elsewhere: what the page takes as the text size modifier
MOD = "metaKey" if sys.platform == "darwin" else "ctrlKey"


def spin(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


class TestTerminalPage(unittest.TestCase):
    term = None

    skip_reason = None

    @classmethod
    def setUpClass(cls):
        why = NO_SCREEN and f"needs a screen ({NO_SCREEN})"
        if not why and not et.WEBENGINE_AVAILABLE:
            why = "no QtWebEngine"
        if why:
            if REQUIRED:
                raise RuntimeError(f"NODEHOP_TERMINAL_PAGE=1 but the page cannot run: {why}")
            cls.skip_reason = why  # each test skips (tests/run.py fails a file that ran none)
            return
        cls.cm = ConfigManager.shared()
        cls.cm.save_settings = lambda *a, **kw: None  # the size is kept in memory only
        cls.cm.settings[et.FONT_SETTING] = 15  # saved size from an earlier run
        cls.term = et.EmbeddedTerminalWidget(MagicMock())
        cls.term.resize(800, 400)
        cls.term.show()
        if not spin(lambda: cls.term._page_loaded, 90):
            raise RuntimeError("the terminal page did not load")

    @classmethod
    def tearDownClass(cls):
        if cls.term is not None:
            cls.term.close()
            spin(lambda: False, 0.3)

    def js(self, code):
        box = []
        self.term.web_view.page().runJavaScript(code, box.append)
        self.assertTrue(spin(lambda: box, 10), f"no answer from the page for {code!r}")
        return box[0]

    def page_size(self):
        return self.js("term.options.fontSize")

    def wait_size(self, px):
        spin(lambda: self.page_size() == px, 5)
        self.assertEqual(self.page_size(), px)

    def key(self, key, code, shift=False, mod=True):
        self.js("""(function () {
            var t = document.querySelector('.xterm-helper-textarea');
            t.focus();
            t.dispatchEvent(new KeyboardEvent('keydown', {key: %r, code: %r, %s: %s, shiftKey: %s,
                bubbles: true, cancelable: true}));
            return true;
        })()""" % (key, code, MOD, "true" if mod else "false", "true" if shift else "false"))

    def wheel(self, delta_y, mod=True):
        self.js("""(function () {
            document.querySelector('.xterm-screen').dispatchEvent(new WheelEvent('wheel',
                {deltaY: %d, %s: %s, bubbles: true, cancelable: true}));
            return true;
        })()""" % (delta_y, MOD, "true" if mod else "false"))

    def setUp(self):
        if self.skip_reason:
            self.skipTest(self.skip_reason)
        et.set_terminal_font_px(20)
        self.wait_size(20)

    def test_page_opens_with_the_saved_size(self):
        # setUp has changed the size by now: check the address the page was opened with
        url = self.term.web_view.url().query()
        self.assertIn("size=15", url)

    def test_size_from_nodehop(self):
        et.set_terminal_font_px(24)
        self.wait_size(24)
        et.set_terminal_font_px(100)  # clamped
        self.wait_size(et.FONT_MAX_PX)

    def test_keys(self):
        self.key("-", "Minus")
        self.wait_size(19)
        self.assertEqual(et.terminal_font_px(), 19)  # the page told NodeHop, which keeps it
        self.key("=", "Equal")
        self.key("+", "Equal", shift=True)
        self.wait_size(21)
        self.key("0", "Digit0")
        self.wait_size(et.system_mono_font()[1])
        self.assertNotIn(et.FONT_SETTING, self.cm.settings)

    def test_keys_that_are_not_text_size(self):
        self.key("_", "Minus", shift=True)  # Ctrl+Shift+- still sends ^_ to the shell
        self.key("-", "Minus", mod=False)  # a plain minus is typed
        spin(lambda: False, 0.5)
        self.assertEqual(self.page_size(), 20)

    def test_mouse_wheel(self):
        self.wheel(-120)
        self.wait_size(21)
        self.wheel(120)
        self.wheel(120)
        self.wait_size(19)
        self.wheel(-120, mod=False)  # plain wheel scrolls, size stays
        spin(lambda: False, 0.5)
        self.assertEqual(self.page_size(), 19)

    def test_page_is_not_zoomed(self):
        self.key("=", "Equal")
        self.wait_size(21)
        self.assertEqual(self.term.web_view.zoomFactor(), 1.0)


if __name__ == "__main__":
    unittest.main()
