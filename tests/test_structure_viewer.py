"""Right-click → Open in Latix Lite: which files, which command, and the copies of files on a server."""
import io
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
from nodehop.file_kind import kind_of_head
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
        if path not in self.files:
            raise FileNotFoundError(path)
        data, mtime = self.files[path]
        return SimpleNamespace(st_size=len(data), st_mtime=mtime, st_mode=stat.S_IFREG)

    def get(self, remote, local, callback=None, **_kw):
        self.fetched.append(remote)
        data = self.files[remote][0]
        with open(local, "wb") as f:
            for i in range(0, len(data), 4):
                f.write(data[i:i + 4])
                callback(min(i + 4, len(data)), len(data))


    def open(self, path, _mode):
        data, fake = io.BytesIO(self.files[path][0]), self

        class Remote(io.BytesIO):
            def read(self, n=-1):
                got = io.BytesIO.read(self, n)
                fake.read_bytes = getattr(fake, "read_bytes", 0) + len(got)
                return got

            def prefetch(self, *_a, **_k):
                pass
        return Remote(data.getvalue())


class FakeConn(mock.MagicMock):
    pass


def make_conn(files):
    conn = FakeConn()
    conn.is_connected = True
    conn.current_site_info = {"name": "CLUSTER", "host": "h", "username": "me", "port": 22}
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


CELL = "Mo S\n1.0\n3.16 0 0\n-1.58 2.7366 0\n0 0 20\n"
KINDS = {  # the first lines of one file of each kind
    ".vasp": CELL + "Mo S\n1 2\nSelective dynamics\nDirect\n0.333 0.667 0.5 T T F\n",
    ".xdatcar": CELL + "Mo S\n1 2\nDirect configuration=     1\n0.333 0.667 0.5\n",
    ".cif": "# made by hand\n\ndata_MoS2\n_cell_length_a 3.16\n",
    ".pdb": "REMARK x\nATOM      1  N   ALA A   1      11.104   6.134  -6.504  1.00  0.00           N\n",
    ".xyz": "3\nwater\nO 0.0 0.0 0.1\nH 0 0.7 -0.4\nH 0 -0.7 -0.4\n",
    ".extxyz": '2\nLattice="5 0 0 0 5 0 0 0 5" Properties=species:S:1:pos:R:3\nNa 0 0 0\nCl 2 2 2\n',
    ".lammpstrj": "ITEM: TIMESTEP\n0\nITEM: NUMBER OF ATOMS\n2\n",
    ".lmp": "LAMMPS data\n\n2 atoms\n1 atom types\n\n0.0 5.0 xlo xhi\n",
    ".xsf": "CRYSTAL\nPRIMVEC\n5 0 0\n0 5 0\n0 0 5\n",
    ".cube": "a\nb\n 2 0.0 0.0 0.0\n 4 0.5 0.0 0.0\n 4 0.0 0.5 0.0\n 4 0.0 0.0 0.5\n 6 0.0 1.0 1.0 1.0\n",
    ".gen": "2 S\nNa Cl\n1 1 0.0 0.0 0.0\n2 2 2.0 2.0 2.0\n",
    ".mol": "x\n  y\n\n  2  1  0  0  0  0  0  0  0  0999 V2000\n",
    ".outcar": " vasp.6.4.2 20Jul23\n",
    ".vasprun": '<?xml version="1.0" encoding="ISO-8859-1"?>\n<modeling>\n',
    ".traj": "- of UlmASE-Trajectory",
}
NO_KINDS = ("", "hello\nworld\n", "#!/bin/bash\n#SBATCH -N 1\n", "1\n2\n3\n4\n5\n6\n7\n8\n", "data_ = 5\nprint(1)\n", "3\n\n1 2 3\n",
            "NSW = 0\nENCUT = 500\n", "Automatic mesh\n0\nGamma\n4 4 1\n0 0 0\n", "0.1 0.2 0.3\n" * 20, CELL, CELL + "Mo S\n1 2\n")


class TestNames(unittest.TestCase):
    def test_the_content_tells(self):
        for kind, text in KINDS.items():
            self.assertEqual(kind_of_head(text.encode()), kind)
            self.assertEqual(kind_of_head(text.replace("\n", "\r\n").encode()), kind, "Windows line ends")
        for text in NO_KINDS:
            self.assertEqual(kind_of_head(text.encode()), "", text)
        self.assertEqual(kind_of_head(b"\0\1" * 50), "")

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
            sv.start(sv.find_viewer(), ["/a b/POSCAR", "-x.cif"], ["T:/r/POSCAR"], server="me@h:22")
        self.assertTrue(wait_until(lambda: os.path.exists(out)))
        with open(out) as f:
            self.assertEqual(f.read().splitlines(), ["--source", "T:/r/POSCAR", "--server", "me@h:22", "--", "/a b/POSCAR", "-x.cif", "qpa="])

    def test_not_installed(self):
        with mock.patch.dict(os.environ, {"PATH": self.tmp.name}), mock.patch.object(sv.Path, "home", lambda: sv.Path(self.tmp.name)):
            self.assertIsNone(sv.find_viewer())


class TestCopies(Base):
    def fetch(self, conn, *paths, cancelled=lambda: False):
        return sv.fetch(conn, paths, lambda *_: None, cancelled)

    def test_copied_once_and_again_when_it_changed(self):
        conn = make_conn({"/r/a/POSCAR": [b"one", 1000], "/r/b/POSCAR": [b"two", 1000]})
        got = self.fetch(conn, "/r/a/POSCAR", "/r/b/POSCAR")
        self.assertEqual([s for _, s in got], ["CLUSTER:/r/a/POSCAR", "CLUSTER:/r/b/POSCAR"])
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
        with self.assertRaises(FileNotFoundError):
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


class TestFollowing(Base):
    def start(self, conn, path, **kw):
        copy = sv.fetch(conn, [path], lambda *_: None, lambda: False)[0][0]
        f = sv.Follower(conn, path, copy, every=0.05)
        self.addCleanup(f.stop)
        f.start()
        return f, copy

    @staticmethod
    def text(path):
        with open(path, "rb") as f:
            return f.read()

    def test_new_states_come_until_the_viewer_lets_go(self):
        conn = make_conn({"/r/CONTCAR": [b"one", 1000]})
        files = conn.sftp_fake.files
        f, copy = self.start(conn, "/r/CONTCAR")
        files["/r/CONTCAR"] = [b"two", 1001]
        self.assertTrue(wait_until(lambda: self.text(copy) == b"two"))
        files["/r/CONTCAR"] = [b"", 1002]  # the next run empties it
        time.sleep(0.2)
        self.assertEqual(self.text(copy), b"two")
        files["/r/CONTCAR"] = [b"three", 1003]
        self.assertTrue(wait_until(lambda: self.text(copy) == b"three"))
        conn.is_connected = False
        self.assertTrue(wait_until(lambda: self.text(copy + ".sync").startswith(b"error")))
        conn.is_connected = True
        self.assertTrue(wait_until(lambda: self.text(copy + ".sync") == b"ok"))
        os.unlink(copy + ".live")  # "Stop" in the viewer
        f.join(3)
        self.assertFalse(f.is_alive())
        self.assertEqual(os.listdir(os.path.dirname(copy)), ["CONTCAR"])

    def test_it_ends_when_the_viewer_is_gone(self):
        f, copy = self.start(make_conn({"/r/POSCAR": [b"x", 1000]}), "/r/POSCAR")
        self.assertTrue(f.wanted())  # the viewer is still starting
        f._began -= sv.START_SECONDS + 1
        self.assertFalse(f.wanted())
        f.join(3)
        self.assertFalse(f.is_alive())

    def test_of_a_growing_file_only_the_new_part(self):
        old = bytes(range(256)) * 400
        conn = make_conn({"/r/XDATCAR": [old, 1000]})
        fake = conn.sftp_fake
        copy = sv.Path(sv.fetch(conn, ["/r/XDATCAR"], lambda *_: None, lambda: False)[0][0])
        fake.files["/r/XDATCAR"] = [old + b"new frame", 1001]
        self.assertTrue(sv.update_copy(fake, "/r/XDATCAR", copy, lambda: False))
        self.assertEqual(copy.read_bytes(), old + b"new frame")
        self.assertEqual(fake.read_bytes, sv.TAIL_CHECK + 9)
        self.assertFalse(sv.update_copy(fake, "/r/XDATCAR", copy, lambda: False))
        again = b"z" * (len(old) + 5000)  # longer, but another run
        fake.files["/r/XDATCAR"] = [again, 1002]
        self.assertTrue(sv.update_copy(fake, "/r/XDATCAR", copy, lambda: False))
        self.assertEqual(copy.read_bytes(), again)
        self.assertEqual(os.listdir(copy.parent), ["XDATCAR"])

    def test_one_follower_per_file_and_closing_the_tab_ends_it(self):
        conn = make_conn({"/r/POSCAR": [b"x", 1000]})
        copy = sv.fetch(conn, ["/r/POSCAR"], lambda *_: None, lambda: False)[0][0]
        f = sv.follow(conn, "/r/POSCAR", copy)
        self.assertIs(sv.follow(conn, "/r/POSCAR", copy), f)
        sv.stop_following(make_conn({}))
        self.assertTrue(f.wanted())
        sv.stop_following(conn)
        f.join(3)
        self.assertFalse(f.is_alive())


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
                self.assertEqual([a.text() for a in acts], ["Open in Latix Lite", "Follow live in Latix Lite"])
                acts, _m = self.labels(pane, [entry("/r/POSCAR"), entry("/r/a.cif")])
                self.assertEqual([a.text() for a in acts], ["Compare 2 structures in Latix Lite", "Open 2 files in Latix Lite"])
                for sel in ([entry("/r/INCAR")], [entry("/r/POSCAR"), entry("/r/INCAR")], [entry("/r/x.cif", is_dir=True)], []):
                    self.assertEqual(self.labels(pane, sel)[0], [])
            with mock.patch.object(sv, "find_viewer", lambda: None):
                self.assertEqual(self.labels(pane, [entry("/r/POSCAR")])[0], [])

    def test_a_structure_may_have_any_name(self):
        good = {"mos2": KINDS[".vasp"], "WS2_relaxed.old": KINDS[".cif"], "md": KINDS[".xdatcar"], "1abc": KINDS[".pdb"]}
        bad = {"script": "#!/bin/bash\nsrun vasp\n", "numbers": "1\n2\n3 3 3\n4 4 4\n5 5 5\n6\n7\n8\n", "empty": ""}
        local = LocalPane()
        self.addCleanup(local.close)
        for name, body in {**good, **bad, "INCAR": KINDS[".vasp"], "data.csv": KINDS[".vasp"]}.items():
            path = os.path.join(self.tmp.name, name)
            with open(path, "w") as f:
                f.write(body)
            with mock.patch.object(sv, "find_viewer", lambda: "/x/latix-lite"):
                acts, _m = self.labels(local, [entry(path)])
                self.assertEqual(len(acts), 2 if name in good else 0, name)
        conn = make_conn({f"/r/{n}": [b.encode(), 1000] for n, b in {**good, **bad}.items()})
        remote = RemotePane(conn)
        self.addCleanup(remote.close)
        with mock.patch.object(sv, "find_viewer", lambda: "/x/latix-lite"), mock.patch.object(sv, "start") as start, \
                mock.patch.object(QMessageBox, "warning") as warn:
            self.assertEqual(self.labels(remote, [entry("/r/KPOINTS")])[0], [])
            acts, _m = self.labels(remote, [entry("/r/mos2")])
            acts[0].trigger()
            self.assertTrue(wait_until(lambda: start.called))
            acts, _m = self.labels(remote, [entry("/r/script")])
            acts[0].trigger()
            self.assertTrue(wait_until(lambda: warn.called))
            self.assertIn("script is not a structure file", warn.call_args.args[2])
            self.assertEqual((start.call_count, conn.sftp_fake.fetched), (1, ["/r/mos2"]))  # not even copied

    def test_local_file_goes_straight_to_the_viewer(self):
        pane = LocalPane()
        self.addCleanup(pane.close)
        with mock.patch.object(sv, "find_viewer", lambda: "/x/latix-lite"), mock.patch.object(sv, "start") as start:
            acts, _m = self.labels(pane, [entry("/r/POSCAR")])
            acts[0].trigger()
            acts[1].trigger()
        self.assertEqual(start.call_args_list, [mock.call("/x/latix-lite", ["/r/POSCAR"], (), live=False, server="", compare=False),
                                                mock.call("/x/latix-lite", ["/r/POSCAR"], (), live=True, server="", compare=False)])

    def test_remote_file_is_copied_first(self):
        conn = make_conn({"/r/POSCAR": [b"atoms", 1000]})
        pane = RemotePane(conn)
        self.addCleanup(pane.close)
        with mock.patch.object(sv, "start") as start:
            pane.open_in_structure_viewer("/x/latix-lite", [entry("/r/POSCAR", 5)])
            self.assertTrue(wait_until(lambda: start.called))
        viewer, files, sources = start.call_args.args
        self.assertEqual((viewer, list(sources)), ("/x/latix-lite", ["CLUSTER:/r/POSCAR"]))
        self.assertEqual(start.call_args.kwargs, {"live": False, "server": "me@h:22", "compare": False})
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

    def test_folders_are_compared_by_the_structure_in_them(self):
        conn = make_conn({"/r/a/CONTCAR": [b"end a", 1000], "/r/a/POSCAR": [b"start", 1000],
                          "/r/b/CONTCAR": [b"", 1000], "/r/b/POSCAR": [b"start b", 1000], "/r/x.cif": [b"cif", 1000]})
        pane = RemotePane(conn)
        self.addCleanup(pane.close)
        sel = [entry("/r/a", is_dir=True), entry("/r/b", is_dir=True), entry("/r/x.cif")]
        with mock.patch.object(sv, "find_viewer", lambda: "/x/latix-lite"), mock.patch.object(sv, "start") as start, \
                mock.patch.object(QMessageBox, "warning") as warn:
            acts, _m = self.labels(pane, sel)
            self.assertEqual([a.text() for a in acts], ["Compare 3 structures in Latix Lite"])
            acts[0].trigger()
            self.assertTrue(wait_until(lambda: start.called))
            self.assertEqual(list(start.call_args.args[2]), ["CLUSTER:/r/a/CONTCAR", "CLUSTER:/r/b/POSCAR", "CLUSTER:/r/x.cif"])
            self.assertTrue(start.call_args.kwargs["compare"])
            self.assertEqual([open(f, "rb").read() for f in start.call_args.args[1]], [b"end a", b"start b", b"cif"])
            pane.open_in_structure_viewer("/x/latix-lite", [sel[0], entry("/r/empty", is_dir=True)], compare=True)
            self.assertTrue(wait_until(lambda: warn.called))
        self.assertIn("No CONTCAR or POSCAR in: empty", warn.call_args.args[2])
        self.assertEqual(start.call_count, 1)

    def test_local_folders_are_compared(self):
        pane = LocalPane()
        self.addCleanup(pane.close)
        with tempfile.TemporaryDirectory() as top:
            sel = []
            for name in ("one", "two"):
                os.mkdir(os.path.join(top, name))
                sel.append(entry(os.path.join(top, name), is_dir=True))
            with open(os.path.join(top, "one", "POSCAR"), "w") as f:
                f.write("x")
            with mock.patch.object(sv, "start") as start, mock.patch.object(QMessageBox, "information") as said:
                pane.open_in_structure_viewer("/x/latix-lite", sel, compare=True)
                self.assertIn("two", said.call_args.args[2])
                with open(os.path.join(top, "two", "CONTCAR"), "w") as f:
                    f.write("x")
                pane.open_in_structure_viewer("/x/latix-lite", sel, compare=True)
        self.assertEqual([os.path.relpath(f, top).replace(os.sep, "/") for f in start.call_args.args[1]], ["one/POSCAR", "two/CONTCAR"])
        self.assertTrue(start.call_args.kwargs["compare"])


if __name__ == "__main__":
    unittest.main()
