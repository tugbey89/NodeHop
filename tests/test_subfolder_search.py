"""Search by name in a folder and all its subfolders (Ctrl+F): on this computer, with find on a
server, over SFTP where there is no GNU find, and how the panes show and act on the results."""
import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.sftp_engine import SizeCancelled
from nodehop.ui import file_table
from nodehop.ui.file_table import repeated_names, without_nested
from nodehop.ui.local_pane import LocalPane, _scan_local_dir, _search_local
from nodehop.ui.remote_pane import RemotePane
from tests.test_folder_sizes import local_shell_connection, wait_until


def has_gnu_find():
    if sys.platform == "win32" or not shutil.which("find"):
        return False
    return "GNU" in subprocess.run(["sh", "-c", "find --version"], capture_output=True, text=True).stdout


GNU_FIND = has_gnu_find()

FILES = ["OUTCAR", "run1/OUTCAR", "run1/relax/OUTCAR", "run1/relax/INCAR", "run2/outcar.gz", "run2/notes.txt",
         "run2/.cache/OUTCAR", "run2/a[1]*b.txt", "run2/Şekil.png"]


class TreeTest(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="nodehop_search_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        for f in FILES:
            if sys.platform == "win32" and "*" in f:
                continue
            path = os.path.join(self.root, *f.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("x" * 10)

    def rel(self, entries):
        return sorted(os.path.relpath(e["path"], self.root).replace(os.sep, "/") for e in entries)


class TestHelpers(unittest.TestCase):
    def test_without_nested(self):
        self.assertEqual(without_nested(["/a/b/c", "/a/b", "/a/bc", "/d"]), ["/a/b", "/a/bc", "/d"])
        self.assertEqual(without_nested(["/a/x", "/b/x"]), ["/a/x", "/b/x"])

    def test_repeated_names(self):
        self.assertEqual(repeated_names(["a", "b", "a", "a", "c", "b"]), ["a", "b"])


class TestLocalWalk(TreeTest):
    def search(self, query, hidden=False, root=None, limit=None):
        found = []

        def add(entries):
            found.extend(entries)
            return limit is None or len(found) < limit

        partial = _search_local(root or self.root, query, hidden, add, threading.Event())
        return found, partial

    def test_every_level(self):
        found, partial = self.search("outcar")
        self.assertEqual(self.rel(found), ["OUTCAR", "run1/OUTCAR", "run1/relax/OUTCAR", "run2/outcar.gz"])
        self.assertFalse(partial)
        self.assertEqual(self.rel(self.search("outcar", hidden=True)[0])[-2:], ["run2/.cache/OUTCAR", "run2/outcar.gz"])

    def test_folders_are_found_and_only_the_chosen_root_is_read(self):
        self.assertEqual(self.rel(self.search("relax")[0]), ["run1/relax"])
        self.assertEqual(self.rel(self.search("outcar", root=os.path.join(self.root, "run1"))[0]),
                         ["run1/OUTCAR", "run1/relax/OUTCAR"])

    def test_stops_when_told(self):
        self.assertEqual(len(self.search("outcar", limit=1)[0]), 1)

    @unittest.skipIf(sys.platform == "win32", "links need rights on Windows")
    def test_a_link_to_a_parent_folder_does_not_loop(self):
        os.symlink(self.root, os.path.join(self.root, "run1", "loop"))
        self.assertEqual(len(self.search("outcar")[0]), 4)
        self.assertEqual(self.rel(self.search("loop")[0]), ["run1/loop"])

    def test_missing_folder_is_an_error(self):
        with self.assertRaises(OSError):
            self.search("x", root=os.path.join(self.root, "gone"))


@unittest.skipUnless(GNU_FIND, "needs GNU find")
class TestRemoteFind(TreeTest):
    def setUp(self):
        super().setUp()
        self.conn = local_shell_connection()
        self.conn._lock = threading.RLock()
        self.conn.sftp = MagicMock()
        self.conn.sftp.stat.side_effect = os.stat
        self.conn._search_sftp = MagicMock(side_effect=AssertionError("find should have been enough"))

    def search(self, query, hidden=False, root=None):
        found = []
        partial = self.conn.search_tree(root or self.root, query, lambda e: found.extend(e) or True, show_hidden=hidden)
        return found, partial

    def test_same_as_on_this_computer(self):
        for hidden in (False, True):
            for query in ("outcar", "run", "a[1]*b", "[", "şekil", "nothing like this", ".cache"):
                here = []
                _search_local(self.root, query, hidden, lambda e: here.extend(e) or True, threading.Event())
                found, partial = self.search(query, hidden)
                self.assertEqual(self.rel(found), self.rel(here), (query, hidden))
                self.assertFalse(partial)

    def test_entries_look_like_a_listing(self):
        os.symlink(os.path.join(self.root, "run1"), os.path.join(self.root, "link_dir"))
        os.symlink(os.path.join(self.root, "OUTCAR"), os.path.join(self.root, "link_file"))
        by_name = {e["name"]: e for e in self.search("link_")[0]}
        self.assertTrue(by_name["link_dir"]["is_dir"] and by_name["link_dir"]["is_link"])
        self.assertFalse(by_name["link_file"]["is_dir"])
        self.assertEqual(by_name["link_file"]["size"], 10)  # of the file, not the length of the link
        e = self.search("notes")[0][0]
        self.assertEqual((e["size"], e["is_dir"], e["is_link"]), (10, False, False))
        self.assertTrue(e["permissions"].startswith("-rw"))
        self.assertAlmostEqual(e["mtime"], os.path.getmtime(e["path"]), delta=1.5)

    def test_hidden_folder_can_be_the_root(self):
        self.assertEqual(self.rel(self.search("outcar", root=os.path.join(self.root, "run2", ".cache"))[0]),
                         ["run2/.cache/OUTCAR"])

    def test_names_with_quotes_and_spaces(self):
        odd = os.path.join(self.root, "it's a $(dir); x")
        os.makedirs(odd)
        open(os.path.join(odd, "new\nline 'q'.txt"), "w").close()
        self.assertEqual([e["path"] for e in self.search("line 'q'", root=odd)[0]],
                         [os.path.join(odd, "new\nline 'q'.txt")])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads everything")
    def test_unreadable_subfolder_is_reported(self):
        locked = os.path.join(self.root, "run1", "relax")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        found, partial = self.search("outcar")
        self.assertTrue(partial)
        self.assertEqual(self.rel(found), ["OUTCAR", "run1/OUTCAR", "run2/outcar.gz"])

    def test_missing_folder_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.search("x", root=os.path.join(self.root, "gone"))

    def test_enough_found_stops_find(self):
        self.assertFalse(self.conn.search_tree(self.root, "outcar", lambda e: False))

    def test_cancel(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(self.conn, "_kill_remote_pid"), self.assertRaises(SizeCancelled):
            self.conn._exec_cancellable("sleep 5", 30, cancel, lambda c: True)


class TestWithoutGnuFind(TreeTest):
    """macOS, BusyBox and Windows servers: the folders are read over SFTP."""

    def run_with(self, result, **kw):
        conn = local_shell_connection()
        conn._exec_cancellable = lambda *a: result
        conn.acquire_sftp = lambda: None
        conn.release_sftp = lambda *a, **k: None

        def list_dir(path, show_hidden=False):
            return _scan_local_dir(path, show_hidden)

        conn.list_dir = list_dir
        found = []
        partial = conn.search_tree(self.root, "outcar", lambda e: found.extend(e) or True, **kw)
        return self.rel(found), partial

    def test_fallback(self):
        expected = ["OUTCAR", "run1/OUTCAR", "run1/relax/OUTCAR", "run2/outcar.gz"]
        for result in ((1, "", "find: -printf: unknown primary or operator", 1700000000),
                       (1, "", "find: unrecognized: -printf", 1700000000),
                       (127, "", "env: 'find': No such file or directory", 1700000000),
                       (0, "", "", None)):
            self.assertEqual(self.run_with(result), (expected, False), result)

    def test_cancelled(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(SizeCancelled):
            self.run_with((127, "", "", None), cancel=cancel)


class TestPane(TreeTest):
    def setUp(self):
        super().setUp()
        self.pane = LocalPane(self.root)
        self.pane.show()
        self.addCleanup(self.pane.deleteLater)
        self.addCleanup(self.pane.close)

    def finished(self):
        return self.pane._search is not None and self.pane._search.done and not self.pane._search_tick.isActive()

    def search(self, text, expect=None):
        if not self.pane.filter_container.isVisible():
            self.pane._toggle_filter_bar()
        self.pane.filter_edit.setText(text)
        self.assertTrue(wait_until(self.finished))
        return self.shown()

    def shown(self):
        t = self.pane.table
        return self.rel(t.entry_at_row(r) for r in range(t.rowCount()) if not t.isRowHidden(r))

    def select(self, *rels):
        t = self.pane.table
        t.clearSelection()
        t.setSelectionMode(t.SelectionMode.MultiSelection)
        for r in range(t.rowCount()):
            if self.rel([t.entry_at_row(r)])[0] in rels:
                t.selectRow(r)
        t.setSelectionMode(t.SelectionMode.ExtendedSelection)

    def test_open_folder_and_all_below(self):
        self.pane._toggle_filter_bar()
        self.pane.filter_edit.setText("outcar")
        self.assertEqual(self.shown(), ["OUTCAR"])  # at once, before any folder is read
        self.assertTrue(wait_until(self.finished))
        self.assertEqual(self.shown(), ["OUTCAR", "run1/OUTCAR", "run1/relax/OUTCAR", "run2/outcar.gz"])
        t = self.pane.table
        texts = {t._model.index(r, 0).data(Qt.ItemDataRole.DisplayRole) for r in range(t.rowCount())}
        self.assertIn("OUTCAR", texts)
        self.assertIn("OUTCAR  —  " + os.path.join("run1", "relax"), texts)
        self.assertEqual([t.entry_at_row(r)["_where"] for r in range(3)], ["", "run1", os.path.join("run1", "relax")])
        self.assertIn("and its subfolders", self.pane.footer_label.text())
        self.pane._hide_filter_bar()
        self.assertEqual(self.shown(), ["OUTCAR", "run1", "run2"])

    def test_selected_folder_is_the_start(self):
        self.select("run1")
        self.assertEqual(self.search("outcar"), ["run1/OUTCAR", "run1/relax/OUTCAR"])
        self.assertIn("run1", self.pane.btn_search_scope.text())
        self.select("run1/relax/OUTCAR")  # selecting a result does not change what is searched
        self.assertEqual(self.pane.search_root(), os.path.join(self.root, "run1"))
        self.pane.btn_search_scope.click()  # the whole open folder instead
        self.assertTrue(wait_until(self.finished))
        self.assertEqual(len(self.shown()), 4)

    def test_same_names_are_told_apart_when_sorting(self):
        self.search("outcar")
        self.select("run1/OUTCAR")
        self.pane.table.horizontalHeader().sectionClicked.emit(1)
        self.assertEqual(self.rel(self.pane.table.selected_entries()), ["run1/OUTCAR"])
        self.search("outca")
        self.assertEqual(self.rel(self.pane.table.selected_entries()), ["run1/OUTCAR"])

    def test_refresh_looks_again_and_keeps_the_results(self):
        self.search("outcar")
        os.remove(os.path.join(self.root, "run1", "OUTCAR"))
        open(os.path.join(self.root, "plain.txt"), "w").close()
        self.pane.refresh()
        self.assertEqual(len(self.shown()), 4)  # no flicker while looking
        self.assertTrue(wait_until(self.finished))
        self.assertEqual(self.shown(), ["OUTCAR", "run1/relax/OUTCAR", "run2/outcar.gz"])
        self.pane._hide_filter_bar()
        self.assertEqual(self.shown(), ["OUTCAR", "plain.txt", "run1", "run2"])

    def test_auto_refresh_does_not_search_again(self):
        self.search("outcar")
        job = self.pane._search
        open(os.path.join(self.root, "plain.txt"), "w").close()
        self.pane.auto_refresh = True
        self.pane._on_auto_refresh_timer()
        self.pane.refresh_in_background()
        self.assertTrue(wait_until(lambda: not self.pane._bg_refresh_busy))
        self.assertIs(self.pane._search, job)
        self.pane._hide_filter_bar()  # what was missed is read now
        self.assertIn("plain.txt", self.shown())

    def test_opening_a_found_folder_shows_its_contents(self):
        self.search("relax")
        self.pane._on_entry_activated(self.pane.table.entry_at_row(0))
        self.assertEqual(self.pane.current_path, os.path.join(self.root, "run1", "relax"))
        self.assertEqual(self.shown(), ["run1/relax/INCAR", "run1/relax/OUTCAR"])
        self.assertFalse(self.pane.filter_container.isVisible())
        self.assertEqual(self.pane.filter_edit.text(), "")

    def test_show_in_its_folder(self):
        self.search("incar")
        self.pane.show_in_folder(self.pane.table.entry_at_row(0))
        self.assertEqual(self.pane.current_path, os.path.join(self.root, "run1", "relax"))
        self.assertEqual(self.rel(self.pane.table.selected_entries()), ["run1/relax/INCAR"])

    def test_limit(self):
        with patch.object(file_table, "MAX_SEARCH_RESULTS", 2):
            self.assertEqual(len(self.search("outcar")), 2)
            self.assertIn("only the first 2", self.pane.footer_label.text())

    def test_new_text_stops_the_running_search(self):
        started, cancels = [], []

        def slow(root, query, on_found, cancel):
            started.append(query)
            cancels.append(cancel)
            cancel.wait(10)
            return False

        with patch.object(self.pane, "search_tree", slow):
            self.pane._toggle_filter_bar()
            self.pane.filter_edit.setText("out")
            self.assertTrue(wait_until(lambda: started == ["out"]))
            self.assertIn("searching", self.pane.footer_label.text())
            self.pane.filter_edit.setText("outc")
            self.assertTrue(cancels[0].is_set())
            self.assertTrue(wait_until(lambda: started == ["out", "outc"]))
            self.pane._hide_filter_bar()
            self.assertTrue(cancels[1].is_set())

    def test_results_appear_while_searching(self):
        go = threading.Event()

        def slow(root, query, on_found, cancel):
            on_found([e for e in _scan_local_dir(os.path.join(root, "run1"), False) if query in e["name"].lower()])
            go.wait(10)
            return False

        with patch.object(self.pane, "search_tree", slow):
            self.pane._toggle_filter_bar()
            self.pane.filter_edit.setText("outcar")
            self.assertTrue(wait_until(lambda: self.shown() == ["run1/OUTCAR"]))
            self.assertFalse(self.pane._search.done)
            go.set()
            self.assertTrue(wait_until(self.finished))

    def test_move_of_same_names_is_refused(self):
        dest = os.path.join(self.root, "run2")
        with patch("nodehop.ui.file_table.QMessageBox.warning") as warn, \
                patch.object(self.pane, "_execute_local_move") as move:
            self.pane._move_local_entries([os.path.join(self.root, "OUTCAR"),
                                           os.path.join(self.root, "run1", "OUTCAR")], dest)
            warn.assert_called_once()
            move.assert_not_called()


class TestRemotePane(TreeTest):
    def setUp(self):
        super().setUp()
        self.conn = MagicMock()
        self.conn.is_connected = True
        self.conn.current_site_info = {"host": "h", "username": "u"}
        self.conn.get_home_dir.return_value = "/w"
        listing = [{"name": "sub", "path": "/w/sub", "is_dir": True, "is_link": False, "size": 0, "mtime": 1}]
        self.conn.list_dir_resolved.side_effect = lambda p, show_hidden=False: (p, [dict(e) for e in listing])

        def search_tree(root, query, on_found, show_hidden=False, cancel=None):
            on_found([{"name": "OUTCAR", "path": root.rstrip("/") + f"/{d}/OUTCAR", "is_dir": False, "is_link": False,
                       "size": 1, "mtime": 1, "permissions": "-rw-r--r--"} for d in ("a", "b")])
            return True

        self.conn.search_tree.side_effect = search_tree
        self.pane = RemotePane(self.conn)
        self.pane.set_connected_state(True, "u@h")
        self.pane.navigate_to("/w")
        self.assertTrue(wait_until(lambda: self.pane.table.rowCount() == 1))
        self.pane.show()
        self.pane._toggle_filter_bar()
        self.pane.filter_edit.setText("outcar")
        self.assertTrue(wait_until(lambda: self.pane._results is not None and len(self.pane._results) == 2))
        self.addCleanup(self.pane.deleteLater)
        self.addCleanup(self.pane.close)

    def test_shown(self):
        idx = self.pane.table._model.index
        self.assertEqual(idx(0, 0).data(), "OUTCAR  —  a")
        self.assertEqual(idx(0, 2).data(), "-rw-r--r--")
        self.assertIn("some folders could not be read", self.pane.footer_label.text())

    def test_compress_uses_the_place_of_each_result(self):
        self.conn.exec_command.return_value = (0, "", "")
        self.pane.table.selectAll()
        with patch("nodehop.ui.remote_pane.QInputDialog.getText", return_value=("x.tar.gz", True)):
            self.pane._compress_selected_remote("tar.gz")
        self.assertTrue(wait_until(lambda: self.conn.exec_command.called))
        self.assertTrue(self.conn.exec_command.call_args[0][0].endswith("-- a/OUTCAR b/OUTCAR"))

    def test_disconnect_ends_the_search(self):
        self.pane.set_connected_state(False)
        self.assertEqual((self.pane._results, self.pane.filter_edit.text(), self.pane.table.rowCount()), (None, "", 0))


class TestClosingATab(unittest.TestCase):
    def test_running_searches_are_stopped(self):
        from nodehop.ui.main_window import MainWindow
        win = MainWindow()
        self.addCleanup(win.close)
        s = win.session
        jobs = []
        for pane in (s.local_pane, s.remote_pane, s.host_pane):
            pane._search = file_table._Search("/", "x", False)
            jobs.append(pane._search)
        s.shutdown()
        self.assertTrue(all(job.cancel.is_set() for job in jobs))


class TestTransfersOfSameNames(unittest.TestCase):
    def test_download_is_refused(self):
        from nodehop.ui.main_window import MainWindow
        s = MagicMock()
        s.uses_host = False
        with tempfile.TemporaryDirectory() as td:
            entries = [{"name": "OUTCAR", "path": f"/w/{d}/OUTCAR", "is_dir": False, "size": 1} for d in "ab"]
            MainWindow._handle_download(MagicMock(), entries, td, s)
            s.local_pane.warn_same_names.assert_called_once()
            s.worker.add_transfer.assert_not_called()
            MainWindow._handle_download(MagicMock(), entries[:1], td, s)
            s.worker.add_transfer.assert_called_once()

    def test_upload_is_refused(self):
        from nodehop.ui.main_window import MainWindow
        pane = MagicMock()
        entries = [{"name": "OUTCAR", "path": f"/w/{d}/OUTCAR", "is_dir": False, "size": 1} for d in "ab"]
        with patch("nodehop.ui.main_window.run_async") as run:
            MainWindow._send_after_check(MagicMock(), "upload", entries, "/dest", MagicMock(), MagicMock(), pane)
            pane.warn_same_names.assert_called_once()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
