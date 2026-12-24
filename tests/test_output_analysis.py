"""Analysis of calculations: values read from output files, here and on a server, and the window
that plots them."""
import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import math
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication, QMenu

app = QApplication.instance() or QApplication(sys.argv)

from nodehop import output_values as ov
from nodehop.ui import analysis_dialog as ad
from nodehop.ui import value_chart as vc
from tests.test_folder_sizes import local_shell_connection, wait_until

HAS_SHELL = os.name == "posix" and all(shutil.which(c) for c in ("sh", "grep", "awk", "head"))

OUTCAR_HEAD = """
   NIONS =      2
   IBRION =      0    ionic relax: 0-MD 1-quasi-New 2-CG
   POTIM  = 2.0000    time-step for ionic-motion
  volume of cell :      99.00
"""
QE = """
     Program PWSCF v.7.2 starts on  1Dec2026 at 10: 0: 0
     number of atoms/cell      =            2
     unit-cell volume          =    1000.0000 (a.u.)^3
     iteration #  1     ecut=    50.00 Ry     beta= 0.70
     total energy              =     -99.00000000 Ry
     estimated scf accuracy    <       0.50000000 Ry
     iteration #  2     ecut=    50.00 Ry     beta= 0.70
     the Fermi energy is     1.5000 ev
!    total energy              =    -100.00000000 Ry
     estimated scf accuracy    <       0.00000100 Ry
     total magnetization       =     2.00 Bohr mag/cell
     Total force =     0.100000     Total SCF correction =     0.000001
          total   stress  (Ry/bohr**3)                   (kbar)     P=       12.50
     iteration #  1     ecut=    50.00 Ry     beta= 0.70
!    total energy              =    -100.10000000 Ry
     Total force =     0.010000     Total SCF correction =     0.000001
          total   stress  (Ry/bohr**3)                   (kbar)     P=       -2.50
"""
LAMMPS = """LAMMPS (22 Jul 2025)
units metal
timestep 0.002
run 200
   Step          Temp          PotEng
         0   300            -10
WARNING: something (src/x.cpp:1)
       100   310            -11
Loop time of 1 on 1 procs
run 100
   Step          Temp          PotEng         Press
       100   310            -11             5
       200   320            -12             6
       300   33"""


def outcar_step(i, energy, temp, force):
    return f"""
--------------------------------------- Iteration   {i:4d}(   1)  ---------------------------------------
  energy without entropy =      -9.00000000  energy(sigma->0) =      -9.00000000
--------------------------------------- Iteration   {i:4d}(   2)  ---------------------------------------
 number of electron      16.0000000 magnetization       {i}.5000000
  energy without entropy =     -10.00000000  energy(sigma->0) =     -10.00000000
 E-fermi :   2.5000     XC(G=0): -10.0
  in kB       1.00000     2.00000     3.00000     0.10000     0.20000     0.30000
  external pressure =        2.00 kB  Pullay stress =        0.00 kB
  volume of cell :      100.00
 POSITION                                       TOTAL-FORCE (eV/Angst)
 -----------------------------------------------------------------------------------
      0.00000      0.00000      0.00000         {force:.6f}      0.000000      0.000000
      1.00000      1.00000      1.00000        -0.010000      0.000000      0.000000
 -----------------------------------------------------------------------------------
  free  energy   TOTEN  =        {energy:.8f} eV
  energy  without entropy=       {energy:.8f}  energy(sigma->0) =       {energy:.8f}
  kinetic energy EKIN   =         0.100000
  kin. lattice  EKIN_LAT=         0.000000  (temperature  {temp:.2f} K)
  total energy   ETOTAL =        {energy + 0.1:.8f} eV
     LOOP+:  cpu time     20.0000: real time     21.0000
"""


def vasprun_step(energy, force):
    return f"""<calculation>
 <scstep> <energy> <i name="e_fr_energy">  -1.0 </i> <i name="e_wo_entrp"> -1.0 </i>
   <i name="e_0_energy">  {energy} </i>
 </energy> </scstep>
 <structure><crystal><varray name="basis" >
   <v>  2.0 0.0 0.0 </v>
   <v>  0.0 3.0 0.0 </v>
   <v>  0.0 0.0 4.0 </v>
  </varray> <i name="volume">     24.0 </i>
 </crystal></structure>
 <varray name="forces" >
   <v>  {force} 0.0 0.0 </v>
   <v>  0.0 0.0 0.0 </v>
 </varray>
 <varray name="stress" >
   <v>  3.0 0.0 0.0 </v>
   <v>  0.0 6.0 0.0 </v>
   <v>  0.0 0.0 9.0 </v>
 </varray>
 <energy>
   <i name="e_fr_energy">  {energy} </i>
 </energy>
</calculation>
"""


def write(folder, name, text):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


class ShellSource(ov.RemoteSource):
    """A server whose commands run in a local shell and whose files are this computer's."""
    _files = ov.LocalSource()

    def __init__(self, conn=None):
        super().__init__(conn or local_shell_connection())

    def join(self, folder, name):  # (on Windows these are no server paths)
        return self._files.join(folder, name)

    def split(self, path):
        return self._files.split(path)

    def stat(self, path):
        return self._files.stat(path)

    def listdir(self, folder):
        return self._files.listdir(folder)

    def chunks(self, path, offset, length):
        return self._files.chunks(path, offset, length)


class ScanSource(ov.LocalSource):
    """A computer without grep and awk (Windows)."""

    def _run(self, cmd):
        raise OSError("no commands")


class Base(unittest.TestCase):
    def setUp(self):
        # a name that a shell would trip over
        self.tmp = tempfile.mkdtemp(prefix="nodehop it's $HOME ")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def read(self, name, src=None):
        src = src or ov.LocalSource()
        folder, files, first = ov.find_files(src, os.path.join(self.tmp, name), False)
        self.assertEqual(first, name)
        res = ov.read_values(src, folder, name, files[name])
        return res, {s["key"]: s for s in res["series"]}

    def read_both(self, name):
        """The file read here; on a server and without grep the same must come out."""
        res, by = self.read(name)
        for src in [ScanSource()] + ([ShellSource()] if HAS_SHELL else []):
            far, _by = self.read(name, src)
            self.assertEqual(repr(far["series"]), repr(res["series"]))
            self.assertEqual(far["facts"], res["facts"])
        return res, by


class TestReading(Base):
    def test_outcar_steps(self):
        """Each value belongs to its own step; a running step is left out; MD steps have times."""
        text = OUTCAR_HEAD + outcar_step(1, -10.0, 300, 0.5) + outcar_step(2, -11.0, 310, 0.25)
        write(self.tmp, "OUTCAR", text + outcar_step(3, -12.0, 320, 0.1).split("  free  energy")[0])
        res, v = self.read_both("OUTCAR")
        self.assertEqual((v["F"]["y"], v["F"]["axis"], v["F"]["x"]), ([-10.0, -11.0], "time", [0.002, 0.004]))
        self.assertEqual((v["T"]["y"], v["mag"]["y"]), ([300.0, 310.0], [1.5, 2.5]))
        self.assertEqual((v["fmax"]["y"], v["P"]["y"], v["szz"]["y"]), ([0.5, 0.25], [2.0, 2.0], [3.0, 3.0]))
        self.assertEqual((v["V"]["y"], v["nscf"]["y"], v["wall"]["y"]), ([100.0] * 2, [2.0] * 2, [21.0] * 2))
        self.assertEqual((v["scf_E"]["axis"], len(v["scf_E"]["y"]), v["scf_dE"]["log"]), ("scf", 6, True))
        self.assertIn(("Time", "0.004 ps"), res["facts"])

    def test_relaxation_says_whether_it_converged(self):
        head = OUTCAR_HEAD.replace("IBRION =      0", "IBRION =      2")
        write(self.tmp, "INCAR", "IBRION = 2 ; NSW = 50 # steps\nEDIFFG = -0.02\n")
        text = head + outcar_step(1, -10.0, 0, 0.5) + outcar_step(2, -11.0, 0, 0.01)
        text = "\n".join(line for line in text.split("\n") if "temperature" not in line)
        write(self.tmp, "OUTCAR", text)
        res, v = self.read_both("OUTCAR")
        facts = dict(res["facts"])
        self.assertEqual((facts["Steps"], facts["Relaxation"]), ("2 of 50", "not converged yet"))
        self.assertEqual(facts["Change since step 1"], "-1.0000 eV (-500.0 meV/atom)")
        self.assertEqual(v["fmax"]["marks"], [(0.02, "EDIFFG")])
        write(self.tmp, "OUTCAR", text + "\n reached required accuracy - stopping structural energy minimisation\n")
        self.assertEqual(dict(self.read_both("OUTCAR")[0]["facts"])["Relaxation"], "converged")

    def test_oszicar(self):
        """All algorithms are counted; a number that did not fit is a gap."""
        write(self.tmp, "OSZICAR", "       N       E                     dE\n"
              "DAV:   1    -0.10E+02   -0.10E+02 0 96 0.7E-05\nDIA:   2    -0.12E+02   -0.20E+01 0 96 0.7E-05\n"
              "   1 F= -.12000000E+02 E0= -.12100000E+02  d E =-.86E-01  mag=     1.5000\n"
              "RMM:   1    ************   0.10E-01 0 96 0.7E-05\n"
              "   2 F= -.13000000E+02 E0= -.13100000E+02  d E =-.86E-01  mag=     1.6000\n")
        _res, v = self.read_both("OSZICAR")
        self.assertEqual((v["F"]["y"], v["E0"]["y"], v["mag"]["y"]), ([-12.0, -13.0], [-12.1, -13.1], [1.5, 1.6]))
        self.assertEqual((v["nscf"]["y"], v["scf_dE"]["y"]), ([2.0, 1.0], [10.0, 2.0, 0.01]))
        self.assertTrue(math.isnan(v["scf_E"]["y"][2]))

    def test_vasprun(self):
        write(self.tmp, "vasprun.xml", '<incar>\n<i type="int" name="IBRION">     2</i>\n</incar>\n<atoms>       2 </atoms>\n'
              + vasprun_step(-5.0, 0.5) + vasprun_step(-6.0, -0.25) + vasprun_step(-7.0, 1).split("</calculation>")[0])
        _res, v = self.read_both("vasprun.xml")
        self.assertEqual((v["F"]["y"], v["E0"]["y"], v["fmax"]["y"]), ([-5.0, -6.0], [-5.0, -6.0], [0.5, 0.25]))
        self.assertEqual((v["P"]["y"], v["szz"]["y"], v["c"]["y"], v["V"]["y"]), ([6.0] * 2, [9.0] * 2, [4.0] * 2, [24.0] * 2))

    def test_xdatcar_displacement(self):
        """An atom that leaves the cell on one side has moved a little, not a cell length; the frame
        being written is left out."""
        head = "sys\n 1.0\n 10 0 0\n 0 10 0\n 0 0 10\n A B\n 1 1\n"
        frames = [(0.95, 0.5), (0.05, 0.5), (0.15, 0.6)]
        text = head + "".join(f"Direct configuration= {i + 1:5d}\n {a} 0 0\n 0 {b} 0\n" for i, (a, b) in enumerate(frames))
        write(self.tmp, "XDATCAR", text + "Direct configuration=     4\n 0.2 0")
        write(self.tmp, "INCAR", "IBRION=0\nPOTIM=2\nNBLOCK=10\n")
        _res, v = self.read_both("XDATCAR")
        for got, want in zip(v["msd_0"]["y"] + v["msd_1"]["y"], [0, 1, 4, 0, 0, 1]):
            self.assertAlmostEqual(got, want)
        self.assertEqual([round(t, 6) for t in v["msd"]["x"]], [0.02, 0.04, 0.06])
        with patch.object(ov, "XDATCAR_LIMIT", 140):  # a very large file: only its last frames
            res, v = self.read("XDATCAR")
        self.assertEqual([round(t, 6) for t in v["msd"]["x"]], [0.04, 0.06])
        self.assertIn("last 2 frames", res["notes"][0])

    def test_pw_output_and_the_choice_in_a_folder(self):
        write(self.tmp, "relax.out", QE)
        bands = write(self.tmp, "bands.out", "\n     Program PWSCF v.7.2 starts\n     highest occupied level (ev):     4.0\n")
        write(self.tmp, "slurm-1.out", "hello\n")
        os.utime(bands, (2e9, 2e9))  # newer, but it has no energy
        for src in [ov.LocalSource()] + ([ShellSource()] if HAS_SHELL else []):
            _folder, files, first = ov.find_files(src, self.tmp, True)
            self.assertEqual((files, first), ({"bands.out": "qe", "relax.out": "qe"}, "relax.out"))
        res, v = self.read_both("relax.out")
        self.assertAlmostEqual(v["E"]["y"][1], -100.1 * 13.605693, places=3)
        self.assertEqual((v["P"]["y"], v["Ef"]["y"][0], v["mag"]["y"][0]), ([12.5, -2.5], 1.5, 2.0))
        self.assertEqual([s["key"] for s in ov.overview(res)], ["E", "ftot", "P"])

    def test_md_log(self):
        """Runs follow each other without the repeated step; a cut last line is left out."""
        write(self.tmp, "log.lammps", LAMMPS)
        res, v = self.read_both("log.lammps")
        self.assertEqual((v["Temp"]["y"], v["Temp"]["unit"]), ([300.0, 310.0, 320.0], "K"))
        self.assertEqual((v["Temp"]["axis"], v["Temp"]["x"]), ("time", [0.0, 0.2, 0.4]))
        self.assertEqual(repr(v["Press"]["y"]), "[nan, nan, 6.0]")
        self.assertIn(("Steps", "200 of 300"), res["facts"])
        with patch.object(ov, "READ_WHOLE", 10):  # a large one is searched instead: same values
            self.assertEqual(repr(self.read_both("log.lammps")[0]["series"]), repr(res["series"]))

    def test_thermo_out(self):
        write(self.tmp, "run.in", "time_step 2 # fs\ndump_thermo 10\nrun 100\n")
        row = "300 1 -5 1 1 1 2 0 0 0 3 0 0 0 4\n"
        write(self.tmp, "thermo.out", row + row.replace("300", "310"))
        _res, v = self.read_both("thermo.out")
        self.assertEqual((v["T"]["y"], v["T"]["x"], v["Volume"]["y"]), ([300.0, 310.0], [0.02, 0.04], [24.0, 24.0]))

    def test_unknown_files_say_what_can_be_read(self):
        write(self.tmp, "notes.log", "hello\n")
        for is_dir, path in ((True, self.tmp), (False, os.path.join(self.tmp, "notes.log"))):
            with self.assertRaises(ov.NotReadable) as e:
                ov.find_files(ov.LocalSource(), path, is_dir)
            self.assertIn("OUTCAR", str(e.exception))

    def test_a_growing_file_is_only_continued(self):
        path = write(self.tmp, "OSZICAR", "a" * 10000 + "\n")
        src = ov.LocalSource()
        src.read_whole(path)
        with open(path, "a", newline="\n") as f:
            f.write("new\n")
        with patch.object(src, "read_range", wraps=src.read_range) as rr:
            self.assertTrue(src.read_whole(path).endswith("a\nnew\n"))
        self.assertLess(sum(c.args[2] for c in rr.call_args_list), 5000)
        write(self.tmp, "OSZICAR", "b" * 20000)  # another run: read again
        self.assertEqual(src.read_whole(path), "b" * 20000)

    def test_csv(self):
        a = ov.make("F", "step", [1, 2], [-1.5, float("nan")])
        b = ov.make("scf_E", "scf", [1, 2, 3], [1, 2, 3])
        self.assertEqual(ov.to_csv([a, b]), '"Step","Free energy (TOTEN) (eV)","Electronic iteration",'
                         '"Energy, electronic iterations (eV)"\n1,-1.5,1,1\n2,,2,2\n,,3,3\n')


class TestServersWithoutCommands(Base):
    def _source(self, code=None, out="", err=""):
        conn = MagicMock()
        conn.is_connected = True
        conn._exec_cancellable.side_effect = [(code, out, err, None)] * 20 if code is not None else RuntimeError("refused")
        return ShellSource(conn)

    def test_the_file_is_searched_here(self):
        write(self.tmp, "OUTCAR", OUTCAR_HEAD + outcar_step(1, -10.0, 300, 0.5) + outcar_step(2, -11.0, 310, 0.25))
        want = repr(self.read("OUTCAR")[0]["series"])
        for src in (self._source(), self._source(1, "This service allows sftp connections only.\n"),
                    self._source(127, "", "grep: not found")):
            self.assertEqual(repr(self.read("OUTCAR", src)[0]["series"]), want)

    def test_not_when_it_is_very_large(self):
        write(self.tmp, "OUTCAR", OUTCAR_HEAD)
        with patch.object(ov, "SCAN_LIMIT", 10), self.assertRaisesRegex(RuntimeError, "refused"):
            self.read("OUTCAR", self._source())


class TestWindow(Base):
    def open(self, path, is_dir=True):
        dlg = ad.AnalysisDialog(path, is_dir)
        self.addCleanup(dlg.close)
        self.assertTrue(wait_until(lambda: not dlg._busy))
        return dlg

    def test_choose_values_and_save_them(self):
        write(self.tmp, "relax.out", QE)
        dlg = self.open(self.tmp)
        self.assertEqual([s["key"] for s in dlg.chart.series], ["E", "ftot", "P"])  # the overview
        self.assertFalse(dlg.btn_overview.isEnabled())
        dlg.choose(["P", "Ef"])
        self.assertEqual({s["key"] for s in dlg.chart.series}, {"P", "Ef"})
        out = os.path.join(self.tmp, "out")
        dlg.save_csv(out + ".csv")
        with open(out + ".csv", encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 3)
        for ext in (".png", ".svg"):
            dlg.save_picture(out + ext)
            self.assertGreater(os.path.getsize(out + ext), 1000)
        dlg.save_csv(os.path.join(self.tmp, "no", "x.csv"))
        self.assertIn("Could not save", dlg.lbl_status.text())
        dlg.btn_overview.click()
        self.assertEqual(len(dlg.chart.series), 3)

    def test_refresh_keeps_the_choice_and_a_lost_file_keeps_the_plot(self):
        path = write(self.tmp, "OUTCAR", OUTCAR_HEAD + outcar_step(1, -10.0, 300, 0.5) + outcar_step(2, -11.0, 310, 0.2))
        dlg = self.open(path, False)
        dlg.choose(["T"])
        with patch.object(ad, "LIVE_SECONDS", 0.05):
            dlg.chk_live.setChecked(True)
            with open(path, "a", newline="\n") as f:
                f.write(outcar_step(3, -12.0, 320, 0.1))
            self.assertTrue(wait_until(lambda: len(dlg.chart.series[0]["y"]) == 3))
            dlg.chk_live.setChecked(False)
        self.assertEqual([s["key"] for s in dlg.chart.series], ["T"])
        self.assertTrue(wait_until(lambda: not dlg._busy))
        os.remove(path)
        with patch("traceback.print_exc"):
            dlg.refresh()
            self.assertTrue(wait_until(lambda: not dlg._busy))
        self.assertIn("Could not read", dlg.lbl_status.text())
        self.assertEqual(len(dlg.chart.series[0]["y"]), 3)

    def test_closing_stops_the_reading(self):
        write(self.tmp, "OUTCAR", OUTCAR_HEAD)
        dlg = self.open(self.tmp)
        self.assertIn("no values to plot", dlg.chart.message)
        dlg.close()
        self.assertTrue(dlg.src.cancel.is_set())
        with self.assertRaises(ov.Stopped):
            dlg.src.read_range(os.path.join(self.tmp, "OUTCAR"), 0, 10)

    def test_menus(self):
        from nodehop.ui.local_pane import LocalPane
        pane = LocalPane()
        self.addCleanup(pane.close)

        def texts(*entries):
            menu = QMenu()
            pane.build_context_menu(menu, [dict({"path": "/x/" + e["name"], "size": 1, "mtime": 0}, **e) for e in entries])
            return [a.text() for a in menu.actions() if "Analyze" in a.text()]
        self.assertEqual(texts({"name": "OUTCAR", "is_dir": False}), ["Analyze (plot values)"])
        self.assertEqual(texts({"name": "photo.png", "is_dir": False}), [])
        self.assertEqual(texts({"name": "run1", "is_dir": True}), ["Analyze folder"])
        self.assertEqual(texts(), ["Analyze this folder"])


class TestMainWindow(unittest.TestCase):
    def test_a_job_opens_its_folder_on_its_own_computer(self):
        from nodehop.ui import remote_pane
        from nodehop.ui.main_window import MainWindow
        w = MainWindow()
        self.addCleanup(w.close)
        s = w.session
        with patch.object(remote_pane, "open_analysis") as opened:
            for side, conn, pane in (("right", s.conn, s.remote_pane), ("left", s.host_conn, s.host_pane)):
                mon = s.transfer_widget.slurm_box.monitor(side)
                mon.analyze_folder_requested.emit("/scratch/run")  # not connected: nothing opens
                self.assertFalse(opened.called)
                conn.is_connected = True
                try:
                    mon.analyze_folder_requested.emit("/scratch/run")
                finally:
                    conn.is_connected = False
                opened.assert_called_once_with("/scratch/run", True, sftp_conn=conn, parent=pane.window())
                opened.reset_mock()


class TestChart(unittest.TestCase):
    def test_ticks(self):
        ticks, step = vc.nice_ticks(-5665.5503, -5665.5501, 4)
        self.assertEqual([vc.tick_text(t, step, 5665.55) for t in ticks][:2], ["-5,665.55025", "-5,665.55020"])
        self.assertEqual(vc.nice_ticks(1, 6, 9, whole=True)[0], [1, 2, 3, 4, 5, 6])
        self.assertEqual(vc.log_ticks(0.8, 2000), [1, 10, 100, 1000])
        self.assertEqual(len({vc.tick_text(t, 2.5e6, 2e7) for t in (1e7, 1.25e7, 1.5e7)}), 3)

    def test_many_points_keep_their_peaks(self):
        y = [0.0] * 200000
        y[123456] = 50.0
        chart = vc.ValueChart()
        chart.resize(600, 300)
        chart.set_series([dict(ov.make("T", "step", range(1, 200001), y), color=0)])
        chart.grab()
        panel = chart.panels[0]
        polys = panel.lines(panel.series[0])
        self.assertLess(sum(len(p) for p in polys), 6000)
        self.assertAlmostEqual(min(q.y() for p in polys for q in p), panel.py(50.0))
        chart._hover = panel.plot.center()
        self.assertEqual(len(chart.hover_text()), 2)


if __name__ == "__main__":
    unittest.main()
