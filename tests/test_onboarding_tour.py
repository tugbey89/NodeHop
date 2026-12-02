import os
import sys
import tempfile
import unittest

# Never touch the user's real ~/.config/nodehop
os.environ["NODEHOP_CONFIG_DIR"] = tempfile.mkdtemp(prefix="nodehop_tour_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault
os.environ["QT_QPA_PLATFORM"] = "offscreen"

try:
    import PyQt6.QtWebEngineWidgets  # noqa: F401
except ImportError:
    pass

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.ui.main_window import MainWindow


class TestOnboardingTour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.window = MainWindow()
        cls.window.resize(1320, 860)
        cls.window.show()
        app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.window.close()
        app.processEvents()

    def setUp(self):
        self.window.onboarding_tour.stop(mark_seen=False)
        self.window.resize(1320, 860)
        self.window.transfer_widget.tabs.setCurrentIndex(0)
        app.processEvents()

    def tearDown(self):
        self.window.onboarding_tour.stop(mark_seen=False)
        app.processEvents()

    def test_help_menu_action_and_shortcut(self):
        self.assertIsNotNone(self.window.act_tutorial)
        self.assertEqual(self.window.act_tutorial.shortcut().toString(), "F1")
        self.assertFalse(self.window.onboarding_tour.is_active)

        self.window.act_tutorial.trigger()
        app.processEvents()
        self.assertTrue(self.window.onboarding_tour.is_active)
        self.assertEqual(len(self.window.onboarding_tour.steps), 13)
        self.assertEqual(self.window.onboarding_tour.step_index, 0)

    def test_welcome_prompt_start_and_dismiss(self):
        self.window.cfg.settings["onboarding_tutorial_seen"] = False
        tour = self.window.onboarding_tour

        # Prompt & dismiss ("Not Now") marks tutorial seen
        tour.prompt_first_run()
        app.processEvents()
        self.assertIsNotNone(tour._welcome)
        self.assertTrue(tour._welcome.isVisible())
        self.assertTrue(self.window.rect().contains(tour._welcome.geometry()))

        tour._welcome.btn_skip.click()
        app.processEvents()
        self.assertIsNone(tour._welcome)
        self.assertTrue(self.window.is_tutorial_seen())

        # Prompt & start launches step 0
        self.window.cfg.settings["onboarding_tutorial_seen"] = False
        tour.prompt_first_run()
        app.processEvents()
        tour._welcome.btn_start.click()
        app.processEvents()
        self.assertIsNone(tour._welcome)
        self.assertTrue(tour.is_active)
        self.assertEqual(tour.step_index, 0)

    def test_all_12_steps_resolve_targets_and_stay_inside_window(self):
        tour = self.window.onboarding_tour
        finished = []
        tour.finished.connect(lambda: finished.append(True))

        for size in ((1320, 860), (980, 640)):
            self.window.resize(*size)
            app.processEvents()
            tour.start(0)
            app.processEvents()

            total = len(tour.steps)
            self.assertEqual(total, 13)
            for idx in range(total):
                self.assertEqual(tour.step_index, idx)
                step = tour.steps[idx]
                res = tour._resolve_target(step)
                self.assertIsNotNone(res, f"Step {idx} ({step.id}) had no visible target at {size}")
                self.assertTrue(tour._ring.isVisible(), f"Ring hidden on step {step.id}")
                self.assertTrue(tour._card.isVisible(), f"Card hidden on step {step.id}")
                # Ring inner border must stay centered on the resolved target rect (even at window edges like View menu)
                _w, target_rect = res
                ring_in_win = tour._ring._inner_offset.translated(tour._ring.pos())
                self.assertLessEqual(
                    abs(ring_in_win.center().x() - target_rect.center().x()), 2,
                    f"Ring X off-center on step {step.id}: ring={ring_in_win} target={target_rect}",
                )
                self.assertLessEqual(
                    abs(ring_in_win.center().y() - target_rect.center().y()), 2,
                    f"Ring Y off-center on step {step.id}: ring={ring_in_win} target={target_rect}",
                )
                # Card must always stay completely inside the main window
                self.assertTrue(
                    self.window.rect().contains(tour._card.geometry()),
                    f"Card clipped on step {step.id} at {size}: card={tour._card.geometry()} win={self.window.rect()}",
                )
                # Spotlight ring must be click-through
                self.assertTrue(tour._ring.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                if idx < total - 1:
                    tour.next()
                    app.processEvents()

            # Back button works from last step
            tour.prev()
            app.processEvents()
            self.assertEqual(tour.step_index, total - 2)
            tour.next()
            app.processEvents()
            self.assertEqual(tour.step_index, total - 1)

            # Finishing on last step closes tour and marks seen
            tour.next()
            app.processEvents()
            self.assertFalse(tour.is_active)
            self.assertTrue(self.window.is_tutorial_seen())

        self.assertEqual(len(finished), 2)

    def test_interactive_quick_actions_and_theme_switch(self):
        tour = self.window.onboarding_tour
        tour.start(0)
        app.processEvents()

        # Jump to quick_filter step and run quick action
        filter_idx = next(i for i, s in enumerate(tour.steps) if s.id == "quick_filter")
        tour.start(filter_idx)
        app.processEvents()
        self.assertTrue(tour._card.btn_quick.isVisible())
        tour._card.btn_quick.click()
        app.processEvents()
        self.assertTrue(self.window.local_pane.filter_container.isVisible())
        self.assertIn("quick_filter", tour._completed)
        self.assertTrue(tour._card.lbl_action.text().startswith("✓"))

        # Jump to ssh_terminal step and verify quick action switches bottom tab
        term_idx = next(i for i, s in enumerate(tour.steps) if s.id == "ssh_terminal")
        tour.start(term_idx)
        app.processEvents()
        tour._card.btn_quick.click()
        app.processEvents()
        self.assertEqual(self.window.transfer_widget.tabs.currentIndex(), 2)
        self.assertIn("ssh_terminal", tour._completed)

        # Jump to slurm_hpc step and verify quick action switches bottom tab
        slurm_idx = next(i for i, s in enumerate(tour.steps) if s.id == "slurm_hpc")
        tour.start(slurm_idx)
        app.processEvents()
        tour._card.btn_quick.click()
        app.processEvents()
        self.assertEqual(self.window.transfer_widget.tabs.currentIndex(), 3)
        self.assertIn("slurm_hpc", tour._completed)

        # Jump to colors step and verify live accent color cycling keeps quick button visible
        from nodehop.ui import theme as nh_theme
        colors_idx = next(i for i, s in enumerate(tour.steps) if s.id == "colors")
        tour.start(colors_idx)
        app.processEvents()
        before_accent = nh_theme.current().get("accent_name")
        tour._card.btn_quick.click()
        app.processEvents()
        mid_accent = nh_theme.current().get("accent_name")
        self.assertNotEqual(before_accent, mid_accent)
        self.assertIn("colors", tour._completed)
        self.assertTrue(tour._card.btn_quick.isVisible())
        tour._card.btn_quick.click()
        app.processEvents()
        self.assertNotEqual(mid_accent, nh_theme.current().get("accent_name"))

        # Jump to final themes_finish step and toggle theme live
        theme_idx = next(i for i, s in enumerate(tour.steps) if s.id == "themes_finish")
        tour.start(theme_idx)
        app.processEvents()
        before_theme = self.window.cfg.settings.get("theme")
        tour._card.btn_quick.click()
        app.processEvents()
        after_theme = self.window.cfg.settings.get("theme")
        self.assertNotEqual(before_theme, after_theme)
        self.assertIn("themes_finish", tour._completed)

        tour.stop(mark_seen=True)
        app.processEvents()
        self.assertFalse(tour.is_active)

    def test_schedule_first_run_and_mouse_click_timers(self):
        from unittest.mock import patch
        from PyQt6.QtCore import QEvent, QPointF
        from PyQt6.QtGui import QMouseEvent

        # Verify PyQt6 QTimer.singleShot(msec, slot) signature works when not offscreen
        self.window.cfg.settings["onboarding_tutorial_seen"] = False
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "", "PYTEST_CURRENT_TEST": ""}):
            self.window._schedule_first_run_tutorial()

        # Verify clicking a target widget schedules _mark_current_interacted without TypeError
        tour = self.window.onboarding_tour
        tour.start(0)
        app.processEvents()
        btn = self.window.btn_site_manager
        ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(4, 4),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        tour.eventFilter(btn, ev)
        app.processEvents()
        tour.stop(mark_seen=False)


if __name__ == "__main__":
    unittest.main()
