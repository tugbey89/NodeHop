import os
# Never touch the user's real ~/.config/nodehop (sites, groups, settings)
import tempfile as _tempfile
os.environ["NODEHOP_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="nodehop_cfg_")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"  # nor the real password vault

import re
import stat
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

from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QTableWidget
from PyQt6.QtCore import Qt, QPoint

app = QApplication.instance() or QApplication(sys.argv)


def wait_until(cond, timeout=5.0):
    """Processes events until ``cond()`` is true (dialogs load files on worker threads)."""
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return cond()


def header_level_widths(widget):
    """Widths at which a ShrinkingBar header (``widget.header``) shows its full, short and
    icon-only texts. Worked out from the font in use: fonts differ between systems."""
    bar = widget.header
    widget.resize(8000, widget.height())
    app.processEvents()
    status_w = bar.status.sizeHint().width() + bar.bar.spacing() if bar.status is not None else 0
    needs = []
    for level in (0, 1):
        for w, texts in bar._labels.items():
            w.setText(texts[level])
        bar.level = level
        bar._equalize()
        needs.append(bar._width() + status_w)
    bar.fit()
    return needs[0] + 10, needs[1], max(250, needs[1] - status_w - 40)


def slurm_fit_width(mon):
    """Window width at which the SLURM job list just fits with names at their shortest."""
    want = mon._wanted_widths()
    need = sum(want) - want[1] + mon.NAME_MIN_WIDTH
    return need + (mon.width() - mon.table.viewport().width()) + 1

from nodehop.config import ConfigManager
from nodehop.sftp_engine import SftpConnection
from nodehop.transfer_manager import TransferWorker, TransferTask, QUEUED, RUNNING, COMPLETED
from nodehop.ui.file_table import FileTable, BrowserPane
from nodehop.ui.local_pane import LocalPane
from nodehop.ui.remote_pane import RemotePane, _is_archive
from nodehop.ui.syntax_highlighter import CodeHighlighter
from nodehop.ui.file_editor_dialog import FileEditorDialog, CodeEditor
from nodehop.ui.quick_look_dialog import ImagePreviewDialog, DataTableDialog
from nodehop.ui.live_log_dialog import LiveLogDialog, TailWorker
from nodehop.ui.diff_sync_dialog import DirectoryDiffDialog
from nodehop.ui.embedded_terminal import EmbeddedTerminalWidget
from nodehop.ui.slurm_monitor import SlurmJobMonitorWidget
from nodehop.ui.site_manager_dialog import SiteManagerDialog
from nodehop.ui.main_window import MainWindow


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

    def test_remote_bookmarks_per_server(self):
        cfg = ConfigManager()
        cfg.settings["remote_bookmarks"] = [{"name": "old", "path": "/scratch/old"}]  # from before
        cfg.add_bookmark("remote", "/home/a/run", "A run", site="a@cluster-a")
        self.assertEqual([b["path"] for b in cfg.get_bookmarks("remote", "a@cluster-a")], ["/home/a/run"])
        self.assertEqual(cfg.get_bookmarks("remote", "b@cluster-b"), [])  # not on the other server
        # earlier bookmarks show on every server until bookmarked again on one of them
        self.assertEqual(cfg.get_shared_remote_bookmarks("b@cluster-b")[0]["path"], "/scratch/old")
        cfg.add_bookmark("remote", "/scratch/old", "old", site="b@cluster-b")
        self.assertEqual(cfg.get_shared_remote_bookmarks("a@cluster-a"), [])
        self.assertEqual([b["path"] for b in cfg.get_bookmarks("remote", "b@cluster-b")], ["/scratch/old"])
        cfg.remove_bookmark("remote", "/home/a/run", site="a@cluster-a")
        self.assertEqual(cfg.get_bookmarks("remote", "a@cluster-a"), [])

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
        import nodehop.config as C
        cfg = ConfigManager()
        cfg.settings["site_groups"] = ["GroupA"]
        cfg.save_sites([{"id": "a", "name": "Keep me", "host": "a.example", "folder": "GroupA"}])
        n_before = len(C.list_backups())
        cfg.save_sites(cfg.sites)  # unchanged: no new backup
        self.assertEqual(len(C.list_backups()), n_before)

        good = C.list_backups()[0]
        self.assertEqual(good["sites"][0]["name"], "Keep me")
        self.assertEqual(good["site_groups"], ["GroupA"])
        if os.name == "posix":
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
        from nodehop.ui.site_manager_dialog import RestoreBackupDialog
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
        # The empty column before Job ID ("Align Right") belongs to the row: double-click and
        # right-click work there too
        spacer = monitor.table.item(1, monitor.SPACER)
        self.assertIsNotNone(spacer)
        self.assertTrue(spacer.flags() & Qt.ItemFlag.ItemIsSelectable)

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
        sacct["out"] = "12345|RUNNING|02:16:00\n"
        monitor._parse_and_display_jobs(raw_squeue_finished)
        self.assertTrue(wait_until(lambda: "12345" in monitor._unconfirmed and not monitor._checking))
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
        self.assertTrue(wait_until(lambda: "12345" in monitor._unconfirmed and not monitor._checking))
        self.assertEqual(notifs, [])
        monitor._parse_and_display_jobs(raw_squeue_finished)
        self.assertTrue(wait_until(lambda: "12345" in monitor._finished))
        self.assertEqual(monitor._finished["12345"]["state"], "FINISHED")
        self.assertEqual(len(notifs), 1)
        monitor._finished.clear()
        monitor._notified.clear()
        monitor._parse_and_display_jobs(raw_squeue)

        # sacct confirms the end: finished right away, with its real state
        sacct["out"] = "12345|COMPLETED|02:20:00\n"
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
        from nodehop.ui.site_manager_dialog import SiteManagerDialog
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
    @unittest.skipUnless(hasattr(os, "mkfifo"), "sshpass and named pipes are for Linux and macOS")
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

        with patch("nodehop.ui.remote_pane.sys.platform", "linux"), \
             patch("shutil.which", return_value="/usr/bin/gnome-terminal"):
            with patch("subprocess.Popen") as mock_popen:
                pane.open_ssh_terminal_here()
                self.assertTrue(mock_popen.called)
                cmd = mock_popen.call_args[0][0]
                script_path = cmd[2]
                self.assertTrue(os.path.exists(script_path))
                with open(script_path) as f:
                    content = f.read()
                # The password is in neither the script nor a file: a pipe gives it once
                self.assertNotIn("SecretPassword123!", content)
                self.assertNotIn("SSHPASS", content)
                m = re.search(r"sshpass -f (\S+) ssh -t -o StrictHostKeyChecking=accept-new", content)
                self.assertTrue(m, content)
                pipe = m.group(1)
                self.assertTrue(stat.S_ISFIFO(os.stat(pipe).st_mode))
                self.assertEqual(os.stat(os.path.dirname(pipe)).st_mode & 0o777, 0o700)
                with open(pipe) as f:
                    self.assertEqual(f.read(), "SecretPassword123!\n")
                self.assertTrue(wait_until(lambda: not os.path.exists(os.path.dirname(pipe))))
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
        from nodehop.ui.site_manager_dialog import SiteManagerDialog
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
        from nodehop.ui.site_manager_dialog import SiteManagerDialog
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


class TestBugFixRegressions(unittest.TestCase):
    def test_host_key_tofu_pins_verifies_and_rejects_mismatch(self):
        import paramiko
        from nodehop import sftp_engine

        key1 = paramiko.RSAKey.generate(1024)
        key2 = paramiko.RSAKey.generate(1024)
        with tempfile.TemporaryDirectory() as td:
            old_dir = os.environ.get("NODEHOP_CONFIG_DIR")
            os.environ["NODEHOP_CONFIG_DIR"] = td
            try:
                host = "unit-test-host.invalid"
                port = 22229
                # Isolate from user's ~/.ssh/known_hosts while exercising _app_known_hosts_path
                fake_home = os.path.join(td, "fakehome")
                os.makedirs(fake_home, exist_ok=True)
                with patch("nodehop.sftp_engine.Path.home", return_value=sftp_engine.Path(fake_home)), \
                        patch("nodehop.sftp_engine._host_key_prompt_handler", None):
                    sftp_engine._verify_or_trust_host_key(host, port, key1)
                    kh = sftp_engine._app_known_hosts_path()
                    self.assertTrue(kh.is_file())
                    if os.name == "posix":
                        self.assertEqual(os.stat(kh).st_mode & 0o777, 0o600)
                    # Same key passes
                    sftp_engine._verify_or_trust_host_key(host, port, key1)
                    # Different key raises BadHostKeyException
                    with self.assertRaises(paramiko.BadHostKeyException):
                        sftp_engine._verify_or_trust_host_key(host, port, key2)
                    # Policy enforces the same rule
                    client = paramiko.SSHClient()
                    policy = sftp_engine._TrustOnFirstUsePolicy(host, port)
                    with self.assertRaises(paramiko.BadHostKeyException):
                        policy.missing_host_key(client, host, key2)
                    client.close()
            finally:
                if old_dir is None:
                    os.environ.pop("NODEHOP_CONFIG_DIR", None)
                else:
                    os.environ["NODEHOP_CONFIG_DIR"] = old_dir

    def test_terminal_cwd_detection_guards_empty_user_host_and_home(self):
        conn = SftpConnection()
        conn.is_connected = True
        conn.ssh_client = MagicMock()
        conn.current_site_info = {"username": "", "host": ""}
        conn.get_home_dir = MagicMock(return_value="")
        conn.exec_command = MagicMock(return_value=(0, "", ""))

        def fake_xprop(args, **_kwargs):
            if "_NET_CLIENT_LIST" in args:
                return "_NET_CLIENT_LIST(WINDOW): window id # 0x123"
            if "WM_CLASS" in args:
                return 'WM_CLASS(STRING) = "gnome-terminal", "gnome-terminal"'
            if "_NET_WM_NAME" in args:
                return '_NET_WM_NAME(UTF8_STRING) = "alice@cluster:~/sub"'
            return ""

        with patch("nodehop.sftp_engine.sys.platform", "linux"), \
             patch("nodehop.sftp_engine.subprocess.check_output", side_effect=fake_xprop):
            cwds = conn.get_active_terminal_cwds()
        self.assertEqual(cwds, [])

        # Empty home fallback uses "/" rather than TypeError
        conn.current_site_info = {"username": "alice", "host": "cluster"}
        with patch("nodehop.sftp_engine.sys.platform", "linux"), \
             patch("nodehop.sftp_engine.subprocess.check_output", side_effect=fake_xprop):
            cwds2 = conn.get_active_terminal_cwds()
        self.assertEqual(cwds2, ["/sub"])

    def test_direct_routes_weakref_non_collision_and_cancel(self):
        from nodehop.direct_copy import DirectRoutes, copy_direct

        routes = DirectRoutes()

        class DummyTransport:
            pass

        t1 = DummyTransport()
        tid1 = routes._tid(t1)
        del t1
        t2 = DummyTransport()
        tid2 = routes._tid(t2)
        self.assertNotEqual(tid1, tid2)

        closed_conn = MagicMock()
        closed_conn.get_transport.return_value = None
        mode, reason = routes.route(closed_conn, closed_conn, lambda *_a: None)
        self.assertIsNone(mode)
        self.assertEqual(reason, "connection closed")

        import paramiko
        src_conn = MagicMock()
        dst_conn = MagicMock()
        src_conn.current_site_info = {"host": "src.example", "username": "u", "port": 22}
        dst_conn.current_site_info = {"host": "dst.example", "username": "u", "port": 22}
        dst_trans = MagicMock()
        dst_trans.get_remote_server_key.return_value = paramiko.RSAKey.generate(1024)
        dst_conn.get_transport.return_value = dst_trans
        chan = MagicMock()
        chan.exit_status_ready.return_value = False
        chan.recv_ready.return_value = False
        chan.recv_stderr_ready.return_value = False
        src_trans = MagicMock()
        src_trans.is_active.return_value = True
        src_conn.open_session.return_value = chan
        src_conn.get_transport.return_value = src_trans

        def cancelled():
            raise InterruptedError("cancelled")

        with patch("nodehop.direct_copy.paramiko.agent.AgentRequestHandler"):
            with self.assertRaises(InterruptedError):
                copy_direct(
                    "push", src_conn, dst_conn, "/src/file", "/dst/file.part", 0,
                    lambda: 0, lambda _n: None, check_cancelled=cancelled,
                )
        chan.close.assert_called()

    def test_transfer_remote_mkdir_raises_and_trailing_slash_basename(self):
        import threading

        t = TransferTask("upload", "/tmp/myfolder/", "/remote/")
        self.assertEqual(t.filename, "myfolder")

        conn = MagicMock()
        sftp = MagicMock()
        sftp.mkdir.side_effect = PermissionError("denied")
        sftp.stat.side_effect = FileNotFoundError("missing")
        conn.sftp = sftp
        conn.acquire_sftp.return_value = sftp
        conn._lock = threading.RLock()

        worker = TransferWorker(conn)
        worker.add_task = MagicMock()
        worker.stats_updated = MagicMock()
        with self.assertRaises(IOError):
            worker._remote_mkdir("/no/perm/dir", conn=conn)

        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "sub")
            os.makedirs(src_dir)
            with open(os.path.join(src_dir, "a.txt"), "w") as f:
                f.write("hi")
            worker.conn = conn
            enqueued = []
            worker._enqueue = lambda *a, **kw: enqueued.append((a, kw))
            worker._remote_mkdir = MagicMock()
            worker._expand_directory_safe("upload", src_dir + os.sep, "/remote")
            self.assertEqual(len(enqueued), 1)
            self.assertEqual(enqueued[0][0][2], "/remote/sub")

    def test_config_filezilla_crypt_bad_port_and_default_sites_isolation(self):
        from nodehop import config as cfg_mod

        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<FileZilla3><Servers>\n'
            '  <Server><Host>h.example</Host><Port>notaport</Port><Protocol>1</Protocol>'
            '<Name>A</Name><User>u</User><Pass encoding="crypt">ciphertxt</Pass></Server>\n'
            '  <Server><Host>h.example</Host><Port>2222</Port><Protocol>1</Protocol>'
            '<Name>B</Name><User>u</User><Pass encoding="base64">dG9w</Pass></Server>\n'
            '</Servers></FileZilla3>\n'
        )
        with tempfile.TemporaryDirectory() as td:
            fz_path = os.path.join(td, "sitemanager.xml")
            with open(fz_path, "w", encoding="utf-8") as f:
                f.write(xml)
            with patch.object(cfg_mod.Path, "home", return_value=cfg_mod.Path(td)), \
                 patch.dict(os.environ, {"APPDATA": td}), \
                 patch("sys.platform", "linux"):
                os.makedirs(os.path.join(td, ".config", "filezilla"), exist_ok=True)
                shutil.copyfile(fz_path, os.path.join(td, ".config", "filezilla", "sitemanager.xml"))
                parsed = cfg_mod.parse_filezilla_sites()
            self.assertEqual(len(parsed), 2)
            self.assertEqual(parsed[0]["port"], 22)
            self.assertEqual(parsed[0]["password"], "")
            self.assertEqual(parsed[1]["port"], 2222)
            self.assertEqual(parsed[1]["password"], "top")
            self.assertNotEqual(parsed[0]["id"], parsed[1]["id"])
            self.assertEqual([p["name"] for p in parsed], ["A", "B"])

        # Labels of older builds lose the program name; other sites are left alone
        old = {"name": "Lab (FileZilla)", "notes": "Imported via FileZilla sitemanager.xml (Lab)"}
        cfg_mod._neutral_import_labels(old)
        self.assertEqual(old, {"name": "Lab", "notes": "Imported from another SFTP client (Lab)"})
        own = {"name": "FileZilla box", "notes": "mine"}
        cfg_mod._neutral_import_labels(own)
        self.assertEqual(own, {"name": "FileZilla box", "notes": "mine"})

        cm = ConfigManager()
        before_default_name = cfg_mod.DEFAULT_SITES[0]["name"]
        cm.sites[0]["name"] = "MUTATED_IN_INSTANCE"
        self.assertEqual(cfg_mod.DEFAULT_SITES[0]["name"], before_default_name)

        cm.add_bookmark("local", "/tmp/work" + os.sep)
        self.assertEqual(cm.get_bookmarks("local")[-1]["name"], "work")

    def test_path_bar_focus_out_reverts_and_windows_segments(self):
        import ntpath
        from PyQt6.QtGui import QFocusEvent
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QLineEdit
        from nodehop.ui.path_bar import PathBar

        edit = QLineEdit()
        bar = PathBar(edit, posix=True, home_fn=lambda: "/home/alice", accepts_drop=lambda _m: False)
        edit.setText("/home/alice/work")
        bar.resize(400, 32)
        bar.show()
        app.processEvents()

        bar.start_edit()
        edit.setText("/uncommitted/junk")
        QApplication.sendEvent(edit, QFocusEvent(QEvent.Type.FocusOut))
        app.processEvents()
        self.assertEqual(edit.text(), "/home/alice/work")
        self.assertEqual(bar._shown_path, "/home/alice/work")
        bar.close()

        win_edit = QLineEdit()
        win_bar = PathBar(win_edit, posix=False, home_fn=lambda: r"C:\Users\alice", accepts_drop=lambda _m: False)
        with patch("nodehop.ui.path_bar.os.path", ntpath), patch("nodehop.ui.path_bar.os.sep", "\\"):
            segs_home = win_bar._segments(r"C:\Users\alice\Docs")
            self.assertEqual(
                segs_home,
                [("Home", r"C:\Users\alice", "home"), ("Docs", r"C:\Users\alice\Docs", None)],
            )
            segs_other = win_bar._segments(r"D:\Data\sub")
            self.assertEqual(
                segs_other,
                [("D:", "D:\\", "laptop"), ("Data", r"D:\Data", None), ("sub", r"D:\Data\sub", None)],
            )
            self.assertTrue(win_bar._is_ancestor_or_same("c:\\users\\alice", r"C:\Users\alice\Docs"))
        win_bar.close()

    def test_file_editor_decode_bytes_bom_and_lossy(self):
        from nodehop.ui.file_editor_dialog import decode_bytes

        text, enc, lossy = decode_bytes(b"\xef\xbb\xbfhello")
        self.assertEqual((text, enc, lossy), ("hello", "utf-8-sig", False))

        # 0x81, 0x8d are undefined in cp1254 and invalid UTF-8
        text2, enc2, lossy2 = decode_bytes(b"\x81\x8d\xff")
        self.assertTrue(lossy2)
        self.assertEqual(enc2, "utf-8")
        self.assertIn("\ufffd", text2)

    def test_syntax_highlighter_strings_comments_and_sbatch(self):
        from PyQt6.QtGui import QTextDocument

        doc_py = QTextDocument()
        doc_py.setPlainText("x = '# keep' # drop 'quote'")
        hl_py = CodeHighlighter(doc_py, ".py", is_dark=True)
        app.processEvents()
        block_py = doc_py.firstBlock()
        formats_py = block_py.layout().formats()
        hash_in_str_pos = block_py.text().index("# keep")
        quote_in_cmt_pos = block_py.text().index("'quote'")
        for r in formats_py:
            if r.start <= hash_in_str_pos < r.start + r.length:
                self.assertEqual(r.format.foreground().color(), hl_py.fmt_string.foreground().color())
            if r.start <= quote_in_cmt_pos < r.start + r.length:
                self.assertEqual(r.format.foreground().color(), hl_py.fmt_comment.foreground().color())

        doc_sh = QTextDocument()
        doc_sh.setPlainText('#SBATCH --job-name="myjob"')
        hl_sh = CodeHighlighter(doc_sh, ".sh", is_dark=True)
        app.processEvents()
        block_sh = doc_sh.firstBlock()
        dir_fmts = [r for r in block_sh.layout().formats()
                    if r.start == 0 and r.format.foreground().color() == hl_sh.fmt_directive.foreground().color()]
        self.assertTrue(dir_fmts)

        doc_f = QTextDocument()
        doc_f.setPlainText("c old style fortran comment")
        hl_f = CodeHighlighter(doc_f, ".f", is_dark=True)
        app.processEvents()
        block_f = doc_f.firstBlock()
        cmt_fmts = [r for r in block_f.layout().formats()
                    if r.start == 0 and r.format.foreground().color() == hl_f.fmt_comment.foreground().color()]
        self.assertTrue(cmt_fmts)

    def test_data_table_numeric_sort_and_tsv_copy(self):
        from nodehop.ui.quick_look_dialog import _SortableTableItem

        items = []
        for raw, num in [("10", 10.0), ("2", 2.0), ("-5.5", -5.5), ("abc", None)]:
            it = _SortableTableItem(raw)
            if num is not None:
                it.setData(Qt.ItemDataRole.UserRole, num)
            items.append(it)
        ordered = [it.text() for it in sorted(items)]
        self.assertEqual(ordered, ["-5.5", "2", "10", "abc"])

        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as tf:
            tf.write("k,v\na,1\nb,2\n")
            csv_path = tf.name
        try:
            dlg = DataTableDialog(csv_path, is_remote=False)
            self.assertTrue(wait_until(lambda: dlg.table.rowCount() == 2))
            dlg.table.selectAll()
            dlg._copy_selected()
            clip = QApplication.clipboard().text()
            self.assertEqual(clip, "a\t1\nb\t2")
            dlg.close()
        finally:
            os.unlink(csv_path)

    def test_site_manager_empty_clear_key_passphrase_and_group_delete(self):
        from PyQt6.QtWidgets import QMessageBox
        from nodehop.ui.site_manager_dialog import SiteManagerDialog

        with tempfile.TemporaryDirectory() as td:
            old_dir = os.environ.get("NODEHOP_CONFIG_DIR")
            os.environ["NODEHOP_CONFIG_DIR"] = td
            try:
                cfg = ConfigManager()
                cfg.sites = [
                    {
                        "id": "s_grp", "name": "ClusterNode", "host": "h1", "port": 22,
                        "user": "u", "auth_type": "password", "password": "pw",
                        "key_path": "/id_ed25519", "folder": " Compute ",
                        "local_dir": "", "remote_dir": "",
                    },
                    {
                        "id": "s_keep", "name": "OutsideNode", "host": "h2", "port": 22,
                        "user": "u", "auth_type": "password", "password": "pw",
                        "key_path": "", "folder": "",
                        "local_dir": "", "remote_dir": "",
                    },
                ]
                cfg.settings["site_groups"] = ["Compute"]
                cfg.save_sites(cfg.sites)

                dlg = SiteManagerDialog(cfg)
                app.processEvents()
                dlg.edit_key.setText("/tmp/my_key")
                dlg.combo_auth.setCurrentIndex(1)  # SSH Key
                app.processEvents()
                self.assertTrue(dlg.edit_pass.isEnabled())
                self.assertEqual(dlg.lbl_pass.text(), "Key Passphrase:")
                self.assertEqual(dlg.edit_key.text(), "/tmp/my_key")

                # Select group and delete it -> removes group + sites within it atomically
                grp_item = None
                for i in range(dlg.site_tree.topLevelItemCount()):
                    it = dlg.site_tree.topLevelItem(i)
                    if it.data(0, Qt.ItemDataRole.UserRole) == "Compute":
                        grp_item = it
                        break
                self.assertIsNotNone(grp_item)
                dlg.site_tree.setCurrentItem(grp_item)
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    dlg._delete_current()
                self.assertNotIn("Compute", cfg.settings.get("site_groups", []))
                self.assertEqual([s["id"] for s in cfg.sites], ["s_keep"])
                dlg.close()

                # Empty sites clears form cleanly
                cfg2 = ConfigManager()
                cfg2.sites = []
                cfg2.settings["site_groups"] = []
                dlg2 = SiteManagerDialog(cfg2)
                dlg2._clear_form_fields()
                self.assertEqual(dlg2.edit_name.text(), "")
                self.assertFalse(dlg2.btn_save.isEnabled())
                dlg2.close()
            finally:
                if old_dir is None:
                    os.environ.pop("NODEHOP_CONFIG_DIR", None)
                else:
                    os.environ["NODEHOP_CONFIG_DIR"] = old_dir

    def test_slurm_monitor_conn_gen_and_quoted_job_id(self):
        from nodehop.ui.slurm_monitor import SlurmJobMonitorWidget

        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {"host": "hpc", "port": 22, "user": "u"}
        conn.exec_command.return_value = (0, "JobState=COMPLETED", "")
        mon = SlurmJobMonitorWidget(conn)

        captured_callbacks = []

        def fake_run_async(fn, on_result=None, on_error=None, owner=None):
            captured_callbacks.append((fn, on_result, on_error))

        with patch("nodehop.ui.slurm_monitor.run_async", side_effect=fake_run_async):
            mon.refresh_jobs()
            self.assertTrue(mon._is_refreshing)
            mon.set_connected_state(False)
            self.assertFalse(mon._is_refreshing)
            # Simulate late result arriving after disconnect
            _, on_result, _ = captured_callbacks[0]
            on_result((0, "JOBID|STATE\n999|RUNNING\n", ""))
            self.assertEqual(mon._active, [])

        # Check job_id quoting in _show_selected_details
        row_item = MagicMock()
        row_item.text.return_value = "12345;rm -rf /"
        mon.table.currentRow = MagicMock(return_value=0)
        mon.table.item = MagicMock(return_value=row_item)
        with patch("nodehop.ui.slurm_monitor.run_async", side_effect=fake_run_async):
            mon._show_selected_details()
            work_fn, _, _ = captured_callbacks[-1]
            work_fn()
            sent_cmd = conn.exec_command.call_args[0][0]
            self.assertIn("'12345;rm -rf /'", sent_cmd)
        mon.close()

    def test_slurm_job_end_not_lost_when_sacct_check_is_cut_off(self):
        """A job leaves squeue, but the connection drops before sacct confirms its end.
        It must still be reported on the next connection, even though by then the saved
        'last seen' time is later than the job's end (so sacct -S no longer lists it)."""
        import json as _json
        from pathlib import Path
        from nodehop.ui import slurm_monitor as sm

        cfg = tempfile.mkdtemp(prefix="slurm_cfg_")
        squeue = {"out": "777|calc|short|u|RUNNING|1:00|1|n01|/w\n"}
        held = []  # sacct -j lookups that never got an answer

        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {"host": "hpc-lost", "port": 22, "username": "u"}

        def exec_command(cmd, timeout=30):
            if cmd.startswith("squeue"):
                return 0, squeue["out"], ""
            return 0, "", ""  # away report: sacct lists nothing (job ended before 'since')
        conn.exec_command.side_effect = exec_command

        def fake_run_async(fn, on_result=None, on_error=None, owner=None):
            if getattr(fn, "__qualname__", "").startswith("SlurmJobMonitorWidget._job_left_queue"):
                held.append(on_result)  # cut off: the answer never arrives
                return
            on_result(fn())

        with patch.object(sm, "ACTIVE_JOBS_FILE", Path(cfg) / "active.json"), \
                patch.object(sm, "FINISHED_JOBS_FILE", Path(cfg) / "finished.json"), \
                patch.object(sm, "run_async", side_effect=fake_run_async):
            mon = sm.SlurmJobMonitorWidget(conn)
            reports = []
            mon.away_report_requested.connect(lambda t, m, lvl: reports.append(m))
            mon.set_connected_state(True)      # first listing: job 777 running
            squeue["out"] = ""
            mon.refresh_jobs()                 # 777 gone, sacct lookup pending
            self.assertEqual(len(held), 1)
            saved = _json.loads((Path(cfg) / "active.json").read_text())["u@hpc-lost:22"]
            self.assertIn("777", saved["jobs"], "job awaiting confirmation dropped from saved state")

            mon.set_connected_state(False)     # connection lost before sacct answered
            mon.set_connected_state(True)      # next connection: away report
            self.assertTrue(any("777" in m for m in reports), reports)
            mon.close()
        shutil.rmtree(cfg, ignore_errors=True)

    def _slurm_env(self):
        """(monitor factory, squeue/sacct answers, finished-job ids on disk); run_async is queued."""
        import json as _json
        from pathlib import Path
        from nodehop.ui import slurm_monitor as sm

        cfg = Path(tempfile.mkdtemp(prefix="slurm_cfg_"))
        self.addCleanup(shutil.rmtree, cfg, ignore_errors=True)
        answers = {"squeue": "", "sacct": "COMPLETED|2:00\n", "away": "", "hold": False}
        pending, busy = [], []

        def fake_run_async(fn, on_result=None, on_error=None, owner=None):
            if answers["hold"] and "_job_left_queue" in fn.__qualname__:
                return  # the answer never arrives
            pending.append((fn, on_result))
            if busy:
                return
            busy.append(1)
            while pending:
                f, cb = pending.pop(0)
                cb(f())
            busy.clear()

        def exec_command(cmd, timeout=30):
            kind = "squeue" if cmd.startswith("squeue") else "sacct" if cmd.startswith("sacct") else "away"
            if kind == "sacct":  # one "<id>|<state>|<elapsed>" line per job asked about
                ids = cmd.split()[2].strip("'").split(",")
                return 0, "".join(f"{i}|{answers['sacct']}" for i in ids), ""
            return 0, answers[kind], ""

        for name, value in (("ACTIVE_JOBS_FILE", cfg / "a.json"), ("FINISHED_JOBS_FILE", cfg / "f.json"),
                            ("run_async", fake_run_async)):
            p = patch.object(sm, name, value)
            p.start()
            self.addCleanup(p.stop)

        def monitor():
            conn = MagicMock()
            conn.is_connected = True
            conn.current_site_info = {"host": "h", "port": 22, "username": "u"}
            conn.exec_command.side_effect = exec_command
            mon = sm.SlurmJobMonitorWidget(conn)
            mon._send_system_notification = lambda *_a: None
            self.addCleanup(mon.close)
            return mon

        def on_disk():
            return [j["id"] for j in _json.loads((cfg / "f.json").read_text()).get("u@h:22", [])]

        return monitor, answers, on_disk

    @staticmethod
    def _squeue(*ids):
        return "".join(f"{i}|calc|short|u|RUNNING|1:00|1|n01|/w\n" for i in ids)

    def test_slurm_job_end_seen_after_auto_reconnect_cut_off_a_check(self):
        """squeue leaves a running job out once, and an automatic reconnect (no disconnected
        state in between) cuts off the check: its real end later must still be noticed."""
        monitor, answers, _ = self._slurm_env()
        mon = monitor()
        answers["squeue"] = self._squeue("1")
        mon.set_connected_state(True)
        answers.update(squeue="", hold=True)
        mon.refresh_jobs()
        answers.update(squeue=self._squeue("1"), hold=False)
        mon.set_connected_state(True)
        answers["squeue"] = ""
        mon.refresh_jobs()
        self.assertEqual(list(mon._finished), ["1"])
        self.assertEqual(mon._unconfirmed, {})

    def test_slurm_clear_finished_keeps_job_that_ended_behind_the_question(self):
        from nodehop.ui import slurm_monitor as sm
        monitor, answers, on_disk = self._slurm_env()
        mon = monitor()
        answers["squeue"] = self._squeue("1", "2")
        mon.set_connected_state(True)
        answers["squeue"] = self._squeue("2")
        mon.refresh_jobs()
        with patch.object(sm.QMessageBox, "question", return_value=sm.QMessageBox.StandardButton.No):
            mon.btn_clear_finished.click()
        self.assertEqual(list(mon._finished), ["1"])

        def question(*_a):
            answers["squeue"] = ""
            mon.refresh_jobs()  # job 2 ends while the question is open
            return sm.QMessageBox.StandardButton.Yes

        with patch.object(sm.QMessageBox, "question", side_effect=question):
            mon.btn_clear_finished.click()
        self.assertEqual(list(mon._finished), ["2"])
        self.assertEqual(on_disk(), ["2"])
        with patch.object(sm.QMessageBox, "question", return_value=sm.QMessageBox.StandardButton.Yes):
            mon.btn_clear_finished.click()
        self.assertEqual((mon.table.rowCount(), on_disk()), (0, []))
        self.assertFalse(mon.btn_clear_finished.isEnabled())

    def test_slurm_columns_left_spread_or_right(self):
        from nodehop.ui import slurm_monitor as sm
        conn = MagicMock(is_connected=True, current_site_info={"host": "hpc", "port": 22, "username": "u"})
        a, b = SlurmJobMonitorWidget(conn), SlurmJobMonitorWidget(conn)
        a.resize(1800, 300)
        a.show()
        a._parse_and_display_jobs("1|short|gpu|u|RUNNING|1:00|1|n1|/w")
        app.processEvents()
        # wide enough for the full texts next to the status ("1 active job(s)") in this font
        full = max(1800, header_level_widths(a)[0])
        a.resize(full, 300)
        app.processEvents()
        hdr = a.table.horizontalHeader()
        right_edge = lambda: hdr.sectionViewportPosition(7) + hdr.sectionSize(7)
        sizes = lambda: [hdr.sectionSize(c) for c in range(7)]
        right_align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        try:
            sm.set_column_mode("packed")
            packed = sizes()
            self.assertEqual(hdr.sectionViewportPosition(0), 0)  # Job ID at the left edge
            self.assertTrue(hdr.isSectionHidden(a.SPACER))
            self.assertLessEqual(hdr.sectionSize(1), a.NAME_MAX_WIDTH)
            self.assertEqual(a.btn_layout.text(), "⇤ Left")
            for c in range(8):  # texts against the right edge of every column, in every layout
                self.assertEqual(a.table.item(0, c).textAlignment(), right_align)
            self.assertEqual(hdr.defaultAlignment(), right_align)

            a.btn_layout.click()  # one button steps left -> spread -> right; every list follows
            self.assertEqual(a.btn_layout.text(), "↔ Spread")
            self.assertTrue(b.btn_layout.text().startswith("↔"))  # (narrow: icon only)
            self.assertEqual(sm.ConfigManager.shared().settings["slurm_columns"], "spread")
            gaps = [s - p for s, p in zip(sizes(), packed)]
            self.assertTrue(all(g > 0 for g in gaps) and max(gaps) - min(gaps) <= 1)  # equal gaps
            self.assertEqual(hdr.sectionViewportPosition(0), 0)  # flush at both edges
            self.assertEqual(right_edge(), a.table.viewport().width())
            self.assertEqual(a.table.item(0, 7).textAlignment(), right_align)

            a.btn_layout.click()
            self.assertEqual(a.btn_layout.text(), "⇥ Right")
            self.assertEqual(sizes(), packed)  # the same columns, spaced the same, at the right edge
            self.assertEqual(right_edge(), a.table.viewport().width())
            self.assertGreater(hdr.sectionViewportPosition(0), 0)
            self.assertEqual(a.table.item(0, 7).textAlignment(), right_align)
            self.assertEqual(a.table.item(0, 0).text(), "1")  # the empty column changes no index
            a.resize(full + 400, 300)  # (wider, not narrower: the full texts must still fit)
            app.processEvents()
            app.processEvents()
            self.assertEqual(right_edge(), a.table.viewport().width())  # follows the width

            hdr.resizeSection(2, 300)  # dragged by hand: kept on the next refresh
            a._parse_and_display_jobs("1|short|gpu|u|RUNNING|1:01|1|n1|/w")
            self.assertEqual(hdr.sectionSize(2), 300)
            a._choose_column_mode("right")  # header menu: the same layout again undoes it
            self.assertEqual(sm.column_mode(), "right")
            self.assertEqual(sizes(), packed)

            a.btn_layout.click()  # and round again to the left
            self.assertEqual(a.btn_layout.text(), "⇤ Left")
            self.assertEqual(sizes(), packed)
            self.assertEqual(hdr.sectionViewportPosition(0), 0)
        finally:
            sm.set_column_mode("packed")
            a.close()

    def test_slurm_column_titles_sort_the_jobs(self):
        conn = MagicMock(is_connected=True, current_site_info={"host": "hpc", "port": 22, "username": "u"})
        mon = SlurmJobMonitorWidget(conn)
        mon._finished["5"] = {"id": "5", "name": "old", "partition": "cpu", "user": "u",
                              "state": "COMPLETED", "time": "9:00:00", "nodes": "1", "finished_at": 1}
        mon._parse_and_display_jobs("\n".join([
            "10|beta|gpu|u|RUNNING|1-02:00:00|4|n1|/w",
            "9|Alpha|cpu|u|PENDING|0:00|12|(Priority)|/w",
            "100|gamma|gpu|u|RUNNING|59:59|2|n2|/w",
        ]))
        hdr = mon.table.horizontalHeader()
        ids = lambda: [mon.table.item(r, 0).text() for r in range(mon.table.rowCount())]
        self.assertEqual(ids(), ["10", "9", "100", "5"])  # squeue's order, finished below
        self.assertFalse(hdr.isSortIndicatorShown())

        mon._on_header_clicked(0)  # Job ID by value, not as text
        self.assertEqual(ids(), ["9", "10", "100", "5"])
        self.assertTrue(hdr.isSortIndicatorShown())
        self.assertEqual(hdr.sortIndicatorSection(), 0)
        self.assertEqual(hdr.sortIndicatorOrder(), Qt.SortOrder.AscendingOrder)
        mon._on_header_clicked(0)
        self.assertEqual(ids(), ["100", "10", "9", "5"])  # active jobs stay above finished ones
        self.assertEqual(hdr.sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        mon._on_header_clicked(0)  # third click: squeue's order again
        self.assertEqual(ids(), ["10", "9", "100", "5"])
        self.assertFalse(hdr.isSortIndicatorShown())

        mon._on_header_clicked(5)  # elapsed time, D-HH:MM:SS read as a duration
        self.assertEqual(ids(), ["9", "100", "10", "5"])
        mon._on_header_clicked(6)  # nodes as numbers
        self.assertEqual(ids(), ["100", "10", "9", "5"])
        mon._on_header_clicked(1)  # names ignore case
        self.assertEqual(ids(), ["9", "10", "100", "5"])
        mon.table.selectRow(1)
        mon._parse_and_display_jobs("10|beta|gpu|u|RUNNING|1-02:00:01|4|n1|/w\n"
                                    "100|gamma|gpu|u|RUNNING|1:00:00|2|n2|/w\n"
                                    "9|Alpha|cpu|u|RUNNING|0:01|12|n3|/w")
        self.assertEqual(ids(), ["9", "10", "100", "5"])  # the sort holds over refreshes
        self.assertEqual(mon.table.currentRow(), 1)  # and so does the selected job

    def test_slurm_narrow_list_keeps_every_title_whole(self):
        conn = MagicMock(is_connected=True, current_site_info={"host": "hpc", "port": 22, "username": "u"})
        mon = SlurmJobMonitorWidget(conn)
        mon.resize(800, 300)
        mon.show()
        try:
            mon._parse_and_display_jobs("\n".join(
                f"58241{i}|fp13_0{i}_a_rather_long_job_name|defq|u|RUNNING|1-14:55:52|1|a0{i}|/w"
                for i in range(12)))
            mon._on_header_clicked(7)  # the arrow needs room in the last title too
            app.processEvents()
            mon.resize(max(800, slurm_fit_width(mon)), 300)  # (wider fonts need more room)
            app.processEvents()
            app.processEvents()
            hdr = mon.table.horizontalHeader()
            self.assertGreaterEqual(hdr.sectionSize(7), hdr.sectionSizeHint(7))
            self.assertEqual(hdr.sectionViewportPosition(7) + hdr.sectionSize(7), mon.table.viewport().width())

            mon.resize(min(560, slurm_fit_width(mon) - 240), 300)  # narrower still: names are cut short, then the list scrolls
            app.processEvents()
            app.processEvents()
            self.assertEqual(hdr.sectionSize(1), mon.NAME_MIN_WIDTH)
            self.assertGreaterEqual(hdr.sectionSize(7), hdr.sectionSizeHint(7))
        finally:
            mon.close()

    def test_slurm_header_buttons_equally_wide(self):
        conn = MagicMock(is_connected=True, current_site_info={"host": "hpc", "port": 22, "username": "u"})
        mon = SlurmJobMonitorWidget(conn)
        btns = [mon.btn_layout, mon.btn_refresh, mon.btn_folder, mon.btn_term,
                mon.btn_desktop_term, mon.btn_details, mon.btn_clear_finished]
        mon.show()
        try:
            for width, level in zip(header_level_widths(mon), (0, 1, 2)):  # full, short, icons only
                mon.resize(width, 300)
                app.processEvents()
                self.assertEqual(mon.header.level, level)
                self.assertEqual(len({b.width() for b in btns}), 1, [b.width() for b in btns])
                for _mode in range(3):  # equally tall, too, in every layout
                    self.assertEqual(len({b.height() for b in btns}), 1, [b.height() for b in btns])
                    mon.btn_layout.click()
                    app.processEvents()
                for text in ("⇤ Left", "↔ Spread", "⇥ Right"):  # the arrows' fallback font
                    mon.btn_layout.setText(text)                 # does not make it taller
                    self.assertEqual(mon.btn_layout.sizeHint().height(), QPushButton("Refresh").sizeHint().height())
                self.assertLessEqual(mon.ctrl_bar.geometry().right(), mon.width())  # nothing cut off
        finally:
            mon.close()

    def test_slurm_cleared_jobs_stay_cleared_with_two_windows(self):
        from nodehop.ui import slurm_monitor as sm
        monitor, answers, on_disk = self._slurm_env()
        a, b = monitor(), monitor()
        answers["squeue"] = self._squeue("1", "2")
        a.set_connected_state(True)
        b.set_connected_state(True)
        answers["squeue"] = self._squeue("2")
        a.refresh_jobs()
        b.refresh_jobs()
        with patch.object(sm.QMessageBox, "question", return_value=sm.QMessageBox.StandardButton.Yes):
            a.btn_clear_finished.click()
        self.assertEqual(on_disk(), [])
        answers["squeue"] = ""
        a.refresh_jobs()
        b.refresh_jobs()
        self.assertEqual(on_disk(), ["2"])

    def test_idle_sftp_pool_never_blocks_commands(self):
        """A burst of small transfers leaves idle SFTP sessions that fill the server's session
        limit (MaxSessions): squeue & co. must still get a channel, not fail until disconnect."""
        import socket
        import threading
        import paramiko
        from nodehop.sftp_engine import SftpConnection

        limit = 4

        class Server(paramiko.ServerInterface):
            transport = None

            def check_auth_password(self, username, password):
                return paramiko.AUTH_SUCCESSFUL

            def check_channel_request(self, kind, chanid):
                if len(self.transport._channels.values()) >= limit:
                    return paramiko.OPEN_FAILED_CONNECT_FAILED  # like OpenSSH over MaxSessions
                return paramiko.OPEN_SUCCEEDED

            def check_channel_exec_request(self, channel, command):
                def reply():
                    channel.sendall(b"JOBID\n")
                    channel.send_exit_status(0)
                    channel.close()
                threading.Timer(0.05, reply).start()
                return True

        a, b = socket.socketpair()
        st = paramiko.Transport(a)
        st.add_server_key(paramiko.RSAKey.generate(2048))
        st.set_subsystem_handler("sftp", paramiko.SFTPServer)
        srv = Server()
        srv.transport = st
        st.start_server(server=srv, event=threading.Event())
        ct = paramiko.Transport(b)
        conn = SftpConnection()
        try:
            ct.connect(username="u", password="p")
            conn.target_transport = ct
            conn.is_connected = True
            conn.sftp = conn.open_sftp_client()
            clients = [conn.acquire_sftp() for _ in range(limit - 1)]
            self.assertTrue(all(clients))
            self.assertIsNone(conn.open_sftp_client())  # the server is full
            # all busy: fails with the server's answer, takes nothing away from the transfers
            with patch.object(SftpConnection, "SESSION_WAIT", 0.3):
                with self.assertRaises(paramiko.ChannelException):
                    conn.exec_command("squeue", timeout=5)
            self.assertTrue(all(not c.get_channel().closed for c in clients))
            # a transfer that ends while a command waits gives its channel to that command
            threading.Timer(0.3, conn.release_sftp, args=(clients[0],)).start()
            self.assertEqual(conn.exec_command("squeue", timeout=5), (0, "JOBID\n", ""))
            # idle pooled sessions make room (the browsing session stays open)
            extra = conn.acquire_sftp()
            for c in clients[1:] + [extra]:
                conn.release_sftp(c)
            self.assertEqual(len(conn._pool), limit - 1)
            self.assertEqual(conn.exec_command("squeue", timeout=5), (0, "JOBID\n", ""))
            self.assertFalse(conn.sftp.get_channel().closed)
            self.assertEqual(conn._session_waiters, 0)
        finally:
            conn.close()
            st.close()

    def test_embedded_terminal_shell_gen_drops_stale_callback(self):
        from nodehop.ui.embedded_terminal import EmbeddedTerminalWidget

        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {"host": "hpc", "user": "u"}
        term = EmbeddedTerminalWidget(conn)

        captured = []
        with patch("nodehop.ui.embedded_terminal.run_async",
                   side_effect=lambda fn, on_result=None, on_error=None, owner=None: captured.append((fn, on_result, on_error))):
            term.start_shell("/work")
            self.assertTrue(term._starting)
            term.close_shell()
            self.assertFalse(term._starting)
            _, on_result, _ = captured[0]
            fake_chan = MagicMock()
            on_result(fake_chan)
            fake_chan.close.assert_called_once()
            self.assertIsNone(term.channel)
        term.close()

    def test_main_window_host_connect_stale_gen_guard(self):
        from nodehop.ui.main_window import MainWindow

        win = MainWindow()
        s = win.session
        s.host_conn = MagicMock()
        s.host_connecting = True
        s.host_gen = 1

        captured = []
        with patch("nodehop.ui.main_window.run_async",
                   side_effect=lambda fn, *args, on_result=None, on_error=None, owner=None: captured.append(on_result)):
            win.connect_host({"id": "h1", "name": "H1", "host": "h1", "port": 22, "user": "u"}, s, auto=True)
            stale_cb = captured[0]
            # Simulate a newer attempt now in progress (host_connecting=True, host_gen bumped)
            s.host_gen += 1
            s.host_connecting = True
            s.host_site = None
            stale_cb((True, "OK"))
            s.host_conn.close_async.assert_not_called()

            # Now simulate cancellation (not connecting, host_site=None)
            s.host_connecting = False
            s.host_site = None
            stale_cb((True, "OK"))
            s.host_conn.close_async.assert_called_once()
        win.close()

    def test_remote_pane_missing_terminal_cleans_temp_and_compress_validates(self):
        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {
            "host": "hpc", "port": 22, "username": "u", "auth_type": "password", "password": "pw",
            "use_jump": True, "jump_host": "jump", "jump_port": 22, "jump_user": "ju",
            "jump_auth_type": "password", "jump_password": "jpw",
        }
        pane = RemotePane(conn)
        pane.current_path = "/home/u"

        pane.get_selected_entries = MagicMock(return_value=[{"name": "f.txt", "path": "/home/u/f.txt", "is_dir": False}])
        with patch.object(QInputDialog, "getText", return_value=("bad/name", True)), \
             patch.object(QMessageBox, "warning") as warn_mock:
            pane._compress_selected_remote("tar.gz")
            warn_mock.assert_called_once()
            conn.exec_command.assert_not_called()

        before = set(os.listdir(tempfile.gettempdir()))
        # Case 1: no terminal emulator -> early return with info dialog, no temp files
        with patch("nodehop.ui.remote_pane.sys.platform", "linux"), \
             patch("nodehop.ui.remote_pane.shutil.which", return_value=None), \
             patch.object(QMessageBox, "information") as info_mock:
            pane.open_ssh_terminal_here("/home/u")
            info_mock.assert_called_once()
        after_none = set(os.listdir(tempfile.gettempdir()))
        self.assertEqual({p for p in (after_none - before) if "nodehop" in p}, set())

        # Case 2: terminal found in which, sshpass present, Popen raises -> temp files cleaned
        with patch("nodehop.ui.remote_pane.sys.platform", "linux"), \
             patch("nodehop.ui.remote_pane.shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if b in ("xterm", "sshpass") else None), \
             patch("nodehop.ui.remote_pane.subprocess.Popen", side_effect=OSError("spawn failed")), \
             patch.object(QMessageBox, "information") as info_mock:
            pane.open_ssh_terminal_here("/home/u")
            info_mock.assert_called_once()
        after_fail = set(os.listdir(tempfile.gettempdir()))
        self.assertEqual({p for p in (after_fail - before) if "nodehop" in p}, set())

        # Live Log and Quick Look dialogs open cleanly without NameError (Qt import)
        conn.get_transport.return_value = None
        conn.acquire_sftp.return_value.open.return_value.__enter__.return_value.read.return_value = b""
        pane.open_live_log("/var/log/slurm.out")
        pane.open_quick_look({"name": "plot.png", "path": "/home/u/plot.png", "is_dir": False})
        pane.open_quick_look({"name": "data.csv", "path": "/home/u/data.csv", "is_dir": False})
        for dlg in pane.window().findChildren(ImagePreviewDialog) + pane.window().findChildren(DataTableDialog) + pane.window().findChildren(LiveLogDialog):
            self.assertTrue(dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))
            # dialog-type windows cannot be minimized / maximized under GNOME
            self.assertEqual(dlg.windowType(), Qt.WindowType.Window)
            dlg.close()

        # The HPC console outlives a reconnect: it must not run commands on another server
        from nodehop.ui.slurm_dialog import HpcToolsDialog
        from nodehop.ui.slurm_monitor import JobDetailsDialog
        hpc = HpcToolsDialog(conn)
        self.assertEqual(hpc.windowTitle(), "HPC & SLURM console - u@hpc")
        with patch("nodehop.ui.slurm_dialog.run_async") as run_mock, \
             patch.object(QMessageBox, "warning") as warn_mock:
            hpc.run_command("squeue")
            run_mock.assert_called_once()
            hpc._set_running(False)
            conn.current_site_info = dict(conn.current_site_info, host="other")
            hpc.run_command("scancel 1")
            run_mock.assert_called_once()
            warn_mock.assert_called_once()
        details = JobDetailsDialog("1", "JobId=1")
        for dlg in (hpc, details):
            self.assertEqual(dlg.windowType(), Qt.WindowType.Window)
            dlg.close()

        with tempfile.TemporaryDirectory() as td:
            lp = LocalPane()
            img_p = os.path.join(td, "a.png")
            csv_p = os.path.join(td, "b.csv")
            with open(img_p, "wb") as f:
                f.write(b"")
            with open(csv_p, "w") as f:
                f.write("a,b\n1,2\n")
            lp.open_quick_look({"name": "a.png", "path": img_p, "is_dir": False})
            lp.open_quick_look({"name": "b.csv", "path": csv_p, "is_dir": False})
            for dlg in lp.window().findChildren(ImagePreviewDialog) + lp.window().findChildren(DataTableDialog):
                self.assertTrue(dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))
                dlg.close()
            app.processEvents()
            lp.close()
        from nodehop.ui.async_utils import wait_for_all
        from nodehop.ui.live_log_dialog import _live_workers
        wait_for_all(1500)
        for w in list(_live_workers):
            w.wait(500)
        app.processEvents()
        pane.close()

    def test_stub_sftp_open_does_not_truncate_without_o_trunc(self):
        import test_server

        with tempfile.TemporaryDirectory() as td:
            sample = os.path.join(td, "resume.bin")
            with open(sample, "wb") as f:
                f.write(b"HELLO_WORLD")
            iface = test_server.StubSFTPInterface(server=MagicMock())
            with patch.object(test_server, "ROOT_DIR", td):
                handle = iface.open("/resume.bin", os.O_RDWR | os.O_CREAT, None)
                try:
                    self.assertNotIsInstance(handle, int)
                    self.assertEqual(handle.readfile.read(5), b"HELLO")
                finally:
                    handle.close()

    def test_toast_action_dismisses_first_and_icon_cache_key(self):
        from PyQt6.QtWidgets import QPushButton, QWidget
        from nodehop.ui.toast import Toast
        from nodehop.ui import icons, theme

        order = []
        host_w = QWidget()
        mgr = MagicMock()
        mgr.host = host_w
        mgr._remove = MagicMock(side_effect=lambda _t: order.append("dismiss"))
        toast = Toast(mgr, "Title", "hello", "info", "Go", lambda: order.append("action"), 0)
        btn = toast.findChild(QPushButton, "toastAction")
        self.assertIsNotNone(btn)
        btn.click()
        self.assertEqual(order, ["dismiss", "action"])
        toast.close()
        host_w.close()

        icons._cache.clear()
        orig = theme.current()["name"]
        try:
            theme.manager.apply("dark")
            ic_dark = icons.icon("folder", color="#123456", size=18)
            theme.manager.apply("light")
            ic_light = icons.icon("folder", color="#123456", size=18)
            self.assertIsNot(ic_dark, ic_light)
        finally:
            theme.manager.apply(orig)

    def test_filtered_table_select_all_excludes_hidden_rows(self):
        with tempfile.TemporaryDirectory() as td:
            for fn in ("keep_important.txt", "temp_1.tmp", "temp_2.tmp"):
                open(os.path.join(td, fn), "w").close()
            pane = LocalPane(initial_path=td)
            pane._apply_filter(".tmp")
            pane.table.selectAll()
            selected = [e["name"] for e in pane.table.selected_entries()]
            self.assertEqual(sorted(selected), ["temp_1.tmp", "temp_2.tmp"])
            self.assertNotIn("keep_important.txt", selected)
            pane.close()

    def test_transfer_worker_acquire_sftp_no_livelock_when_no_channels(self):
        conn = MagicMock()
        conn.is_connected = True
        conn.acquire_sftp.return_value = None  # server refuses all dedicated channels
        worker = TransferWorker(conn, max_concurrent=4)
        try:
            t1 = TransferTask("download", "/a", "/tmp/a", size=100)
            t2 = TransferTask("download", "/b", "/tmp/b", size=100)
            with worker._lock:
                worker._active[t1.id] = t1
                worker._active[t2.id] = t2
            # Must return None immediately (shared fallback) instead of deadlocking forever
            t0 = time.monotonic()
            res = worker._acquire_sftp(t1)
            self.assertIsNone(res)
            self.assertLess(time.monotonic() - t0, 1.0)
        finally:
            worker.stop()

    def test_quick_look_read_remote_bounds_prefetch(self):
        from nodehop.ui.quick_look_dialog import _read_remote

        sftp = MagicMock()
        sftp.stat.return_value.st_size = 10 * 1024 * 1024 * 1024  # 10 GB remote file
        rf = sftp.open.return_value.__enter__.return_value
        rf.read.return_value = b"col1,col2\n1,2\n"
        conn = MagicMock()
        conn.is_connected = True
        conn.acquire_sftp.return_value = sftp
        conn.check_alive.return_value = True

        limit = 5 * 1024 * 1024
        data = _read_remote(conn, "/big.csv", limit)
        self.assertEqual(data, b"col1,col2\n1,2\n")
        rf.prefetch.assert_called_once_with(limit, max_concurrent_requests=32)

    def test_syntax_highlighter_linear_json_and_freeform_fortran(self):
        from PyQt6.QtGui import QTextDocument

        # Free-form Fortran (.f90): column-1 'c' statements must NOT be highlighted as comments
        doc_f90 = QTextDocument()
        doc_f90.setPlainText("contains\ncall foo()\nINTEGER :: x")
        hl_f90 = CodeHighlighter(doc_f90, ".f90", is_dark=True)
        app.processEvents()
        b0 = doc_f90.firstBlock()
        kw_color = hl_f90.fmt_keyword.foreground().color()
        cmt_color = hl_f90.fmt_comment.foreground().color()
        type_color = hl_f90.fmt_type.foreground().color()
        self.assertTrue(any(r.format.foreground().color() == kw_color for r in b0.layout().formats()))
        self.assertFalse(any(r.format.foreground().color() == cmt_color for r in b0.layout().formats()))
        b2 = b0.next().next()
        self.assertTrue(any(r.format.foreground().color() == type_color for r in b2.layout().formats()))

        # Large minified JSON must highlight rapidly without quadratic freeze
        js_src = "{" + ",".join(f'"k{i}":"v{i}_abcd"' for i in range(2000)) + "}"
        doc_js = QTextDocument()
        t0 = time.perf_counter()
        CodeHighlighter(doc_js, ".json", is_dark=True)
        doc_js.setPlainText(js_src)
        self.assertLess(time.perf_counter() - t0, 0.5)

    def test_remote_compress_zip_and_colon_tar_and_trap_with_spaces(self):
        import subprocess
        from PyQt6.QtWidgets import QInputDialog

        conn = MagicMock()
        conn.is_connected = True
        conn.exec_command.return_value = (0, "", "")
        conn.current_site_info = {
            "host": "hpc", "port": 22, "username": "u", "auth_type": "password", "password": "pw",
            "use_jump": True, "jump_host": "jump", "jump_port": 22, "jump_user": "ju",
            "jump_auth_type": "password", "jump_password": "jpw",
        }
        pane = RemotePane(conn)
        pane.current_path = "/home/u"
        pane.get_selected_entries = MagicMock(return_value=[{"name": "f.txt", "path": "/home/u/f.txt", "is_dir": False}])

        # 1) zip must place '--' AFTER archive name
        captured_cmds = []
        def fake_run_async(fn, on_result=None, on_error=None, owner=None, **_kw):
            res = fn()
            if on_result:
                on_result(res)

        conn.exec_command.side_effect = lambda cmd, timeout=30: (captured_cmds.append(cmd), (0, "", ""))[1]
        with patch("nodehop.ui.remote_pane.run_async", side_effect=fake_run_async), \
             patch.object(pane, "refresh"), \
             patch.object(QInputDialog, "getText", return_value=("out.zip", True)):
            pane._compress_selected_remote("zip")
        self.assertEqual(len(captured_cmds), 1)
        self.assertIn("zip -qr ./out.zip -- f.txt", captured_cmds[0])

        # 2) tar with colon in archive name must use './' prefix
        captured_cmds.clear()
        with patch("nodehop.ui.remote_pane.run_async", side_effect=fake_run_async), \
             patch.object(pane, "refresh"), \
             patch.object(QInputDialog, "getText", return_value=("run_12:30.tar.gz", True)):
            pane._compress_selected_remote("tar.gz")
        self.assertIn("tar -czf ./run_12:30.tar.gz -- f.txt", captured_cmds[0])

        # 3) open_ssh_terminal_here with spaces in TMPDIR produces valid bash syntax
        with tempfile.TemporaryDirectory(prefix="nodehop dir ") as spaced_tmp:
            with patch("nodehop.ui.remote_pane.sys.platform", "linux"), \
                 patch.dict(os.environ, {"TMPDIR": spaced_tmp}), \
                 patch("nodehop.ui.remote_pane.shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if b in ("xterm", "sshpass") else None), \
                 patch("nodehop.ui.remote_pane.subprocess.Popen") as mock_popen:
                pane.open_ssh_terminal_here("/home/u")
                script_path = mock_popen.call_args[0][0][-1]
            if os.name == "posix" and shutil.which("bash"):
                chk = subprocess.run(["bash", "-n", script_path], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, chk.stderr)
            with open(script_path) as sf:
                content = sf.read()
            self.assertIn("trap _nodehop_cleanup EXIT HUP INT TERM", content)
            self.assertIn(" -- u@hpc ", content)
            try:
                os.remove(script_path)
            except OSError:
                pass
        pane.close()

    def test_editor_readonly_blocks_tab_and_replace_and_utf16_decode(self):
        from PyQt6.QtGui import QKeyEvent
        from nodehop.ui.file_editor_dialog import CodeEditor, decode_bytes

        # UTF-16 BOM decoded cleanly without CP1254 corruption
        raw_u16 = "hello world\n".encode("utf-16")
        text, enc, lossy = decode_bytes(raw_u16)
        self.assertEqual(text, "hello world\n")
        self.assertEqual(enc, "utf-16")
        self.assertFalse(lossy)

        # Read-only CodeEditor ignores Tab and FileEditorDialog ignores Replace
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "ro.txt")
            with open(p, "w") as f:
                f.write("foo bar")
            dlg = FileEditorDialog(p, is_remote=False)
            dlg.editor.setReadOnly(True)
            dlg.editor.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier))
            dlg.edit_find.setText("foo")
            dlg.edit_replace.setText("baz")
            dlg._replace_all()
            self.assertEqual(dlg.editor.toPlainText(), "foo bar")
            dlg.close()

    def test_diff_sync_preserves_checkboxes_on_filter_toggle(self):
        from nodehop.ui.diff_sync_dialog import DirectoryDiffDialog

        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "a.txt"), "w") as f:
                f.write("hello")
            conn = MagicMock()
            conn.is_connected = True
            conn.list_dir.return_value = [
                {"name": "b.txt", "path": "/b.txt", "is_dir": False, "size": 5, "mtime": time.time()}
            ]
            with patch("nodehop.ui.diff_sync_dialog.run_async",
                       side_effect=lambda fn, on_result=None, on_error=None, owner=None: on_result(fn())):
                dlg = DirectoryDiffDialog(td, "/", conn, MagicMock())
                # Uncheck row 0, then toggle "Show differences only" off and on
                dlg.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
                dlg.chk_diff_only.setChecked(False)
                dlg.chk_diff_only.setChecked(True)
                self.assertEqual(dlg.table.item(0, 0).checkState(), Qt.CheckState.Unchecked)
                dlg.close()

    def test_path_bar_rebuild_restores_override_cursor_mid_drag(self):
        from PyQt6.QtWidgets import QLineEdit
        from nodehop.ui.path_bar import PathBar

        le = QLineEdit()
        bar = PathBar(le, posix=True, home_fn=lambda: "/home/u", accepts_drop=lambda _md: False)
        bar._rebuild("/home/u/a/b/c")
        bar._dragging = True
        QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
        bar._rebuild("/home/u/other")
        self.assertFalse(bar._dragging)
        self.assertIsNone(QApplication.overrideCursor())
        bar.close()

    def test_windows_compatibility_helpers(self):
        """Verifies Windows-specific paths: FileZilla APPDATA, SSH launcher, test_server containment, and WinPty."""
        from nodehop import config as cfg_mod
        from nodehop.ui.local_pane import _copy_local_items
        import test_server

        # 1) FileZilla import checks %APPDATA%\FileZilla\sitemanager.xml on Windows
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<FileZilla3><Servers><Server><Host>win.example</Host><Port>2200</Port>'
            '<Name>WinSite</Name><User>alice</User><Pass encoding="base64">c2VjcmV0</Pass>'
            '</Server></Servers></FileZilla3>\n'
        )
        with tempfile.TemporaryDirectory() as td:
            fz_dir = os.path.join(td, "FileZilla")
            os.makedirs(fz_dir, exist_ok=True)
            with open(os.path.join(fz_dir, "sitemanager.xml"), "w", encoding="utf-8") as f:
                f.write(xml)
            with patch("nodehop.config.sys.platform", "win32"), \
                 patch.dict(os.environ, {"APPDATA": td}), \
                 patch.object(cfg_mod.Path, "home", return_value=cfg_mod.Path(os.path.join(td, "emptyhome"))):
                parsed = cfg_mod.parse_filezilla_sites()
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0]["host"], "win.example")
            self.assertEqual(parsed[0]["port"], 2200)
            self.assertEqual(parsed[0]["password"], "secret")

        # 2) test_server._real_path stays strictly inside ROOT_DIR on Windows
        with tempfile.TemporaryDirectory() as td:
            iface = test_server.StubSFTPInterface(server=MagicMock())
            with patch.object(test_server, "ROOT_DIR", td):
                self.assertEqual(iface._real_path("/"), td)
                sub = iface._real_path("/ornek_proje/slurm_job.sh")
                self.assertTrue(os.path.normcase(sub).startswith(os.path.normcase(td)))
                escaped = iface._real_path("/../../etc/passwd")
                self.assertTrue(os.path.normcase(escaped).startswith(os.path.normcase(td)))

        # 3) RemotePane Windows desktop SSH terminal launcher builds valid PowerShell launcher
        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {
            "host": "cluster.example", "port": 2222, "username": "alice",
            "auth_type": "password", "use_jump": True,
            "jump_host": "jump.example", "jump_port": 2202, "jump_user": "bastion",
            "jump_auth_type": "password",
        }
        pane = RemotePane(conn)
        pane.current_path = "/scratch/alice/run 1"
        with patch("nodehop.ui.remote_pane.sys.platform", "win32"), \
             patch("nodehop.ui.remote_pane.shutil.which", side_effect=lambda b: f"C:\\Windows\\{b}.exe" if b in ("ssh", "wt", "powershell") else None), \
             patch("nodehop.ui.remote_pane.subprocess.Popen") as mock_popen:
            pane.open_ssh_terminal_here()
            self.assertTrue(mock_popen.called)
            cmd = mock_popen.call_args[0][0]
            self.assertEqual(cmd[0], "C:\\Windows\\wt.exe")
            ps1_path = cmd[-1]
            self.assertTrue(ps1_path.endswith(".ps1"))
            with open(ps1_path, "r", encoding="utf-8-sig") as f:
                ps1 = f.read()
            self.assertIn("'-p', '2222'", ps1)
            self.assertIn("'-J', 'bastion@jump.example:2202'", ps1)
            self.assertIn("'alice@cluster.example'", ps1)
            self.assertIn("'cd ''/scratch/alice/run 1'' && exec $SHELL -l'", ps1)
            os.remove(ps1_path)
        pane.close()

        # 4) _copy_local_items refuses copying a directory into itself / child
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "parent")
            child = os.path.join(src, "child")
            os.makedirs(child, exist_ok=True)
            errs, created = _copy_local_items([src], child)
            self.assertEqual(created, [])
            self.assertTrue(any("into itself" in e for e in errs))

        # 5) Real Windows ConPTY smoke test when running on Windows with pywinpty installed
        from nodehop.ui import embedded_terminal as et
        if sys.platform == "win32" and et._WIN_PTY:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                ch = et.WinPtyChannel(td)
                try:
                    ch.resize_pty(100, 30)
                    ch.send("echo NODEHOP_WIN_OK\r")
                    deadline = time.monotonic() + 8.0
                    buf = b""
                    while time.monotonic() < deadline and b"NODEHOP_WIN_OK" not in buf:
                        if ch.recv_ready():
                            buf += ch.recv(4096)
                        else:
                            time.sleep(0.05)
                    self.assertIn(b"NODEHOP_WIN_OK", buf)
                finally:
                    ch.close()
                    end_wait = time.monotonic() + 2.0
                    while time.monotonic() < end_wait and ch._pty.isalive():
                        time.sleep(0.05)
                    self.assertFalse(ch._pty.isalive())

    def test_windows_taskbar_pinning_and_ico(self):
        """Verifies multi-resolution nodehop.ico generation and Windows taskbar relaunch helpers."""
        import struct
        from nodehop.utils import win_taskbar

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ico_path = win_taskbar.ensure_ico_file(repo_root)
        self.assertIsNotNone(ico_path)
        self.assertTrue(os.path.isfile(ico_path))

        # Verify ICO header and multi-resolution entries
        with open(ico_path, "rb") as f:
            data = f.read()
        reserved, kind, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, kind), (0, 1))
        self.assertEqual(count, len(win_taskbar.ICO_SIZES))

        # Verify build_ico_from_pngs builds a fresh ICO into a temp directory
        with tempfile.TemporaryDirectory() as td:
            out_ico = os.path.join(td, "test.ico")
            icons_dir = os.path.join(repo_root, "assets", "icons")
            pngs = [os.path.join(icons_dir, f"nodehop-{s}.png") for s in win_taskbar.ICO_SIZES]
            self.assertTrue(win_taskbar.build_ico_from_pngs(pngs, out_ico))
            self.assertTrue(os.path.isfile(out_ico))
            self.assertGreater(os.path.getsize(out_ico), 1000)

        # Verify resolve_relaunch_command prefers sibling pythonw.exe over python.exe
        with tempfile.TemporaryDirectory() as td:
            py_exe = os.path.join(td, "python.exe")
            pyw_exe = os.path.join(td, "pythonw.exe")
            script = os.path.join(td, "main.py")
            for p in (py_exe, pyw_exe, script):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("")
            cmd = win_taskbar.resolve_relaunch_command(script, executable=py_exe, frozen=False)
            self.assertEqual(cmd, f'"{pyw_exe}" "{script}"')

            # Frozen executable omits the script argument
            frozen_cmd = win_taskbar.resolve_relaunch_command(script, executable=py_exe, frozen=True)
            self.assertEqual(frozen_cmd, f'"{py_exe}"')

        # On real Windows, verify Win32 LoadImageW + SHGetPropertyStoreForWindow on a real HWND
        if sys.platform == "win32":
            import ctypes
            u32 = ctypes.windll.user32
            for sz in win_taskbar.ICO_SIZES:
                hicon = u32.LoadImageW(None, ico_path, 1, sz, sz, 0x10)
                self.assertTrue(bool(hicon), f"LoadImageW failed for {sz}x{sz}")
                u32.DestroyIcon(hicon)

            # Create a lightweight native Win32 message/top-level window to verify COM IPropertyStore
            hwnd = u32.CreateWindowExW(0, "STATIC", "NodeHopTest", 0, 0, 0, 1, 1, None, None, None, None)
            self.assertTrue(bool(hwnd))
            try:
                cmd = win_taskbar.resolve_relaunch_command(os.path.join(repo_root, "main.py"))
                self.assertTrue(
                    win_taskbar.apply_window_taskbar_properties(hwnd, relaunch_command=cmd, icon_path=ico_path)
                )
                props = win_taskbar.read_window_taskbar_properties(hwnd)
                self.assertEqual(props["app_id"], win_taskbar.APP_USER_MODEL_ID)
                self.assertEqual(props["display_name"], win_taskbar.APP_DISPLAY_NAME)
                self.assertEqual(props["relaunch_command"], cmd)
                self.assertEqual(props["icon_resource"], f"{os.path.abspath(ico_path)},0")

                self.assertTrue(win_taskbar.clear_window_taskbar_properties(hwnd))
                cleared = win_taskbar.read_window_taskbar_properties(hwnd)
                self.assertTrue(all(v is None for v in cleared.values()))
            finally:
                u32.DestroyWindow(hwnd)

    def test_macos_compatibility_helpers(self):
        """Verifies macOS-specific paths (mocked): Terminal.app SSH launcher, Finder AppleScript, lsof cwd, notifications."""
        from nodehop.utils import formatters
        from nodehop.ui.embedded_terminal import LocalPtyChannel
        from nodehop.ui.slurm_monitor import SlurmJobMonitorWidget

        # 1) RemotePane macOS desktop SSH terminal creates .command script and opens Terminal.app
        conn = MagicMock()
        conn.is_connected = True
        conn.current_site_info = {
            "host": "cluster.edu", "port": 2222, "username": "alice",
            "auth_type": "password", "password": "pw",
            "use_jump": True, "jump_host": "bastion.edu", "jump_port": 22, "jump_user": "gate",
            "jump_auth_type": "password",
        }
        pane = RemotePane(conn)
        pane.current_path = "/scratch/alice/run 1"
        with patch("nodehop.ui.remote_pane.sys.platform", "darwin"), \
             patch("nodehop.ui.remote_pane.shutil.which", return_value=None), \
             patch("nodehop.ui.remote_pane.subprocess.Popen") as mock_popen:
            pane.open_ssh_terminal_here()
            self.assertTrue(mock_popen.called)
            cmd = mock_popen.call_args[0][0]
            self.assertEqual(cmd[:3], ["open", "-a", "Terminal"])
            script_path = cmd[3]
            self.assertTrue(script_path.endswith(".command"))
            with open(script_path, "r", encoding="utf-8") as f:
                script = f.read()
            self.assertIn("#!/usr/bin/env bash", script)
            self.assertIn("-p 2222", script)
            self.assertIn("bastion.edu", script)
            self.assertIn("alice@cluster.edu", script)
            self.assertIn("/scratch/alice/run 1", script)
            self.assertIn("exec $SHELL -l", script)
            os.remove(script_path)
        pane.close()

        # 2) Finder open windows via osascript
        with tempfile.TemporaryDirectory() as td:
            fake_out = f"{td}/\n/nonexistent/nodehop/path/\n{td}\n"
            with patch("nodehop.utils.formatters.sys.platform", "darwin"), \
                 patch("nodehop.utils.formatters.subprocess.check_output", return_value=fake_out):
                dirs = formatters.get_open_file_manager_dirs()
            self.assertEqual(dirs, [td])

        # 3) macOS Terminal.app window title CWD detection in SftpConnection
        sconn = SftpConnection()
        sconn.is_connected = True
        sconn.current_site_info = {"username": "alice", "host": "cluster.edu"}
        sconn.get_home_dir = MagicMock(return_value="/home/alice")
        sconn.exec_command = MagicMock(return_value=(0, "", ""))
        with patch("nodehop.sftp_engine.sys.platform", "darwin"), \
             patch("nodehop.sftp_engine.subprocess.check_output", return_value="alice@cluster.edu:~/runs\n"):
            cwds = sconn.get_active_terminal_cwds()
        self.assertEqual(cwds, ["/home/alice/runs"])

        # 4) LocalPtyChannel.cwd() on macOS parses lsof -Fn output
        dummy_ch = object.__new__(LocalPtyChannel)
        dummy_ch.proc = MagicMock(pid=4242)
        with patch("nodehop.ui.embedded_terminal.sys.platform", "darwin"), \
             patch("nodehop.ui.embedded_terminal.subprocess.check_output", return_value="p4242\nfcwd\nn/Users/alice/work\n"):
            self.assertEqual(dummy_ch.cwd(), "/Users/alice/work")

        # 5) SLURM notification on macOS calls osascript safely via argv
        mon = SlurmJobMonitorWidget(conn)
        with patch("nodehop.ui.slurm_monitor.sys.platform", "darwin"), \
             patch("nodehop.ui.slurm_monitor.shutil.which", side_effect=lambda b: "/usr/bin/osascript" if b == "osascript" else None), \
             patch("nodehop.ui.slurm_monitor.subprocess.Popen") as mock_popen:
            mon._send_system_notification('Job "1" done', "State: COMPLETED")
            self.assertTrue(mock_popen.called)
            args = mock_popen.call_args[0][0]
            self.assertEqual(args[0], "osascript")
            self.assertEqual(args[-2:], ['Job "1" done', "State: COMPLETED"])
        mon.close()


if __name__ == "__main__":
    unittest.main()
