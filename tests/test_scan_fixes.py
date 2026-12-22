"""Fixes from a scan for bugs and bottlenecks: transfers never mix two files, local copies and
the editor never change or replace what they should not, errors are logged without a console,
proxy commands work on Windows, job arrays are followed, and a short network drop keeps the queue."""
import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import json
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import paramiko
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox

app = QApplication.instance() or QApplication(sys.argv)

import main as main_mod
from nodehop import config as cfg_mod
from nodehop import sftp_engine
from nodehop import transfer_manager as tm
from nodehop.ui import file_editor_dialog as ed
from nodehop.ui import local_pane as lp
from nodehop.ui import slurm_monitor as sm
from nodehop.ui.main_window import MainWindow
from tests.test_interactive_auth import _serve, _KEY_FILE


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nodehop_scan_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def write(self, name, data):
        p = Path(self.path(*name.split("/")))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)


# ----------------------------------------------------------------------------- transfers
class FolderSftp:
    """An SFTP session on a folder of this computer."""

    def __init__(self, root):
        self.root = root

    def _p(self, path):
        return os.path.join(self.root, path.lstrip("/"))

    def stat(self, path):
        return os.stat(self._p(path))

    def open(self, path, mode="rb"):
        f = open(self._p(path), mode)
        return _Remote(f)

    def get(self, remote, local, callback=None, **_kw):
        data = Path(self._p(remote)).read_bytes()
        Path(local).write_bytes(data)
        callback(len(data), len(data))

    def put(self, local, remote, callback=None, confirm=True):
        data = Path(local).read_bytes()
        Path(self._p(remote)).write_bytes(data)
        callback(len(data), len(data))

    def utime(self, path, times):
        os.utime(self._p(path), times)

    def chmod(self, _path, _mode):
        pass

    def remove(self, path):
        os.remove(self._p(path))

    def posix_rename(self, a, b):
        os.replace(self._p(a), self._p(b))


class _Remote:
    def __init__(self, f):
        self.f = f
        self.read, self.write, self.seek = f.read, f.write, f.seek

    def prefetch(self, *_a, **_kw):
        pass

    def set_pipelined(self, _v):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.f.close()


class TestResumeOnlyTheSameFile(TempDirCase):
    def setUp(self):
        super().setUp()
        self.sftp = FolderSftp(self.path("server"))
        self.write("server/runA/output.log", b"A" * 3000)
        self.write("server/runB/output.log", b"B" * 4000)
        os.makedirs(self.path("dl"))
        day_ago = time.time() - 86400
        for run in ("runA", "runB"):
            os.utime(self.path("server", run, "output.log"), (day_ago, day_ago))
        self.worker = tm.TransferWorker(MagicMock(is_connected=False, current_site_info={"host": "h", "port": 22}))
        self.addCleanup(self.worker.stop)

    def interrupt(self, kind, src, dst):
        """Runs a transfer that breaks half-way; returns its task."""
        task = tm.TransferTask(kind, src, dst)

        def half(a, b, callback=None, **_kw):
            source, target = (self.sftp._p(a), b) if kind == "download" else (a, self.sftp._p(b))
            data = Path(source).read_bytes()
            Path(target).write_bytes(data[:len(data) // 2])
            raise EOFError("connection lost")
        run = self.worker._exec_download if kind == "download" else self.worker._exec_upload
        with patch.object(self.sftp, "get", half), patch.object(self.sftp, "put", half):
            with self.assertRaises(EOFError):
                run(task, self.sftp)
        return task

    def parts(self, *folder):
        return [n for n in os.listdir(self.path(*folder)) if n.endswith(tm.PART_SUFFIX)]

    def test_download_does_not_continue_another_file(self):
        self.interrupt("download", "/runA/output.log", self.path("dl"))
        self.worker._exec_download(tm.TransferTask("download", "/runB/output.log", self.path("dl")), self.sftp)
        self.assertEqual(Path(self.path("dl", "output.log")).read_bytes(), b"B" * 4000)

    def test_download_continues_the_same_file(self):
        self.interrupt("download", "/runA/output.log", self.path("dl"))
        with patch.object(self.sftp, "get", side_effect=AssertionError("started over")):
            self.worker._exec_download(tm.TransferTask("download", "/runA/output.log", self.path("dl")), self.sftp)
        self.assertEqual(Path(self.path("dl", "output.log")).read_bytes(), b"A" * 3000)
        self.assertEqual(self.parts("dl"), [])

    def test_retry_after_the_source_changed_starts_over_and_leaves_nothing(self):
        task = self.interrupt("download", "/runA/output.log", self.path("dl"))
        self.write("server/runA/output.log", b"C" * 3500)
        self.worker._exec_download(task, self.sftp)
        self.assertEqual(Path(self.path("dl", "output.log")).read_bytes(), b"C" * 3500)
        self.assertEqual(self.parts("dl"), [])

    def test_upload_does_not_continue_another_file(self):
        os.makedirs(self.path("server", "dst"))
        one, two = self.write("x/data.bin", b"1" * 1000), self.write("y/data.bin", b"2" * 2000)
        self.interrupt("upload", one, "/dst")
        self.worker._exec_upload(tm.TransferTask("upload", two, "/dst"), self.sftp)
        self.assertEqual(Path(self.path("server", "dst", "data.bin")).read_bytes(), b"2" * 2000)

    def test_relay_does_not_continue_another_file(self):
        other = FolderSftp(self.path("other"))
        os.makedirs(self.path("other", "dst"))
        st = self.sftp.stat("/runA/output.log")
        part = tm.part_path_for("/dst/output.log", "a:22", "/runA/output.log", st.st_size, st.st_mtime)
        Path(other._p(part)).write_bytes(b"A" * 1500)
        conn = MagicMock(current_site_info={"host": "a", "port": 22})
        self.worker.direct_enabled = False
        self.worker._exec_relay(tm.TransferTask("push", "/runB/output.log", "/dst"), self.sftp, other, conn, conn)
        self.assertEqual(Path(self.path("other", "dst", "output.log")).read_bytes(), b"B" * 4000)
        self.worker._exec_relay(tm.TransferTask("push", "/runA/output.log", "/dst"), self.sftp, other, conn, conn)
        self.assertEqual(Path(self.path("other", "dst", "output.log")).read_bytes(), b"A" * 3000)

    def test_part_name_fits_the_file_name_limit(self):
        part = tm.part_path_for("/d/" + "ş" * 127, "x")
        self.assertLessEqual(len(part.rsplit("/", 1)[1].encode("utf-8")), 255)
        self.assertTrue(part.startswith("/d/ş") and part.endswith(tm.PART_SUFFIX))

    def test_two_transfers_to_one_file_take_turns(self):
        a = tm.TransferTask("download", "/runA/output.log", self.path("dl"))
        b = tm.TransferTask("download", "/runB/output.log", self.path("dl"))
        running, most = [], []

        def attempts(task):
            running.append(task)
            most.append(len(running))
            time.sleep(0.1)
            running.remove(task)
        with patch.object(self.worker, "_run_attempts", attempts):
            threads = [threading.Thread(target=self.worker._run_task, args=(t,)) for t in (a, b)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
        self.assertEqual(most, [1, 1])
        self.assertEqual((a.status, b.status), (tm.COMPLETED, tm.COMPLETED))
        self.assertFalse(tm._BUSY_TARGETS)

    def test_waiting_transfer_can_be_cancelled(self):
        task = tm.TransferTask("download", "/runA/output.log", self.path("dl"))
        key = self.worker._target_key(task)
        tm._BUSY_TARGETS.add(key)
        self.addCleanup(tm._BUSY_TARGETS.discard, key)
        t = threading.Thread(target=self.worker._run_task, args=(task,))
        t.start()
        task.cancel_requested = True
        t.join(5)
        self.assertEqual(task.status, tm.CANCELLED)


class TestLocalNames(TempDirCase):
    def test_windows_names(self):
        with patch.object(tm.sys, "platform", "win32"):
            for remote, local in (("/x/run_12:30.log", "run_12%3A30.log"), ("/x/a?b", "a%3Fb"),
                                  ("/x/..\\..\\evil", "..%5C..%5Cevil"), ("/x/dot.", "dot%2E"),
                                  ("/x/nul.txt", "%6Eul.txt"), ("/x/console.log", "console.log"),
                                  ("/x/normal name.txt", "normal name.txt"), ("/x/..", "_"), ("/", "root")):
                self.assertEqual(tm.local_name_for(remote), local)

    def test_other_systems_keep_the_name(self):
        with patch.object(tm.sys, "platform", "linux"):
            self.assertEqual(tm.local_name_for("/x/run_12:30.log"), "run_12:30.log")
            self.assertEqual(tm.local_name_for("/"), "root")

    def test_folder_download_stays_inside_the_target(self):
        target = self.path("a", "b")
        os.makedirs(target)
        conn = MagicMock(is_connected=False)
        w = tm.TransferWorker(conn)
        self.addCleanup(w.stop)
        with patch.object(tm.sys, "platform", "win32"):
            w._expand_directory("download", "/srv/..\\..\\escaped", target, set(), 0, lister=lambda p: (p, []))
        self.assertEqual(os.listdir(self.dir), ["a"])
        self.assertEqual(os.listdir(target), ["..%5C..%5Cescaped"])


# ----------------------------------------------------------------------------- local files
class TestLocalFiles(TempDirCase):
    def test_copy_keeps_a_file_whose_name_differs_only_in_case(self):
        src = self.write("s/Report.txt", b"NEW")
        self.write("d/report.txt", b"OLD")
        errors, created = lp._copy_local_items([src], self.path("d"))
        self.assertEqual(errors, [])
        found = {n: Path(self.path("d", n)).read_bytes() for n in os.listdir(self.path("d"))}
        self.assertEqual(found, {"report.txt": b"OLD", created[0]: b"NEW"})

    def test_copy_twice_makes_numbered_copies(self):
        src = self.write("d/a.txt", b"1")
        self.assertEqual(lp._copy_local_items([src, src], self.path("d")), ([], ["a (copy).txt", "a (copy 2).txt"]))

    def rename(self, old, new):
        pane = lp.LocalPane(self.dir)
        self.addCleanup(pane.deleteLater)
        with patch.object(QInputDialog, "getText", return_value=(new, True)), \
                patch.object(lp.QMessageBox, "warning") as warn:
            pane.rename_entry({"path": self.path(old), "name": old, "is_dir": False})
        return warn

    def test_rename_only_the_case(self):
        self.write("File.txt", b"x")
        self.rename("File.txt", "file.txt").assert_not_called()
        self.assertEqual(os.listdir(self.dir), ["file.txt"])

    def test_rename_never_replaces_another_file(self):
        self.write("a.txt", b"a")
        self.write("b.txt", b"b")
        self.rename("a.txt", "b.txt").assert_called_once()
        self.assertEqual(Path(self.path("b.txt")).read_bytes(), b"b")

    def test_delete_folder_with_read_only_files(self):
        for name in ("a", "obj", "z"):
            os.chmod(self.write(f"repo/.git/{name}", b"x"), stat.S_IREAD)
        lp._delete_tree(self.path("repo"))
        self.assertFalse(os.path.exists(self.path("repo")))
        single = self.write("ro.txt", b"x")
        os.chmod(single, stat.S_IREAD)
        lp._delete_file(single)
        self.assertFalse(os.path.exists(single))


# ----------------------------------------------------------------------------- editor
class TestLineEndings(unittest.TestCase):
    def restore(self, before, edit):
        e = ed.LineEndings(before)
        return e.restore(edit(e.plain))

    def test_unchanged_text_is_kept(self):
        for t in ("", "a", "a\nb\n", "a\r\nb\r\n", "a\rb\r", "a\r\nb\nc\rd", "\r\n\n\r", "a\n\rb"):
            self.assertEqual(self.restore(t, lambda x: x), t)

    def test_new_lines_get_the_usual_ending(self):
        self.assertEqual(self.restore("a\r\nb\r\n", lambda x: x + "c\n"), "a\r\nb\r\nc\r\n")
        self.assertEqual(self.restore("a\rb\r", lambda x: x + "c\n"), "a\rb\rc\r")

    def test_mixed_file_changes_only_where_it_was_edited(self):
        text = "a\nb\r\nc\r\nd\n"
        self.assertEqual(self.restore(text, lambda x: x.replace("b", "B")), "a\nB\r\nc\r\nd\n")
        self.assertEqual(self.restore(text, lambda x: x.replace("c", "c\nnew")), "a\nb\r\nc\r\nnew\r\nd\n")
        self.assertEqual(self.restore(text, lambda x: x.replace("b\n", "")), "a\nc\r\nd\n")
        self.assertEqual(self.restore(text, lambda x: ""), "")


class TestEditorKeepsTheFile(TempDirCase):
    def open(self, data, name="f.txt"):
        self.file = self.write(name, data)
        dlg = ed.FileEditorDialog(self.file, is_remote=False)
        self.addCleanup(dlg.deleteLater)
        self.addCleanup(setattr, dlg, "is_modified", False)
        return dlg

    def append(self, dlg, text):
        cur = dlg.editor.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        cur.insertText(text)

    def saved(self):
        return Path(self.file).read_bytes()

    def test_only_the_edit_is_written(self):
        for data, enc in (("bir\r\niki\u00a0x\r\n", "utf-8"), ("ş\r\nğ\r\n", "cp1254"), ("a\nb\u2028c\n", "utf-8")):
            dlg = self.open(data.encode(enc))
            self.append(dlg, "son")
            dlg.save_file()
            self.assertEqual(self.saved(), (data + "son").encode(enc))
            self.assertFalse(dlg.is_modified)

    def test_utf16_keeps_its_byte_order(self):
        for bom, codec in ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
            dlg = self.open(bom + "a\r\nb".encode(codec))
            self.append(dlg, "c")
            dlg.save_file()
            self.assertEqual(self.saved(), bom + "a\r\nbc".encode(codec))

    def test_text_the_editor_cannot_hold_is_read_only(self):
        dlg = self.open("a\u2029b\n".encode("utf-8"))
        self.assertTrue(dlg.editor.isReadOnly())
        self.assertFalse(dlg.btn_save.isEnabled())

    def test_change_by_another_program_is_not_replaced_silently(self):
        dlg = self.open(b"mine\n")
        self.append(dlg, "more")
        Path(self.file).write_bytes(b"theirs\n")
        with patch.object(ed.QMessageBox, "warning", return_value=QMessageBox.StandardButton.Cancel) as ask:
            dlg.save_file()
        ask.assert_called_once()
        self.assertEqual(self.saved(), b"theirs\n")
        self.assertTrue(dlg.is_modified)
        closed = []
        with patch.object(ed.QMessageBox, "warning", return_value=QMessageBox.StandardButton.Save):
            dlg.save_file(on_done_callback=lambda: closed.append(1))
        self.assertEqual(self.saved(), b"mine\nmore")
        self.assertEqual(closed, [1])

    def test_touched_but_unchanged_file_is_saved_without_a_question(self):
        dlg = self.open(b"mine\n")
        self.append(dlg, "more")
        os.utime(self.file, (1, 1))
        with patch.object(ed.QMessageBox, "warning") as ask:
            dlg.save_file()
            self.append(dlg, "!")
            dlg.save_file()  # our own save is no foreign change either
        ask.assert_not_called()
        self.assertEqual(self.saved(), b"mine\nmore!")

    def test_remote_save_notices_a_change(self):
        class Attr:
            def __init__(self, n, t):
                self.st_size, self.st_mtime, self.st_mode = n, t, stat.S_IFREG | 0o644
        known = ed.FileState(100, 3, ed._digest(b"old"))
        sftp = MagicMock()
        for now, content, changed in ((Attr(3, 100), b"old", False), (Attr(3, 200), b"old", False),
                                      (Attr(3, 200), b"new", True), (Attr(9, 200), b"", True)):
            sftp.stat.return_value = now
            with patch.object(ed, "_read_from", return_value=content):
                self.assertEqual(ed._remote_changed(sftp, "/f", known), changed)
        sftp.stat.side_effect = IOError(2, "gone")
        self.assertFalse(ed._remote_changed(sftp, "/f", known))

    # Over LAZY_FROM_CHARS with few lines: coloring 60 000 short ones took a slow Mac over 10 s
    LONG_LINE = b"import os  # " + b"x" * 100 + b"\n"

    def test_theme_change_is_no_edit(self):
        for lines in (10, 4000):  # short, and colored in slices
            dlg = self.open(self.LONG_LINE * lines, "a.py")
            dlg._on_theme_changed({"name": "light"})
            self.assertEqual(dlg.highlighter._slice_timer.isActive(), lines == 4000)
            self.assertTrue(wait_until(lambda: not dlg.highlighter._slice_timer.isActive(), 60))
            self.assertFalse(dlg.is_modified)
            self.assertFalse(dlg.windowTitle().startswith("*"))

    def test_long_file_is_colored_to_the_end(self):
        dlg = self.open(self.LONG_LINE * 4000, "a.py")
        doc = dlg.editor.document()
        self.assertFalse(doc.lastBlock().previous().layout().formats())  # shown first
        cur = dlg.editor.textCursor()  # typing meanwhile does not leave lines out
        QApplication.processEvents()
        self.assertTrue(dlg.highlighter._slice_timer.isActive())
        cur.insertText("import sys\n" * 500)
        self.assertTrue(wait_until(lambda: not dlg.highlighter._slice_timer.isActive(), 60))
        block, plain = doc.begin(), 0
        while block.isValid():
            plain += bool(block.text()) and not block.layout().formats()
            block = block.next()
        self.assertEqual(plain, 0)
        self.assertTrue(dlg.is_modified)


# ----------------------------------------------------------------------------- errors, connection
class TestErrorLog(TempDirCase):
    def test_error_is_logged_and_shown_without_a_console(self):
        log = self.path("nodehop.log")
        with patch.object(main_mod, "LOG_FILE", log), patch.object(main_mod, "LOG_DIR", self.dir), \
                patch.object(main_mod, "QMessageBox") as box, patch.object(sys, "stderr", None):
            try:
                raise ValueError("bug in a slot")
            except ValueError:
                main_mod._excepthook(*sys.exc_info())
        self.assertIn("bug in a slot", Path(log).read_text(encoding="utf-8"))
        box.return_value.exec.assert_called_once()


class TestProxyCommand(TempDirCase):
    """On every system: a relay script in a folder with a space, so the command needs quotes."""

    def setUp(self):
        super().setUp()
        self.relay = self.write("my relay/relay.py", b"""
import os, socket, sys, threading
s = socket.create_connection((sys.argv[1], int(sys.argv[2])))
def down():
    for d in iter(lambda: s.recv(65536), b""):
        os.write(1, d)
threading.Thread(target=down, daemon=True).start()
for d in iter(lambda: os.read(0, 65536), b""):
    s.sendall(d)
""")

    def connect(self, command):
        conn = sftp_engine.SftpConnection()
        self.addCleanup(conn.close)
        return conn, conn.connect({"host": "127.0.0.1", "port": _serve("key"), "username": "u",
                                   "auth_type": "key", "key_path": _KEY_FILE, "proxy_command": command})

    def test_connects_with_quoted_paths(self):
        conn, (ok, msg) = self.connect(f'"{sys.executable}" "{self.relay}" %h %p')
        self.assertTrue(ok, msg)
        self.assertEqual(conn.get_home_dir(), "/")

    def test_a_command_that_ends_is_explained_at_once(self):
        started = time.monotonic()
        code = "import sys; sys.stderr.write('no route'); sys.exit(3)"
        _conn, (ok, msg) = self.connect(f'"{sys.executable}" -c "{code}"')
        self.assertFalse(ok)
        self.assertIn("exit code 3: no route", msg)
        self.assertLess(time.monotonic() - started, 10)


class TestKnownHosts(TempDirCase):
    def setUp(self):
        super().setUp()
        self.key = paramiko.RSAKey.generate(1024)
        self.kh = Path(self.path("known_hosts"))
        line = "%s ssh-rsa " + self.key.get_base64()
        self.text = "\n".join(["# mine", line % "one", "bad ssh-rsa AAAA!x", "bad ssh-rsa AAAAB", line % "two"])
        self.kh.write_text(self.text, encoding="utf-8")  # no newline at the end

    def test_hosts_after_a_damaged_line_stay_known(self):
        hk = sftp_engine._load_host_keys_file(self.kh)
        for host in ("one", "two"):
            self.assertTrue(hk.check(host, self.key), host)

    def test_trusting_a_host_keeps_every_other_line(self):
        with patch.object(sftp_engine, "_app_known_hosts_path", return_value=self.kh):
            sftp_engine._trust_host_key("three", 2222, self.key)
        text = self.kh.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(self.text + "\n"))
        self.assertTrue(sftp_engine._load_host_keys_file(self.kh).check("[three]:2222", self.key))


class TestReconnect(unittest.TestCase):
    def window(self, message):
        """The parts of MainWindow the watchdog uses, with one tab whose connection is lost."""
        s = MagicMock(connecting=False, user_disconnected=False, closed=False, site={"host": "h"},
                      reconnect_attempts=0, reconnect_refusals=0, next_reconnect_at=0.0)
        s.conn.check_alive.return_value = False
        w = MagicMock(sessions=[s], RECONNECT_WAITS=MainWindow.RECONNECT_WAITS,
                      RECONNECT_REFUSALS=MainWindow.RECONNECT_REFUSALS)
        w._after_failed_reconnect = lambda *a: MainWindow._after_failed_reconnect(w, *a)
        tries = []

        def connect(site, auto, session):
            tries.append(self.now)
            session.gen = 1
            MainWindow._on_connection_finished(w, session, 1, (False, message), site, auto)
        w.connect_to_site = connect
        return w, s, tries

    def run_for(self, w, seconds):
        self.now = 1000.0
        with patch("nodehop.ui.main_window.time.monotonic", side_effect=lambda: self.now):
            while self.now < 1000 + seconds:
                MainWindow._check_connection(w)
                self.now += 4

    def test_short_drop_keeps_the_queue(self):
        w, s, tries = self.window("Connection timed out.")
        self.run_for(w, 300)
        s.worker.cancel_all.assert_not_called()
        self.assertGreater(len(tries), 5)
        self.assertLess(len(tries), 12)  # not every 4 s
        self.run_for(w, 1200)
        s.worker.cancel_all.assert_called_once()
        self.assertIsNone(s.site)

    def test_waiting_can_be_cancelled(self):
        w = MainWindow()
        self.addCleanup(w.close)
        s = w.session
        w._update_header_buttons()
        self.assertTrue(w.btn_quick_disconnect.isHidden())
        s.site, s.user_disconnected = {"host": "h", "port": 22, "username": "u"}, False
        s.next_reconnect_at = time.monotonic() + 60
        w._update_header_buttons()
        self.assertFalse(w.btn_quick_disconnect.isHidden())
        self.assertEqual(w.btn_quick_disconnect.text(), "Cancel")
        with patch.object(w, "connect_to_site") as connect:
            w.disconnect_session(s)
            s.next_reconnect_at = 0.0
            w._check_connection()
        connect.assert_not_called()
        self.assertIsNone(s.site)
        self.assertTrue(w.btn_quick_disconnect.isHidden())

    def test_cancelling_a_reconnect_empties_the_queue(self):
        """It would otherwise run on whatever server the tab is connected to next."""
        w = MainWindow()
        self.addCleanup(w.close)
        s = w.session
        s.site, s.user_disconnected, s.connecting = {"host": "h"}, False, True
        s.worker.add_transfer("download", "/a.txt", tempfile.gettempdir(), size=1)
        with patch("nodehop.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.No) as ask:
            w.disconnect_session(s)
            self.assertTrue(s.connecting)
            self.assertEqual(s.worker.active_count(), 1)
            ask.return_value = QMessageBox.StandardButton.Yes
            w.disconnect_session(s)
        self.assertFalse(s.connecting)
        self.assertEqual(s.worker.active_count(), 0)

    def test_refused_login_is_not_repeated(self):
        w, s, tries = self.window("Authentication failed: wrong password or verification code.")
        self.run_for(w, 600)
        self.assertEqual(len(tries), MainWindow.RECONNECT_REFUSALS)
        s.worker.cancel_all.assert_called_once()


# ----------------------------------------------------------------------------- uploads
class TestUploadAsksFirst(TempDirCase):
    def setUp(self):
        super().setUp()
        self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.s = self.window.session
        self.there = {"/r/old.txt": stat.S_IFREG}
        conn = MagicMock(is_connected=True, current_site_info={"host": "h", "port": 22, "username": "u"})
        conn.lstat.side_effect = lambda p: SimpleNamespace(st_mode=self.there[p]) if p in self.there else None
        conn.list_dir_resolved.return_value = ("/r", [{"name": "old.txt", "is_dir": False}])
        self.conn = conn
        p = patch.object(self.s, "conn", conn)
        p.start()
        self.addCleanup(p.stop)
        self.sent = []
        self.s.worker.add_transfer = lambda kind, src, dst, **kw: self.sent.append(os.path.basename(src))

    def upload(self, names, answer=None):
        paths = [self.write(n, b"x") for n in names]
        with patch.object(self.window, "_confirm_download_conflicts", return_value=answer) as ask:
            self.window._handle_upload(paths, "/r")
            wait_until(lambda: self.sent or ask.called, 30)
            wait_until(lambda: False, 0.1)
        return ask

    def test_new_files_go_without_a_question(self):
        self.upload(["new.txt"]).assert_not_called()
        self.assertEqual(self.sent, ["new.txt"])

    def test_existing_files_are_asked_about(self):
        for answer, sent in (("cancel", []), ("skip", ["new.txt"]), ("overwrite", ["old.txt", "new.txt"])):
            self.sent.clear()
            ask = self.upload(["old.txt", "new.txt"], answer)
            ask.assert_called_once()
            self.assertEqual([c[1] for c in ask.call_args.args[0]], ["old.txt"])
            self.assertEqual(self.sent, sent)

    def test_connection_lost_while_checking_is_logged(self):
        def lost(_path):
            self.conn.is_connected = False
        self.conn.lstat.side_effect = lost
        path = self.write("new.txt", b"x")
        with patch.object(self.s.transfer_widget, "log_message") as log:
            self.window._handle_upload([path], "/r")
            self.assertTrue(wait_until(lambda: log.called, 30))
        self.assertIn("not started", log.call_args.args[1])
        self.assertEqual(self.sent, [])

    def test_many_files_need_one_listing(self):
        names = ["old.txt"] + [f"n{i}" for i in range(MainWindow.LIST_FROM)]
        self.upload(names, "skip").assert_called_once()
        self.conn.lstat.assert_not_called()
        self.assertEqual(self.sent, names[1:])


# ----------------------------------------------------------------------------- SLURM job arrays
class TestArrayIds(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(sm.array_tasks("500_[1-3,7%2]"), ("500", {1, 2, 3, 7}))
        self.assertEqual(sm.array_tasks("500_[0-8:4]"), ("500", {0, 4, 8}))
        self.assertEqual(sm.array_tasks("500_4"), ("500", {4}))
        self.assertEqual(sm.array_tasks("500_[1,3,...]"), ("500", None))
        self.assertIsNone(sm.array_tasks("500"))
        self.assertEqual(sm._array_id("500", {7, 1, 2, 3}), "500_[1-3,7]")

    def left(self, gone, current):
        return list(sm.really_gone({j: {"id": j} for j in gone}, current))

    def test_really_gone(self):
        self.assertEqual(self.left(["500_[1-4]"], ["500_[2-4]", "500_1"]), [])
        self.assertEqual(self.left(["500_[1-4]"], ["500_[3-4]", "500_1"]), ["500_2"])
        self.assertEqual(self.left(["500_[1-100]"], []), ["500_[1-100]"])
        self.assertEqual(self.left(["500_[1-100]"], ["500_7"]), ["500_[1-6,8-100]"])
        self.assertEqual(self.left(["500_[1,3,...]"], ["500_9"]), [])
        self.assertEqual(self.left(["500_[1,3,...]"], ["501_9"]), ["500_[1,3,...]"])
        self.assertEqual(self.left(["500_3", "77"], ["500_4"]), ["500_3", "77"])
        self.assertEqual(self.left(["500_3"], ["500_[3]"]), [])  # requeued: waiting again


class TestJobArrayMonitor(TempDirCase):
    def setUp(self):
        super().setUp()
        for name, file in (("ACTIVE_JOBS_FILE", "a.json"), ("FINISHED_JOBS_FILE", "f.json")):
            p = patch.object(sm, name, Path(self.path(file)))
            p.start()
            self.addCleanup(p.stop)

        def run_now(fn, on_result=None, on_error=None, owner=None):
            on_result(fn())
        p = patch.object(sm, "run_async", side_effect=run_now)
        p.start()
        self.addCleanup(p.stop)
        self.squeue, self.sacct, self.cmds = "", "", []
        self.mon = self.monitor()

    def monitor(self):
        conn = MagicMock(is_connected=True, current_site_info={"host": "h", "port": 22, "username": "u"})

        def exec_command(cmd, timeout=30):
            self.cmds.append(cmd)
            if cmd.startswith("squeue"):
                return 0, self.squeue, ""
            if cmd.startswith("sacct -j"):
                return 0, self.sacct, ""
            return 0, "SINCE=2020-01-01T00:00:00\n" + self.away, ""
        self.away = ""
        conn.exec_command.side_effect = exec_command
        mon = sm.SlurmJobMonitorWidget(conn)
        self.addCleanup(mon.close)
        mon._send_system_notification = lambda *_a: None
        self.finished, self.started, self.reports = [], [], []
        mon.job_finished_notification.connect(lambda t, m, lv: self.finished.append(t))
        mon.job_started_notification.connect(lambda t, m, lv: self.started.append(t))
        mon.away_report_requested.connect(lambda t, m, lv: self.reports.append(m))
        return mon

    @staticmethod
    def listing(*jobs):
        return "\n".join(f"{i}|arr|short|u|{st}|0:10|1|n01|/w" for i, st in jobs)

    def refresh(self, *jobs):
        self.squeue = self.listing(*jobs)
        self.mon.refresh_jobs()

    def test_a_starting_task_is_no_finished_job(self):
        self.squeue = self.listing(("500_[1-4]", "PENDING"))
        self.mon.set_connected_state(True)
        for _ in range(3):
            self.refresh(("500_[2-4]", "PENDING"), ("500_1", "RUNNING"))
        self.assertEqual((self.finished, self.started), ([], ["SLURM job 500_1 started"]))
        self.assertEqual(self.mon._finished, {})
        self.sacct = "500_1|COMPLETED|0:20\n"
        self.refresh(("500_[2-4]", "PENDING"))
        self.assertEqual(self.finished, ["SLURM job 500_1 finished: COMPLETED"])

    def test_cancelled_array_is_one_finished_entry(self):
        self.squeue = self.listing(("500_[1-100]", "PENDING"))
        self.mon.set_connected_state(True)
        self.sacct = "500_[1-100]|CANCELLED by 1|0:00\n"
        self.refresh()
        self.assertIn("sacct -j 500 -X", self.cmds[-1])
        self.assertEqual({k: v["state"] for k, v in self.mon._finished.items()}, {"500_[1-100]": "CANCELLED"})

    def test_task_that_ran_between_two_refreshes(self):
        self.squeue = self.listing(("500_[1-3]", "PENDING"))
        self.mon.set_connected_state(True)
        self.sacct = "500_1|FAILED|0:01\n"
        self.refresh(("500_[2-3]", "PENDING"))
        self.assertEqual(self.finished, ["SLURM job 500_1 finished: FAILED"])

    def test_many_starting_tasks_are_one_message(self):
        self.squeue = self.listing(("500_[1-50]", "PENDING"))
        self.mon.set_connected_state(True)
        self.refresh(("500_[21-50]", "PENDING"), *((f"500_{i}", "RUNNING") for i in range(1, 21)))
        self.assertEqual(self.started, ["20 SLURM jobs started"])

    def test_array_that_moved_on_while_away(self):
        self.squeue = self.listing(("500_[1-40]", "PENDING"))
        self.mon.set_connected_state(True)
        self.mon.refresh_jobs()
        self.mon.close()
        self.mon = self.monitor()
        self.squeue = self.listing(("500_[31-40]", "PENDING"))
        self.away = "".join(f"500_{i}|arr|COMPLETED|0:01|2030-01-01T00:00:00|/w\n" for i in range(1, 30))
        self.mon.set_connected_state(True)
        self.assertEqual(sorted(self.mon._finished), sorted([f"500_{i}" for i in range(1, 30)] + ["500_[30]"]))
        self.assertEqual(len(self.reports), 1)

    def test_commands_work_in_csh(self):
        self.squeue = self.listing(("77", "RUNNING"))
        self.mon.set_connected_state(True)
        self.refresh()
        for cmd in self.cmds:
            if not cmd.startswith("sh -c "):
                self.assertNotIn("2>", cmd)

    def test_error_text_from_stderr_is_understood(self):
        self.mon.conn.exec_command.side_effect = lambda cmd, timeout=30: (127, "", "bash: squeue: command not found")
        self.mon.set_connected_state(True)
        self.assertIn("not installed", self.mon.lbl_status.text())


# ----------------------------------------------------------------------------- sites, processes
class TestFileZillaPort(unittest.TestCase):
    def test_same_host_on_another_port_is_another_site(self):
        site = {"id": "mine", "host": "gw", "port": 22, "username": "u", "auth_type": "password", "password": ""}
        other = {"id": "fz_x", "host": "gw", "port": 2222, "username": "u", "auth_type": "password",
                 "password": "secret", "name": "Other"}
        folder = Path(tempfile.mkdtemp(prefix="nodehop_sites_"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        with patch.object(cfg_mod, "SITES_FILE", folder / "sites.json"), \
                patch.object(cfg_mod, "parse_filezilla_sites", return_value=[other]):
            (folder / "sites.json").write_text(json.dumps([site]), encoding="utf-8")
            sites = cfg_mod.ConfigManager().sites
        by_port = {int(s["port"]): s for s in sites}
        self.assertEqual(sorted(by_port), [22, 2222])
        self.assertFalse(by_port[22].get("password"))


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TestWindowsProcessList(unittest.TestCase):
    def test_lists_a_child_with_its_command_line(self):
        from nodehop.utils.win_processes import list_processes
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "çalışma ŞĞİ"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        row = next(p for p in list_processes() if p["pid"] == child.pid)
        self.assertEqual(row["ppid"], os.getpid())
        self.assertIn("çalışma ŞĞİ", row["args"])
        self.assertLess(row["age"], 30)
        self.assertGreater(row["mem"], 100_000)


if __name__ == "__main__":
    unittest.main()
