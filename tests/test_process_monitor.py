import os
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import sys
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.ui import process_monitor as pm


def _sync_run_async(fn, *args, on_result=None, on_error=None, owner=None):
    try:
        res = fn(*args)
    except Exception as e:  # pragma: no cover - reported like the real helper
        on_error(str(e))
        return
    on_result(res)


def _ps(*lines, me=500, parent=499):
    return "\n".join([f"{pm.SELF_MARK} {me} {parent}", *lines]) + "\n"


class TestClassify(unittest.TestCase):
    def test_scripts(self):
        for args, label in [
            ("python train.py --epochs 3", "train.py"),
            ("/usr/bin/python3.11 -u /a/b/run.py", "run.py"),
            ("python3 -m torch.distributed.run x.py", "-m torch.distributed.run"),
            ("bash run.sh arg", "run.sh"),
            ("Rscript fit.R", "fit.R"),
            ("/usr/lib/R/bin/exec/R --no-echo --file=a.R", "a.R"),
            ("julia sim.jl", "sim.jl"),
            ("perl -w x.pl", "x.pl"),
            ('"C:\\Python311\\python.exe" "C:\\x y\\t.py"', "t.py"),
            ("./run.sh", "run.sh"),
        ]:
            is_script, got, _interp = pm.classify(args)
            self.assertTrue(is_script, args)
            self.assertEqual(got, label, args)

    def test_not_scripts(self):
        for args in ["-bash", "bash", "zsh", "python", "/bin/sh -c echo hi", "bash -lc 'x'",
                     "/usr/bin/pipewire", "sshd: me@notty", ""]:
            self.assertFalse(pm.classify(args)[0], args)

    def test_etime(self):
        self.assertEqual(pm.parse_etime("1-02:03:04"), 93784)
        self.assertEqual(pm.parse_etime("02:03:04"), 7384)
        self.assertEqual(pm.parse_etime("03:04"), 184)
        self.assertEqual(pm.parse_etime("bogus"), 0)


class TestParsePs(unittest.TestCase):
    def test_own_commands_are_left_out(self):
        out = _ps(
            "  499     1 Ss   10:00  0.0  0.0 bash -c sh -c '...'",
            "  500   499 S    00:01  0.0  0.0 sh -c echo NODEHOP_SELF",
            "  501   500 R    00:00  0.0  0.0 ps -ww -x -o pid=",
            "  700     1 Sl   1-01:00:00 99.5  2.5 python train.py --lr 0.1",
        )
        rows = pm.parse_ps(out)
        self.assertEqual([r["pid"] for r in rows], [700])
        r = rows[0]
        self.assertEqual((r["script"], r["cpu"], r["mem"], r["secs"]), ("train.py", "99.5", "2.5", 90000))
        self.assertEqual(r["args"], "python train.py --lr 0.1")

    def test_commands_are_quoted_for_csh(self):
        # Everything runs inside `sh -c '…'` so a csh / tcsh login shell never parses it
        self.assertTrue(pm.LIST_CMD.startswith("sh -c '"))
        self.assertTrue(pm.details_cmd(42).startswith("sh -c '"))
        self.assertIn("p=42;", pm.cwd_cmd(42))
        with self.assertRaises((TypeError, ValueError)):
            pm.cwd_cmd("1; rm -rf ~")


class TestMonitor(unittest.TestCase):
    def _monitor(self, outputs):
        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {"host": "hpc", "port": 22, "username": "u"}
        conn.exec_command.side_effect = [(0, o, "") for o in outputs]
        mon = pm.ProcessMonitorWidget(pm.ProcessSource(conn))
        return mon, conn

    def test_lists_scripts_and_announces_long_ones_that_end(self):
        pm._ANNOUNCED.clear()
        first = _ps("700 1 Sl 05:00 10.0 1.0 python train.py",
                    "701 700 Sl 05:00 1.0 1.0 python train.py",       # its data loader worker
                    "702 1 S 00:10 0.0 0.0 bash quick.sh",            # too short to announce
                    "800 1 S 10:00 0.0 0.0 /usr/bin/vim notes.txt")
        second = _ps("900 1 S 00:01 0.0 0.0 python next.py")
        mon, _conn = self._monitor([first, second, second])
        ended = []
        mon.process_ended.connect(lambda t, m, lvl: ended.append(t))
        with patch.object(pm, "run_async", side_effect=_sync_run_async):
            mon.set_connected_state(True)
            mon.refresh()
            self.assertEqual(mon.table.rowCount(), 3)  # vim is not a script
            mon.chk_scripts.setChecked(False)
            self.assertEqual(mon.table.rowCount(), 4)
            mon.chk_scripts.setChecked(True)
            mon.refresh()
            self.assertEqual(ended, ["Script ended: train.py"])  # once: not for the worker / short one
            self.assertEqual(mon.table.rowCount(), 1)
            # a second tab watching the same server does not announce it again
            other, _c = self._monitor([first, second])
            other.process_ended.connect(lambda t, m, lvl: ended.append("again"))
            other.set_connected_state(True)
            other.refresh()
            other.refresh()
            self.assertEqual(ended, ["Script ended: train.py"])

    def test_late_answer_after_disconnect_is_dropped(self):
        mon, _conn = self._monitor([_ps("700 1 S 01:00 0.0 0.0 python a.py")])
        captured = []
        with patch.object(pm, "run_async", side_effect=lambda fn, *a, on_result=None, on_error=None, owner=None:
                          captured.append((fn, on_result))):
            mon.set_connected_state(True)
            mon.refresh()
            mon.set_connected_state(False)
        fn, on_result = captured[-1]
        on_result(fn())
        self.assertEqual(mon.table.rowCount(), 0)

    def test_switcher_left_follows_other_computer(self):
        server = MagicMock(is_connected=False, current_site_info={})
        host = MagicMock(is_connected=True, current_site_info={"host": "home"})
        sw = pm.ProcessSwitcher(server)
        sw.set_left_connection(host)
        self.assertIs(sw.stack.currentWidget(), sw.local)  # this computer works without a connection
        sw.set_left_available(True, "home")
        self.assertIs(sw.stack.currentWidget(), sw.left)
        sw.show_side("right")
        self.assertIs(sw.stack.currentWidget(), sw.right)
        sw.show_side("left")
        sw.set_left_available(False)
        self.assertIs(sw.stack.currentWidget(), sw.local)
        for mon in sw.monitors():
            mon.set_connected_state(False)

    @unittest.skipIf(sys.platform == "win32", "uses ps")
    def test_this_computer_lists_a_running_script(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            script = os.path.join(d, "nodehop_probe.py")
            with open(script, "w") as f:
                f.write("import time\ntime.sleep(20)\n")
            proc = subprocess.Popen([sys.executable, script], cwd=d)
            try:
                src = pm.ProcessSource(pm.LocalShell(), local=True)
                rows = [r for r in src.list() if r["pid"] == proc.pid]
                self.assertEqual(len(rows), 1)
                self.assertTrue(rows[0]["is_script"])
                self.assertEqual(rows[0]["script"], "nodehop_probe.py")
                self.assertFalse(any(r["pid"] == os.getpid() for r in src.list()))  # not NodeHop itself
                if sys.platform.startswith("linux"):
                    self.assertEqual(os.path.realpath(src.cwd(proc.pid)), os.path.realpath(d))
            finally:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    unittest.main()
