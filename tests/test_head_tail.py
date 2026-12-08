import os
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication, QMessageBox

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.ui import head_tail_dialog as ht


def wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return cond()


def _rr(data: bytes):
    return lambda o, n: data[o:o + n]


class TestReading(unittest.TestCase):
    def test_head_and_tail_like_coreutils(self):
        data = b"".join(b"line %d\n" % i for i in range(1, 50001))
        head, whole = ht.read_head(_rr(data), len(data), 3)
        self.assertEqual((head, whole), (b"line 1\nline 2\nline 3\n", False))
        tail, whole = ht.read_tail(_rr(data), len(data), 3)
        self.assertEqual((tail, whole), (b"line 49998\nline 49999\nline 50000\n", False))
        # no final newline: the last line still counts as one
        tail, _ = ht.read_tail(_rr(b"a\nb\nc"), 5, 2)
        self.assertEqual(tail, b"b\nc")
        # fewer lines than asked: the whole file
        self.assertEqual(ht.read_head(_rr(b"a\nb\n"), 4, 10), (b"a\nb\n", True))
        self.assertEqual(ht.read_tail(_rr(b"a\nb\n"), 4, 10), (b"a\nb\n", True))
        self.assertEqual(ht.read_tail(_rr(b""), 0, 10), (b"", True))

    def test_reads_only_what_it_needs(self):
        data = b"x" * 10 + b"\n" + b"y" * (50 * 1024 * 1024)
        reads = []

        def rr(o, n):
            reads.append(n)
            return data[o:o + n]

        head, _ = ht.read_head(rr, len(data), 1)
        self.assertEqual(head, b"x" * 10 + b"\n")
        self.assertEqual(sum(reads), ht.FIRST_BLOCK)
        reads.clear()
        tail, whole = ht.read_tail(rr, len(data), 1, max_bytes=1024 * 1024)  # one huge line: capped
        self.assertLessEqual(sum(reads), 1024 * 1024)
        self.assertFalse(whole)


class TestDialog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nodehop_ht_")
        self.path = os.path.join(self.tmp, "run.log")
        with open(self.path, "w") as f:
            f.writelines(f"step {i}\n" for i in range(1, 20001))

    def _wait_loaded(self, dlg):
        self.assertTrue(wait_until(lambda: dlg.btn_reload.isEnabled() and dlg.size is not None))

    def test_small_file_opens_whole_then_head_and_tail(self):
        dlg = ht.HeadTailDialog(self.path, is_remote=False)  # Quick Look: "auto"
        self._wait_loaded(dlg)
        self.assertEqual(dlg.mode, "all")
        self.assertTrue(dlg.btn_all.isChecked())
        self.assertIn("Whole file · 20,000 lines", dlg.lbl_status.text())
        self.assertFalse(dlg.spin_lines.isEnabled())
        dlg.btn_tail.click()
        self.assertTrue(wait_until(lambda: dlg.view.toPlainText().startswith("step 19001\n")))
        self.assertTrue(dlg.view.toPlainText().endswith("step 20000"))
        self.assertIn("Last 1,000 lines", dlg.lbl_status.text())
        dlg.btn_head.click()
        self.assertTrue(wait_until(lambda: dlg.view.toPlainText().endswith("step 1000")))
        dlg.close()

    def test_typed_line_count_like_head_minus_n(self):
        dlg = ht.HeadTailDialog(self.path, is_remote=False, mode="all")
        self._wait_loaded(dlg)
        dlg.spin_lines.lineEdit().selectAll()
        dlg.spin_lines.lineEdit().insert("100")
        dlg.spin_lines.lineEdit().returnPressed.emit()  # Enter: applies the typed number
        dlg.spin_lines.interpretText()
        self.assertTrue(wait_until(lambda: dlg.view.toPlainText().endswith("step 100")))
        self.assertEqual(dlg.mode, "head")  # a line count from "All" means head -n
        self.assertEqual(dlg.view.blockCount(), 100)
        dlg.btn_tail.click()
        self.assertTrue(wait_until(lambda: dlg.view.toPlainText().startswith("step 19901\n")))
        dlg.close()

    def test_big_file_opens_in_head(self):
        with patch.object(ht, "AUTO_ALL_BYTES", 1000):
            dlg = ht.HeadTailDialog(self.path, is_remote=False)
            self._wait_loaded(dlg)
        self.assertEqual(dlg.mode, "head")
        self.assertTrue(dlg.view.toPlainText().endswith("step 1000"))
        dlg.close()

    def test_binary_file_is_not_dumped_unless_asked(self):
        path = os.path.join(self.tmp, "data.bin")
        with open(path, "wb") as f:
            f.write(bytes(range(256)) * 400)
        dlg = ht.HeadTailDialog(path, is_remote=False)
        self._wait_loaded(dlg)
        self.assertIn("looks like a binary file", dlg.view.toPlainText())
        self.assertFalse(dlg.btn_force.isHidden())
        dlg.btn_force.click()
        self.assertTrue(wait_until(lambda: "looks like a binary" not in dlg.view.toPlainText()))
        self.assertTrue(dlg.btn_force.isHidden())
        dlg.close()

    def test_edit_button_opens_the_editor(self):
        opened = []
        dlg = ht.HeadTailDialog(self.path, is_remote=False, on_edit=opened.append)
        self._wait_loaded(dlg)
        self.assertTrue(dlg.btn_edit.isEnabled())
        dlg.btn_edit.click()
        self.assertEqual(opened, [self.path])
        with patch.object(ht, "MAX_EDIT_SIZE", 10):  # too large to edit: no editor
            dlg2 = ht.HeadTailDialog(self.path, is_remote=False, on_edit=opened.append)
            self._wait_loaded(dlg2)
            self.assertFalse(dlg2.btn_edit.isEnabled())
            dlg2._edit()
        self.assertEqual(opened, [self.path])
        dlg2.close()

    def test_colours_and_line_numbers(self):
        path = os.path.join(self.tmp, "train.py")
        with open(path, "w") as f:
            f.write("import os\n" * 50)
        dlg = ht.HeadTailDialog(path, is_remote=False)
        self._wait_loaded(dlg)
        self.assertIs(dlg.highlighter.document(), dlg.view.document())  # coloured
        self.assertEqual(dlg.view.first_line_number, 1)
        self.assertEqual(dlg.view.blockCount(), 50)  # no empty line after the last one
        dlg.close()

    def test_windows_line_ends(self):
        path = os.path.join(self.tmp, "win.log")
        with open(path, "w", newline="\r\n") as f:
            f.writelines(f"step {i}\n" for i in range(1, 51))
        dlg = ht.HeadTailDialog(path, is_remote=False, mode="all")
        self._wait_loaded(dlg)
        self.assertEqual(dlg.view.blockCount(), 50)  # no empty line after the last one
        self.assertTrue(dlg.view.toPlainText().endswith("step 50"))
        self.assertIn("50 lines", dlg.lbl_status.text())
        dlg.close()

    def test_tail_is_numbered_with_the_file_line_numbers(self):
        dlg = ht.HeadTailDialog(self.path, is_remote=False, mode="tail")
        self.assertTrue(wait_until(lambda: "lines in all" in dlg.lbl_status.text()))
        self.assertEqual(dlg.view.first_line_number, 19001)  # "step 19001" is line 19001
        self.assertIn("20,000 lines in all", dlg.lbl_status.text())
        dlg.close()

    def test_remote_lines_are_counted_on_the_server(self):
        conn = MagicMock()
        conn.exec_command.return_value = (0, "3000000\n", "")
        self.assertEqual(ht.count_newlines("/scratch/my run.log", conn), 3000000)
        self.assertEqual(conn.exec_command.call_args[0][0], "sh -c 'wc -l < '\"'\"'/scratch/my run.log'\"'\"''")
        conn.exec_command.return_value = (127, "", "sh: wc: not found")
        with self.assertRaises(RuntimeError):
            ht.count_newlines("/x", conn)

    def test_tail_numbered_from_the_end_when_lines_cannot_be_counted(self):
        with patch.object(ht, "count_newlines", side_effect=RuntimeError("no wc")):
            dlg = ht.HeadTailDialog(self.path, is_remote=False, mode="tail")
            self.assertTrue(wait_until(lambda: "from the end" in dlg.lbl_status.text()))
        self.assertEqual(dlg.view.first_line_number, -1000)  # -1000 … -1
        dlg.close()

    def test_click_in_line_count_selects_it(self):
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest
        dlg = ht.HeadTailDialog(self.path, is_remote=False, mode="head")
        dlg.show()
        self._wait_loaded(dlg)
        le = dlg.spin_lines.lineEdit()
        for _ in range(2):  # first click (focus) and a click when it already has focus
            le.deselect()
            QTest.mouseClick(le, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                             QPoint(8, le.height() // 2))
            self.assertEqual(le.selectedText(), "1,000")
        QTest.keyClicks(le, "50")
        QTest.keyClick(le, Qt.Key.Key_Return)
        self.assertTrue(wait_until(lambda: dlg.view.blockCount() == 50))
        dlg.close()

    def test_quick_look_opens_text_files_read_only(self):
        from nodehop.ui import local_pane
        pane = local_pane.LocalPane(initial_path=self.tmp)
        with patch.object(local_pane, "open_head_tail") as ql, \
                patch.object(pane, "open_file_editor") as editor_open:
            for size in (100, 50 * 1024 * 1024):
                pane.open_quick_look({"name": "run.log", "path": self.path, "is_dir": False, "size": size})
            self.assertEqual(ql.call_count, 2)
            self.assertEqual(ql.call_args.kwargs["on_edit"], pane.open_file_editor)
            editor_open.assert_not_called()

    def test_editor_offers_quick_look_for_a_file_too_large(self):
        from nodehop.ui import file_editor_dialog as fe
        with patch.object(fe, "MAX_EDIT_SIZE", 1000), \
                patch.object(fe.QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                patch.object(ht, "open_head_tail") as ht_open:
            editor = fe.FileEditorDialog(self.path, is_remote=False)
            editor.show()
            self.assertTrue(wait_until(lambda: ht_open.called))
            self.assertEqual(ht_open.call_args[0][:2], (self.path, False))
            self.assertTrue(wait_until(lambda: not editor.isVisible()))


if __name__ == "__main__":
    unittest.main()
