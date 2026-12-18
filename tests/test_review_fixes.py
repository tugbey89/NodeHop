"""Fixes from a review for bugs and bottlenecks: replacing a remote file never loses it, a big
transfer queue stays fast, slow local folders do not freeze the window, ended SLURM jobs are
checked with one sacct, deleted imported sites stay deleted, and the terminal text size."""
import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from nodehop import config as cfg_mod
from nodehop import transfer_manager as tm
from nodehop.sftp_engine import SftpConnection, replace_remote_file
from nodehop.ui import async_utils, embedded_terminal as et, local_pane as lp, process_monitor as pm
from nodehop.ui import slurm_monitor as sm
from nodehop.ui.file_editor_dialog import _write_to


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


# ----------------------------------------------------------------------------- remote replace
class _File:
    def __init__(self, fs, path):
        self.fs, self.path = fs, path
        fs[path] = b""

    def set_pipelined(self, _v):
        pass

    def write(self, data):
        self.fs[self.path] += data

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        pass


class _Attr:
    def __init__(self, n):
        self.st_size, self.st_mode = n, stat.S_IFREG | 0o644


class _Prefix:
    """``x in _Prefix(p)``: x starts with p (names with a random part)."""

    def __init__(self, prefix):
        self.prefix = prefix

    def __contains__(self, x):
        return x.startswith(self.prefix)


class FakeSftp:
    """An SFTP v3 server without posix-rename: rename refuses an existing target."""

    def __init__(self, files, fail_rename_from=()):
        self.fs = dict(files)
        self.fail_rename_from = set(fail_rename_from)  # sources a rename fails for anyway (quota...)

    def lstat(self, p):
        if p not in self.fs:
            raise IOError(2, "no such file")
        return _Attr(len(self.fs[p]))

    stat = lstat

    def open(self, p, _mode):
        return _File(self.fs, p)

    def chmod(self, _p, _m):
        pass

    def posix_rename(self, _a, _b):
        raise IOError("posix-rename not supported")

    def rename(self, a, b):
        if b in self.fs or a in self.fail_rename_from or a not in self.fs:
            raise IOError("Failure")
        self.fs[b] = self.fs.pop(a)

    def remove(self, p):
        self.fs.pop(p)


class TestReplaceRemoteFile(unittest.TestCase):
    def test_replaces_existing_file_without_posix_rename(self):
        sftp = FakeSftp({"/d/f": b"old", "/d/f.tmp": b"new"})
        replace_remote_file(sftp, "/d/f.tmp", "/d/f")
        self.assertEqual(sftp.fs, {"/d/f": b"new"})

    def test_failed_replace_keeps_the_old_file(self):
        sftp = FakeSftp({"/d/f": b"old", "/d/f.tmp": b"new"}, fail_rename_from={"/d/f.tmp"})
        with self.assertRaises(IOError):
            replace_remote_file(sftp, "/d/f.tmp", "/d/f")
        self.assertEqual(sftp.fs["/d/f"], b"old")
        self.assertEqual(len(sftp.fs), 2)  # the new copy is still there too

    def test_editor_save_never_loses_the_file(self):
        sftp = FakeSftp({"/home/u/job.sh": b"OLD CONTENT"})
        sftp.fail_rename_from = _Prefix("/home/u/job.sh.nodehop-tmp.")
        with self.assertRaises(IOError):
            _write_to(sftp, "/home/u/job.sh", b"NEW CONTENT")
        self.assertEqual(sftp.fs, {"/home/u/job.sh": b"OLD CONTENT"})

    def test_rename_error_raised_when_nothing_is_in_the_way(self):
        sftp = FakeSftp({"/d/f.tmp": b"new"}, fail_rename_from={"/d/f.tmp"})
        with self.assertRaises(IOError):
            replace_remote_file(sftp, "/d/f.tmp", "/d/f")
        self.assertEqual(sftp.fs, {"/d/f.tmp": b"new"})


# ----------------------------------------------------------------------------- transfer queue
class _BlockingConn:
    """Every started transfer waits (holds its place) until ``release`` is set."""
    is_connected = True
    current_site_info = {}

    def __init__(self):
        self.release = threading.Event()
        self.started = []
        self._lock = threading.Lock()

    def acquire_sftp(self, open_new=True):
        self.release.wait(30)
        return None

    def check_alive(self):
        return True


class TestTransferQueue(unittest.TestCase):
    MB = 1024 * 1024

    def make_worker(self, max_concurrent=2):
        conn = _BlockingConn()
        w = tm.TransferWorker(conn, max_concurrent=max_concurrent)
        w.is_running = False  # no dispatcher thread: rounds are run by hand below
        w._dispatcher_thread.join(2)
        started = []

        def start(task, lane="mid"):
            task.lane = lane
            task.status = tm.RUNNING
            w._active[task.id] = task
            started.append(task.src_path)
        w._start_task = start
        self.addCleanup(conn.release.set)
        return w, started

    def dispatch(self, w):
        """One round of the dispatcher, on this thread."""
        rounds = []

        def wait(_t):
            rounds.append(1)
            if len(rounds) > 1:
                w.is_running = False
        w.is_running = True
        with patch.object(w._wake, "wait", side_effect=wait):
            w._dispatcher_loop()

    def test_order_rules_are_kept(self):
        w, started = self.make_worker(max_concurrent=1)
        w._enqueue("download", "/mid1", "/tmp", size=20 * self.MB)
        w._enqueue("download", "/mid2", "/tmp", size=20 * self.MB)
        w._enqueue("download", "/small1", "/tmp", size=1 * self.MB)
        w._enqueue("download", "/large", "/tmp", size=200 * self.MB)
        w._enqueue("download", "/small2", "/tmp", size=1 * self.MB)
        self.dispatch(w)
        # mid lane holds one: the small file behind mid2 goes, the one behind the large waits
        self.assertEqual(started, ["/mid1", "/small1"])
        for t in list(w._active.values()):
            w._on_task_finished(t)
        self.dispatch(w)
        self.assertEqual(started, ["/mid1", "/small1", "/mid2"])
        w._on_task_finished(next(iter(w._active.values())))
        self.dispatch(w)
        self.assertEqual(started[-1], "/large")  # runs alone
        self.dispatch(w)
        self.assertEqual(started[-1], "/large")
        w._on_task_finished(next(iter(w._active.values())))
        self.dispatch(w)
        self.assertEqual(started[-1], "/small2")

    def test_cancelled_tasks_are_skipped(self):
        w, started = self.make_worker()
        for i in range(5):
            w._enqueue("download", f"/f{i}", "/tmp", size=1 * self.MB)
        first = list(w.tasks)[:3]
        for tid in first:
            w.cancel_task(tid)
        self.dispatch(w)
        self.assertEqual(started, ["/f3", "/f4"])
        self.assertEqual(w._pending_ids, set())

    def test_big_queue_of_mid_size_files_is_fast(self):
        conn = _BlockingConn()
        self.addCleanup(conn.release.set)
        w = tm.TransferWorker(conn, max_concurrent=4)
        self.addCleanup(w.stop)
        started = time.perf_counter()
        for i in range(20000):  # used to take ~45 s (the whole queue rescanned per file)
            w._enqueue("download", f"/r/f{i}", "/tmp/x", size=50 * self.MB)
        self.assertLess(time.perf_counter() - started, 8.0)
        self.assertTrue(wait_until(lambda: len(w._active) == 4, 5))

    def test_retry_right_after_failure_keeps_the_new_run(self):
        w, started = self.make_worker()
        w._enqueue("download", "/a", "/tmp", size=1 * self.MB)
        self.dispatch(w)
        task = next(iter(w.tasks.values()))
        old_run = task.run = object()
        task.status = tm.FAILED  # the old run failed, its thread has not cleaned up yet
        w.retry_task(task.id)
        w._start_task = tm.TransferWorker._start_task.__get__(w)  # real start: new run token
        with patch.object(tm.threading, "Thread"):
            self.dispatch(w)
        self.assertIsNot(task.run, old_run)
        w._on_task_finished(task, old_run)  # the old thread ends now
        self.assertIn(task.id, w._active)

    def test_download_into_vanished_folder_fails(self):
        w, _ = self.make_worker()
        gone = os.path.join(tempfile.mkdtemp(), "deleted")
        task = tm.TransferTask("download", "/r/data.csv", gone, size=10)
        sftp = MagicMock()
        sftp.stat.return_value = MagicMock(st_size=10, st_mtime=1)
        with self.assertRaises(IOError):
            w._exec_download(task, sftp)
        self.assertFalse(os.path.exists(gone))

    def test_folder_walk_creates_folders_on_its_own_session(self):
        conn = MagicMock()
        conn._lock = threading.RLock()
        own = MagicMock()
        conn.acquire_sftp.return_value = own
        w = tm.TransferWorker(conn)
        self.addCleanup(w.stop)
        w._enqueue = lambda *a, **kw: None
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "top", "sub"))
            w._expand_directory_safe("upload", os.path.join(td, "top"), "/remote")
        own.mkdir.assert_any_call("/remote/top")
        own.mkdir.assert_any_call("/remote/top/sub")
        conn.sftp.mkdir.assert_not_called()
        conn.release_sftp.assert_called_once()


# ----------------------------------------------------------------------------- cancellable command
class TestPidMarker(unittest.TestCase):
    def test_number_printed_by_shell_rc_is_not_taken_for_the_pid(self):
        from tests.test_folder_sizes import local_shell_connection
        conn = local_shell_connection()
        killed = []
        conn._kill_remote_pid = killed.append
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        # what a chatty rc file would print before the PID line
        orig_open = conn.open_session

        def open_session(*a):
            ch = orig_open(*a)
            run = ch.exec_command
            ch.exec_command = lambda cmd: run("echo 42; " + cmd)
            return ch
        conn.open_session = open_session
        from nodehop.sftp_engine import SizeCancelled
        with self.assertRaises(SizeCancelled):
            conn._exec_cancellable("sleep 5", 30, cancel)
        self.assertEqual(len(killed), 1)
        self.assertNotEqual(killed[0], "42")
        self.assertTrue(killed[0].isdigit())


# ----------------------------------------------------------------------------- local folders
class TestLocalNavigation(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nodehop_nav_")
        for name in ("a.txt", "b.txt"):
            Path(self.root, name).write_text("x")
        os.makedirs(os.path.join(self.root, "slow"))
        Path(self.root, "slow", "c.txt").write_text("y")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_normal_folder_is_shown_at_once(self):
        pane = lp.LocalPane(self.root)
        self.addCleanup(pane.deleteLater)
        self.assertEqual(sorted(e["name"] for e in pane.table.entries), ["a.txt", "b.txt", "slow"])

    def test_slow_folder_does_not_block_the_window(self):
        pane = lp.LocalPane(self.root)
        self.addCleanup(pane.deleteLater)
        real_scan = lp._scan_local_dir
        gate = threading.Event()

        def slow_scan(path, hidden):
            gate.wait(5)
            return real_scan(path, hidden)
        slow = os.path.join(self.root, "slow")
        with patch.object(lp, "_scan_local_dir", side_effect=slow_scan):
            started = time.monotonic()
            pane.navigate_to(slow)
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertEqual(pane.current_path, self.root)  # still the old folder meanwhile
            self.assertTrue(pane.busy_label.text())
            gate.set()
            self.assertTrue(wait_until(lambda: pane.current_path == slow))
        self.assertEqual([e["name"] for e in pane.table.entries], ["c.txt"])
        self.assertFalse(pane.busy_label.text())

    def test_newer_navigation_wins_over_a_slow_one(self):
        pane = lp.LocalPane(self.root)
        self.addCleanup(pane.deleteLater)
        real_scan = lp._scan_local_dir
        gate = threading.Event()
        slow = os.path.join(self.root, "slow")

        def scan(path, hidden):
            if path == slow:
                gate.wait(5)
            return real_scan(path, hidden)
        with patch.object(lp, "_scan_local_dir", side_effect=scan):
            pane.navigate_to(slow)
            pane.navigate_to(self.root)  # the user went elsewhere
            gate.set()
            time.sleep(0.2)
            wait_until(lambda: False, 0.3)
        self.assertEqual(pane.current_path, self.root)
        self.assertFalse(pane.busy_label.text())

    def test_missing_folder_warns(self):
        pane = lp.LocalPane(self.root)
        self.addCleanup(pane.deleteLater)
        with patch.object(lp.QMessageBox, "warning") as warn:
            pane.navigate_to(os.path.join(self.root, "nope"))
        warn.assert_called_once()
        self.assertEqual(pane.current_path, self.root)


# ----------------------------------------------------------------------------- SLURM
class TestSlurmBatchedSacct(unittest.TestCase):
    def test_many_ended_jobs_are_checked_with_one_command(self):
        cfg = Path(tempfile.mkdtemp(prefix="slurm_cfg_"))
        self.addCleanup(shutil.rmtree, cfg, ignore_errors=True)
        ids = [f"900_{i}" for i in range(30)]
        squeue = {"out": "".join(f"{i}|arr|short|u|RUNNING|1:00|1|n01|/w\n" for i in ids)}
        cmds = []

        def exec_command(cmd, timeout=30):
            cmds.append(cmd)
            if cmd.startswith("squeue"):
                return 0, squeue["out"], ""
            if cmd.startswith("sacct -j"):
                asked = cmd.split()[2].strip("'").split(",")
                return 0, "".join(f"{i}|COMPLETED|1:00\n" for i in asked), ""
            return 0, "", ""

        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {"host": "h", "port": 22, "username": "u"}
        conn.exec_command.side_effect = exec_command

        def run_now(fn, on_result=None, on_error=None, owner=None):
            on_result(fn())

        with patch.object(sm, "ACTIVE_JOBS_FILE", cfg / "a.json"), \
                patch.object(sm, "FINISHED_JOBS_FILE", cfg / "f.json"), \
                patch.object(sm, "run_async", side_effect=run_now):
            mon = sm.SlurmJobMonitorWidget(conn)
            self.addCleanup(mon.close)
            mon._send_system_notification = lambda *_a: None
            notes = []
            mon.notification_requested.connect(lambda t, m: notes.append(t))
            mon.set_connected_state(True)
            squeue["out"] = ""
            cmds.clear()
            mon.refresh_jobs()
        sacct_cmds = [c for c in cmds if c.startswith("sacct -j")]
        self.assertEqual(len(sacct_cmds), 1)
        self.assertEqual(sorted(mon._finished), sorted(ids))
        self.assertEqual(notes, ["30 SLURM jobs finished"])  # one summary, not 30 pop-ups


class TestSlurmSlowCluster(unittest.TestCase):
    def _monitor(self, exec_command):
        cfg = Path(tempfile.mkdtemp(prefix="slurm_cfg_"))
        self.addCleanup(shutil.rmtree, cfg, ignore_errors=True)
        for name, file in (("ACTIVE_JOBS_FILE", "a.json"), ("FINISHED_JOBS_FILE", "f.json")):
            p = patch.object(sm, name, cfg / file)
            p.start()
            self.addCleanup(p.stop)
        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {"host": "h", "port": 22, "username": "u"}
        conn.exec_command.side_effect = exec_command
        mon = sm.SlurmJobMonitorWidget(conn)
        mon.SLOW_NOTICE_MS = 30
        self.addCleanup(mon.close)
        self.addCleanup(mon._timer.stop)
        return mon

    def test_slow_answer_is_announced_and_then_shown(self):
        answer = threading.Event()
        self.addCleanup(answer.set)
        timeouts = []

        def exec_command(cmd, timeout=30):
            if cmd.startswith("squeue"):
                timeouts.append(timeout)
                answer.wait(10)
                return 0, "7|slow|gpu|u|RUNNING|1:00|1|n01|/w\n", ""
            return 0, "", ""

        mon = self._monitor(exec_command)
        mon.set_connected_state(True)
        self.assertTrue(wait_until(lambda: "still waiting" in mon.lbl_status.toolTip()))
        answer.set()
        self.assertTrue(wait_until(lambda: mon.table.rowCount() == 1))
        self.assertIn("1 active", mon.lbl_status.toolTip())
        self.assertEqual(timeouts, [60])

    def test_quick_answer_shows_no_slow_notice(self):
        mon = self._monitor(lambda cmd, timeout=30: (0, "", ""))
        mon.set_connected_state(True)
        self.assertTrue(wait_until(lambda: not mon._is_refreshing))
        wait_until(lambda: False, timeout=0.15)  # let the notice's timer fire
        self.assertIn("0 active", mon.lbl_status.toolTip())

    def test_timeout_says_the_cluster_did_not_answer(self):
        def exec_command(cmd, timeout=30):
            raise TimeoutError(f"Command timed out after {timeout} s: {cmd}")

        mon = self._monitor(exec_command)
        mon.set_connected_state(True)
        self.assertTrue(wait_until(lambda: "no answer from the cluster within 60 s" in mon.lbl_status.toolTip()))
        self.assertTrue(mon.btn_refresh.isEnabled())


# ----------------------------------------------------------------------------- imported sites
class TestImportedSitesMerge(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nodehop_cfgdir_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        d = Path(self.dir)
        self.patches = [patch.object(cfg_mod, n, v) for n, v in (
            ("CONFIG_DIR", d), ("CONFIG_FILE", d / "config.json"), ("SITES_FILE", d / "sites.json"),
            ("BACKUP_DIR", d / "backups"))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.imported = [{"id": "fz_abc", "name": "Lab", "host": "lab.example", "port": 22,
                          "username": "u", "auth_type": "password", "password": "theirs"}]
        p = patch.object(cfg_mod, "parse_filezilla_sites", side_effect=lambda: [dict(s) for s in self.imported])
        p.start()
        self.addCleanup(p.stop)

    def test_deleted_site_does_not_come_back(self):
        cm = cfg_mod.ConfigManager()
        self.assertIn("fz_abc", [s["id"] for s in cm.sites])
        cm.delete_site("fz_abc")
        cm2 = cfg_mod.ConfigManager()
        self.assertNotIn("fz_abc", [s["id"] for s in cm2.sites])

    def test_password_changed_here_is_kept(self):
        cm = cfg_mod.ConfigManager()
        site = cm.get_site_by_id("fz_abc")
        site["password"] = "mine"
        cm.save_sites(cm.sites)
        cm2 = cfg_mod.ConfigManager()
        self.assertEqual(cm2.get_site_by_id("fz_abc")["password"], "mine")

    def test_site_with_edited_address_is_not_added_twice(self):
        cm = cfg_mod.ConfigManager()
        cm.get_site_by_id("fz_abc")["host"] = "lab2.example"
        cm.save_sites(cm.sites)
        cm2 = cfg_mod.ConfigManager()
        self.assertEqual([s["id"] for s in cm2.sites].count("fz_abc"), 1)
        self.assertEqual(len([s for s in cm2.sites if s.get("name") == "Lab"]), 1)

    def test_explicit_import_brings_a_deleted_site_back_later(self):
        cm = cfg_mod.ConfigManager()
        cm.delete_site("fz_abc")
        cm.undismiss_imported(["fz_abc"])
        cm2 = cfg_mod.ConfigManager()
        self.assertIn("fz_abc", [s["id"] for s in cm2.sites])


# ----------------------------------------------------------------------------- small ones
class TestSmallFixes(unittest.TestCase):
    def test_dedicated_job_does_not_use_the_pool(self):
        names = []
        done = threading.Event()

        def job():
            names.append(threading.current_thread().name)
            done.set()
        async_utils.run_async(job, dedicated=True)
        self.assertTrue(done.wait(5))
        self.assertEqual(names, ["nodehop-async-long"])
        self.assertTrue(wait_until(lambda: async_utils._get_pool()._pending == 0, 5))

    def test_announcement_memory_is_bounded(self):
        pm._ANNOUNCED.clear()
        for i in range(2600):
            pm._first_announcement(("local", i, "x"))
        self.assertLessEqual(len(pm._ANNOUNCED), 2001)
        self.assertIn(("local", 2599, "x"), pm._ANNOUNCED)
        pm._ANNOUNCED.clear()


# ----------------------------------------------------------------------------- terminal text size
class TestTerminalTextSize(unittest.TestCase):
    def setUp(self):
        self.cm = cfg_mod.ConfigManager.shared()
        self.cm.settings.pop(et.FONT_SETTING, None)
        self.addCleanup(self.cm.settings.pop, et.FONT_SETTING, None)

    def test_steps_and_reset(self):
        base = et.system_mono_font()[1]
        self.assertEqual(et.terminal_font_px(), base)
        et.step_terminal_font(1)
        self.assertEqual(et.terminal_font_px(), int(base) + 1)
        et.step_terminal_font(-1)
        et.step_terminal_font(-1)
        self.assertEqual(et.terminal_font_px(), int(base) - 1)
        et.step_terminal_font(0)
        self.assertNotIn(et.FONT_SETTING, self.cm.settings)
        self.assertEqual(et.terminal_font_px(), base)

    def test_limits(self):
        et.set_terminal_font_px(100)
        self.assertEqual(et.terminal_font_px(), et.FONT_MAX_PX)
        et.set_terminal_font_px(2)
        self.assertEqual(et.terminal_font_px(), et.FONT_MIN_PX)
        self.cm.settings[et.FONT_SETTING] = "junk"
        self.assertEqual(et.terminal_font_px(), et.system_mono_font()[1])

    def test_every_terminal_follows_and_it_is_saved(self):
        with patch.object(et, "WEBENGINE_AVAILABLE", False):
            t1 = et.EmbeddedTerminalWidget(MagicMock())
            t2 = et.EmbeddedTerminalWidget(MagicMock())
        self.addCleanup(t1.deleteLater)
        self.addCleanup(t2.deleteLater)
        with patch.object(self.cm, "save_settings") as save:
            et.set_terminal_font_px(21)
            et.set_terminal_font_px(22)
            self.assertEqual(t1.fallback_edit.font().pixelSize(), 22)
            self.assertEqual(t2.fallback_edit.font().pixelSize(), 22)
            self.assertTrue(wait_until(lambda: save.called, 3))
            wait_until(lambda: False, 0.7)
            self.assertEqual(save.call_count, 1)  # several changes, one save

    def test_page_is_told_the_new_size(self):
        with patch.object(et, "WEBENGINE_AVAILABLE", False):
            term = et.EmbeddedTerminalWidget(MagicMock())
        self.addCleanup(term.deleteLater)
        term.web_view = MagicMock()
        term._page_loaded = True
        et.set_terminal_font_px(19)
        js = term.web_view.page().runJavaScript.call_args[0][0]
        self.assertIn("setTerminalFont", js)
        self.assertIn(", 19)", js)
        term.web_view = None

    def test_bridge_steps_from_the_page(self):
        bridge = et.PyBridge(MagicMock())
        base = et.terminal_font_px()
        bridge.change_font_size(5)  # clamped to one step
        self.assertEqual(et.terminal_font_px(), int(base) + 1)
        bridge.change_font_size(0)
        self.assertEqual(et.terminal_font_px(), base)

    def test_menu(self):
        from PyQt6.QtWidgets import QMenu
        menu = QMenu()
        et.fill_font_menu(menu)
        texts = [a.text() for a in menu.actions() if a.text()]
        self.assertEqual(texts[1:], ["Larger", "Smaller", "Default size"])
        self.assertFalse(menu.actions()[-1].isEnabled())  # already the default
        et.set_terminal_font_px(et.FONT_MAX_PX)
        et.fill_font_menu(menu)
        self.assertFalse(next(a for a in menu.actions() if a.text() == "Larger").isEnabled())

    def test_page_has_the_keys_and_wheel(self):
        html = (Path(__file__).resolve().parents[1] / "assets" / "xterm" / "index.html").read_text("utf-8")
        self.assertIn("change_font_size", html)
        self.assertIn("'wheel'", html)
        self.assertIn("passive: false", html)


if __name__ == "__main__":
    unittest.main()
