"""nodehop --send FILE: taking files from other programs and asking where to put them."""
import ntpath
import os
import posixpath
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NODEHOP_CONFIG_DIR", tempfile.mkdtemp(prefix="nodehop_test_"))

try:
    from PyQt6 import QtWebEngineWidgets  # noqa: F401 - before the application
except ImportError:
    pass
from PyQt6.QtWidgets import QApplication, QWidget

from nodehop import handoff, places
from nodehop.ui import main_window
from nodehop.ui.send_dialog import SendDialog

app = QApplication.instance() or QApplication([])
TREE = {"/home/me": ["runs/", "POSCAR"], "/home/me/runs": ["a/", "B/"], "/home/me/runs/a": []}


def wait_until(check, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if check():
            return True
        time.sleep(0.01)
    return False


def session(name):
    def listing(path, show_hidden=False):
        path = posixpath.normpath(path)
        if path not in TREE:
            raise OSError("no such folder")
        return path, [{"name": n.rstrip("/"), "is_dir": n.endswith("/")} for n in TREE[path]]
    return SimpleNamespace(
        conn=SimpleNamespace(is_connected=True, list_dir_resolved=listing), closed=False, workspace=QWidget(),
        site={"name": name, "username": "me", "host": name + ".edu"},
        remote_pane=SimpleNamespace(current_path="/home/me", home_path=lambda: "/home/me"))


class Window(QWidget):
    def __init__(self, sessions):
        super().__init__()
        self.sessions = sessions
        self.session = sessions[-1] if sessions else None
        self.session_tabs = mock.Mock()
        self.uploads = []

    def _handle_upload(self, files, folder, s):
        self.uploads.append((files, folder, s))


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nodehop_test_")
        self.file = os.path.join(self.dir, "POSCAR")
        with open(self.file, "w") as f:
            f.write("x" * 20)

    def test_arguments(self):
        self.assertIsNone(handoff.take_files(["main.py", "--self-test"]))
        argv = ["main.py", "--send", "--", self.file, "/no/such/file"]
        self.assertEqual(handoff.take_files(argv), [self.file])
        self.assertEqual(argv, ["main.py"])

    def test_running_window_takes_the_files(self):
        self.assertFalse(handoff.give_to_running([self.file]))  # nobody there
        got = []
        receiver = handoff.Receiver(got.append)
        self.addCleanup(receiver.close)
        self.assertTrue(receiver.listening)
        self.assertFalse(handoff.Receiver(got.append).listening)  # a second NodeHop leaves it to the first
        import subprocess
        import sys
        code = ("import sys; from PyQt6.QtCore import QCoreApplication; a = QCoreApplication([]); from nodehop import handoff; "
                "sys.exit(0 if handoff.give_to_running(sys.argv[1:]) else 3)")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.Popen([sys.executable, "-c", code, self.file, "/no/such/file"], cwd=root)
        self.assertTrue(wait_until(lambda: p.poll() is not None, 20))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(got, [[self.file]])

    def test_dialog_sends_only_after_the_button(self):
        a, b = session("alpha"), session("beta")
        w = Window([a, b])
        d = SendDialog(w, [self.file])
        self.assertEqual(d.server_box.currentText(), "beta  (me@beta.edu)")  # the tab being looked at
        self.assertTrue(wait_until(d.btn_send.isEnabled))
        self.assertIn("Already in this folder", d.note.text())
        self.assertEqual([d.list.item(i).text() for i in range(d.list.count())], ["..", "runs"])
        d._enter(d.list.item(1))
        self.assertFalse(d.btn_send.isEnabled())  # not before the folder is there
        self.assertTrue(wait_until(d.btn_send.isEnabled))
        self.assertEqual(d.folder, "/home/me/runs")
        d.path_edit.setText("/home/me/runs/a")
        self.assertFalse(d.btn_send.isEnabled())  # typed, not opened
        d.open_folder("~/runs/a")
        self.assertTrue(wait_until(d.btn_send.isEnabled))
        self.assertEqual(w.uploads, [])
        d.name_edit.setText("a/b")
        self.assertFalse(d.btn_send.isEnabled())
        d.name_edit.setText("POSCAR_2")
        d.btn_send.click()
        (files, folder, s), = w.uploads
        self.assertEqual((os.path.basename(files[0]), folder, s), ("POSCAR_2", "/home/me/runs/a", b))
        with open(files[0]) as f:
            self.assertEqual(len(f.read()), 20)

    def test_wrong_folder_and_late_connection(self):
        s = session("alpha")
        s.conn.is_connected = False
        w = Window([s])
        d = SendDialog(w, [self.file])
        self.assertFalse(d.btn_send.isEnabled())
        self.assertIn("Connect to a server", d.note.text())
        s.conn.is_connected = True
        self.assertTrue(wait_until(d.btn_send.isEnabled))
        d.open_folder("/nowhere")
        self.assertTrue(wait_until(lambda: "no such folder" in d.note.text()))
        self.assertFalse(d.btn_send.isEnabled())
        d.reject()
        self.assertEqual(w.uploads, [])

    def test_show_arguments_and_the_running_window(self):
        argv = ["main.py", "--show", "A B:/r/POSCAR", "--server", "me@h:22"]
        self.assertEqual(handoff.take_show(argv), ["A B:/r/POSCAR", "me@h:22"])
        self.assertEqual(argv, ["main.py"])
        self.assertIsNone(handoff.take_show(["main.py", "--show"]))
        got = []
        receiver = handoff.Receiver(got.append, None, lambda *a: got.append(a))
        self.addCleanup(receiver.close)
        import subprocess
        import sys
        code = ("import sys; from PyQt6.QtCore import QCoreApplication; a = QCoreApplication([]); from nodehop import handoff; "
                "sys.exit(0 if handoff.give_to_running(show=sys.argv[1:]) else 3)")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.Popen([sys.executable, "-c", code, "T:/r/POSCAR", ""], cwd=root)
        self.assertTrue(wait_until(lambda: p.poll() is not None, 20))
        self.assertEqual((p.returncode, got), (0, [("T:/r/POSCAR", "")]))


class PlacesTest(unittest.TestCase):
    def setUp(self):
        from nodehop import sftp_engine
        cfg = sftp_engine.paramiko.SSHConfig.from_text("Host alpha\n  HostName 10.0.0.7\n  User me\n  Port 2222\n")
        p = mock.patch.object(sftp_engine, "load_ssh_config", lambda *_a: cfg)
        p.start()
        self.addCleanup(p.stop)

    def test_places_and_machines(self):
        self.assertEqual(places.split_place("My site:/r/a/../POSCAR"), ("My site", "/r/POSCAR"))
        self.assertEqual(places.split_place(self_file := os.path.abspath(__file__)), ("", self_file))
        for bad in ("", "POSCAR", "x:POSCAR", ":/r", "a:/r\nb"):
            self.assertIsNone(places.split_place(bad), bad)
        alias = {"name": "UHeM/A", "host": "alpha"}
        self.assertEqual(places.server_text(alias), "me@10.0.0.7:2222")
        self.assertTrue(places.is_site({"host": "10.0.0.7", "username": "me", "port": 2222}, "x", places.parse_server("alpha")))
        self.assertFalse(places.is_site({"host": "10.0.0.7", "username": "you", "port": 2222}, "x", places.parse_server("alpha")))
        self.assertTrue(places.is_site(alias, "UHeM-A", None))

    def window(self, connected=True):
        from nodehop.ui.main_window import MainWindow
        shown, connects = [], []

        def one(name, host, up):
            return SimpleNamespace(
                conn=SimpleNamespace(is_connected=up), site={"name": name, "host": host, "username": "me", "port": 22}, closed=False,
                uses_host=False, workspace=name, remote_pane=SimpleNamespace(show_file=lambda p: shown.append((name, p))),
                local_pane=SimpleNamespace(show_file=lambda p: shown.append(("here", p))))
        a, b = one("Lab A", "a.edu", connected), one("Lab B", "b.edu", connected)
        w = SimpleNamespace(session=a, sessions=[a, b], session_tabs=mock.Mock(), cfg=SimpleNamespace(sites=[a.site, b.site]),
                            _come_forward=lambda: None, connect_to_site=connects.append)
        return (lambda *args: MainWindow.show_place(w, *args)), shown, connects

    def test_the_right_tab_shows_the_file(self):
        show, shown, _ = self.window()
        show("other name:/r/POSCAR", "me@b.edu:22")
        show("Lab B:/r/POSCAR", "")
        show("Lab B:/r/POSCAR", "me@10.9.9.9:22")  # an address NodeHop knows by another name
        show(os.path.abspath(__file__), "")
        self.assertEqual(shown, [("Lab B", "/r/POSCAR")] * 3 + [("here", os.path.abspath(__file__))])

    def test_a_site_with_one_letter_is_no_windows_drive(self):
        with mock.patch.object(places.os, "path", ntpath):
            self.assertEqual(places.split_place("B:/r/POSCAR", on_server=True), ("B", "/r/POSCAR"))
            self.assertEqual(places.split_place("B:/r/POSCAR"), ("", "B:\\r\\POSCAR"))

    def test_nothing_is_connected_without_a_yes(self):
        show, shown, connects = self.window(connected=False)
        Box = main_window.QMessageBox
        with mock.patch.object(Box, "question", return_value=Box.StandardButton.No):
            show("B:/r/POSCAR", "me@b.edu:22")
        self.assertEqual(connects, [])
        with mock.patch.object(Box, "question", return_value=Box.StandardButton.Yes):
            show("B:/r/POSCAR", "me@b.edu:22")
        self.assertEqual([(c["name"], c["remote_dir"]) for c in connects], [("Lab B", "/r")])
        with mock.patch.object(Box, "information") as info:
            show("X:/r/POSCAR", "me@x.edu:22")
        self.assertEqual((info.call_count, shown), (1, []))

    def test_an_unknown_server_is_asked_for(self):
        show, shown, _ = self.window()
        with mock.patch.object(main_window.QInputDialog, "getItem", return_value=("2. Lab B", True)) as ask:
            show("X:/r/POSCAR", "me@x.edu:22")
        self.assertEqual((ask.call_args.args[3], shown), (["1. Lab A", "2. Lab B"], [("Lab B", "/r/POSCAR")]))


if __name__ == "__main__":
    unittest.main()
