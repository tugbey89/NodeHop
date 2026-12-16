import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault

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

        # Transfer summary and buttons show on the Transfers tab only
        tw = window.transfer_widget
        for i in (0, 1, 2, 3, 0):
            tw.tabs.setCurrentIndex(i)
            self.assertEqual(tw.corner.isHidden(), i != 0)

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

    def test_back_from_subfolder_keeps_scroll_and_selected_folder_shows_counts(self):
        from PyQt6.QtTest import QTest
        top = os.path.join(self.temp_dir, "many")
        for i in range(120):
            os.makedirs(os.path.join(top, f"d{i:03d}"))
        sub = os.path.join(top, "d090")
        for name in ("x1", "x2"):
            os.makedirs(os.path.join(sub, name))
        for name in ("a.txt", "b.txt", "c.txt", ".hidden"):
            open(os.path.join(sub, name), "w").close()

        pane = LocalPane(top)
        pane.resize(500, 360)
        pane.show()
        QApplication.processEvents()
        try:
            bar = pane.table.verticalScrollBar()
            bar.setValue(bar.maximum() * 3 // 4)
            left_at = bar.value()
            self.assertGreater(left_at, 0)

            # A selected folder tells what it holds, without going in (hidden files left out)
            row = next(r for r in range(pane.table.rowCount()) if pane.table.entry_at_row(r)["name"] == "d090")
            pane.table.selectRow(row)
            for _ in range(50):
                QTest.qWait(20)
                if "inside" in pane.footer_label.text():
                    break
            self.assertIn("inside: 2 folders, 3 files", pane.footer_label.text())

            pane.navigate_to(sub)
            self.assertEqual(bar.value(), 0)
            pane.go_up()
            QApplication.processEvents()
            self.assertEqual(bar.value(), left_at)  # where the list was left
            self.assertEqual([e["name"] for e in pane.table.selected_entries()], ["d090"])

            # Higher up and back down: no longer remembered
            pane.go_up()
            pane.navigate_to(top)
            self.assertEqual(bar.value(), 0)
        finally:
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
                # the bug took minutes; slow CI machines (Intel macOS) need ~6 s for a good run
                self.assertLess(time.perf_counter() - t, 20.0)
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

    def test_local_pane_drag_drop_move_into_subfolder_parent_and_crumbs(self):
        import time
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
        from nodehop.ui.local_pane import _move_local_items
        from nodehop.ui.path_bar import _CrumbButton

        parent_dir = os.path.join(self.temp_dir, "workspace")
        sub_dir = os.path.join(parent_dir, "archive")
        other_dir = os.path.join(parent_dir, "nested")
        os.makedirs(sub_dir)
        os.makedirs(other_dir)
        file_a = os.path.join(parent_dir, "report.txt")
        file_b = os.path.join(parent_dir, "notes.txt")
        with open(file_a, "w", encoding="utf-8") as f:
            f.write("report")
        with open(file_b, "w", encoding="utf-8") as f:
            f.write("notes")

        pane = LocalPane(parent_dir)
        pane.resize(500, 360)
        pane.show()
        QApplication.processEvents()
        try:
            table = pane.table
            # Find row indices: folders sorted first (archive, nested), then files (notes.txt, report.txt)
            row_of = {table.entry_at_row(r)["name"]: r for r in range(table.rowCount())}
            r_archive = row_of["archive"]
            r_report = row_of["report.txt"]
            r_notes = row_of["notes.txt"]

            # 1) Drag report.txt onto another file (notes.txt) -> rejected
            md_report = pane._make_drag_payload([table.entry_at_row(r_report)])
            pos_notes = QPointF(20, table.rowViewportPosition(r_notes) + 10)
            ev_enter = QDragEnterEvent(pos_notes.toPoint(), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                       md_report, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dragEnterEvent(ev_enter)
            self.assertTrue(ev_enter.isAccepted())  # accepted on enter so dragMoveEvent keeps firing
            ev_move_file = QDragMoveEvent(pos_notes.toPoint(), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                          md_report, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dragMoveEvent(ev_move_file)
            self.assertFalse(ev_move_file.isAccepted())
            self.assertEqual(table._drop_target_row, -1)

            # 2) Drag archive folder onto itself -> rejected
            md_archive = pane._make_drag_payload([table.entry_at_row(r_archive)])
            pos_archive = QPointF(20, table.rowViewportPosition(r_archive) + 10)
            ev_self = QDragMoveEvent(pos_archive.toPoint(), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                     md_archive, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dragMoveEvent(ev_self)
            self.assertFalse(ev_self.isAccepted())
            self.assertEqual(table._drop_target_row, -1)

            # 3) Drag report.txt onto archive subfolder -> accepted with MoveAction, highlighted, moved!
            ev_move_dir = QDragMoveEvent(pos_archive.toPoint(), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                         md_report, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dragMoveEvent(ev_move_dir)
            self.assertTrue(ev_move_dir.isAccepted())
            self.assertEqual(ev_move_dir.dropAction(), Qt.DropAction.MoveAction)
            self.assertEqual(table._drop_target_row, r_archive)

            ev_drop = QDropEvent(pos_archive, Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                 md_report, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dropEvent(ev_drop)
            self.assertTrue(ev_drop.isAccepted())
            self.assertEqual(ev_drop.dropAction(), Qt.DropAction.MoveAction)
            self.assertEqual(table._drop_target_row, -1)

            deadline = time.time() + 5
            moved_path = os.path.join(sub_dir, "report.txt")
            while not os.path.exists(moved_path) and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            self.assertTrue(os.path.exists(moved_path))
            self.assertFalse(os.path.exists(file_a))

            # 4) Drag notes.txt onto PinnedParentRow ('..') -> moves to self.temp_dir
            md_notes = pane._make_drag_payload([{"name": "notes.txt", "path": file_b, "is_dir": False}])
            ev_parent = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                   md_notes, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.pinned_parent_row.dropEvent(ev_parent)
            self.assertTrue(ev_parent.isAccepted())
            self.assertEqual(ev_parent.dropAction(), Qt.DropAction.MoveAction)
            parent_notes = os.path.join(self.temp_dir, "notes.txt")
            deadline = time.time() + 5
            while not os.path.exists(parent_notes) and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            self.assertTrue(os.path.exists(parent_notes))
            self.assertFalse(os.path.exists(file_b))

            # 5) Breadcrumb bar: current folder crumb rejects own drag; parent crumb accepts MoveAction
            crumbs = [b for b in pane.path_bar.inner.findChildren(_CrumbButton) if b.parent() is pane.path_bar.inner]
            cur_crumb = next(b for b in crumbs if os.path.normpath(b.path) == os.path.normpath(parent_dir))
            par_crumb = next(b for b in crumbs if os.path.normpath(b.path) == os.path.normpath(self.temp_dir))
            md_nested = pane._make_drag_payload([{"name": "nested", "path": other_dir, "is_dir": True}])
            self.assertIsNone(cur_crumb._resolve_action(md_nested))
            self.assertEqual(par_crumb._resolve_action(md_nested), Qt.DropAction.MoveAction)

            # 6) Conflict handling: overwrite=False refuses overwrite; overwrite=True replaces cleanly
            dup_src = os.path.join(parent_dir, "report.txt")
            with open(dup_src, "w", encoding="utf-8") as f:
                f.write("new-version")
            errs, moved = _move_local_items([dup_src], sub_dir, overwrite=False)
            self.assertEqual(moved, [])
            self.assertTrue(any("already exists" in e for e in errs))
            with open(moved_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "report")

            errs, moved = _move_local_items([dup_src], sub_dir, overwrite=True)
            self.assertEqual(errs, [])
            self.assertEqual(moved, ["report.txt"])
            with open(moved_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "new-version")

            # 7) Refuses moving a folder into itself or a child folder
            errs, moved = _move_local_items([parent_dir], sub_dir, overwrite=True)
            self.assertEqual(moved, [])
            self.assertTrue(any("into itself" in e for e in errs))
        finally:
            pane.close()

    def test_remote_pane_drag_drop_move_and_sftp_move_entry(self):
        import time
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QDragMoveEvent, QDropEvent
        from nodehop.ui.file_table import MIME_LOCAL, MIME_REMOTE, MIME_REMOTE_ORIGIN, paths_to_urls

        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.current_site_info = {"username": "alice", "host": "cluster.edu", "port": 22}
        mock_conn.normalize_path.side_effect = lambda p: p
        mock_conn.lstat.return_value = None
        mock_conn.list_dir_resolved.return_value = ("/work", [])

        pane = RemotePane(mock_conn)
        pane.set_connected_state(True, "cluster.edu")
        pane.current_path = "/work"
        entries = [
            {"name": "results", "path": "/work/results", "is_dir": True, "is_link": False, "size": 0, "mtime": 0},
            {"name": "job.sh", "path": "/work/job.sh", "is_dir": False, "is_link": False, "size": 42, "mtime": 0},
        ]
        pane.populate(entries, "/")
        pane.resize(500, 360)
        pane.show()
        QApplication.processEvents()
        try:
            table = pane.table
            row_of = {table.entry_at_row(r)["name"]: r for r in range(table.rowCount())}
            r_results = row_of["results"]
            r_job = row_of["job.sh"]

            pos_results = QPointF(20, table.rowViewportPosition(r_results) + 10)
            pos_job = QPointF(20, table.rowViewportPosition(r_job) + 10)

            # 1) Drag job.sh onto results subfolder -> MoveAction + calls move_entry
            md_job = pane._make_drag_payload([table.entry_at_row(r_job)])
            ev_move = QDragMoveEvent(pos_results.toPoint(), Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                     md_job, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dragMoveEvent(ev_move)
            self.assertTrue(ev_move.isAccepted())
            self.assertEqual(ev_move.dropAction(), Qt.DropAction.MoveAction)
            self.assertEqual(table._drop_target_row, r_results)

            ev_drop = QDropEvent(pos_results, Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                                 md_job, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dropEvent(ev_drop)
            self.assertTrue(ev_drop.isAccepted())
            self.assertEqual(ev_drop.dropAction(), Qt.DropAction.MoveAction)

            deadline = time.time() + 5
            while not mock_conn.move_entry.called and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            mock_conn.move_entry.assert_called_once_with("/work/job.sh", "/work/results/job.sh", overwrite=False)

            # 2) Drag from a different server origin is rejected for intra-pane move
            md_other = pane._make_drag_payload([table.entry_at_row(r_job)])
            md_other.setData(MIME_REMOTE_ORIGIN, b"bob@other.edu:22")
            self.assertIsNone(table.drop_action_for(md_other, "/work/results"))

            # 3) Cross-pane local drag onto remote subfolder still uses CopyAction & emits upload_drop_requested
            uploads = []
            pane.upload_drop_requested.connect(lambda paths, dst: uploads.append((paths, dst)))
            from PyQt6.QtCore import QMimeData
            md_local = QMimeData()
            md_local.setUrls(paths_to_urls(["/tmp/local_a.txt"]))
            md_local.setData(MIME_LOCAL, b"1")
            ev_up = QDropEvent(pos_results, Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                               md_local, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            table.dropEvent(ev_up)
            self.assertTrue(ev_up.isAccepted())
            self.assertEqual(ev_up.dropAction(), Qt.DropAction.CopyAction)
            self.assertEqual(uploads, [(["/tmp/local_a.txt"], "/work/results")])
        finally:
            pane.close()

        # 4) SftpConnection.move_entry: SFTP rename first, overwrite guard, EXDEV fallback to mv
        sconn = SftpConnection()
        sconn.is_connected = True
        sconn.sftp = MagicMock()
        sconn.sftp.lstat.side_effect = FileNotFoundError()
        sconn.move_entry("/a/x.txt", "/a/sub/x.txt", overwrite=False)
        sconn.sftp.rename.assert_called_once_with("/a/x.txt", "/a/sub/x.txt")

        # Existing destination with overwrite=False raises FileExistsError
        sconn.sftp.lstat.side_effect = None
        sconn.sftp.lstat.return_value = MagicMock(st_mode=0o100644)
        with self.assertRaises(FileExistsError):
            sconn.move_entry("/a/x.txt", "/a/sub/x.txt", overwrite=False)

        # Fallback to mv when SFTP rename raises (cross-filesystem)
        sconn.sftp.rename.reset_mock()
        sconn.sftp.rename.side_effect = IOError("EXDEV")
        sconn.sftp.lstat.side_effect = [FileNotFoundError(), MagicMock(st_mode=0o100644)]
        sconn.exec_command = MagicMock(return_value=(0, "", ""))
        sconn.move_entry("/home/a/x.txt", "/scratch/a/x.txt", overwrite=False)
        self.assertTrue(sconn.exec_command.called)
        self.assertIn("mv -- /home/a/x.txt /scratch/a/x.txt", sconn.exec_command.call_args[0][0])

    def test_download_warns_when_file_or_folder_exists_in_destination(self):
        """Downloading files/folders that already exist locally or on a left-side host warns first."""
        import stat
        import time
        from PyQt6.QtWidgets import QMessageBox

        window = MainWindow()
        try:
            s = window.session
            s.conn.is_connected = True
            s.worker.add_transfer = MagicMock()

            dest_dir = os.path.join(self.temp_dir, "downloads")
            os.makedirs(dest_dir)
            with open(os.path.join(dest_dir, "existing.txt"), "w") as f:
                f.write("old")
            os.makedirs(os.path.join(dest_dir, "existing_dir"))

            e_new = {"name": "fresh.txt", "path": "/remote/fresh.txt", "is_dir": False, "size": 10}
            e_file = {"name": "existing.txt", "path": "/remote/existing.txt", "is_dir": False, "size": 20}
            e_dir = {"name": "existing_dir", "path": "/remote/existing_dir", "is_dir": True, "size": 0}

            # 1) No conflict -> queues directly without prompting
            with patch.object(window, "_confirm_download_conflicts") as mock_confirm:
                window._handle_download([e_new], dest_dir, s)
                mock_confirm.assert_not_called()
                s.worker.add_transfer.assert_called_once_with("download", "/remote/fresh.txt", dest_dir,
                                                              is_dir=False, size=10)

            # 2) Existing file + Cancel -> nothing queued
            s.worker.add_transfer.reset_mock()
            with patch.object(window, "_confirm_download_conflicts", return_value="cancel") as mock_confirm:
                window._handle_download([e_file], dest_dir, s)
                mock_confirm.assert_called_once()
                conflicts_arg, total_arg, dest_arg = mock_confirm.call_args[0]
                self.assertEqual(total_arg, 1)
                self.assertEqual(dest_arg, dest_dir)
                self.assertEqual([(c[1], c[2]) for c in conflicts_arg], [("existing.txt", False)])
                s.worker.add_transfer.assert_not_called()

            # 3) Existing folder + Cancel -> detected as directory and not queued
            s.worker.add_transfer.reset_mock()
            with patch.object(window, "_confirm_download_conflicts", return_value="cancel") as mock_confirm:
                window._handle_download([e_dir], dest_dir, s)
                mock_confirm.assert_called_once()
                conflicts_arg = mock_confirm.call_args[0][0]
                self.assertEqual([(c[1], c[2]) for c in conflicts_arg], [("existing_dir", True)])
                s.worker.add_transfer.assert_not_called()

            # 4) Existing folder + Overwrite -> queued
            s.worker.add_transfer.reset_mock()
            with patch.object(window, "_confirm_download_conflicts", return_value="overwrite"):
                window._handle_download([e_dir], dest_dir, s)
                s.worker.add_transfer.assert_called_once_with("download", "/remote/existing_dir", dest_dir,
                                                              is_dir=True, size=0)

            # 5) Mixed (existing file + existing folder + new file) + Skip existing -> only new file queued
            s.worker.add_transfer.reset_mock()
            with patch.object(window, "_confirm_download_conflicts", return_value="skip") as mock_confirm:
                window._handle_download([e_file, e_dir, e_new], dest_dir, s)
                mock_confirm.assert_called_once()
                conflicts_arg, total_arg, _ = mock_confirm.call_args[0]
                self.assertEqual(total_arg, 3)
                self.assertEqual([c[1] for c in conflicts_arg], ["existing.txt", "existing_dir"])
                s.worker.add_transfer.assert_called_once_with("download", "/remote/fresh.txt", dest_dir,
                                                              is_dir=False, size=10)

            # 6) Verify _confirm_download_conflicts dialog buttons, text, and return values
            from PyQt6.QtCore import QTimer
            captured = {}
            orig_exec = QMessageBox.exec

            def fake_exec_pick(label):
                def _exec(box):
                    captured["icon"] = box.icon()
                    captured["text"] = box.text()
                    captured["buttons"] = [b.text() for b in box.buttons()]
                    captured["default"] = box.defaultButton()
                    for b in box.buttons():
                        if b.text() == label or (
                            label == "Cancel" and box.standardButton(b) == QMessageBox.StandardButton.Cancel
                        ):
                            QTimer.singleShot(0, b.click)
                            break
                    return orig_exec(box)
                return _exec

            with patch.object(QMessageBox, "exec", fake_exec_pick("Cancel")):
                res = window._confirm_download_conflicts([(e_file, "existing.txt", False)], 1, dest_dir)
                self.assertEqual(res, "cancel")
                self.assertEqual(captured["icon"], QMessageBox.Icon.Warning)
                self.assertIn("existing.txt", captured["text"])
                self.assertIn("Overwrite", captured["buttons"])
                self.assertNotIn("Skip existing", captured["buttons"])

            with patch.object(QMessageBox, "exec", fake_exec_pick("Skip existing")):
                res = window._confirm_download_conflicts(
                    [(e_file, "existing.txt", False), (e_dir, "existing_dir", True)], 3, dest_dir
                )
                self.assertEqual(res, "skip")
                self.assertIn("existing_dir/", captured["text"])
                self.assertIn("Skip existing", captured["buttons"])

            with patch.object(QMessageBox, "exec", fake_exec_pick("Overwrite")):
                res = window._confirm_download_conflicts([(e_dir, "existing_dir", True)], 1, dest_dir)
                self.assertEqual(res, "overwrite")
                self.assertIn("folder 'existing_dir'", captured["text"])

            # 7) Relay pull (uses_host=True): checks destination on host_conn via lstat
            s.worker.add_transfer.reset_mock()
            s.host_site = {"name": "LeftBox", "host": "left.example"}
            s.left_stack.setCurrentWidget(s.host_pane)
            s.host_conn.is_connected = True
            s.host_pane.current_path = "/left/dest"
            s.host_conn.lstat = MagicMock(side_effect=lambda p: (
                MagicMock(st_mode=stat.S_IFDIR | 0o755) if p.endswith("/existing_dir") else None
            ))
            with patch.object(window, "_confirm_download_conflicts", return_value="skip") as mock_confirm:
                window._handle_download([e_dir, e_new], "", s)
                deadline = time.time() + 5
                while not s.worker.add_transfer.called and time.time() < deadline:
                    QApplication.processEvents()
                    time.sleep(0.02)
                mock_confirm.assert_called_once()
                conflicts_arg, total_arg, dest_arg = mock_confirm.call_args[0]
                self.assertEqual(total_arg, 2)
                self.assertEqual(dest_arg, "/left/dest")
                self.assertEqual([(c[1], c[2]) for c in conflicts_arg], [("existing_dir", True)])
                s.worker.add_transfer.assert_called_once_with("pull", "/remote/fresh.txt", "/left/dest",
                                                              is_dir=False, size=10)
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
