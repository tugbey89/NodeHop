import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")

import sys
import tempfile
import shutil
import unittest
from unittest.mock import MagicMock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

try:
    import PyQt6.QtWebEngineWidgets
except ImportError:
    pass

from PyQt6.QtWidgets import QApplication, QFrame, QPushButton, QWidget
from PyQt6.QtCore import Qt

app = QApplication.instance() or QApplication(sys.argv)

from nodehop.config import ConfigManager
from nodehop.sftp_engine import SftpConnection
from nodehop.transfer_manager import TransferWorker, TransferTask
from nodehop.ui.main_window import MainWindow
from nodehop.ui.local_pane import LocalPane
from nodehop.ui.remote_pane import RemotePane
from nodehop.ui.transfer_widget import TransferWidget
from nodehop.ui.live_log_dialog import LiveLogDialog
from nodehop.ui.diff_sync_dialog import DirectoryDiffDialog


class TestUIAndIntegration(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="nodehop_test2_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_main_window_tabs_and_tools(self):
        window = MainWindow()
        self.assertIsNotNone(window.transfer_widget)
        # Check tabs: Transfers, Activity log, SSH Terminal, SLURM Jobs
        tab_names = [window.transfer_widget.tabs.tabText(i) for i in range(window.transfer_widget.tabs.count())]
        self.assertTrue(any("Transfers" in t for t in tab_names))
        self.assertIn("Activity log", tab_names)
        self.assertIn("SSH Terminal", tab_names)
        self.assertIn("SLURM Jobs", tab_names)

        # Check Site Manager button replaces logo on top-left
        self.assertIsNotNone(window.btn_site_manager)
        self.assertEqual(window.btn_site_manager.text(), "Site Manager")
        self.assertEqual(window.btn_sites.text(), "Site Manager")

        # Directory Comparison & Sync is switched off for now
        self.assertFalse(hasattr(window, "btn_diff"))
        # Check Quota label exists
        self.assertIsNotNone(window.lbl_quota)

        window.close()

    def test_live_log_streaming(self):
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_channel = MagicMock()
        mock_channel.closed = False
        mock_channel.recv_ready.side_effect = [True, False]
        mock_channel.recv.return_value = b"[Step 100/1000] Energy = -1234.56 kcal/mol\n"
        mock_channel.exit_status_ready.return_value = True

        mock_transport = MagicMock()
        mock_transport.open_session.return_value = mock_channel
        mock_conn.ssh_client.get_transport.return_value = mock_transport

        dlg = LiveLogDialog("/remote/run.log", mock_conn)
        self.assertIsNotNone(dlg.tail_worker)
        dlg.close()

    def test_open_ssh_terminal_command(self):
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.current_site_info = {
            "host": "cluster.edu",
            "port": 2222,
            "username": "researcher",
            "key_path": "",
            "use_jump": True,
            "jump_host": "bastion.edu",
            "jump_port": 22,
            "jump_user": "gate"
        }

        pane = RemotePane(mock_conn)
        pane.current_path = "/scratch/researcher/sim1"

        with patch("nodehop.ui.remote_pane.sys.platform", "linux"), \
             patch("shutil.which", side_effect=lambda name: "/usr/bin/gnome-terminal" if name == "gnome-terminal" else (None if name == "sshpass" else "/usr/bin/" + name)):
            with patch("subprocess.Popen") as mock_popen:
                pane.open_ssh_terminal_here()
                self.assertTrue(mock_popen.called)
                cmd = mock_popen.call_args[0][0]
                self.assertEqual(cmd[0], "gnome-terminal")
                self.assertEqual(cmd[1], "--")
                script_file = cmd[2]
                self.assertTrue(os.path.exists(script_file))
                with open(script_file) as f:
                    content = f.read()
                self.assertIn("-p 2222", content)
                self.assertIn("bastion.edu", content)
                self.assertIn("researcher@cluster.edu", content)
                self.assertIn("cd /scratch/researcher/sim1 && exec $SHELL -l", content)
                try:
                    os.remove(script_file)
                except OSError:
                    pass
        pane.close()

    def test_quick_look_shortcut(self):
        pane = LocalPane(self.temp_dir)
        # Create an image file
        img_path = os.path.join(self.temp_dir, "plot.png")
        with open(img_path, "wb") as f:
            # Simple minimal 1x1 PNG bytes
            f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")

        pane.refresh()
        # Find row for plot.png
        for r in range(pane.table.rowCount()):
            e = pane.table.entry_at_row(r)
            if e and e["name"] == "plot.png":
                pane.table.selectRow(r)
                break

        # Trigger quick look
        with patch.object(pane, "open_quick_look") as mock_ql:
            pane._on_space_pressed()
            self.assertTrue(mock_ql.called)

        pane.close()

    def test_theme_switch_with_large_folder_is_fast(self):
        """A theme change used to rebuild every row while columns re-measured all rows (minutes)."""
        import time
        from PyQt6.QtGui import QColor
        from nodehop.ui import theme
        for i in range(1500):
            open(os.path.join(self.temp_dir, f"f{i}.txt"), "w").close()
        window = MainWindow()
        window.show()
        window.session.local_pane.navigate_to(self.temp_dir)
        deadline = time.time() + 10
        while window.session.local_pane.table.rowCount() < 1500 and time.time() < deadline:
            QApplication.processEvents()
        table = window.session.local_pane.table
        self.assertGreaterEqual(table.rowCount(), 1500)
        try:
            for mode in ("dark", "light"):
                t = time.perf_counter()
                window.set_theme(mode, save=False)
                self.assertLess(time.perf_counter() - t, 5.0)
                # rows are recolored in place, and auto-sized columns are back on
                fg = table.model().index(0, 1).data(Qt.ItemDataRole.ForegroundRole)
                self.assertEqual(fg, QColor(theme.current()["text_muted"]))
                self.assertEqual(table._auto_hold, 0)
        finally:
            window.close()

    def test_notification_history(self):
        from nodehop.ui.toast import NotificationHistoryPopup, ToastManager
        window = MainWindow()
        window.show()
        try:
            toasts = window.toasts
            toasts.clear_history()
            clicked = []
            toasts.show("SLURM job 1 started", "Job 1 (amber) is now running", level="info",
                        action_text="Show jobs", action=lambda: clicked.append(1))
            toasts.show("SLURM job 1 finished: COMPLETED", "Job 1 (amber)", level="success")
            self.assertEqual(toasts.unread_count, 2)
            self.assertIn("2 new", window.btn_notifications.toolTip())

            # Bell opens the list (newest first) and marks everything read
            window.btn_notifications.click()
            QApplication.processEvents()
            popup = window.findChild(NotificationHistoryPopup)
            self.assertIsNotNone(popup)
            rows = popup.findChildren(QFrame, "notifRow")
            self.assertEqual(len(rows), 2)
            self.assertEqual(toasts.unread_count, 0)
            self.assertEqual(window.btn_notifications.toolTip(), "Notification history")
            # the action button still works from the history
            buttons = [b for b in popup.findChildren(QPushButton, "toastAction")]
            self.assertEqual(len(buttons), 1)
            buttons[0].click()
            self.assertEqual(clicked, [1])
            popup.close()

            # Kept across restarts (actions are not)
            host = QWidget()
            again = ToastManager(host, history_file=toasts.history_file)
            self.assertEqual([e["title"] for e in again.history],
                             ["SLURM job 1 started", "SLURM job 1 finished: COMPLETED"])
            self.assertIsNone(again.action_for(again.history[0]))
            host.removeEventFilter(again)
            host.deleteLater()

            toasts.clear_history()
            self.assertEqual(toasts.history, [])
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
