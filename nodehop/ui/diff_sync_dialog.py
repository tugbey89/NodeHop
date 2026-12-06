import html
import os
from typing import Dict, Any, List

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox,
    QMessageBox, QAbstractItemView
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor

from nodehop.ui.async_utils import run_async
from nodehop.utils.formatters import format_size, format_time

class DirectoryDiffDialog(QDialog):
    """
    Directory Comparison & Synchronization Dialog.
    Compares files between local and remote directories, highlights differences,
    and lets the user selectively synchronize them.
    """
    def __init__(self, local_dir: str, remote_dir: str, sftp_conn, transfer_worker, parent=None):
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
        self.local_dir = local_dir
        self.remote_dir = remote_dir
        self.conn = sftp_conn
        self.transfer_worker = transfer_worker
        self.diff_entries = []

        self.setWindowTitle("⚖️ Directory Comparison & Synchronization")
        self.resize(950, 600)

        self._init_ui()
        self._run_comparison()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Header paths
        path_box = QVBoxLayout()
        self.lbl_local = QLabel(f"💻 <b>Local:</b> <code>{html.escape(self.local_dir)}</code>")
        self.lbl_remote = QLabel(f"🌐 <b>Remote:</b> <code>{html.escape(self.remote_dir)}</code>")
        path_box.addWidget(self.lbl_local)
        path_box.addWidget(self.lbl_remote)
        layout.addLayout(path_box)

        # Controls & Filter Bar
        ctrl_bar = QHBoxLayout()
        self.chk_diff_only = QCheckBox("Show differences only")
        self.chk_diff_only.setChecked(True)
        self.chk_diff_only.toggled.connect(self._apply_filter)
        ctrl_bar.addWidget(self.chk_diff_only)

        btn_select_uploads = QPushButton("Select Uploads (Local -> Remote)")
        btn_select_uploads.clicked.connect(lambda: self._select_by_action("upload"))
        ctrl_bar.addWidget(btn_select_uploads)

        btn_select_downloads = QPushButton("Select Downloads (Remote -> Local)")
        btn_select_downloads.clicked.connect(lambda: self._select_by_action("download"))
        ctrl_bar.addWidget(btn_select_downloads)

        btn_select_all = QPushButton("Select All")
        btn_select_all.clicked.connect(lambda: self._set_all_checks(True))
        ctrl_bar.addWidget(btn_select_all)

        btn_unselect_all = QPushButton("Unselect All")
        btn_unselect_all.clicked.connect(lambda: self._set_all_checks(False))
        ctrl_bar.addWidget(btn_unselect_all)

        ctrl_bar.addStretch()

        btn_refresh = QPushButton("🔄 Refresh")
        btn_refresh.clicked.connect(self._run_comparison)
        ctrl_bar.addWidget(btn_refresh)

        layout.addLayout(ctrl_bar)

        # Comparison Table
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Sync", "File Name", "Direction / Action", "Local Size & Time", "Remote Size & Time", "Status"
        ])
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in [0, 2, 3, 4, 5]:
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)  # no row-number column, like the other lists
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table)

        # Bottom Bar
        bottom_bar = QHBoxLayout()
        self.lbl_summary = QLabel("Comparing directories...")
        bottom_bar.addWidget(self.lbl_summary)

        bottom_bar.addStretch()

        self.btn_sync = QPushButton("🚀 Sync Selected Items")
        self.btn_sync.setObjectName("primaryBtn")
        self.btn_sync.clicked.connect(self._execute_sync)
        bottom_bar.addWidget(self.btn_sync)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        bottom_bar.addWidget(btn_close)

        layout.addLayout(bottom_bar)

    def _run_comparison(self):
        if not self.conn.is_connected:
            QMessageBox.warning(self, "No Connection", "Remote server is not connected.")
            return

        self.lbl_summary.setText("Scanning directories...")
        self.table.setRowCount(0)
        self.diff_entries.clear()

        # 1+2. Read both folders on a worker thread (a remote listing can take seconds)
        local_dir, remote_dir, conn = self.local_dir, self.remote_dir, self.conn
        self._scan_id = getattr(self, "_scan_id", 0) + 1
        scan_id = self._scan_id

        def work():
            local_files = {}
            try:
                for f in os.listdir(local_dir):
                    p = os.path.join(local_dir, f)
                    if os.path.isfile(p):
                        st = os.stat(p)
                        local_files[f] = {"name": f, "path": p, "size": st.st_size, "mtime": st.st_mtime}
            except Exception as e:
                raise RuntimeError(f"Failed to read local directory: {e}")
            remote_files = {}
            try:
                for it in conn.list_dir(remote_dir, show_hidden=True):
                    if not it["is_dir"]:
                        remote_files[it["name"]] = it
            except Exception as e:
                raise RuntimeError(f"Failed to read remote directory: {e}")
            return local_files, remote_files

        def done(res):
            if scan_id == self._scan_id:
                self._show_comparison(*res)

        def failed(msg):
            if scan_id == self._scan_id:
                self.lbl_summary.setText("Comparison failed.")
                QMessageBox.critical(self, "Error", msg)

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _show_comparison(self, local_files: Dict[str, Any], remote_files: Dict[str, Any]):
        # 3. Compare all unique filenames
        all_names = sorted(set(local_files.keys()) | set(remote_files.keys()))

        count_uploads = 0
        count_downloads = 0
        count_identical = 0

        for name in all_names:
            loc = local_files.get(name)
            rem = remote_files.get(name)

            if loc and not rem:
                status = "Local Only"
                action = "upload"
                color = "#28a745" # Green
                count_uploads += 1
            elif rem and not loc:
                status = "Remote Only"
                action = "download"
                color = "#dc3545" # Red
                count_downloads += 1
            else:
                # Both exist: compare size and mtime
                size_diff = loc["size"] != rem["size"]
                loc_m = loc.get("mtime") or 0
                rem_m = rem.get("mtime") or 0
                time_diff = abs(loc_m - rem_m) > 2  # tolerance 2s

                if not size_diff and not time_diff:
                    status = "Identical"
                    action = "none"
                    color = "#6c757d"
                    count_identical += 1
                elif not time_diff and size_diff:
                    status = "Size Differs (same time)"
                    action = "upload" if loc_m >= rem_m else "download"
                    color = "#fd7e14"
                    count_uploads += 1 if action == "upload" else 0
                    count_downloads += 1 if action == "download" else 0
                elif loc_m > rem_m:
                    status = "Local Newer / Different"
                    action = "upload"
                    color = "#fd7e14"  # Orange
                    count_uploads += 1
                else:
                    status = "Remote Newer / Different"
                    action = "download"
                    color = "#007bff"  # Blue
                    count_downloads += 1

            entry = {
                "name": name,
                "status": status,
                "action": action,
                "color": color,
                "local": loc,
                "remote": rem,
                "checked": action != "none",
            }
            self.diff_entries.append(entry)

        self._apply_filter()
        self.lbl_summary.setText(
            f"Found {len(all_names)} files: "
            f"⬆ {count_uploads} to upload, ⬇ {count_downloads} to download, ✔ {count_identical} identical."
        )

    def _on_item_changed(self, item: QTableWidgetItem):
        if item.column() == 0:
            idx = item.data(Qt.ItemDataRole.UserRole + 1)
            if isinstance(idx, int) and 0 <= idx < len(self.diff_entries):
                self.diff_entries[idx]["checked"] = (item.checkState() == Qt.CheckState.Checked)

    def _apply_filter(self):
        show_diff_only = self.chk_diff_only.isChecked()
        visible = [(i, e) for i, e in enumerate(self.diff_entries)
                   if not (show_diff_only and e["status"] == "Identical")]
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(visible))
            for row, (entry_idx, entry) in enumerate(visible):
                # Checkbox (preserve user's previous check state across filter toggles)
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                chk_item.setCheckState(
                    Qt.CheckState.Checked if entry.get("checked", entry["action"] != "none")
                    else Qt.CheckState.Unchecked
                )
                chk_item.setData(Qt.ItemDataRole.UserRole, entry)
                chk_item.setData(Qt.ItemDataRole.UserRole + 1, entry_idx)

                name_item = QTableWidgetItem(entry["name"])

                action_str = "⬆ Upload to Remote" if entry["action"] == "upload" else ("⬇ Download to Local" if entry["action"] == "download" else "— None")
                action_item = QTableWidgetItem(action_str)
                action_item.setForeground(QColor(entry["color"]))

                loc = entry["local"]
                loc_str = f"{format_size(loc['size'])} ({format_time(loc['mtime'])})" if loc else "Missing"
                loc_item = QTableWidgetItem(loc_str)

                rem = entry["remote"]
                rem_str = f"{format_size(rem['size'])} ({format_time(rem['mtime'])})" if rem else "Missing"
                rem_item = QTableWidgetItem(rem_str)

                status_item = QTableWidgetItem(entry["status"])
                status_item.setForeground(QColor(entry["color"]))

                self.table.setItem(row, 0, chk_item)
                self.table.setItem(row, 1, name_item)
                self.table.setItem(row, 2, action_item)
                self.table.setItem(row, 3, loc_item)
                self.table.setItem(row, 4, rem_item)
                self.table.setItem(row, 5, status_item)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.blockSignals(False)

    def _select_by_action(self, action: str):
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            entry = item.data(Qt.ItemDataRole.UserRole)
            if entry["action"] == action:
                item.setCheckState(Qt.CheckState.Checked)

    def _set_all_checks(self, checked: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            item.setCheckState(state)

    def _execute_sync(self):
        selected_entries = []
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item.checkState() == Qt.CheckState.Checked:
                entry = item.data(Qt.ItemDataRole.UserRole)
                if entry["action"] in ("upload", "download"):
                    selected_entries.append(entry)

        if not selected_entries:
            QMessageBox.information(self, "No Selection", "Please check at least one file to sync.")
            return

        reply = QMessageBox.question(
            self, "Confirm Synchronization",
            f"Are you sure you want to synchronize {len(selected_entries)} file(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for entry in selected_entries:
            if entry["action"] == "upload":
                local_path = entry["local"]["path"]
                self.transfer_worker.add_transfer(
                    "upload", local_path, self.remote_dir, is_dir=False, size=entry["local"]["size"]
                )
            elif entry["action"] == "download":
                remote_path = entry["remote"]["path"]
                self.transfer_worker.add_transfer(
                    "download", remote_path, self.local_dir, is_dir=False, size=entry["remote"]["size"]
                )

        QMessageBox.information(
            self, "Sync Queued",
            f"{len(selected_entries)} file(s) added to the transfer queue!"
        )
        self.accept()
