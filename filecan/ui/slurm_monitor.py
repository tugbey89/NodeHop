import os
import re
import shlex
import shutil
import subprocess
from typing import Dict, Any, List, Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox,
    QMessageBox, QAbstractItemView, QDialog, QTextEdit, QMenu
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor

from filecan.ui import icons, theme
from filecan.ui.async_utils import run_async

class JobDetailsDialog(QDialog):
    """Shows raw scontrol show job output for a selected SLURM job."""
    def __init__(self, job_id: str, details_text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"ℹ️ SLURM Job Details: {job_id}")
        self.resize(700, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        lbl = QLabel(f"<b>SLURM scontrol details for Job ID {job_id}:</b>")
        layout.addWidget(lbl)

        txt = QTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText(details_text)
        txt.setStyleSheet("font-family: monospace; font-size: 11px;")
        layout.addWidget(txt)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignRight)


class SlurmJobMonitorWidget(QWidget):
    """
    Live SLURM Job Monitor for cluster jobs.
    Monitors jobs via `squeue -u $USER`, displays job state, runtime,
    detects completions/failures, and allows cancellation via `scancel`.
    """
    notification_requested = pyqtSignal(str, str)  # title, message
    open_folder_requested = pyqtSignal(str)  # remote path of a job's working directory

    COLS = ["Job ID", "Name", "Partition", "User", "State", "Time", "Nodes", "Reason / NodeList"]

    def __init__(self, sftp_connection, parent=None):
        super().__init__(parent)
        self.conn = sftp_connection
        self._prev_jobs: Dict[str, Dict[str, str]] = {}
        self._is_refreshing = False

        self._init_ui()

        # Auto-refresh timer (default 15 seconds)
        self._timer = QTimer(self)
        self._timer.setInterval(15000)
        self._timer.timeout.connect(self._on_timer)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # Header controls
        ctrl_bar = QHBoxLayout()
        ctrl_bar.setSpacing(6)

        self.lbl_status = QLabel("SLURM Jobs: Not connected")
        self.lbl_status.setObjectName("paneSubtitle")
        ctrl_bar.addWidget(self.lbl_status)

        ctrl_bar.addStretch()

        self.chk_auto = QCheckBox("Auto-refresh (15s)")
        self.chk_auto.setChecked(True)
        self.chk_auto.toggled.connect(self._toggle_auto_refresh)
        ctrl_bar.addWidget(self.chk_auto)

        self.btn_refresh = QPushButton("🔄 Refresh")
        self.btn_refresh.clicked.connect(self.refresh_jobs)
        ctrl_bar.addWidget(self.btn_refresh)

        self.btn_folder = QPushButton("📂 Go to Job Folder")
        self.btn_folder.setToolTip("Open the selected job's working directory in the remote pane")
        self.btn_folder.clicked.connect(self._open_selected_job_folder)
        ctrl_bar.addWidget(self.btn_folder)

        self.btn_details = QPushButton("ℹ Details")
        self.btn_details.clicked.connect(self._show_selected_details)
        ctrl_bar.addWidget(self.btn_details)

        self.btn_cancel = QPushButton("🚫 Cancel Job")
        self.btn_cancel.setStyleSheet("color: #e53935;")
        self.btn_cancel.clicked.connect(self._cancel_selected_job)
        ctrl_bar.addWidget(self.btn_cancel)

        layout.addLayout(ctrl_bar)

        # Jobs Table
        self.table = QTableWidget()
        self.table.setColumnCount(len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in [0, 2, 3, 4, 5, 6, 7]:
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.itemDoubleClicked.connect(lambda item: self._show_selected_details())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        layout.addWidget(self.table)

    def set_connected_state(self, connected: bool):
        if connected:
            self.lbl_status.setText("SLURM Jobs: Ready")
            if self.chk_auto.isChecked():
                self._timer.start()
            self.refresh_jobs()
        else:
            self._timer.stop()
            self.lbl_status.setText("SLURM Jobs: Not connected")
            self.table.setRowCount(0)
            self._prev_jobs.clear()

    def _toggle_auto_refresh(self, checked: bool):
        if checked and self.conn.is_connected:
            self._timer.start()
        else:
            self._timer.stop()

    def _on_timer(self):
        if self.conn.is_connected:
            self.refresh_jobs()

    def refresh_jobs(self):
        if not self.conn.is_connected or self._is_refreshing:
            return

        self._is_refreshing = True
        self.btn_refresh.setEnabled(False)

        cmd = "squeue -u $USER -o '%i|%j|%P|%u|%T|%M|%D|%R|%Z' 2>&1"

        def work():
            _code, out, err = self.conn.exec_command(cmd, timeout=10)
            return out.strip(), err.strip()

        def done(res):
            self._is_refreshing = False
            self.btn_refresh.setEnabled(True)
            out, err = res
            self._parse_and_display_jobs(out)

        def failed(msg):
            self._is_refreshing = False
            self.btn_refresh.setEnabled(True)
            self.lbl_status.setText(f"SLURM Jobs: Error querying cluster ({msg})")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _parse_and_display_jobs(self, raw_output: str):
        lines = [line.strip() for line in raw_output.splitlines() if line.strip()]
        current_jobs: Dict[str, Dict[str, str]] = {}

        if not lines or "command not found" in raw_output.lower() or "slurm_load_jobs" in raw_output.lower() and "error" in raw_output.lower():
            if "command not found" in raw_output.lower():
                self.lbl_status.setText("SLURM is not installed on this remote host.")
            else:
                self.lbl_status.setText("No active SLURM jobs found.")
            self.table.setRowCount(0)
            self._prev_jobs.clear()
            return

        # Skip header if present (starts with JOBID or %i)
        data_lines = []
        for line in lines:
            if line.startswith("JOBID") or line.startswith("JOB_ID") or line.startswith("%i"):
                continue
            parts = line.split("|")
            if len(parts) >= 5:
                job_id = parts[0].strip()
                name = parts[1].strip() if len(parts) > 1 else ""
                part = parts[2].strip() if len(parts) > 2 else ""
                user = parts[3].strip() if len(parts) > 3 else ""
                state = parts[4].strip() if len(parts) > 4 else ""
                runtime = parts[5].strip() if len(parts) > 5 else ""
                nodes = parts[6].strip() if len(parts) > 6 else ""
                # Reason (%R) comes before WorkDir (%Z); keep any stray "|" in the reason
                reason = "|".join(parts[7:-1]).strip() if len(parts) > 8 else (parts[7].strip() if len(parts) > 7 else "")
                workdir = parts[-1].strip() if len(parts) > 8 else ""
                current_jobs[job_id] = {
                    "id": job_id, "name": name, "partition": part,
                    "user": user, "state": state, "time": runtime,
                    "nodes": nodes, "reason": reason, "workdir": workdir
                }
                data_lines.append(current_jobs[job_id])

        # Check for completed or state-changed jobs
        for jid, prev_info in self._prev_jobs.items():
            if jid not in current_jobs:
                # Job has left the squeue (finished/completed)
                prev_state = prev_info.get("state", "")
                jname = prev_info.get("name", jid)
                msg = f"Job {jid} ({jname}) has completed on the cluster."
                self.notification_requested.emit("SLURM Job Completed", msg)
                self._send_system_notification("SLURM Job Completed", msg)
            else:
                curr_state = current_jobs[jid]["state"]
                prev_state = prev_info.get("state", "")
                if prev_state in ("PENDING", "CONFIGURING") and curr_state == "RUNNING":
                    msg = f"Job {jid} ({current_jobs[jid]['name']}) is now RUNNING on partition {current_jobs[jid]['partition']}."
                    self.notification_requested.emit("SLURM Job Running", msg)

        self._prev_jobs = current_jobs

        # Update table
        self.table.setRowCount(len(data_lines))
        for row, job in enumerate(data_lines):
            id_item = QTableWidgetItem(job["id"])
            id_item.setData(Qt.ItemDataRole.UserRole, job.get("workdir", ""))
            if job.get("workdir"):
                id_item.setToolTip(job["workdir"])
            self.table.setItem(row, 0, id_item)
            self.table.setItem(row, 1, QTableWidgetItem(job["name"]))
            self.table.setItem(row, 2, QTableWidgetItem(job["partition"]))
            self.table.setItem(row, 3, QTableWidgetItem(job["user"]))

            state_item = QTableWidgetItem(job["state"])
            state = job["state"].upper()
            if state in ("RUNNING", "R"):
                state_item.setForeground(QColor("#2e7d32"))
            elif state in ("PENDING", "PD"):
                state_item.setForeground(QColor("#f57c00"))
            elif state in ("COMPLETED", "CD"):
                state_item.setForeground(QColor("#1976d2"))
            elif state in ("FAILED", "F", "CANCELLED", "CA", "TIMEOUT", "TO"):
                state_item.setForeground(QColor("#d32f2f"))
            self.table.setItem(row, 4, state_item)

            self.table.setItem(row, 5, QTableWidgetItem(job["time"]))
            self.table.setItem(row, 6, QTableWidgetItem(job["nodes"]))
            self.table.setItem(row, 7, QTableWidgetItem(job["reason"]))

        self.lbl_status.setText(f"SLURM Jobs: {len(data_lines)} active job(s)")

    def _show_context_menu(self, pos):
        item = self.table.itemAt(pos)
        if item is None:
            return
        self.table.selectRow(item.row())
        menu = QMenu(self)
        menu.addAction("📂 Go to Job Folder", self._open_selected_job_folder)
        menu.addAction("ℹ Details", self._show_selected_details)
        menu.addSeparator()
        menu.addAction("🚫 Cancel Job", self._cancel_selected_job)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    @staticmethod
    def _parse_workdir(scontrol_output: str) -> str:
        m = re.search(r"\bWorkDir=(\S.*?)\s*$", scontrol_output, re.MULTILINE)
        return m.group(1).strip() if m else ""

    def _open_selected_job_folder(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "No selection", "Please select a SLURM job first.")
            return
        id_item = self.table.item(row, 0)
        job_id = id_item.text()
        workdir = (id_item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if workdir:
            self.open_folder_requested.emit(workdir)
            return

        # squeue gave no %Z (old SLURM, or the list came from elsewhere): ask scontrol
        cmd = f"scontrol show job {shlex.quote(job_id)} 2>&1"

        def work():
            _code, out, _err = self.conn.exec_command(cmd, timeout=8)
            return self._parse_workdir(out)

        def done(path):
            if path:
                id_item.setData(Qt.ItemDataRole.UserRole, path)
                self.open_folder_requested.emit(path)
            else:
                QMessageBox.warning(self, "Job folder", f"Could not find the working directory of job {job_id}.")

        def failed(msg):
            QMessageBox.warning(self, "Job folder", f"Could not read job {job_id}:\n{msg}")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _show_selected_details(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "No selection", "Please select a SLURM job first.")
            return

        job_id = self.table.item(row, 0).text()
        cmd = f"scontrol show job {job_id} 2>&1"

        def work():
            _code, out, _err = self.conn.exec_command(cmd, timeout=8)
            return out

        def done(details):
            dlg = JobDetailsDialog(job_id, details, parent=self.window())
            dlg.exec()

        def failed(msg):
            QMessageBox.warning(self, "Job details", f"Could not read job {job_id}:\n{msg}")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _cancel_selected_job(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "No selection", "Please select a SLURM job to cancel.")
            return

        job_id = self.table.item(row, 0).text()
        job_name = self.table.item(row, 1).text()

        confirm = QMessageBox.question(
            self, "Confirm Cancel Job",
            f"Are you sure you want to cancel SLURM job {job_id} ({job_name})?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        cmd = f"scancel {job_id}"

        def work():
            code, out, err = self.conn.exec_command(cmd, timeout=8)
            if code != 0:
                raise RuntimeError((err or out).strip() or f"scancel exited with code {code}")
            return out + err

        def done(out):
            self.refresh_jobs()
            QMessageBox.information(self, "Job Cancelled", f"scancel {job_id} executed.")

        def failed(msg):
            QMessageBox.warning(self, "Cancel job", f"scancel {job_id} failed:\n{msg}")
            self.refresh_jobs()

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _send_system_notification(self, title: str, message: str):
        if shutil.which("notify-send"):
            try:
                subprocess.Popen(["notify-send", "-a", "NodeHop", title, message], start_new_session=True)
            except Exception:
                pass
