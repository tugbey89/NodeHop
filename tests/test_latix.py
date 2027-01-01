"""Right-click → Analyse in Latix: which files, how Latix is found and started, what is copied from a server."""
import os
import stat
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import test_structure_viewer as base
from test_structure_viewer import LocalPane, QMenu, QMessageBox, RemotePane, entry, make_conn, sv, wait_until

from nodehop import latix


def conn_with(files):
    conn = make_conn(files)

    def listdir_attr(folder):
        rows = [SimpleNamespace(filename=os.path.basename(p), st_mode=stat.S_IFREG) for p in files if os.path.dirname(p) == folder]
        if not rows:
            raise FileNotFoundError(folder)
        return rows
    conn.sftp_fake.listdir_attr = listdir_attr
    return conn


def analyse_actions(pane, selected):
    menu = QMenu()
    pane.build_context_menu(menu, selected)
    return [a for a in menu.actions() if a.text() == "Analyse in Latix"], menu


class TestCommand(base.Base):
    def test_names(self):
        for n in ("OUTCAR", "OUTCAR.gz", "OUTCAR_2", "OUTCAR.relax", "vasprun.xml", "vasprun_hse.xml", "vasprun.xml.gz"):
            self.assertTrue(latix.is_run_output(n), n)
        for n in ("outcars", "OUTCAR.txt", "OUTCAR.png", "vasprun.py", "a.xml", "POSCAR", "INCAR"):
            self.assertFalse(latix.is_run_output(n), n)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the applications menu of Linux")
    def test_found_by_command_or_in_the_applications_menu(self):
        home = self.tmp.name
        prog, out = os.path.join(home, "run me.sh"), os.path.join(home, "out")
        with open(prog, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{out}.part"\nmv "{out}.part" "{out}"\n')
        os.chmod(prog, 0o755)
        apps = os.path.join(home, "share", "applications")
        os.makedirs(apps)
        env = {"PATH": "/usr/bin:/bin", "XDG_DATA_HOME": os.path.join(home, "share"), "XDG_DATA_DIRS": "/none"}
        with mock.patch.dict(os.environ, env), mock.patch.object(latix.Path, "home", lambda: latix.Path(home)):
            self.assertIsNone(latix.find())
            with open(os.path.join(apps, "latix.desktop"), "w") as f:
                f.write(f'[Desktop Entry]\nName=Latix\nExec="{prog}" %f\n')
            self.assertEqual(latix.find(), [prog])
            latix.start(latix.find(), "/a b/OUTCAR", "T:/r/OUTCAR", "me@h:22")
            self.assertTrue(wait_until(lambda: os.path.exists(out)))
            with open(out) as f:
                self.assertEqual(f.read().splitlines(), ["--analyse", "--source", "T:/r/OUTCAR", "--server", "me@h:22", "--", "/a b/OUTCAR"])
            os.remove(prog)
            self.assertIsNone(latix.find())


class TestCopies(base.Base):
    def fetch(self, conn, path, cancelled=lambda: False):
        seen = []
        got = latix.fetch(conn, path, lambda *a: seen.append(a), cancelled)
        return got, seen

    def test_the_neighbours_come_along(self):
        d = "/scratch/me/PBE/band/"
        doscar = b"head\n" + b"1 2 3\n" * 10
        files = {d + "vasprun.xml": [b"<modeling>", 1000], d + "INCAR": [b"NSW = 0", 1000], d + "KPOINTS": [b"Line", 1000],
                 d + "DOSCAR": [doscar, 1000], d + "POSCAR": [b"", 1000], d + "WAVECAR": [b"big", 1000], d + "CHGCAR": [b"big", 1000]}
        conn = conn_with(files)
        with mock.patch.object(latix, "DOSCAR_MAX", 20):
            (copy, place), seen = self.fetch(conn, d + "vasprun.xml")
        folder = os.path.dirname(copy)
        self.assertEqual(place, f"CLUSTER:{d}vasprun.xml")
        self.assertTrue(folder.endswith(os.path.join("me", "PBE", "band")))
        self.assertEqual(sorted(os.listdir(folder)), ["DOSCAR", "INCAR", "KPOINTS", "vasprun.xml"])
        with open(os.path.join(folder, "DOSCAR"), "rb") as f:
            self.assertEqual(f.read(), b"head\n1 2 3\n1 2 3\n")  # whole lines only
        self.assertEqual(seen[-1][0], seen[-1][1])
        n = len(conn.sftp_fake.fetched)
        del files[d + "KPOINTS"]  # gone on the server: gone here too, and nothing is copied twice
        again, _seen = self.fetch(conn, d + "vasprun.xml")
        self.assertEqual(again[0], copy)
        self.assertNotIn("KPOINTS", os.listdir(folder))
        self.assertLessEqual(len(conn.sftp_fake.fetched) - n, 1)  # the DOSCAR, now whole
        files[d + "OUTCAR"] = [b"out", 1000]
        other, _seen = self.fetch(conn, d + "OUTCAR")
        self.assertNotEqual(os.path.dirname(other[0]), folder)  # the open window keeps its file
        self.assertTrue(os.path.exists(copy))

    def test_a_neighbour_too_big_stays_and_errors_are_told(self):
        conn = conn_with({"/r/OUTCAR": [b"x" * 50, 1], "/r/IBZKPT": [b"y" * 50, 1]})
        with mock.patch.object(latix, "NEIGHBOUR_MAX", 20):
            (copy, _place), _seen = self.fetch(conn, "/r/OUTCAR")
        self.assertEqual(os.listdir(os.path.dirname(copy)), ["OUTCAR"])
        with self.assertRaises(FileNotFoundError):
            self.fetch(conn, "/r/vasprun.xml")
        with self.assertRaises(sv.Cancelled):
            conn.sftp_fake.files["/r/OUTCAR"] = [b"z" * 60, 2]
            self.fetch(conn, "/r/OUTCAR", cancelled=lambda: True)
        self.assertEqual(conn.release_sftp.call_args.kwargs, {"broken": True})


class TestMenus(base.Base):
    def test_offered_for_one_output_file_when_latix_is_there(self):
        remote, local = RemotePane(make_conn({})), LocalPane()
        self.addCleanup(remote.close)
        self.addCleanup(local.close)
        for pane in (remote, local):
            with mock.patch.object(latix, "find", lambda: ["/x/latix"]):
                self.assertEqual(len(analyse_actions(pane, [entry("/r/OUTCAR")])[0]), 1)
                for sel in ([entry("/r/POSCAR")], [entry("/r/OUTCAR", is_dir=True)], [entry("/r/OUTCAR"), entry("/r/vasprun.xml")]):
                    self.assertEqual(analyse_actions(pane, sel)[0], [])
            with mock.patch.object(latix, "find", lambda: None):
                self.assertEqual(analyse_actions(pane, [entry("/r/OUTCAR")])[0], [])

    def test_from_here_and_from_a_server(self):
        conn = conn_with({"/r/run/OUTCAR": [b"out", 1000], "/r/run/INCAR": [b"IBRION = 0", 1000]})
        remote, local = RemotePane(conn), LocalPane()
        self.addCleanup(remote.close)
        self.addCleanup(local.close)
        with mock.patch.object(latix, "find", lambda: ["/x/latix"]), mock.patch.object(latix, "start") as start, \
                mock.patch.object(QMessageBox, "warning") as warn:
            acts, _menu = analyse_actions(local, [entry("/home/me/OUTCAR")])
            acts[0].trigger()
            start.assert_called_once_with(["/x/latix"], "/home/me/OUTCAR", "", "")
            start.reset_mock()
            acts, _menu = analyse_actions(remote, [entry("/r/run/OUTCAR")])
            acts[0].trigger()
            self.assertTrue(wait_until(lambda: start.called))
            command, copy, place, server = start.call_args.args
            self.assertEqual((command, place, server), (["/x/latix"], "CLUSTER:/r/run/OUTCAR", "me@h:22"))
            self.assertEqual(sorted(os.listdir(os.path.dirname(copy))), ["INCAR", "OUTCAR"])
            remote.analyse_in_latix(["/x/latix"], entry("/r/gone/OUTCAR"))
            self.assertTrue(wait_until(lambda: warn.called))


if __name__ == "__main__":
    unittest.main()
