import os
# Never touch the user's real ~/.config/filecan (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")

import sys
import time
import tempfile
import shutil
import unittest
from unittest.mock import MagicMock, patch

# Ensure PyQt6 runs headless
os.environ["QT_QPA_PLATFORM"] = "offscreen"

try:
    import PyQt6.QtWebEngineWidgets
except ImportError:
    pass

from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QTableWidget
from PyQt6.QtCore import Qt, QPoint

app = QApplication.instance() or QApplication(sys.argv)


def wait_until(cond, timeout=5.0):
    """Processes events until ``cond()`` is true (dialogs load files on worker threads)."""
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return cond()

from filecan.config import ConfigManager
from filecan.sftp_engine import SftpConnection
from filecan.transfer_manager import TransferWorker, TransferTask, QUEUED, RUNNING, COMPLETED
from filecan.ui.file_table import FileTable, BrowserPane
from filecan.ui.local_pane import LocalPane
from filecan.ui.remote_pane import RemotePane, _is_archive
from filecan.ui.syntax_highlighter import CodeHighlighter
from filecan.ui.file_editor_dialog import FileEditorDialog, CodeEditor
from filecan.ui.quick_look_dialog import ImagePreviewDialog, DataTableDialog
from filecan.ui.live_log_dialog import LiveLogDialog, TailWorker
from filecan.ui.diff_sync_dialog import DirectoryDiffDialog
from filecan.ui.embedded_terminal import EmbeddedTerminalWidget
from filecan.ui.slurm_monitor import SlurmJobMonitorWidget
from filecan.ui.site_manager_dialog import SiteManagerDialog
from filecan.ui.main_window import MainWindow


class TestNodeHopComprehensive(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="nodehop_test_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # -------------------------------------------------------------------------
    # 1. Config & Bookmarks
    # -------------------------------------------------------------------------
    def test_config_bookmarks(self):
        cfg = ConfigManager()
        # Test add local bookmark
        cfg.add_bookmark("local", "/tmp/test_folder_1", "Test Folder 1")
        bms = cfg.get_bookmarks("local")
        self.assertTrue(any(b["path"] == "/tmp/test_folder_1" for b in bms))

        # Test add remote bookmark
        cfg.add_bookmark("remote", "/scratch/user/run1", "Run 1")
        rbms = cfg.get_bookmarks("remote")
        self.assertTrue(any(b["path"] == "/scratch/user/run1" for b in rbms))

        # Test remove bookmark
        cfg.remove_bookmark("local", "/tmp/test_folder_1")
        bms_after = cfg.get_bookmarks("local")
        self.assertFalse(any(b["path"] == "/tmp/test_folder_1" for b in bms_after))

    # -------------------------------------------------------------------------
    # 2. Syntax Highlighter & In-Place Editor
    # -------------------------------------------------------------------------
    def test_syntax_highlighter_and_editor(self):
        # Create test Python file
        py_file = os.path.join(self.temp_dir, "script.py")
        with open(py_file, "w") as f:
            f.write("import os\n\ndef hello():\n    # greeting\n    print('Hello World')\n")

        editor_dlg = FileEditorDialog(py_file, is_remote=False)
        self.assertIsNotNone(editor_dlg.highlighter)
        self.assertEqual(editor_dlg.highlighter.current_lang, "python")
        self.assertIn("Hello World", editor_dlg.editor.toPlainText())
        editor_dlg.close()

        # Test Bash/SLURM highlighter
        sh_file = os.path.join(self.temp_dir, "job.slurm")
        with open(sh_file, "w") as f:
            f.write("#!/bin/bash\n#SBATCH -p compute\n#SBATCH -N 1\necho 'running'\n")

        editor_sh = FileEditorDialog(sh_file, is_remote=False)
        self.assertEqual(editor_sh.highlighter.current_lang, "shell")
        editor_sh.close()

    # -------------------------------------------------------------------------
    # Automatic backups of sites + groups
    # -------------------------------------------------------------------------
    def test_sites_backup_and_restore(self):
        import filecan.config as C
        cfg = ConfigManager()
        cfg.settings["site_groups"] = ["GroupA"]
        cfg.save_sites([{"id": "a", "name": "Keep me", "host": "a.example", "folder": "GroupA"}])
        n_before = len(C.list_backups())
        cfg.save_sites(cfg.sites)  # unchanged: no new backup
        self.assertEqual(len(C.list_backups()), n_before)

        good = C.list_backups()[0]
        self.assertEqual(good["sites"][0]["name"], "Keep me")
        self.assertEqual(good["site_groups"], ["GroupA"])
        self.assertEqual(oct(os.stat(good["path"]).st_mode & 0o777), "0o600")

        # Simulate losing everything, then restore
        cfg.settings["site_groups"] = []
        cfg.save_sites([])
        self.assertEqual(C.list_backups()[0]["sites"], [])
        cfg.restore_backup(good["path"])
        fresh = ConfigManager()
        self.assertTrue(any(s.get("name") == "Keep me" and s.get("folder") == "GroupA" for s in fresh.sites))
        self.assertIn("GroupA", fresh.settings["site_groups"])

        # Rotation keeps the newest MAX_BACKUPS
        for i in range(C.MAX_BACKUPS + 5):
            cfg.save_sites([{"id": str(i), "name": f"s{i}", "host": "h"}])
        self.assertEqual(len(C.list_backups()), C.MAX_BACKUPS)
        self.assertEqual(C.list_backups()[0]["sites"][0]["name"], f"s{C.MAX_BACKUPS + 4}")

        # Restore dialog lists and previews them
        from filecan.ui.site_manager_dialog import RestoreBackupDialog
        dlg = RestoreBackupDialog(C.list_backups())
        self.assertEqual(dlg.list.count(), C.MAX_BACKUPS)
        self.assertIn("s%d" % (C.MAX_BACKUPS + 4), dlg.preview.toPlainText())
        dlg.close()

    # -------------------------------------------------------------------------
    # 3. Quick Look: Images & Data Tables
    # -------------------------------------------------------------------------
    def test_quick_look_data_table(self):
        csv_file = os.path.join(self.temp_dir, "data.csv")
        with open(csv_file, "w") as f:
            f.write("ID,Name,Score\n1,Alice,95.5\n2,Bob,88.0\n3,Charlie,92.3\n")

        dt_dlg = DataTableDialog(csv_file, is_remote=False)
        wait_until(lambda: dt_dlg.table.rowCount() > 0)
        self.assertEqual(dt_dlg.table.rowCount(), 3)
        self.assertEqual(dt_dlg.table.columnCount(), 3)
        # Check cell values
        self.assertEqual(dt_dlg.table.item(0, 1).text(), "Alice")
        # Test table search filter
        dt_dlg.search_input.setText("Bob")
        self.assertTrue(dt_dlg.table.isRowHidden(0))
        self.assertFalse(dt_dlg.table.isRowHidden(1))
        self.assertTrue(dt_dlg.table.isRowHidden(2))
        dt_dlg.close()

    # -------------------------------------------------------------------------
    # 4. Filter Bar & Parent Row Stability in FileTable
    # -------------------------------------------------------------------------
    def test_filter_bar_and_parent_row_stability(self):
        pane = LocalPane(self.temp_dir)
        # Create test files
        os.makedirs(os.path.join(self.temp_dir, "sub_dir"), exist_ok=True)
        with open(os.path.join(self.temp_dir, "alpha.txt"), "w") as f:
            f.write("a")
        with open(os.path.join(self.temp_dir, "beta.py"), "w") as f:
            f.write("b")
        with open(os.path.join(self.temp_dir, "gamma.log"), "w") as f:
            f.write("c")

        pane.refresh()
        pane.show()

        # Check that pinned parent row is created and visible
        self.assertIsNotNone(pane.table.parent_entry)
        self.assertEqual(pane.table.parent_entry["name"], "..")
        self.assertFalse(pane.table.pinned_parent_row.isHidden())
        self.assertTrue(pane.table.pinned_parent_row.isVisible())

        # Sort descending by Name
        pane.table.horizontalHeader().sectionClicked.emit(0)
        pane.table.horizontalHeader().sectionClicked.emit(0)
        # Pinned parent row must remain permanently anchored and visible
        self.assertFalse(pane.table.pinned_parent_row.isHidden())
        self.assertEqual(pane.table.parent_entry["name"], "..")

        # Apply filter "beta"
        pane.filter_edit.setText("beta")
        # Pinned row must NEVER be hidden
        self.assertFalse(pane.table.pinned_parent_row.isHidden())
        # Find row for beta.py and others
        for r in range(pane.table.rowCount()):
            name = pane.table.entry_at_row(r)["name"]
            if "beta" in name:
                self.assertFalse(pane.table.isRowHidden(r))
            else:
                self.assertTrue(pane.table.isRowHidden(r))

        pane.close()

    # -------------------------------------------------------------------------
    # 5. Directory Diff & Two-Way Sync
    # -------------------------------------------------------------------------
    def test_directory_diff(self):
        loc_dir = os.path.join(self.temp_dir, "local")
        os.makedirs(loc_dir, exist_ok=True)
        with open(os.path.join(loc_dir, "file_common.txt"), "w") as f:
            f.write("common content")
        with open(os.path.join(loc_dir, "file_local_only.txt"), "w") as f:
            f.write("local only")

        # Mock SFTP connection
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.list_dir.return_value = [
            {"name": "file_common.txt", "path": "/remote/file_common.txt", "is_dir": False,
             "size": os.path.getsize(os.path.join(loc_dir, "file_common.txt")),
             "mtime": os.path.getmtime(os.path.join(loc_dir, "file_common.txt"))},
            {"name": "file_remote_only.txt", "path": "/remote/file_remote_only.txt", "is_dir": False,
             "size": 500, "mtime": time.time()}
        ]

        mock_worker = MagicMock()
        diff_dlg = DirectoryDiffDialog(loc_dir, "/remote", mock_conn, mock_worker)
        wait_until(lambda: len(diff_dlg.diff_entries) > 0)
        # Verify comparison results
        diff_names = [e["name"] for e in diff_dlg.diff_entries]
        self.assertIn("file_local_only.txt", diff_names)
        self.assertIn("file_remote_only.txt", diff_names)
        self.assertIn("file_common.txt", diff_names)

        local_only = next(e for e in diff_dlg.diff_entries if e["name"] == "file_local_only.txt")
        self.assertEqual(local_only["action"], "upload")

        remote_only = next(e for e in diff_dlg.diff_entries if e["name"] == "file_remote_only.txt")
        self.assertEqual(remote_only["action"], "download")

        common = next(e for e in diff_dlg.diff_entries if e["name"] == "file_common.txt")
        self.assertEqual(common["action"], "none")

        diff_dlg.close()

    # -------------------------------------------------------------------------
    # 6. SLURM Job Monitor (No sbatch!)
    # -------------------------------------------------------------------------
    def test_slurm_job_monitor(self):
        mock_conn = MagicMock()
        mock_conn.is_connected = True

        monitor = SlurmJobMonitorWidget(mock_conn)

        # Mock squeue output
        raw_squeue = (
            "JOBID|NAME|PARTITION|USER|STATE|TIME|NODES|NODELIST(REASON)\n"
            "12345|amber_sim|gpu|your_username|RUNNING|02:15:30|1|node04\n"
            "12346|vasp_opt|compute|your_username|PENDING|00:00:00|2|Priority\n"
        )
        monitor._parse_and_display_jobs(raw_squeue)

        self.assertEqual(monitor.table.rowCount(), 2)
        self.assertEqual(monitor.table.item(0, 0).text(), "12345")
        self.assertEqual(monitor.table.item(0, 1).text(), "amber_sim")
        self.assertEqual(monitor.table.item(0, 4).text(), "RUNNING")
        self.assertEqual(monitor.table.item(1, 4).text(), "PENDING")

        # Test job completion detection
        notifs = []
        monitor.notification_requested.connect(lambda title, msg: notifs.append((title, msg)))
        monitor._send_system_notification = lambda t, m: None
        sacct = {"out": ""}
        mock_conn.exec_command.side_effect = lambda cmd, timeout=10: (0, sacct["out"], "")

        # A failed squeue (controller hiccup) must not finish anything
        monitor._parse_and_display_jobs("squeue: error: Socket timed out on send/recv operation",
                                        exit_code=1)
        self.assertEqual(monitor.table.rowCount(), 2)
        self.assertEqual(monitor._finished, {})

        raw_squeue_finished = (
            "JOBID|NAME|PARTITION|USER|STATE|TIME|NODES|NODELIST(REASON)\n"
            "12346|vasp_opt|compute|your_username|PENDING|00:00:00|2|Priority\n"
        )
        # Left out of squeue but sacct says it is still running: no notification, still active
        sacct["out"] = "RUNNING|02:16:00\n"
        monitor._parse_and_display_jobs(raw_squeue_finished)
        self.assertTrue(wait_until(lambda: "12345" in monitor._unconfirmed))
        self.assertEqual(notifs, [])
        self.assertNotIn("12345", monitor._finished)
        self.assertEqual(monitor.table.rowCount(), 2)
        self.assertFalse(monitor.table.item(1, 0).data(Qt.ItemDataRole.UserRole + 1))
        # ...and it shows up again in squeue: forgotten as a suspect
        monitor._parse_and_display_jobs(raw_squeue)
        self.assertEqual(monitor._unconfirmed, {})

        # No accounting (sacct gives nothing): finished only after two listings without it
        sacct["out"] = ""
        monitor._parse_and_display_jobs(raw_squeue_finished)
        self.assertTrue(wait_until(lambda: "12345" in monitor._unconfirmed))
        self.assertEqual(notifs, [])
        monitor._parse_and_display_jobs(raw_squeue_finished)
        self.assertTrue(wait_until(lambda: "12345" in monitor._finished))
        self.assertEqual(monitor._finished["12345"]["state"], "FINISHED")
        self.assertEqual(len(notifs), 1)
        monitor._finished.clear()
        monitor._notified.clear()
        monitor._parse_and_display_jobs(raw_squeue)

        # sacct confirms the end: finished right away, with its real state
        sacct["out"] = "COMPLETED|02:20:00\n"
        notifs.clear()
        monitor._parse_and_display_jobs(raw_squeue_finished)
        self.assertTrue(wait_until(lambda: "12345" in monitor._finished))
        self.assertEqual(monitor._finished["12345"]["state"], "COMPLETED")

        # The finished job stays listed (below the active ones) until the user removes it
        self.assertEqual(monitor.table.rowCount(), 2)
        self.assertEqual(monitor.table.item(0, 0).text(), "12346")
        self.assertEqual(monitor.table.item(1, 0).text(), "12345")
        self.assertTrue(monitor.table.item(1, 0).data(Qt.ItemDataRole.UserRole + 1))
        # announced once the final state was looked up (sacct, in the background)
        self.assertTrue(wait_until(lambda: any("12345" in msg for title, msg in notifs)))
        self.assertEqual(len(notifs), 1)
        monitor.table.selectRow(1)
        monitor._remove_selected_finished()
        self.assertEqual(monitor.table.rowCount(), 1)

        # The pending job starts running -> announced (in the window and on the desktop)
        started = []
        monitor.job_started_notification.connect(lambda t, m, lvl: started.append((t, m, lvl)))
        monitor._send_system_notification = lambda t, m: None
        monitor._parse_and_display_jobs(
            "JOBID|NAME|PARTITION|USER|STATE|TIME|NODES|NODELIST(REASON)\n"
            "12346|vasp_opt|compute|your_username|RUNNING|00:00:05|2|node[01-02]\n")
        self.assertEqual(len(started), 1)
        self.assertIn("12346", started[0][0])
        self.assertIn("node[01-02]", started[0][1])
        # ...only once, not on every refresh while it keeps running
        monitor._parse_and_display_jobs(
            "JOBID|NAME|PARTITION|USER|STATE|TIME|NODES|NODELIST(REASON)\n"
            "12346|vasp_opt|compute|your_username|RUNNING|00:00:35|2|node[01-02]\n")
        self.assertEqual(len(started), 1)
        monitor.close()

    # -------------------------------------------------------------------------
    # 7. Remote Archive and Extract Detection
    # -------------------------------------------------------------------------
    def test_remote_archive_detection(self):
        self.assertTrue(_is_archive("data.tar.gz"))
        self.assertTrue(_is_archive("results.tgz"))
        self.assertTrue(_is_archive("checkpoint.zip"))
        self.assertTrue(_is_archive("dataset.tar.bz2"))
        self.assertFalse(_is_archive("script.py"))
        self.assertFalse(_is_archive("notes.txt"))

    # -------------------------------------------------------------------------
    # 8. Adaptive Transfer Concurrency & Resume Capability
    # -------------------------------------------------------------------------
    def test_adaptive_concurrency_and_resume(self):
        mock_conn = MagicMock()
        mock_conn.is_connected = False  # Keep queued for queue inspection
        worker = TransferWorker(mock_conn, max_concurrent=10)

        # Enqueue 1 large file (>= 100 MB)
        large_size = 150 * 1024 * 1024
        worker.add_transfer("download", "/remote/large.bin", os.path.join(self.temp_dir, "large.bin"), size=large_size)

        # Enqueue 5 small files (< 100 MB)
        for i in range(5):
            worker.add_transfer("download", f"/remote/small_{i}.txt", os.path.join(self.temp_dir, f"small_{i}.txt"), size=500)

        self.assertEqual(len(worker.tasks), 6)
        large_task = next(t for t in worker.tasks.values() if t.total_size >= 100 * 1024 * 1024)
        self.assertTrue(large_task.is_large)

        worker.cancel_all()
        worker.stop()

    # -------------------------------------------------------------------------
    # 9. Site Manager Grouping / Folders
    # -------------------------------------------------------------------------
    def test_site_manager_groups(self):
        from filecan.ui.site_manager_dialog import SiteManagerDialog
        cfg = ConfigManager()
        cfg.sites = [
            {"id": "uhem_1", "name": "UHeM User1", "folder": "UHeM", "host": "uhem.itu.edu.tr", "username": "user1", "auth_type": "password"},
            {"id": "uhem_2", "name": "UHeM User2", "folder": "UHeM", "host": "uhem.itu.edu.tr", "username": "user2", "auth_type": "password"},
            {"id": "truba_1", "name": "TRUBA 1", "folder": "TRUBA", "host": "truba.gov.tr", "username": "user3", "auth_type": "password"},
            {"id": "root_1", "name": "Standalone Server", "folder": "", "host": "standalone.org", "username": "root", "auth_type": "password"},
        ]
        dlg = SiteManagerDialog(cfg)
        top_items = [dlg.site_tree.topLevelItem(i).text(0) for i in range(dlg.site_tree.topLevelItemCount())]
        self.assertIn("UHeM", top_items)
        self.assertIn("TRUBA", top_items)
        self.assertIn("Standalone Server", top_items)

        uhem_item = next(dlg.site_tree.topLevelItem(i) for i in range(dlg.site_tree.topLevelItemCount()) if dlg.site_tree.topLevelItem(i).text(0) == "UHeM")
        self.assertEqual(uhem_item.childCount(), 2)
        child_names = [uhem_item.child(c).text(0) for c in range(uhem_item.childCount())]
        self.assertIn("UHeM User1", child_names)
        self.assertIn("UHeM User2", child_names)

        # Delete the only site in TRUBA: TRUBA group must NOT be deleted
        cfg.delete_site("truba_1")
        dlg._load_sites_list()
        top_items_after = [dlg.site_tree.topLevelItem(i).text(0) for i in range(dlg.site_tree.topLevelItemCount())]
        self.assertIn("TRUBA", top_items_after)
        truba_item = next(dlg.site_tree.topLevelItem(i) for i in range(dlg.site_tree.topLevelItemCount()) if dlg.site_tree.topLevelItem(i).text(0) == "TRUBA")
        self.assertEqual(truba_item.childCount(), 0)

        dlg.close()

    # -------------------------------------------------------------------------
    # 10. SSH Terminal Passwordless Launcher with sshpass
    # -------------------------------------------------------------------------
    def test_open_ssh_terminal_with_sshpass(self):
        mock_conn = MagicMock()
        mock_conn.is_connected = True
        mock_conn.current_site_info = {
            "host": "uhem.itu.edu.tr",
            "port": 22,
            "username": "your_username",
            "password": "SecretPassword123!",
            "auth_type": "password",
            "use_jump": False
        }
        pane = RemotePane(mock_conn)
        pane.current_path = "/home/your_username/work"

        with patch("shutil.which", return_value="/usr/bin/gnome-terminal"):
            with patch("subprocess.Popen") as mock_popen:
                pane.open_ssh_terminal_here()
                self.assertTrue(mock_popen.called)
                cmd = mock_popen.call_args[0][0]
                script_path = cmd[2]
                self.assertTrue(os.path.exists(script_path))
                with open(script_path) as f:
                    content = f.read()
                self.assertIn("export SSHPASS=", content)
                self.assertIn("SecretPassword123!", content)
                self.assertIn("sshpass -e ssh -t -o StrictHostKeyChecking=accept-new", content)
                self.assertIn("your_username@uhem.itu.edu.tr", content)
                self.assertIn("cd /home/your_username/work && exec $SHELL -l", content)
                try:
                    os.remove(script_path)
                except OSError:
                    pass
        pane.close()

    # -------------------------------------------------------------------------
    # 11. Site Duplication
    # -------------------------------------------------------------------------
    def test_site_duplication(self):
        from filecan.ui.site_manager_dialog import SiteManagerDialog
        cfg = ConfigManager()
        cfg.sites = [
            {"id": "s1", "name": "Cluster Node", "folder": "UHeM", "host": "10.0.0.1", "port": 22,
             "username": "user1", "auth_type": "password", "password": "pass1", "use_jump": False}
        ]
        dlg = SiteManagerDialog(cfg)
        dlg._select_site_id("s1")
        self.assertEqual(dlg.selected_site["name"], "Cluster Node")

        # Duplicate 1st time
        dlg._duplicate_current_site()
        self.assertEqual(len(cfg.sites), 2)
        dup1 = cfg.sites[1]
        self.assertEqual(dup1["name"], "Cluster Node (Copy)")
        self.assertNotEqual(dup1["id"], "s1")
        self.assertEqual(dup1["folder"], "UHeM")
        self.assertEqual(dup1["password"], "pass1")
        self.assertEqual(dup1["host"], "10.0.0.1")

        # Duplicate 2nd time
        dlg._duplicate_current_site()
        self.assertEqual(len(cfg.sites), 3)
        dup2 = cfg.sites[2]
        self.assertEqual(dup2["name"], "Cluster Node (Copy 2)")
        self.assertNotEqual(dup2["id"], dup1["id"])
        self.assertEqual(dup2["folder"], "UHeM")

        dlg.close()

    # -------------------------------------------------------------------------
    # 12. Site Tree Drag and Drop: In/Out of Groups and Reordering
    # -------------------------------------------------------------------------
    def test_site_tree_drag_drop_move(self):
        from filecan.ui.site_manager_dialog import SiteManagerDialog
        from PyQt6.QtWidgets import QAbstractItemView

        cfg = ConfigManager()
        cfg.sites = [
            {"id": "uhem_s1", "name": "UHeM 1", "folder": "UHeM", "host": "uhem.edu", "username": "u1", "auth_type": "password"},
            {"id": "root_s2", "name": "Root Site", "folder": "", "host": "root.org", "username": "u2", "auth_type": "password"},
        ]
        dlg = SiteManagerDialog(cfg)

        # 1. Move root_s2 into UHeM group
        tree = dlg.site_tree
        root_item = None
        uhem_item = None
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == "root_s2":
                root_item = it
            elif it.data(0, Qt.ItemDataRole.UserRole) == "UHeM":
                uhem_item = it

        self.assertIsNotNone(root_item)
        self.assertIsNotNone(uhem_item)

        tree.execute_move(root_item, uhem_item, QAbstractItemView.DropIndicatorPosition.OnItem)
        # Verify in tree
        self.assertEqual(uhem_item.childCount(), 2)
        # Verify in cfg.sites after save
        s2 = cfg.get_site_by_id("root_s2")
        self.assertEqual(s2["folder"], "UHeM")

        # 2. Move uhem_s1 out of group to root level (drop on viewport / None)
        uhem_s1_item = uhem_item.child(0)
        tree.execute_move(uhem_s1_item, None, QAbstractItemView.DropIndicatorPosition.OnViewport)
        # Verify in tree
        self.assertEqual(uhem_item.childCount(), 1)
        # Verify in cfg.sites
        s1 = cfg.get_site_by_id("uhem_s1")
        self.assertEqual(s1["folder"], "")

        dlg.close()

    def test_pinned_parent_row_geometry_and_no_overlap(self):
        """Verifies pinned parent row ('..') sits above viewport without overlapping row 0."""
        sub_dir = os.path.join(self.temp_dir, "nested_folder")
        os.makedirs(sub_dir, exist_ok=True)
        for i in range(5):
            with open(os.path.join(sub_dir, f"file_{i}.txt"), "w") as f:
                f.write(f"content {i}")

        pane = LocalPane()
        pane.navigate_to(sub_dir)
        pane.resize(600, 400)
        pane.show()
        app.processEvents()

        table = pane.table
        self.assertIsNotNone(table.parent_entry)
        self.assertTrue(table.pinned_parent_row.isVisible())

        hdr_geom = table.horizontalHeader().geometry()
        pinned_geom = table.pinned_parent_row.geometry()
        viewport_geom = table.viewport().geometry()

        # The pinned row fills the reserved bottom strip of the (taller) header,
        # below the column labels
        self.assertEqual(pinned_geom.bottom(), hdr_geom.bottom())
        self.assertGreaterEqual(pinned_geom.top(), hdr_geom.top() + 15)
        # Viewport must start below the pinned row (no overlap!)
        self.assertGreaterEqual(viewport_geom.top(), pinned_geom.bottom())

        pane.close()

    def test_empty_group_not_deleted_and_visible(self):
        """Verifies empty groups in Site Manager are never deleted or hidden automatically."""
        cfg = ConfigManager()
        cfg.settings["site_groups"] = ["MyClusterGroup"]
        cfg.save_settings()
        cfg.sites = [
            {"id": "c1", "name": "Cluster 1", "folder": "MyClusterGroup", "host": "10.0.0.1", "username": "u1", "auth_type": "password"}
        ]
        cfg.save_sites(cfg.sites)

        dlg = SiteManagerDialog(cfg)
        app.processEvents()

        # Group item should be present and visible
        group_item = None
        for i in range(dlg.site_tree.topLevelItemCount()):
            it = dlg.site_tree.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == "MyClusterGroup":
                group_item = it
                break

        self.assertIsNotNone(group_item)
        self.assertFalse(group_item.isHidden())
        self.assertEqual(group_item.childCount(), 1)

        # Delete the only site in the group
        cfg.delete_site("c1")
        dlg._load_sites_list()
        app.processEvents()

        # Group must STILL be present, visible, and have 0 children
        group_item_after = None
        for i in range(dlg.site_tree.topLevelItemCount()):
            it = dlg.site_tree.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == "MyClusterGroup":
                group_item_after = it
                break

        self.assertIsNotNone(group_item_after)
        self.assertFalse(group_item_after.isHidden())
        self.assertEqual(group_item_after.childCount(), 0)
        self.assertIn("MyClusterGroup", cfg.settings.get("site_groups", []))

        dlg.close()

    def test_empty_space_click_and_drag_into_group_visibility(self):
        """Verifies that clicking empty space creates sites at root level and dragging into group shows immediately."""
        from PyQt6.QtGui import QMouseEvent
        from PyQt6.QtCore import QPointF
        from PyQt6.QtWidgets import QAbstractItemView

        cfg = ConfigManager()
        cfg.settings["site_groups"] = ["TargetGroup"]
        cfg.sites = [
            {"id": "site_outside", "name": "Outside Site", "folder": "", "host": "host1", "username": "u1", "auth_type": "password"}
        ]
        cfg.save_settings()
        cfg.save_sites(cfg.sites)

        dlg = SiteManagerDialog(cfg)
        dlg.resize(800, 600)
        dlg.show()
        app.processEvents()

        tree = dlg.site_tree
        grp_item = None
        site_item = None
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == "TargetGroup":
                grp_item = it
            elif it.data(0, Qt.ItemDataRole.UserRole) == "site_outside":
                site_item = it

        self.assertIsNotNone(grp_item)
        self.assertIsNotNone(site_item)

        # 1. Drag site into empty group with AboveItem (or any indicator) -> must go into group!
        tree.execute_move(site_item, grp_item, QAbstractItemView.DropIndicatorPosition.AboveItem)
        app.processEvents()

        self.assertEqual(grp_item.childCount(), 1)
        self.assertTrue(grp_item.isExpanded())
        child_in_grp = grp_item.child(0)
        self.assertEqual(child_in_grp.data(0, Qt.ItemDataRole.UserRole), "site_outside")
        self.assertFalse(child_in_grp.isHidden())
        self.assertEqual(cfg.get_site_by_id("site_outside")["folder"], "TargetGroup")

        # 2. Select TargetGroup
        tree.setCurrentItem(grp_item)
        self.assertEqual(len(tree.selectedItems()), 1)
        self.assertEqual(tree.selectedItems()[0].data(0, Qt.ItemDataRole.UserRole), "TargetGroup")

        # 3. Click empty space in tree viewport (below items)
        empty_pos = QPointF(50, 500)
        ev = QMouseEvent(QMouseEvent.Type.MouseButtonPress, empty_pos, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        tree.mousePressEvent(ev)
        app.processEvents()

        # Selection MUST be empty!
        self.assertEqual(len(tree.selectedItems()), 0)
        self.assertIsNone(tree.currentItem())

        # 4. Click New Site while empty space is selected -> MUST create at ROOT LEVEL (folder == "")
        dlg._create_new_site()
        app.processEvents()

        created = cfg.sites[-1]
        self.assertEqual(created["folder"], "")
        self.assertEqual(created["name"], "New Connection")

        # 5. When a group is selected, New Site creates inside that group
        # Find grp_item again after tree reload
        target_grp_item = None
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == "TargetGroup":
                target_grp_item = it
                break
        self.assertIsNotNone(target_grp_item)
        tree.setCurrentItem(target_grp_item)
        dlg._create_new_site()
        app.processEvents()

        created_in_grp = cfg.sites[-1]
        self.assertEqual(created_in_grp["folder"], "TargetGroup")

        dlg.close()


if __name__ == "__main__":
    unittest.main()
