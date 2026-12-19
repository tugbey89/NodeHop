"""Folder sizes calculated on request: du on the server, a walk on this computer, and how the
Size column shows them (calculating, out of date, partly unreadable, failed)."""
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
from unittest.mock import MagicMock

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.sftp_engine import SftpConnection, SizeCancelled, parse_du_output
from nodehop.ui.local_pane import LocalPane, _local_dir_size
from nodehop.ui.remote_pane import RemotePane
from nodehop.utils.formatters import format_time

HAS_GNU_DU = shutil.which("du") is not None and sys.platform.startswith("linux")


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def make_tree(root):
    """root/a: 1000 + 2000 bytes (one in a subfolder), root/b: 500 bytes. Returns file bytes per folder."""
    os.makedirs(os.path.join(root, "a", "deep"))
    os.makedirs(os.path.join(root, "b"))
    with open(os.path.join(root, "a", "x.bin"), "wb") as f:
        f.write(b"x" * 1000)
    with open(os.path.join(root, "a", "deep", "y.bin"), "wb") as f:
        f.write(b"y" * 2000)
    with open(os.path.join(root, "b", "z.bin"), "wb") as f:
        f.write(b"z" * 500)
    return {"a": 3000, "b": 500}


def age_tree(root, when):
    """Set the time of ``root`` and everything in it."""
    for folder, _dirs, files in os.walk(root, topdown=False):
        for f in files:
            os.utime(os.path.join(folder, f), (when, when))
        os.utime(folder, (when, when))


class LocalShellChannel:
    """A paramiko-like channel that runs the command in a local shell (a stand-in server)."""

    def __init__(self):
        self.proc = None
        self.closed = False
        self._out = b""
        self._err = b""
        self._lock = threading.Lock()

    def settimeout(self, _t):
        pass

    def exec_command(self, cmd):
        self.proc = subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for stream, attr in ((self.proc.stdout, "_out"), (self.proc.stderr, "_err")):
            threading.Thread(target=self._pump, args=(stream, attr), daemon=True).start()

    def _pump(self, stream, attr):
        for chunk in iter(lambda: stream.read1(65536), b""):
            with self._lock:
                setattr(self, attr, getattr(self, attr) + chunk)

    def _take(self, attr):
        with self._lock:
            data = getattr(self, attr)
            setattr(self, attr, b"")
        return data

    def recv_ready(self):
        with self._lock:
            return bool(self._out)

    def recv_stderr_ready(self):
        with self._lock:
            return bool(self._err)

    def recv(self, _n):
        return self._take("_out")

    def recv_stderr(self, _n):
        return self._take("_err")

    def exit_status_ready(self):
        if self.proc.poll() is None:
            return False
        time.sleep(0.05)  # let the pumps pick up the last output
        return True

    def recv_exit_status(self):
        return self.proc.wait()

    def close(self):
        self.closed = True


def local_shell_connection():
    """An SftpConnection whose commands run in a local shell instead of over SSH."""
    conn = SftpConnection.__new__(SftpConnection)
    conn.channels = []
    transport = MagicMock()
    transport.is_active.return_value = True
    conn.is_connected = True
    conn.get_transport = lambda: transport

    def open_session(_timeout=30, _trans=None):
        ch = LocalShellChannel()
        conn.channels.append(ch)
        return ch

    def exec_command(cmd, timeout=30):
        p = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr

    conn.open_session = open_session
    conn.exec_command = exec_command
    return conn


class TestParseDuOutput(unittest.TestCase):

    def test_sizes_partial_and_missing(self):
        out = "12345\t/work/a\n678\t/work/b\n"
        err = ("du: cannot read directory '/work/a/locked': Permission denied\n"
               "du: cannot access '/work/gone': No such file or directory\n")
        res = parse_du_output(out, err, ["/work/a", "/work/b", "/work/gone"])
        self.assertEqual(res["/work/a"]["bytes"], 12345)
        self.assertTrue(res["/work/a"]["partial"])  # the error is about something inside it
        self.assertIn("Permission denied", res["/work/a"]["error"])
        self.assertEqual(res["/work/b"], {"bytes": 678, "partial": False, "approx": False, "error": ""})
        self.assertIsNone(res["/work/gone"]["bytes"])
        self.assertIn("No such file", res["/work/gone"]["error"])

    def test_similar_names_are_not_mixed_up(self):
        err = "du: cannot read directory '/work/a2/x': Permission denied\n"
        res = parse_du_output("1\t/work/a\n2\t/work/a2\n", err, ["/work/a", "/work/a2"])
        self.assertFalse(res["/work/a"]["partial"])
        self.assertTrue(res["/work/a2"]["partial"])
        # GNU du quotes with ‘…’ in UTF-8 locales, BSD du writes "du: /path: ..."
        self.assertTrue(parse_du_output("1\t/w/a\n", "du: ‘/w/a/x’: denied", ["/w/a"])["/w/a"]["partial"])
        self.assertTrue(parse_du_output("1\t/w/a\n", "du: /w/a/x: denied", ["/w/a"])["/w/a"]["partial"])

    def test_subfolders_listed_by_du_d(self):
        out = "100\t/w/a/sub/deeper\n300\t/w/a/sub\n50\t/w/a/locked\n900\t/w/a\n"
        err = "du: cannot read directory '/w/a/locked/x': Permission denied\n"
        res = parse_du_output(out, err, ["/w/a"])
        self.assertEqual(res["/w/a"]["bytes"], 900)
        self.assertTrue(res["/w/a"]["partial"])
        self.assertNotIn("child", res["/w/a"])
        self.assertEqual(res["/w/a/sub"], {"bytes": 300, "partial": False, "approx": False, "error": "",
                                           "child": True})
        self.assertEqual(res["/w/a/sub/deeper"]["bytes"], 100)
        self.assertTrue(res["/w/a/locked"]["partial"])  # the unreadable folder is inside it
        self.assertTrue(res["/w/a/locked"]["child"])

    def test_falls_back_when_du_has_no_byte_option(self):
        conn = SftpConnection.__new__(SftpConnection)
        calls = []

        def fake_exec(cmd, timeout, cancel):
            calls.append(cmd)
            if "-bDl" in cmd:
                return 1, "", "du: illegal option -- b\nusage: du [-H | -L | -P] ...\n", None
            return 0, "8\t/w/a\n", "", 1700000000

        conn._exec_cancellable = fake_exec
        res = conn.dir_sizes(["/w/a"])
        self.assertEqual(len(calls), 2)
        self.assertIn("du -kH -d 3", calls[1])
        self.assertEqual(res["/w/a"]["since"], 1700000000)
        self.assertEqual(res["/w/a"]["bytes"], 8192)
        self.assertTrue(res["/w/a"]["approx"])
        self.assertNotIn("newest", res["/w/a"])  # such a du cannot tell

    def test_newest_change_from_du_time(self):
        out = "300\t1700000500\t/w/a/sub\n900\t1700000500\t/w/a\n5\t?\t/w/b\n"
        res = parse_du_output(out, "", ["/w/a", "/w/b"], times=True)
        self.assertEqual((res["/w/a"]["bytes"], res["/w/a"]["newest"]), (900, 1700000500))
        self.assertEqual(res["/w/a/sub"]["newest"], 1700000500)
        self.assertEqual(res["/w/b"]["bytes"], 5)
        self.assertNotIn("newest", res["/w/b"])

    def test_kib_from_non_gnu_du(self):
        res = parse_du_output("4\t/w/a\n", "", ["/w/a"], unit=1024)
        self.assertEqual(res["/w/a"]["bytes"], 4096)
        self.assertTrue(res["/w/a"]["approx"])


@unittest.skipUnless(HAS_GNU_DU, "needs GNU du")
class TestDuOnServer(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nodehop_du_")
        self.files = make_tree(self.root)
        self.conn = local_shell_connection()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_sizes_of_several_folders(self):
        a, b = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        os.symlink(a, os.path.join(self.root, "link_to_a"))
        link = os.path.join(self.root, "link_to_a")
        missing = os.path.join(self.root, "missing")
        res = self.conn.dir_sizes([a, b, link, missing])
        # du -b also counts the folders themselves (a few KB each)
        self.assertGreaterEqual(res[a]["bytes"], self.files["a"])
        self.assertLess(res[a]["bytes"], self.files["a"] + 3 * 65536)
        self.assertGreaterEqual(res[b]["bytes"], self.files["b"])
        self.assertLess(res[b]["bytes"], res[a]["bytes"])
        self.assertEqual(res[link]["bytes"], res[a]["bytes"])  # a folder given as a symlink is measured
        self.assertFalse(res[a]["partial"])
        deep = os.path.join(a, "deep")
        self.assertTrue(res[deep]["child"])  # subfolders come with the same du run
        self.assertGreaterEqual(res[deep]["bytes"], 2000)
        self.assertLess(res[deep]["bytes"], res[a]["bytes"])
        self.assertAlmostEqual(res[a]["since"], time.time(), delta=60)  # the server's clock
        self.assertIsNone(res[missing]["bytes"])
        self.assertTrue(res[missing]["error"])

    def test_paths_with_spaces_and_quotes(self):
        odd = os.path.join(self.root, "it's a folder")
        os.makedirs(odd)
        with open(os.path.join(odd, "f"), "wb") as f:
            f.write(b"q" * 4321)
        res = self.conn.dir_sizes([odd])
        self.assertGreaterEqual(res[odd]["bytes"], 4321)

    def test_newest_change_inside(self):
        a = os.path.join(self.root, "a")
        age_tree(a, 1700000000)
        os.utime(os.path.join(a, "deep", "y.bin"), (1700000500, 1700000500))  # a growing output file
        res = self.conn.dir_sizes([a])
        self.assertEqual(os.stat(a).st_mtime, 1700000000)
        self.assertEqual(res[a]["newest"], 1700000500)
        self.assertEqual(res[os.path.join(a, "deep")]["newest"], 1700000500)

    def test_depth_limit(self):
        a = os.path.join(self.root, "a")
        os.makedirs(os.path.join(a, "deep", "l2", "l3", "l4"))
        res = self.conn.dir_sizes([a])
        self.assertIn(os.path.join(a, "deep", "l2", "l3"), res)
        self.assertNotIn(os.path.join(a, "deep", "l2", "l3", "l4"), res)

    def test_server_time_is_read(self):
        code, out, err, since = self.conn._exec_cancellable("echo hi", 10, None)
        self.assertEqual((code, out, err), (0, "hi\n", ""))
        self.assertAlmostEqual(since, time.time(), delta=60)

    def test_batches(self):
        a, b = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        self.conn.DU_BATCH = 1
        res = self.conn.dir_sizes([a, b])
        self.assertEqual(len(self.conn.channels), 2)
        self.assertIsNotNone(res[a]["bytes"])
        self.assertIsNotNone(res[b]["bytes"])

    def test_stop_kills_the_command_on_the_server(self):
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        started = time.monotonic()
        with self.assertRaises(SizeCancelled):
            self.conn._exec_cancellable("sleep 30", 60, cancel)
        self.assertLess(time.monotonic() - started, 5)
        proc = self.conn.channels[0].proc
        self.assertIsNotNone(proc.wait(timeout=5))  # killed by its PID, not left running

    def test_timeout_kills_the_command_too(self):
        with self.assertRaises(TimeoutError):
            self.conn._exec_cancellable("sleep 30", 1, None)
        self.assertIsNotNone(self.conn.channels[0].proc.wait(timeout=5))


class TestLocalFolderSize(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nodehop_lsize_")
        self.files = make_tree(self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_walk_counts_files_and_skips_symlinked_folders(self):
        a = os.path.join(self.root, "a")
        if hasattr(os, "symlink"):
            try:
                os.symlink(os.path.join(self.root, "b"), os.path.join(a, "link_to_b"))
            except OSError:
                pass
        res = _local_dir_size(a, threading.Event())
        link_size = os.lstat(os.path.join(a, "link_to_b")).st_size if os.path.lexists(
            os.path.join(a, "link_to_b")) else 0
        self.assertEqual(res[a]["bytes"], self.files["a"] + link_size)
        self.assertFalse(res[a]["partial"])
        self.assertNotIn("child", res[a])
        deep = os.path.join(a, "deep")
        self.assertEqual(res[deep]["bytes"], 2000)
        self.assertTrue(res[deep]["child"])

    def test_walk_depth_limit(self):
        a = os.path.join(self.root, "a")
        l4 = os.path.join(a, "deep", "l2", "l3", "l4")
        os.makedirs(l4)
        with open(os.path.join(l4, "f"), "wb") as f:
            f.write(b"f" * 70)
        res = _local_dir_size(a, threading.Event())
        self.assertEqual(res[os.path.join(a, "deep", "l2", "l3")]["bytes"], 70)
        self.assertNotIn(l4, res)
        self.assertEqual(res[a]["bytes"], 3070)

    def test_walk_finds_the_newest_change(self):
        a = os.path.join(self.root, "a")
        l4 = os.path.join(a, "deep", "l2", "l3", "l4")
        os.makedirs(l4)
        with open(os.path.join(l4, "f"), "wb") as f:
            f.write(b"f")
        age_tree(a, 1700000000)
        os.utime(os.path.join(l4, "f"), (1700000500, 1700000500))  # below the listed levels
        res = _local_dir_size(a, threading.Event())
        self.assertEqual(res[a]["newest"], 1700000500)
        self.assertEqual(res[os.path.join(a, "deep")]["newest"], 1700000500)
        os.utime(l4, (1700000900, 1700000900))  # a folder's own time counts as well
        self.assertEqual(_local_dir_size(a, threading.Event())[a]["newest"], 1700000900)

    def test_missing_folder_and_stop(self):
        nope = os.path.join(self.root, "nope")
        res = _local_dir_size(nope, threading.Event())
        self.assertIsNone(res[nope]["bytes"])
        stopped = threading.Event()
        stopped.set()
        self.assertIsNone(_local_dir_size(self.root, stopped))

    def test_local_pane_shows_sizes(self):
        pane = LocalPane(self.root)
        try:
            self.assertTrue(wait_until(lambda: len(pane.table.entries) == 2))
            pane.calculate_dir_sizes(pane.table.entries)
            self.assertTrue(wait_until(lambda: not pane._dir_size_pending))
            by_name = {e["name"]: e for e in pane.table.entries}
            self.assertEqual(by_name["a"]["_dir_size"], 3000)
            self.assertEqual(pane._dir_size_text(by_name["b"]), "500 B")
            pane.navigate_to(os.path.join(self.root, "a"))  # inside: its subfolder is known already
            self.assertTrue(wait_until(lambda: [e["name"] for e in pane.table.entries if e["is_dir"]] == ["deep"]))
            self.assertEqual(pane._dir_size_text(pane.table.entries[0] if pane.table.entries[0]["is_dir"]
                                                 else pane.table.entries[1]), "1.95 KB")
        finally:
            pane.close()


class TestRemotePaneSizes(unittest.TestCase):

    def setUp(self):
        self.conn = MagicMock()
        self.conn.is_connected = True
        self.conn.current_site_info = {"username": "alice", "host": "cluster.edu", "port": 22}
        self.release = threading.Event()
        self.release.set()

        def dir_sizes(paths, timeout=3600, cancel=None):
            while not self.release.wait(0.02):
                if cancel is not None and cancel.is_set():
                    raise SizeCancelled("Stopped.")
            table = {"/work/big": {"bytes": 5 * 1024 ** 3, "partial": False, "approx": False, "error": "",
                                   "newest": 90000},
                     "/work/small": {"bytes": 2048, "partial": True, "approx": False,
                                     "error": "du: cannot read directory '/work/small/x': Permission denied"},
                     "/work/locked": {"bytes": None, "partial": False, "approx": False,
                                      "error": "du: cannot read directory '/work/locked': Permission denied"}}
            res = {p: dict(table[p], since=1000) for p in paths}
            if "/work/big" in paths:  # du -d also lists the subfolders
                res["/work/big/run1"] = {"bytes": 3 * 1024 ** 3, "partial": False, "approx": False,
                                         "error": "", "child": True, "since": 1000}
            return res

        self.conn.dir_sizes.side_effect = dir_sizes
        self.pane = RemotePane(self.conn)
        self.pane.set_connected_state(True, "cluster.edu")
        self.pane.current_path = "/work"
        self.entries = lambda mtime=100: [
            {"name": "small", "path": "/work/small", "is_dir": True, "is_link": False, "size": 0, "mtime": mtime},
            {"name": "big", "path": "/work/big", "is_dir": True, "is_link": False, "size": 0, "mtime": 100},
            {"name": "locked", "path": "/work/locked", "is_dir": True, "is_link": False, "size": 0, "mtime": 100},
            {"name": "other", "path": "/work/other", "is_dir": True, "is_link": False, "size": 0, "mtime": 100},
            {"name": "job.sh", "path": "/work/job.sh", "is_dir": False, "is_link": False, "size": 42, "mtime": 100},
        ]
        self.pane.populate(self.entries(), "/")

    def tearDown(self):
        self.release.set()
        self.pane.close()

    def by_name(self):
        return {e["name"]: e for e in self.pane.table.entries}

    def size_cell(self, name, role=Qt.ItemDataRole.DisplayRole, col=1):
        table = self.pane.table
        for r in range(table.rowCount()):
            if table.entry_at_row(r)["name"] == name:
                return table.model().index(r, col).data(role)
        raise KeyError(name)

    def calculate(self, names):
        e = self.by_name()
        self.pane.calculate_dir_sizes([e[n] for n in names])

    def test_nothing_is_calculated_until_asked(self):
        self.assertFalse(self.conn.dir_sizes.called)
        self.assertEqual(self.size_cell("big"), "")
        self.assertEqual(self.size_cell("job.sh"), "42 B")

    def test_calculating_then_shown(self):
        self.release.clear()
        self.calculate(["big", "small", "locked"])
        self.assertEqual(self.size_cell("big"), "calculating…")
        self.assertIn("du", self.size_cell("big", Qt.ItemDataRole.ToolTipRole))
        self.calculate(["big"])  # already running: not asked twice
        self.release.set()
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.assertEqual(self.conn.dir_sizes.call_count, 1)
        self.assertEqual(self.size_cell("big"), "5.00 GB")
        self.assertEqual(self.size_cell("small"), "≥ 2.00 KB")  # partly unreadable
        self.assertIn("at least", self.size_cell("small", Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(self.size_cell("locked"), "?")
        self.assertIn("Permission denied", self.size_cell("locked", Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(self.size_cell("other"), "")
        self.assertIn("just now", self.size_cell("big", Qt.ItemDataRole.ToolTipRole))

    def test_sorting_and_footer_use_the_sizes(self):
        self.calculate(["big", "small"])
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        table = self.pane.table
        table._on_header_clicked(1)
        table._on_header_clicked(1)  # largest first
        order = [table.entry_at_row(r)["name"] for r in range(table.rowCount())]
        self.assertEqual(order[:2], ["big", "small"])
        self.assertEqual(order[-1], "job.sh")  # files stay after the folders
        table.selectRow(order.index("big"))
        self.pane._update_footer()
        self.assertIn("5.00 GB", self.pane.footer_label.text())

    def test_modified_shows_and_sorts_by_the_newest_change_inside(self):
        table = self.pane.table
        last = table.columnCount() - 1
        tip = Qt.ItemDataRole.ToolTipRole
        order = lambda: [table.entry_at_row(r)["name"] for r in range(table.rowCount())]
        self.assertEqual(self.size_cell("big", col=last), format_time(100))
        self.assertIsNone(self.size_cell("big", tip, col=last))
        table._on_header_clicked(last)
        table._on_header_clicked(last)  # newest first
        self.assertNotEqual(order()[0], "big")
        self.calculate(["big", "small"])
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.assertEqual(order()[0], "big")  # sorted again by itself
        self.assertEqual(self.size_cell("big", col=last), format_time(90000))
        self.assertIn(format_time(100), self.size_cell("big", tip, col=last))  # its own date
        self.assertEqual(self.size_cell("small", col=last), format_time(100))  # newest not known
        self.pane.populate(self.entries(), "/")  # kept over a refresh, and not a change by itself
        self.assertEqual(order()[0], "big")
        self.assertEqual(self.size_cell("big"), "5.00 GB")
        self.assertFalse(self.pane.apply_listing_if_changed(self.entries(), "/"))
        later = self.entries()
        later[1]["mtime"] = 200000  # something was added to 'big' after it was measured
        self.pane.populate(later, "/")
        self.assertEqual(self.size_cell("big", col=last), format_time(200000))
        self.pane.reset_dir_sizes()
        self.pane.populate(self.entries(), "/")
        self.assertEqual(self.size_cell("big", col=last), format_time(100))

    def test_changed_folder_is_marked_out_of_date(self):
        self.calculate(["small", "big"])
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.pane.populate(self.entries(), "/")  # a refresh, nothing changed
        self.assertEqual(self.size_cell("big"), "5.00 GB")
        self.pane.populate(self.entries(mtime=200), "/")  # something was added to 'small'
        self.assertTrue(self.size_cell("small").startswith("~ "))
        self.assertIn("changed since", self.size_cell("small", Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(self.size_cell("big"), "5.00 GB")
        self.calculate(["small"])  # calculating again clears the mark
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.assertEqual(self.size_cell("small"), "≥ 2.00 KB")

    def test_subfolders_known_after_measuring_the_folder(self):
        self.calculate(["big"])
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.pane.current_path = "/work/big"
        run1 = lambda mtime: [{"name": "run1", "path": "/work/big/run1", "is_dir": True, "is_link": False,
                               "size": 0, "mtime": mtime}]
        self.pane.populate(run1(500), "/work")  # last changed before du ran
        self.assertEqual(self.size_cell("run1"), "3.00 GB")
        self.pane.populate(run1(1500), "/work")  # changed after du ran
        self.assertEqual(self.size_cell("run1"), "~ 3.00 GB")
        self.assertIn("changed since", self.size_cell("run1", Qt.ItemDataRole.ToolTipRole))

    def test_stop(self):
        self.release.clear()
        self.calculate(["big"])
        self.assertTrue(self.pane._dir_size_cancels)
        self.pane.stop_dir_sizes()
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.assertEqual(self.size_cell("big"), "")
        self.assertFalse(self.pane._dir_size_cancels)

    def test_sizes_are_per_server(self):
        self.calculate(["big"])
        self.assertTrue(wait_until(lambda: not self.pane._dir_size_pending))
        self.pane.set_connected_state(False)
        self.pane.set_connected_state(True, "cluster.edu")  # reconnect to the same server: kept
        self.pane.populate(self.entries(), "/")
        self.assertEqual(self.size_cell("big"), "5.00 GB")
        self.conn.current_site_info = {"username": "alice", "host": "other.edu", "port": 22}
        self.pane.set_connected_state(True, "other.edu")
        self.pane.populate(self.entries(), "/")
        self.assertEqual(self.size_cell("big"), "")

    def test_menu_actions(self):
        from PyQt6.QtWidgets import QMenu
        menu = QMenu()
        self.pane.build_context_menu(menu, [self.by_name()["big"], self.by_name()["job.sh"]])
        texts = [a.text() for a in menu.actions()]
        self.assertIn("Calculate folder size", texts)
        self.assertIn("Calculate sizes of all folders here", texts)
        self.assertNotIn("Stop calculating sizes", texts)
        menu2 = QMenu()
        self.pane.build_context_menu(menu2, [self.by_name()["job.sh"]])
        self.assertNotIn("Calculate folder size", [a.text() for a in menu2.actions()])


if __name__ == "__main__":
    unittest.main()
