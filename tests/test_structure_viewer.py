"""Right-click → Open in Latix Lite: which files, which command, and the copies of files on a server."""
import os
import stat
import sys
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
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox

from nodehop import structure_viewer as sv
from nodehop.ui.local_pane import LocalPane
from nodehop.ui.remote_pane import RemotePane

app = QApplication.instance() or QApplication([])


def wait_until(check, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if check():
            return True
        time.sleep(0.01)
    return False


def entry(path, size=10, is_dir=False):
    return {"name": os.path.basename(path), "path": path, "is_dir": is_dir, "is_link": False, "size": size, "mtime": 100}


class FakeSftp:
    def __init__(self, files):
        self.files = files  # path -> [bytes, mtime]
        self.fetched = []

    def stat(self, path):
        data, mtime = self.files[path]
        return SimpleNamespace(st_size=len(data), st_mtime=mtime)

    def get(self, remote, local, callback=None, **_kw):
        self.fetched.append(remote)
        data = self.files[remote][0]
        with open(local, "wb") as f:
            for i in range(0, len(data), 4):
                f.write(data[i:i + 4])
                callback(min(i + 4, len(data)), len(data))


class FakeConn(mock.MagicMock):
    pass


def make_conn(files):
    conn = FakeConn()
    conn.is_connected = True
    conn.current_site_info = {"name": "TRUBA", "host": "h", "username": "me", "port": 22}
    conn.sftp_fake = FakeSftp(files)
    conn.acquire_sftp.side_effect = lambda *a, **k: conn.sftp_fake
    return conn


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(sv, "copies_dir", lambda: sv.Path(self.tmp.name) / "viewed")
        p.start()
        self.addCleanup(p.stop)


class TestNames(unittest.TestCase):
    def test_structure_files(self):
        for n in ("POSCAR", "CONTCAR", "POSCAR_relaxed", "POSCAR1", "XDATCAR", "OUTCAR", "OUTCAR.gz", "vasprun.xml", "a.CIF",
                  "md.extxyz", "traj.lammpstrj", "dump.lammpstrj", "dump.run1", "data.water", "POSCAR.vasp", "x.cif.gz"):
            self.assertTrue(sv.is_structure_name(n), n)

    def test_other_files(self):
        for n in ("INCAR", "KPOINTS", "POTCAR", "POSCAR.png", "data.csv", "job.sh", "slurm-1.out", "notes.txt", "a.xml",
                  "POSCARS.tar.gz", "positions", "dump.log", "x.py"):
            self.assertFalse(sv.is_structure_name(n), n)


class TestCommand(Base):
    @unittest.skipIf(sys.platform == "win32", "a shell script")
    def test_the_viewer_gets_files_places_and_a_clean_environment(self):
        prog, out = os.path.join(self.tmp.name, "latix-lite"), os.path.join(self.tmp.name, "out")
        with open(prog, "w") as f:
            f.write(f'#!/bin/sh\n{{ printf "%s\\n" "$@"; echo "qpa=$QT_QPA_PLATFORM"; }} > "{out}.part"\nmv "{out}.part" "{out}"\n')
        os.chmod(prog, 0o755)
        with mock.patch.dict(os.environ, {"PATH": self.tmp.name + os.pathsep + os.environ["PATH"], "QT_QPA_PLATFORM": "offscreen"}):
            self.assertEqual(sv.find_viewer(), prog)
            sv.start(sv.find_viewer(), ["/a b/POSCAR", "-x.cif"], ["T:/r/POSCAR"])
        self.assertTrue(wait_until(lambda: os.path.exists(out)))
        with open(out) as f:
            self.assertEqual(f.read().splitlines(), ["--source", "T:/r/POSCAR", "--", "/a b/POSCAR", "-x.cif", "qpa="])

    def test_not_installed(self):
        with mock.patch.dict(os.environ, {"PATH": self.tmp.name}), mock.patch.object(sv.Path, "home", lambda: sv.Path(self.tmp.name)):
            self.assertIsNone(sv.find_viewer())


class TestCopies(Base):
    def fetch(self, conn, *paths, cancelled=lambda: False):
        return sv.fetch(conn, paths, lambda *_: None, cancelled)

    def test_copied_once_and_again_when_it_changed(self):
        conn = make_conn({"/r/a/POSCAR": [b"one", 1000], "/r/b/POSCAR": [b"two", 1000]})
        got = self.fetch(conn, "/r/a/POSCAR", "/r/b/POSCAR")
        self.assertEqual([s for _, s in got], ["TRUBA:/r/a/POSCAR", "TRUBA:/r/b/POSCAR"])
        self.assertNotEqual(got[0][0], got[1][0])
        self.assertEqual([open(c, "rb").read() for c, _ in got], [b"one", b"two"])
        self.assertEqual(self.fetch(conn, "/r/a/POSCAR")[0], got[0])
        self.assertEqual(len(conn.sftp_fake.fetched), 2)  # still current: not copied again
        conn.sftp_fake.files["/r/a/POSCAR"] = [b"new", 1005]  # same size, newer
        self.assertEqual(self.fetch(conn, "/r/a/POSCAR")[0], got[0])
        self.assertEqual(open(got[0][0], "rb").read(), b"new")
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(got[0][0])).st_mode), 0o700)

    def test_cancel_and_errors_leave_no_half_file(self):
        conn = make_conn({"/r/POSCAR": [b"x" * 40, 1000]})
        with self.assertRaises(sv.Cancelled):
            self.fetch(conn, "/r/POSCAR", cancelled=lambda: True)
        self.assertEqual(conn.release_sftp.call_args.kwargs, {"broken": True})
        folder = sv.copy_path(conn, "/r/POSCAR").parent
        self.assertEqual(os.listdir(folder), [])
        with self.assertRaises(KeyError):
            self.fetch(conn, "/r/gone")

    def test_old_copies_go(self):
        conn = make_conn({"/r/POSCAR": [b"x", 1000]})
        copy = self.fetch(conn, "/r/POSCAR")[0][0]
        keep = os.path.join(sv.copies_dir(), "not-ours")
        os.mkdir(keep)
        sv.remove_old_copies()
        self.assertTrue(os.path.exists(copy))
        sv.remove_old_copies(time.time() + sv.KEEP_SECONDS + 60)
        self.assertFalse(os.path.exists(copy))
        self.assertTrue(os.path.isdir(keep))


class TestMenus(Base):
    def labels(self, pane, selected):
        menu = QMenu()
        pane.build_context_menu(menu, selected)
        return [a for a in menu.actions() if "Latix Lite" in a.text()], menu

    def test_offered_for_structures_only_when_installed(self):
        remote = RemotePane(make_conn({}))
        local = LocalPane()
        self.addCleanup(remote.close)
        self.addCleanup(local.close)
        for pane in (remote, local):
            with mock.patch.object(sv, "find_viewer", lambda: "/x/latix-lite"):
                acts, _m = self.labels(pane, [entry("/r/POSCAR")])
                self.assertEqual([a.text() for a in acts], ["Open in Latix Lite"])
                acts, _m = self.labels(pane, [entry("/r/POSCAR"), entry("/r/a.cif")])
                self.assertEqual([a.text() for a in acts], ["Open 2 files in Latix Lite"])
                for sel in ([entry("/r/INCAR")], [entry("/r/POSCAR"), entry("/r/INCAR")], [entry("/r/x.cif", is_dir=True)], []):
                    self.assertEqual(self.labels(pane, sel)[0], [])
            with mock.patch.object(sv, "find_viewer", lambda: None):
                self.assertEqual(self.labels(pane, [entry("/r/POSCAR")])[0], [])

    def test_local_file_goes_straight_to_the_viewer(self):
        pane = LocalPane()
        self.addCleanup(pane.close)
        with mock.patch.object(sv, "find_viewer", lambda: "/x/latix-lite"), mock.patch.object(sv, "start") as start:
            acts, _m = self.labels(pane, [entry("/r/POSCAR")])
            acts[0].trigger()
        start.assert_called_once_with("/x/latix-lite", ["/r/POSCAR"], ())

    def test_remote_file_is_copied_first(self):
        conn = make_conn({"/r/POSCAR": [b"atoms", 1000]})
        pane = RemotePane(conn)
        self.addCleanup(pane.close)
        with mock.patch.object(sv, "start") as start:
            pane.open_in_structure_viewer("/x/latix-lite", [entry("/r/POSCAR", 5)])
            self.assertTrue(wait_until(lambda: start.called))
        viewer, files, sources = start.call_args.args
        self.assertEqual((viewer, list(sources)), ("/x/latix-lite", ["TRUBA:/r/POSCAR"]))
        self.assertEqual(open(files[0], "rb").read(), b"atoms")

    def test_big_remote_file_asks(self):
        conn = make_conn({"/r/XDATCAR": [b"atoms", 1000]})
        pane = RemotePane(conn)
        self.addCleanup(pane.close)
        with mock.patch.object(sv, "start") as start, \
                mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as ask:
            pane.open_in_structure_viewer("/x/latix-lite", [entry("/r/XDATCAR", sv.ASK_ABOVE + 1)])
            wait_until(lambda: start.called, 0.3)
        self.assertEqual((ask.call_count, start.called, conn.sftp_fake.fetched), (1, False, []))

    def test_failed_copy_says_why(self):
        pane = RemotePane(make_conn({}))
        self.addCleanup(pane.close)
        with mock.patch.object(sv, "start") as start, mock.patch.object(QMessageBox, "warning") as warn:
            pane.open_in_structure_viewer("/x/latix-lite", [entry("/r/gone")])
            self.assertTrue(wait_until(lambda: warn.called))
        self.assertFalse(start.called)


if __name__ == "__main__":
    unittest.main()
