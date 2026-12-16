"""Column widths of the file lists: every column edge can be dragged, the dragged widths are kept
(also after a restart), and Name still takes the room that is left."""
import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHeaderView

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.config import ConfigManager
from nodehop.ui import file_table as ft
from nodehop.ui.local_pane import LocalPane


def spin(seconds=0.05):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


class TestColumnWidths(unittest.TestCase):
    def setUp(self):
        self.cm = ConfigManager.shared()
        self.cm.settings.pop(ft.COLUMN_WIDTHS_SETTING, None)
        self.saves = patch.object(self.cm, "save_settings")
        self.save = self.saves.start()
        self.addCleanup(self.saves.stop)
        self.root = tempfile.mkdtemp(prefix="nodehop_cols_")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for name in ("a.txt", "b.dat", "a rather long file name for the name column.txt"):
            Path(self.root, name).write_text("x" * 100)
        self.pane = self.make_pane()

    def make_pane(self):
        pane = LocalPane(self.root)
        pane.resize(900, 400)
        pane.show()
        spin(0.1)
        self.addCleanup(pane.deleteLater)
        return pane

    def hdr(self, pane=None):
        return (pane or self.pane).table.horizontalHeader()

    def sizes(self, pane=None):
        h = self.hdr(pane)
        return [h.sectionSize(c) for c in range(h.count())]

    def drag_edge(self, col, dx, pane=None):
        """Drag the right edge of ``col`` with the mouse, as the user does."""
        h = self.hdr(pane)
        x = h.sectionViewportPosition(col) + h.sectionSize(col) - 1
        y = h.height() // 2 if not (pane or self.pane).table._pin_header.extra else 8
        QTest.mousePress(h.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x, y))
        for step in range(1, 6):
            QTest.mouseMove(h.viewport(), QPoint(x + dx * step // 5, y))
        QTest.mouseRelease(h.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                           QPoint(x + dx, y))
        spin()

    def test_every_column_can_be_dragged(self):
        h = self.hdr()
        for c in range(h.count()):
            self.assertEqual(h.sectionResizeMode(c), QHeaderView.ResizeMode.Interactive)

    def test_columns_fill_the_width_and_name_takes_the_rest(self):
        t = self.pane.table
        self.assertEqual(sum(self.sizes()), t.viewport().width())
        want = t._column_wants()
        for c in range(1, t.columnCount()):
            self.assertEqual(self.sizes()[c], want[c])

    def test_dragging_an_edge_moves_only_that_edge(self):
        t = self.pane.table
        before = self.sizes()
        self.drag_edge(2, 30)  # Type wider, the next column (Modified) gives the room
        after = self.sizes()
        self.assertEqual(after, [before[0], before[1], before[2] + 30, before[3] - 30])
        self.assertEqual(t._user_widths, {2: after[2], 3: after[3]})
        self.drag_edge(2, -20)  # and back a bit
        self.assertEqual(self.sizes(), [before[0], before[1], before[2] + 10, before[3] - 10])

    def test_next_column_at_its_smallest_the_name_gives_way(self):
        t = self.pane.table
        before = self.sizes()
        self.drag_edge(1, 200)  # far more than Type can give
        after = self.sizes()
        self.assertEqual(after[1], before[1] + 200)
        self.assertEqual(after[2], t._min_width())
        self.assertLess(after[0], before[0])
        self.assertEqual(sum(after), t.viewport().width())  # no sideways scrolling

    def test_name_edge(self):
        before = self.sizes()
        self.drag_edge(0, -100)  # Name narrower, Size wider
        after = self.sizes()
        self.assertEqual(after[0], before[0] - 100)
        self.assertEqual(after[1], before[1] + 100)
        self.assertEqual(sum(after), self.pane.table.viewport().width())

    def test_widths_survive_new_folders_and_window_size(self):
        self.drag_edge(1, 30)
        size_w = self.sizes()[1]
        sub = os.path.join(self.root, "sub")
        os.mkdir(sub)
        Path(sub, "z.txt").write_text("1")
        self.pane.navigate_to(sub)
        spin(0.2)
        self.assertEqual(self.sizes()[1], size_w)
        self.pane.resize(1100, 400)
        spin(0.1)
        self.assertEqual(self.sizes()[1], size_w)
        self.assertEqual(sum(self.sizes()), self.pane.table.viewport().width())  # Name grew

    def test_name_sized_by_hand_gives_the_room_to_the_last_column(self):
        self.drag_edge(0, -50)
        name_w = self.sizes()[0]
        self.pane.resize(1100, 400)
        spin(0.1)
        s = self.sizes()
        self.assertEqual(s[0], name_w)
        self.assertEqual(sum(s), self.pane.table.viewport().width())

    def test_kept_after_a_restart_and_per_list(self):
        self.drag_edge(1, 25)
        widths = self.sizes()
        self.assertTrue(self.save.called or ft._save_timer.isActive())
        saved = self.cm.settings[ft.COLUMN_WIDTHS_SETTING]
        self.assertEqual(saved, {"Name|Size|Type|Modified": {"Size": widths[1], "Type": widths[2]}})
        again = self.make_pane()
        self.assertEqual(self.sizes(again)[1:3], widths[1:3])

    def test_double_click_and_menu_fit_the_contents_again(self):
        t = self.pane.table
        fitted = self.sizes()
        self.drag_edge(1, 40)
        t.reset_column_width(1)  # what a double-click on the edge does
        self.assertNotIn(1, t._user_widths)
        self.assertEqual(self.sizes()[1], fitted[1])
        t.reset_column_widths()  # "Fit columns to contents" in the title's menu
        self.assertEqual(t._user_widths, {})
        self.assertEqual(self.sizes(), fitted)
        self.assertNotIn("Name|Size|Type|Modified", self.cm.settings[ft.COLUMN_WIDTHS_SETTING])

    def test_double_click_on_an_edge(self):
        h = self.hdr()
        self.drag_edge(1, 40)
        x = h.sectionViewportPosition(1) + h.sectionSize(1) - 1
        QTest.mouseDClick(h.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                          QPoint(x, h.height() // 2 if not self.pane.table._pin_header.extra else 8))
        spin()
        self.assertNotIn(1, self.pane.table._user_widths)

    def test_narrow_pane_still_hides_columns(self):
        self.pane.resize(260, 400)
        spin(0.1)
        t = self.pane.table
        self.assertTrue(any(t.isColumnHidden(c) for c in range(1, t.columnCount())))
        self.assertFalse(t._user_widths)  # hiding a column is not a drag

    def test_bad_saved_values_are_ignored(self):
        self.cm.settings[ft.COLUMN_WIDTHS_SETTING] = {"Name|Size|Type|Modified": {"Size": "x", "Nope": 50,
                                                                                    "Type": 3}}
        pane = self.make_pane()
        self.assertEqual(pane.table._user_widths, {2: pane.table._min_width()})


if __name__ == "__main__":
    unittest.main()
