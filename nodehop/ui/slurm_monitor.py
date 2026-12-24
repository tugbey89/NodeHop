import html
import json
import os
import re
import time
import shlex
import shutil
import subprocess
import sys
import threading
from typing import Dict, Any, Iterable, List, Optional, Set, Tuple

from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox,
    QMessageBox, QAbstractItemView, QDialog, QTextEdit, QMenu, QStackedWidget,
    QSystemTrayIcon, QStyle, QStyleOptionButton
)
from PyQt6.QtCore import QEvent, QObject, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut

from nodehop.config import CONFIG_DIR, ConfigManager, _atomic_write_json
from nodehop.ui import icons, theme
from nodehop.ui.async_utils import call_later, run_async
from nodehop.ui.shrinking_bar import ShrinkingBar

# Jobs that left squeue stay listed until the user removes them (kept per server, across restarts)
FINISHED_JOBS_FILE = CONFIG_DIR / "slurm_finished_jobs.json"
# Last squeue seen per server (+ when), so jobs that ended while NodeHop was closed or
# disconnected can be reported on the next connection
ACTIVE_JOBS_FILE = CONFIG_DIR / "slurm_active_jobs.json"
MAX_NOTIFIED_IDS = 1000
# sacct states of a job that is not over yet
UNFINISHED_STATES = {"PENDING", "RUNNING", "REQUEUED", "RESIZING", "SUSPENDED", "CONFIGURING",
                     "COMPLETING", "STAGE_OUT", "SIGNALING", "REQUEUE_HOLD", "REQUEUE_FED", "STOPPED"}
FINISHED_ROLE = Qt.ItemDataRole.UserRole + 1
MAX_FINISHED_PER_SERVER = 500


# How the job list uses a wide window: columns packed to the left (the free room after the
# last one), spread over the whole width (the free room shared out as equal gaps, flush at
# both edges) or packed to the right (the free room before the first one).
# One choice for every job list, remembered.
COLUMN_MODES = ("packed", "spread", "right")
COLUMN_MODE_LABELS = {  # (full, short, icon only) texts, tooltip, menu entry
    "packed": (("⇤ Left", "⇤ Left", "⇤"), "Columns against the left edge", "Columns Aligned Left"),
    "spread": (("↔ Spread", "↔ Spread", "↔"), "Columns spread over the whole width, with equal gaps",
               "Columns Spread over the Width"),
    "right": (("⇥ Right", "⇥ Right", "⇥"), "Columns against the right edge, spaced as on the left",
              "Columns Aligned Right"),
}


class _ColumnModeNotifier(QObject):
    changed = pyqtSignal(str)


column_mode_notifier = _ColumnModeNotifier()


def column_mode() -> str:
    cfg = ConfigManager._shared  # never create one here (tests, early start)
    mode = cfg.settings.get("slurm_columns") if cfg is not None else None
    return mode if mode in COLUMN_MODES else "packed"


def set_column_mode(mode: str):
    if mode not in COLUMN_MODES:
        return
    cfg = ConfigManager.shared()
    cfg.settings["slurm_columns"] = mode
    cfg.save_settings()
    column_mode_notifier.changed.emit(mode)


def _load_json_dict(path) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_finished_store() -> Dict[str, List[Dict[str, Any]]]:
    return _load_json_dict(FINISHED_JOBS_FILE)


def _state_level(state: str) -> str:
    st = (state or "").upper()
    if st in ("COMPLETED", "CD"):
        return "success"
    if st in ("FAILED", "F", "CANCELLED", "CA", "TIMEOUT", "TO", "OUT_OF_MEMORY", "OOM", "NODE_FAIL", "NF",
              "BOOT_FAIL", "DEADLINE", "PREEMPTED"):
        return "error"
    return "info"


def _natural_key(text: str):
    """Numbers inside a text sort by value: job 9 before job 10, "a2" before "a10"."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t)
            for t in re.split(r"(\d+)", (text or "").casefold()) if t]


def _slurm_seconds(text: str) -> int:
    """squeue's elapsed time ("MM:SS", "HH:MM:SS" or "D-HH:MM:SS") in seconds; -1 if none."""
    text = (text or "").strip()
    days, _, rest = text.rpartition("-")
    try:
        secs = 0
        for part in rest.split(":"):
            secs = secs * 60 + int(part)
        return secs + (int(days) * 86400 if days else 0)
    except ValueError:
        return -1


# ----------------------------------------------------------------------------- job arrays
# squeue lists the waiting tasks of an array as one line, "500_[1-4]". When task 1 starts, the
# line turns into "500_[2-4]" plus "500_1": the old id is gone although nothing has ended.
_ARRAY_ID = re.compile(r"^(\d+)_(?:(\d+)|\[([^\]]*)\])$")


def array_tasks(job_id: str) -> Optional[Tuple[str, Optional[Set[int]]]]:
    """"500_[1-3,7%2]" -> ("500", {1, 2, 3, 7}), "500_4" -> ("500", {4}); None for other jobs.
    The set is None when squeue cut a long list short ("500_[1,3,5,...]")."""
    m = _ARRAY_ID.match(job_id or "")
    if m is None:
        return None
    base, single, expr = m.groups()
    if single is not None:
        return base, {int(single)}
    tasks: Set[int] = set()
    for part in expr.split("%")[0].split(","):
        r = re.match(r"^(\d+)(?:-(\d+)(?::(\d+))?)?$", part.strip())
        if r is None:
            return base, None
        first = int(r.group(1))
        tasks.update(range(first, int(r.group(2) or first) + 1, max(1, int(r.group(3) or 1))))
    return base, tasks


def _array_id(base: str, tasks: Iterable[int]) -> str:
    """The opposite of array_tasks: "500", {1, 2, 3, 7} -> "500_[1-3,7]"."""
    runs: List[List[int]] = []
    for t in sorted(tasks):
        if runs and t == runs[-1][1] + 1:
            runs[-1][1] = t
        else:
            runs.append([t, t])
    return f"{base}_[" + ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs) + "]"


def _is_task_group(job_id: str) -> bool:
    return "_[" in job_id


ARRAY_SPLIT_MAX = 20  # more tasks leaving the queue at once are followed as one group


def really_gone(gone: Dict[str, Dict[str, Any]], current: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """``gone`` (jobs whose id squeue no longer lists) without array tasks that are still in
    ``current`` under another id. What is left of an array line comes as its single tasks, or
    as one smaller group when there are many."""
    listed: Dict[str, Optional[Set[int]]] = {}
    for jid in current:
        arr = array_tasks(jid)
        if arr is not None:
            base, tasks = arr
            known = listed.get(base, set())
            listed[base] = None if tasks is None or known is None else known | tasks
    out: Dict[str, Dict[str, Any]] = {}
    for jid, job in gone.items():
        arr = array_tasks(jid)
        if arr is None or arr[0] not in listed and not _is_task_group(jid):
            out[jid] = job
            continue
        base, tasks = arr
        alive = listed.get(base, set())
        if tasks is None or alive is None:
            if base not in listed:
                out[jid] = job  # nothing of the array is listed any more
            continue
        left = tasks - alive
        if len(left) > ARRAY_SPLIT_MAX:
            new = _array_id(base, left)
            out[new] = job if new == jid else {**job, "id": new}
        else:
            for t in sorted(left):
                new = f"{base}_{t}"
                out[new] = job if new == jid else {**job, "id": new}
    return out


class _CycleButton(QPushButton):
    """Steps through a few texts: always as wide as the widest of them, so it never moves
    under the mouse while it is clicked again and again."""

    def __init__(self, choices, parent=None):
        super().__init__(parent)
        self.choices = choices  # [(full, short, icon only), ...]

    def sizeHint(self):
        hint = super().sizeHint()
        level = next((i for t in self.choices for i, x in enumerate(t) if x == self.text()), None)
        if level is None:
            return hint
        fm = self.fontMetrics()
        widest = max(fm.horizontalAdvance(t[level]) for t in self.choices)
        hint.setWidth(hint.width() + widest - fm.horizontalAdvance(self.text()))
        # The arrows come from a fallback font with taller lines: be as tall as the other
        # buttons, whose height follows the normal font.
        # (measured like QPushButton measures its text: fm.height() is a pixel short with some
        # fonts and sizes, e.g. DejaVu Sans 10 pt)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text_h = fm.size(Qt.TextFlag.TextShowMnemonic, "Refresh").height()
        plain = self.style().sizeFromContents(QStyle.ContentsType.CT_PushButton, opt,
                                              QSize(hint.width(), text_h), self)
        hint.setHeight(min(hint.height(), plain.height()))
        return hint


class JobDetailsDialog(QDialog):
    """Shows raw scontrol show job output for a selected SLURM job."""
    def __init__(self, job_id: str, details_text: str, parent=None):
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(f"ℹ️ SLURM Job Details: {job_id}")
        self.resize(700, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        lbl = QLabel(f"<b>SLURM scontrol details for Job ID {html.escape(str(job_id))}:</b>")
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
    detects completions/failures and opens a job's working folder. Jobs are
    deliberately not cancellable from here (use scancel in the terminal).
    """
    notification_requested = pyqtSignal(str, str)  # title, message
    # Jobs that ended while we were not connected: title, message, level ("success"/"error"/"info")
    away_report_requested = pyqtSignal(str, str, str)
    # One job finished while connected: title, message, level
    job_finished_notification = pyqtSignal(str, str, str)
    # A pending job started running while connected: title, message, level
    job_started_notification = pyqtSignal(str, str, str)
    open_folder_requested = pyqtSignal(str)  # remote path of a job's working directory
    analyze_folder_requested = pyqtSignal(str)  # plot the values of the job's output files
    open_terminal_requested = pyqtSignal(str)  # open the built-in SSH Terminal in that folder
    open_desktop_terminal_requested = pyqtSignal(str)  # open a desktop terminal in that folder

    COLS = ["Job ID", "Name", "Partition", "User", "State", "Time", "Nodes", "Reason / NodeList"]

    def __init__(self, sftp_connection, parent=None):
        super().__init__(parent)
        self.conn = sftp_connection
        self._prev_jobs: Dict[str, Dict[str, str]] = {}
        self._active: List[Dict[str, str]] = []
        self._finished: Dict[str, Dict[str, Any]] = {}  # job id -> job, oldest first
        self._origin = ""  # user@host:port of the cluster the finished list belongs to
        self._baseline: Optional[Dict[str, Any]] = None  # last squeue saved for this server
        self._first_refresh = False
        self._notified: List[str] = []  # job ids already announced (never announce twice)
        # Jobs missing from squeue whose end sacct has not confirmed yet (still shown as active)
        self._unconfirmed: Dict[str, Dict[str, str]] = {}
        self._gone_misses: Dict[str, int] = {}  # job id -> listings missed with no sacct answer
        self._checking: set = set()  # job ids with a sacct lookup running
        self._is_refreshing = False
        self._refresh_no = 0  # tells a slow refresh's notice from a later refresh
        self._conn_gen = 0
        self._last_active_sig = None
        self._last_active_saved_at = 0.0
        # Clicked column title: (column, Qt.SortOrder), or None for squeue's own order
        self._sort: Optional[tuple] = None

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
        self.ctrl_bar = ctrl_bar  # SlurmSwitcher puts its "which computer" switch first

        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("paneSubtitle")
        self.header = ShrinkingBar(self, ctrl_bar, self.lbl_status)  # texts shrink when narrow
        self.header.set_status("SLURM Jobs: Not connected")
        ctrl_bar.addWidget(self.lbl_status, 1)  # (takes the free room between the buttons)
        ctrl_bar.addStretch()  # (the free room while the status text is hidden)
        lbl = self.header.set_label

        self.chk_auto = QCheckBox()
        lbl(self.chk_auto, "Auto-refresh (15s)", "Auto (15s)", "Auto")
        self.chk_auto.setToolTip("Refresh the job list every 15 seconds")
        self.chk_auto.setChecked(True)
        self.chk_auto.toggled.connect(self._toggle_auto_refresh)
        ctrl_bar.addWidget(self.chk_auto)

        # Column layout: each click steps left -> spread -> right -> left
        self.btn_layout = _CycleButton([COLUMN_MODE_LABELS[k][0] for k in COLUMN_MODES])
        self.btn_layout.clicked.connect(self._cycle_column_mode)
        ctrl_bar.addWidget(self.btn_layout)
        self._sync_layout_button()

        self.btn_refresh = QPushButton()
        self.btn_refresh.setToolTip("Refresh the job list now")
        lbl(self.btn_refresh, "🔄 Refresh", "🔄 Refresh", "🔄")
        self.btn_refresh.clicked.connect(self.refresh_jobs)
        ctrl_bar.addWidget(self.btn_refresh)

        self.btn_folder = QPushButton()
        lbl(self.btn_folder, "📂 Go to Job Folder", "📂 Job Folder", "📂")
        self.btn_folder.setToolTip("Open the selected job's working directory in the remote pane")
        self.btn_folder.clicked.connect(self._open_selected_job_folder)
        ctrl_bar.addWidget(self.btn_folder)

        self.btn_term = QPushButton()
        lbl(self.btn_term, "💻 SSH Terminal", "💻 SSH", "💻")
        self.btn_term.setToolTip("Open the built-in SSH Terminal in the selected job's folder")
        self.btn_term.clicked.connect(lambda: self._with_selected_workdir(self.open_terminal_requested.emit))
        ctrl_bar.addWidget(self.btn_term)

        self.btn_desktop_term = QPushButton()
        lbl(self.btn_desktop_term, "🖥️ Desktop Terminal", "🖥️ Desktop", "🖥️")
        self.btn_desktop_term.setToolTip("Open a desktop terminal (SSH) in the selected job's folder")
        self.btn_desktop_term.clicked.connect(
            lambda: self._with_selected_workdir(self.open_desktop_terminal_requested.emit))
        ctrl_bar.addWidget(self.btn_desktop_term)

        self.btn_details = QPushButton()
        self.btn_details.setToolTip("Details of the selected job")
        lbl(self.btn_details, "ℹ Details", "ℹ Details", "ℹ")
        self.btn_details.clicked.connect(self._show_selected_details)
        ctrl_bar.addWidget(self.btn_details)

        self.btn_clear_finished = QPushButton()
        lbl(self.btn_clear_finished, "🧹 Clear Finished", "🧹 Clear", "🧹")
        self.btn_clear_finished.setToolTip("Remove all finished jobs from this list")
        self.btn_clear_finished.clicked.connect(self._clear_finished)
        ctrl_bar.addWidget(self.btn_clear_finished)


        self.header.same_width(self.btn_layout, self.btn_refresh, self.btn_folder, self.btn_term,
                               self.btn_desktop_term, self.btn_details, self.btn_clear_finished)
        layout.addLayout(ctrl_bar)

        # Jobs Table
        self.table = QTableWidget()
        # one more, empty column: shown before Job ID, it takes the free room when the columns
        # are lined up to the right (logical index last, so every other index stays the same)
        self.table.setColumnCount(len(self.COLS) + 1)
        self.table.setHorizontalHeaderLabels(self.COLS + [""])
        hdr = self.table.horizontalHeader()
        hdr.setDefaultAlignment(self.ALIGN)  # titles line up with the texts below
        # Columns fit their texts (Name up to a limit, then cut off with …); the free room of a
        # wide window goes after the last column, or before the first one ("Align Right")
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        self._laying_out = False
        self._manual_columns = False  # the user dragged a column: keep their widths
        hdr.sectionResized.connect(self._on_section_resized)
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._show_header_menu)
        # Clicking a column title sorts by it: ascending, descending, then back to squeue's order
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(False)
        hdr.sectionClicked.connect(self._on_header_clicked)
        self.SPACER = len(self.COLS)
        hdr.moveSection(self.SPACER, 0)
        hdr.setSectionHidden(self.SPACER, True)
        self.table.viewport().installEventFilter(self)  # its width also changes with scroll bars
        column_mode_notifier.changed.connect(self._on_column_mode_changed)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        vh = self.table.verticalHeader()
        vh.setVisible(False)  # no row-number column, like the other lists
        vh.setDefaultSectionSize(28)
        self.table.itemDoubleClicked.connect(lambda item: self._show_selected_details())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        layout.addWidget(self.table)
        sc = QShortcut(QKeySequence("Delete"), self.table)
        sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        sc.activated.connect(self._remove_selected_finished)
        self._update_clear_button()

    # ----------------------------------------------------------- finished jobs
    def _site_origin(self) -> str:
        site = getattr(self.conn, "current_site_info", None) or {}
        return f"{site.get('username', '')}@{site.get('host', '')}:{site.get('port', 22) or 22}"

    def _load_finished(self):
        self._origin = self._site_origin()
        jobs = _load_finished_store().get(self._origin, [])
        self._finished = {str(j.get("id")): j for j in jobs if isinstance(j, dict) and j.get("id")}
        base = _load_json_dict(ACTIVE_JOBS_FILE).get(self._origin)
        self._baseline = base if isinstance(base, dict) else None
        self._notified = [str(x) for x in (self._baseline or {}).get("notified", [])][-MAX_NOTIFIED_IDS:]
        self._unconfirmed = {}
        self._gone_misses = {}
        self._first_refresh = True
        self._last_active_sig = None
        self._last_active_saved_at = 0.0

    def _save_active(self, current_jobs: Dict[str, Dict[str, str]], force: bool = False):
        """Remember what squeue showed just now (and when) for the next connection."""
        if not self._origin:
            return
        notified_tail = self._notified[-MAX_NOTIFIED_IDS:]
        sig = (
            self._origin,
            tuple(sorted((k, v.get("state", ""), v.get("workdir", "")) for k, v in current_jobs.items())),
            tuple(notified_tail),
        )
        now = time.monotonic()
        if not force and sig == self._last_active_sig and (now - self._last_active_saved_at) < 60.0:
            return  # unchanged within the last minute: avoid fsync on the GUI thread every 15s
        store = _load_json_dict(ACTIVE_JOBS_FILE)
        store[self._origin] = {
            "seen_at": time.time(),
            "jobs": current_jobs,
            "notified": notified_tail,
        }
        try:
            _atomic_write_json(ACTIVE_JOBS_FILE, store)
            self._last_active_sig = sig
            self._last_active_saved_at = now
        except Exception:
            pass

    def _tracked_jobs(self) -> Dict[str, Dict[str, str]]:
        """Jobs to remember as active: the last squeue plus those whose end is unconfirmed."""
        return {**self._unconfirmed, **self._prev_jobs}

    def _remember_notified(self, jid: str):
        if jid not in self._notified:
            self._notified.append(jid)

    def _save_finished(self, added=(), removed=()):
        """Write only what changed: another window or tab on the same server has its own copy
        of the list, and must not bring back jobs removed here (or drop jobs added here)."""
        if not self._origin:
            return
        store = _load_finished_store()
        saved = {str(j.get("id")): j for j in store.get(self._origin, []) if isinstance(j, dict) and j.get("id")}
        for jid in removed:
            saved.pop(jid, None)
        for job in added:
            saved.pop(job["id"], None)
            saved[job["id"]] = job
        jobs = list(saved.values())[-MAX_FINISHED_PER_SERVER:]
        if jobs:
            store[self._origin] = jobs
        else:
            store.pop(self._origin, None)
        try:
            _atomic_write_json(FINISHED_JOBS_FILE, store)
        except Exception:
            pass

    SACCT_BATCH = 200  # job ids per sacct command (keeps the command line short)
    ANNOUNCE_EACH = 5  # more jobs ending at once get one summary notification

    def _job_left_queue(self, jobs: List[Dict[str, str]]):
        """squeue no longer lists these jobs. That alone does not prove they ended: a slow or
        restarting controller can leave a running job out of one answer. So ask sacct first,
        and only call a job finished once sacct says it is over. Without accounting (sacct
        gives nothing) the job must be missing from two listings in a row.

        One sacct command answers for all of them: a job array ending at once used to start
        one command (and one SSH channel) per job, more than the server allows at a time."""
        ask = []
        for job in jobs:
            jid = job["id"]
            # Kept as "unconfirmed" (shown and saved as active) until sacct answers: if the
            # answer never comes (connection lost, app closed) the next connection still knows
            # the job was running and reports how it ended
            self._unconfirmed.setdefault(jid, job)
            if jid not in self._checking:
                self._checking.add(jid)
                ask.append(job)
        if not ask:
            return
        origin = self._origin
        gen = self._conn_gen
        ids = [j["id"] for j in ask]
        # a group of array tasks is asked for by the array's own number
        asked = list(dict.fromkeys(i.split("_")[0] if _is_task_group(i) else i for i in ids))

        def work():
            outs = []
            for i in range(0, len(asked), self.SACCT_BATCH):
                part = ",".join(asked[i:i + self.SACCT_BATCH])
                # (no "2>/dev/null": csh / tcsh as login shell does not know it, and stderr
                # comes separately anyway)
                cmd = f"sacct -j {shlex.quote(part)} -X -n -P -o JobID,State,Elapsed"
                _code, out, _err = self.conn.exec_command(cmd, timeout=20)
                outs.append(out or "")
            return "\n".join(outs)

        def done(out):
            if gen != self._conn_gen or self._origin != origin or not self.conn.is_connected:
                return  # disconnected or switched server meanwhile (do not touch newer connection's _checking)
            self._checking.difference_update(ids)
            rows: Dict[str, List[str]] = {}
            for line in (out or "").splitlines():
                parts = [p.strip() for p in line.strip().split("|")]
                if len(parts) >= 2 and parts[0]:
                    rows.setdefault(parts[0], parts[1:])
            ended = []
            for job in ask:
                jid = job["id"]
                if jid in self._prev_jobs:
                    self._unconfirmed.pop(jid, None)
                    continue  # back in squeue meanwhile: it never ended
                row = self._sacct_row(rows, jid)
                state = row[0].split()[0] if row and row[0] else ""  # "CANCELLED by 123"
                elapsed = row[1] if row and len(row) > 1 else ""
                if state.upper() in UNFINISHED_STATES:
                    self._gone_misses.pop(jid, None)
                    self._unconfirmed[jid] = job  # still alive: look again on the next refresh
                    continue
                if not state:
                    misses = self._gone_misses.get(jid, 0) + 1
                    if misses < 2:
                        self._gone_misses[jid] = misses
                        self._unconfirmed[jid] = job
                        continue
                self._gone_misses.pop(jid, None)
                self._unconfirmed.pop(jid, None)
                ended.append((job, state or "FINISHED", elapsed))
            if ended:
                self._finish_jobs(ended)
            else:
                self._render()

        def failed(_msg):
            # Transient SSH/timeout error: do not increment _gone_misses or falsely mark finished
            if gen == self._conn_gen and self._origin == origin:
                self._checking.difference_update(ids)

        run_async(work, on_result=done, on_error=failed, owner=self)

    @staticmethod
    def _sacct_row(rows: Dict[str, List[str]], jid: str) -> Optional[List[str]]:
        """sacct's [state, elapsed] for ``jid``. Array tasks may be reported in groups cut
        differently from squeue's; for a group the state that matters most counts."""
        row = rows.get(jid) or next((v for k, v in rows.items() if k.startswith(jid + "_")), None)
        arr = array_tasks(jid)
        if row or arr is None:
            return row
        hits = []
        for k, v in rows.items():
            other = array_tasks(k)
            if (v and v[0] and other is not None and other[0] == arr[0]
                    and (arr[1] is None or other[1] is None or arr[1] & other[1])):
                hits.append(v)
        if not hits:
            return None

        def weight(v):
            state = v[0].split()[0].upper()
            return 0 if state in UNFINISHED_STATES else (2 if state == "COMPLETED" else 1)
        best = min(hits, key=weight)
        return [best[0]] if _is_task_group(jid) else best  # (one task's time says nothing about a group)

    def _finish_job(self, job: Dict[str, str], state: str, elapsed: str = ""):
        self._finish_jobs([(job, state, elapsed)])

    def _finish_jobs(self, ended):
        """Moves ``ended`` [(job, state, elapsed)] to the finished list: one save, one redraw."""
        added = []
        for job, state, elapsed in ended:
            done = dict(job)
            done["state"] = state
            if elapsed:
                done["time"] = elapsed
            done["finished_at"] = time.time()
            self._finished.pop(done["id"], None)
            self._finished[done["id"]] = done
            added.append(done)
        self._save_finished(added=added)
        self._render()
        new = [d for d in added if d["id"] not in self._notified]
        if not new:
            return
        for d in new:
            self._remember_notified(d["id"])
        self._save_active(self._tracked_jobs())
        if len(new) <= self.ANNOUNCE_EACH:
            for d in new:
                self._announce_finished(d)
            return
        counts: Dict[str, int] = {}
        for d in new:
            counts[d["state"]] = counts.get(d["state"], 0) + 1
        summary = ", ".join(f"{c} {st.lower()}" for st, c in sorted(counts.items(), key=lambda x: -x[1]))
        lines = [f"{d['id']}  {d.get('name') or ''}  —  {d['state']}" for d in new[-8:][::-1]]
        if len(new) > 8:
            lines.append(f"…and {len(new) - 8} more")
        title = f"{len(new)} SLURM jobs finished"
        msg = f"{summary}\n\n" + "\n".join(lines)
        levels = {_state_level(d["state"]) for d in new}
        level = "error" if "error" in levels else ("success" if levels == {"success"} else "info")
        self.job_finished_notification.emit(title, msg, level)
        self.notification_requested.emit(title, msg)
        self._send_system_notification(title, msg)

    def _announce_all_started(self, jobs: List[Dict[str, str]]):
        if len(jobs) <= self.ANNOUNCE_EACH:
            for job in jobs:
                self._announce_started(job)
            return
        title = f"{len(jobs)} SLURM jobs started"
        lines = [f"{j['id']}  {j.get('name') or ''}" for j in jobs[:8]]
        if len(jobs) > 8:
            lines.append(f"…and {len(jobs) - 8} more")
        msg = "\n".join(lines)
        self.job_started_notification.emit(title, msg, "info")
        self.notification_requested.emit(title, msg)
        self._send_system_notification(title, msg)

    def _announce_started(self, job: Dict[str, str]):
        """A job we saw waiting in the queue has started running."""
        jid = job["id"]
        name = job.get("name") or jid
        title = f"SLURM job {jid} started"
        msg = f"Job {jid} ({name}) is now running"
        if job.get("partition"):
            msg += f" on partition {job['partition']}"
        if job.get("reason"):  # for a running job squeue's %R is the node list
            msg += f"  ·  {job['reason']}"
        if job.get("workdir"):
            msg += f"\n{job['workdir']}"
        self.job_started_notification.emit(title, msg, "info")
        self.notification_requested.emit(title, msg)
        self._send_system_notification(title, msg)

    def _announce_finished(self, job: Dict[str, Any]):
        jid = job["id"]
        state = job.get("state", "FINISHED")
        name = job.get("name") or jid
        title = f"SLURM job {jid} finished" + ("" if state == "FINISHED" else f": {state}")
        msg = f"Job {jid} ({name})" + (f"  ·  {job['time']}" if job.get("time") else "")
        if job.get("workdir"):
            msg += f"\n{job['workdir']}"
        self.job_finished_notification.emit(title, msg, _state_level(state))
        self.notification_requested.emit(title, msg)
        self._send_system_notification(title, msg)

    # ----------------------------------------------------------- finished while away
    def _report_jobs_finished_while_away(self, current_jobs: Dict[str, Dict[str, str]]):
        """On the first listing after connecting: which jobs ended since we last looked?
        Jobs we saw running last time and that are gone now, plus (if SLURM accounting is
        on) every job of ours that ended since then, even ones submitted from a terminal."""
        base = self._baseline or {}
        seen_at = base.get("seen_at")
        if not seen_at:
            self._save_active(current_jobs)
            return  # first connection to this server: nothing to compare with
        skip = set(current_jobs) | set(self._finished) | set(self._notified)
        gone = {jid: dict(j) for jid, j in (base.get("jobs") or {}).items()
                if isinstance(j, dict) and jid not in skip}
        gone = {jid: j for jid, j in really_gone(gone, current_jobs).items() if jid not in skip}
        # groups of array tasks: tasks sacct tells about one by one are taken out of them
        groups = {jid: set(array_tasks(jid)[1] or ()) for jid in gone if _is_task_group(jid)}
        since_epoch = int(float(seen_at)) - 120  # a little overlap for clock differences
        origin = self._origin
        gen = self._conn_gen
        # Format the start time in the cluster's own clock/time zone, then ask sacct
        # Wrapped in `sh -c` so POSIX `$()` works even when the remote login shell is csh/tcsh.
        inner = (f'S=$(date -d @{since_epoch} +%Y-%m-%dT%H:%M:%S 2>/dev/null) || exit 3; echo "SINCE=$S"; '
                 f'sacct -u "$USER" -X -n -P -S "$S" -o JobID,JobName%200,State,Elapsed,End,WorkDir 2>/dev/null '
                 f'|| sacct -u "$USER" -X -n -P -S "$S" -o JobID,JobName%200,State,Elapsed,End 2>/dev/null')
        cmd = "sh -c " + shlex.quote(inner)

        def work():
            _code, out, _err = self.conn.exec_command(cmd, timeout=20)
            return out

        def done(out):
            if gen != self._conn_gen or origin != self._origin or not self.conn.is_connected:
                return
            since = ""
            for line in out.splitlines():
                line = line.strip()
                if line.startswith("SINCE="):
                    since = line[6:]
                    continue
                parts = line.split("|")
                if len(parts) < 5:
                    continue
                jid, name, state, elapsed, end = (p.strip() for p in parts[:5])
                workdir = parts[5].strip() if len(parts) > 5 else ""
                state = state.split()[0] if state else ""
                arr = array_tasks(jid)
                for g, tasks in list(groups.items()) if arr else ():
                    if g == jid:
                        del groups[g]  # told about as a whole: handled like any job below
                    elif g.split("_")[0] == arr[0]:
                        tasks -= arr[1] or tasks
                if not jid or jid in skip:
                    continue
                if state.upper() in UNFINISHED_STATES:
                    gone.pop(jid, None)  # missing from squeue but sacct says it is still going
                    continue
                if since and end and end[:1].isdigit() and end < since:
                    continue  # ended before we last looked
                job = gone.get(jid, {"id": jid, "name": name, "partition": "", "user": "", "nodes": "",
                                     "reason": "", "workdir": workdir})
                job.update({"state": state or "FINISHED", "time": elapsed or job.get("time", "")})
                if workdir and not job.get("workdir"):
                    job["workdir"] = workdir
                job["_end"] = end
                gone[jid] = job
            for g, tasks in groups.items():
                job = gone.pop(g, None)
                if job is not None and tasks:
                    left = _array_id(g.split("_")[0], tasks)
                    gone[left] = {**job, "id": left}
            finish(gone)

        def finish(jobs: Dict[str, Dict[str, Any]]):
            if gen != self._conn_gen or origin != self._origin or not self.conn.is_connected:
                return
            # Re-filter against current live state in case another refresh completed while sacct ran
            already = set(self._prev_jobs) | set(self._finished) | set(self._notified)
            jobs = {jid: j for jid, j in jobs.items() if jid not in already}
            if not jobs:
                self._save_active(self._tracked_jobs(), force=True)
                return
            items = []
            for jid, job in jobs.items():
                job = dict(job)
                end = job.pop("_end", "")
                job.setdefault("state", "FINISHED")
                if job["state"].upper() in UNFINISHED_STATES:
                    job["state"] = "FINISHED"  # squeue state from last time; how it ended is unknown
                try:
                    job["finished_at"] = time.mktime(time.strptime(end, "%Y-%m-%dT%H:%M:%S"))
                except (TypeError, ValueError):
                    job["finished_at"] = time.time()
                job["away"] = True
                items.append(job)
            items.sort(key=lambda j: j["finished_at"])
            for job in items:
                self._finished.pop(job["id"], None)
                self._finished[job["id"]] = job
                self._remember_notified(job["id"])
            self._save_finished(added=items)
            self._save_active(self._tracked_jobs())
            self._render()

            n = len(items)
            counts: Dict[str, int] = {}
            for j in items:
                counts[j["state"]] = counts.get(j["state"], 0) + 1
            summary = ", ".join(f"{c} {st.lower()}" for st, c in sorted(counts.items(), key=lambda x: -x[1]))
            lines = []
            for j in items[-8:][::-1]:
                t = f"  ·  {j['time']}" if j.get("time") else ""
                lines.append(f"{j['id']}  {j.get('name') or ''}  —  {j['state']}{t}")
            if n > 8:
                lines.append(f"…and {n - 8} more")
            title = f"{n} SLURM job{'s' if n != 1 else ''} finished while you were away"
            msg = f"{summary}\n\n" + "\n".join(lines)
            levels = {_state_level(j["state"]) for j in items}
            level = "error" if "error" in levels else ("success" if levels == {"success"} else "info")
            self.away_report_requested.emit(title, msg, level)
            self.notification_requested.emit(title, msg)
            self._send_system_notification(title, msg)

        # Without accounting (sacct missing/disabled) the jobs seen last time are still reported
        run_async(work, on_result=done, on_error=lambda _m: finish(gone), owner=self)

    def _remove_selected_finished(self):
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if item is None or not item.data(FINISHED_ROLE):
            return
        self._finished.pop(item.text(), None)
        self._save_finished(removed=[item.text()])
        self._render()

    def _clear_finished(self):
        if not self._finished:
            return
        # Refreshing goes on behind the question: only remove the jobs it is about
        jids, origin = list(self._finished), self._origin
        reply = QMessageBox.question(
            self, "Clear finished jobs", f"Remove {len(jids)} finished job(s) from this list?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes or origin != self._origin:
            return
        for jid in jids:
            self._finished.pop(jid, None)
        self._save_finished(removed=jids)
        self._render()

    def _update_clear_button(self):
        self.btn_clear_finished.setEnabled(bool(self._finished))

    def set_connected_state(self, connected: bool):
        self._conn_gen += 1
        self._is_refreshing = False
        self.btn_refresh.setEnabled(True)
        self._checking.clear()  # lookups of the old connection never report back (also on auto reconnect)
        if connected:
            self._load_finished()
            self._active = []
            self._render()
            self.header.set_status("SLURM Jobs: Ready")
            if self.chk_auto.isChecked():
                self._timer.start()
            self.refresh_jobs()
        else:
            self._timer.stop()
            self.header.set_status("SLURM Jobs: Not connected")
            self.table.setRowCount(0)
            self._prev_jobs.clear()
            self._active = []
            self._finished = {}
            self._unconfirmed = {}
            self._gone_misses = {}
            self._origin = ""
            self._update_clear_button()

    def _toggle_auto_refresh(self, checked: bool):
        if checked and self.conn.is_connected:
            self._timer.start()
        else:
            self._timer.stop()

    def _on_timer(self):
        if self.conn.is_connected:
            self.refresh_jobs()

    SQUEUE_TIMEOUT = 60  # seconds: a busy cluster may need far longer than usual to answer
    SLOW_NOTICE_MS = 5000  # after this long without an answer, say that we are still waiting

    def refresh_jobs(self):
        if not self.conn.is_connected or self._is_refreshing:
            return

        self._is_refreshing = True
        self._refresh_no += 1
        refresh_no = self._refresh_no
        self.btn_refresh.setEnabled(False)
        gen = self._conn_gen
        origin = self._origin

        # No "2>&1": csh / tcsh as login shell takes the 2 for a user name and writes a file "1"
        cmd = "squeue -u $USER -o '%i|%j|%P|%u|%T|%M|%D|%R|%Z'"

        def work():
            code, out, err = self.conn.exec_command(cmd, timeout=self.SQUEUE_TIMEOUT)
            return code, out.strip(), err.strip()

        def done(res):
            if gen != self._conn_gen or origin != self._origin or not self.conn.is_connected:
                return
            self._is_refreshing = False
            self.btn_refresh.setEnabled(True)
            code, out, err = res
            self._parse_and_display_jobs(f"{out}\n{err}" if err else out, exit_code=code)

        def failed(msg):
            if gen != self._conn_gen or origin != self._origin or not self.conn.is_connected:
                return
            self._is_refreshing = False
            self.btn_refresh.setEnabled(True)
            if "timed out" in msg.lower():
                self.header.set_status(
                    f"SLURM Jobs: no answer from the cluster within {self.SQUEUE_TIMEOUT} s (will retry)")
            else:
                self.header.set_status(f"SLURM Jobs: Error querying cluster ({msg})")

        def still_waiting():
            if self._is_refreshing and refresh_no == self._refresh_no and gen == self._conn_gen:
                self.header.set_status("SLURM Jobs: the cluster is slow, still waiting for its answer…")

        call_later(self, self.SLOW_NOTICE_MS, still_waiting)
        run_async(work, on_result=done, on_error=failed, owner=self)

    def _parse_and_display_jobs(self, raw_output: str, exit_code: int = 0):
        lines = [line.strip() for line in raw_output.splitlines() if line.strip()]
        current_jobs: Dict[str, Dict[str, str]] = {}

        low = raw_output.lower()
        if "command not found" in low:
            self.header.set_status("SLURM is not installed on this remote host.")
            self._active = []
            self._prev_jobs.clear()
            self._render(status=False)
            return
        if exit_code != 0 or ("slurm_load_jobs" in low and "error" in low):
            # squeue failed (controller busy, timeout, ...): its listing cannot be trusted, so
            # keep the list as it was and do not mark any job finished
            self.header.set_status("SLURM Jobs: the cluster did not answer (will retry)")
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
        for jid in current_jobs:
            self._unconfirmed.pop(jid, None)
            self._gone_misses.pop(jid, None)
        gone = {jid: info for jid, info in self._prev_jobs.items() if jid not in current_jobs}
        for jid, info in self._unconfirmed.items():
            gone.setdefault(jid, info)
        gone = {jid: info for jid, info in really_gone(gone, current_jobs).items() if jid not in self._finished}
        for jid in [j for j in self._unconfirmed if j not in gone]:
            self._unconfirmed.pop(jid)  # an array group now followed under another id
            self._gone_misses.pop(jid, None)
        waiting = [array_tasks(jid) for jid, info in self._prev_jobs.items()
                   if _is_task_group(jid) and info.get("state") in ("PENDING", "CONFIGURING")]
        waiting = {arr[0]: arr[1] for arr in waiting if arr is not None}
        started = []
        for jid, job in current_jobs.items():
            if job["state"] != "RUNNING":
                continue
            arr = array_tasks(jid)
            if jid in self._prev_jobs:
                if self._prev_jobs[jid].get("state", "") in ("PENDING", "CONFIGURING"):
                    started.append(job)
            elif arr is not None and arr[0] in waiting:
                tasks = waiting[arr[0]]
                if tasks is None or (arr[1] and arr[1] <= tasks):
                    started.append(job)
        self._announce_all_started(started)

        first, self._first_refresh = self._first_refresh, False
        self._prev_jobs = current_jobs
        if gone:
            # finished only once sacct confirms it (asked after _prev_jobs is the new listing:
            # an answer that comes at once must not find the job "back in squeue")
            self._job_left_queue(list(gone.values()))
        self._active = data_lines
        requeued = [jid for jid in current_jobs if jid in self._finished]
        for jid in requeued:  # a requeued job is active again
            self._finished.pop(jid, None)
        if requeued:
            self._save_finished(removed=requeued)
        if not first:
            # on the first listing the away report saves it; unconfirmed jobs are kept so a
            # restart still checks how they ended
            self._save_active({**self._unconfirmed, **current_jobs})
        self._render()
        if first:
            self._report_jobs_finished_while_away(current_jobs)

    def _render(self, status: bool = True):
        active = list(self._active)
        active_ids = {j["id"] for j in active}
        # missing from the last squeue but not confirmed over: keep showing it as it was
        active += [j for jid, j in self._unconfirmed.items() if jid not in active_ids and jid not in self._finished]
        active_ids = {j["id"] for j in active}
        finished = [j for jid, j in reversed(list(self._finished.items())) if jid not in active_ids]
        if self._sort is not None:  # active jobs stay above the finished ones
            col, order = self._sort
            desc = order == Qt.SortOrder.DescendingOrder
            active.sort(key=lambda j: self._sort_key(j, col, False), reverse=desc)
            finished.sort(key=lambda j: self._sort_key(j, col, True), reverse=desc)
        rows = [(j, False) for j in active] + [(j, True) for j in finished]
        muted = QColor(theme.current()["text_muted"])
        cur = self.table.currentRow()
        cur_id = self.table.item(cur, 0).text() if cur >= 0 and self.table.item(cur, 0) else None
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for row, (job, is_finished) in enumerate(rows):
                id_item = QTableWidgetItem(job["id"])
                id_item.setData(FINISHED_ROLE, is_finished)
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
                elif state in ("FAILED", "F", "CANCELLED", "CA", "TIMEOUT", "TO", "OUT_OF_MEMORY", "NODE_FAIL"):
                    state_item.setForeground(QColor("#d32f2f"))
                elif is_finished:
                    state_item.setForeground(muted)
                self.table.setItem(row, 4, state_item)

                self.table.setItem(row, 5, QTableWidgetItem(job.get("time", "")))
                self.table.setItem(row, 6, QTableWidgetItem(job.get("nodes", "")))
                if is_finished:
                    when = time.strftime("%d.%m %H:%M", time.localtime(job.get("finished_at") or 0))
                    self.table.setItem(row, 7, QTableWidgetItem(f"Finished {when}"))
                    for c in (0, 1, 2, 3, 5, 6, 7):
                        it = self.table.item(row, c)
                        it.setForeground(muted)
                        it.setToolTip(it.toolTip() or "Finished job: kept until you remove it (Delete key)")
                else:
                    self.table.setItem(row, 7, QTableWidgetItem(job.get("reason", "")))
                for c in range(len(self.COLS)):
                    self.table.item(row, c).setTextAlignment(self.ALIGN)
                # the empty column before Job ID ("Align Right") is part of the row too:
                # double-click and right-click work there like on the texts
                spacer = QTableWidgetItem("")
                spacer.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(row, self.SPACER, spacer)
                if job["id"] == cur_id:
                    self.table.selectRow(row)
        finally:
            self.table.setUpdatesEnabled(True)
        self._layout_columns()

        self._update_clear_button()
        if status:
            text = f"SLURM Jobs: {len(active)} active job(s)"
            if finished:
                text += f" · {len(finished)} finished"
            self.header.set_status(text)

    @staticmethod
    def _sort_key(job: Dict[str, Any], col: int, is_finished: bool):
        if col == 5:
            return _slurm_seconds(job.get("time", ""))
        if col == 6:
            nodes = (job.get("nodes") or "").strip()
            return int(nodes) if nodes.isdigit() else -1
        if col == 7 and is_finished:  # shown as "Finished <when>"
            return [(0, int(job.get("finished_at") or 0), "")]
        field = ("id", "name", "partition", "user", "state", "time", "nodes", "reason")[col]
        return _natural_key(str(job.get(field, "")))

    def _on_header_clicked(self, col: int):
        if col == self.SPACER or col >= len(self.COLS):
            self._sync_sort_indicator()
            return
        asc, desc = Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder
        if self._sort is None or self._sort[0] != col:
            self._sort = (col, asc)
        elif self._sort[1] == asc:
            self._sort = (col, desc)
        else:
            self._sort = None  # third click: back to squeue's order
        self._sync_sort_indicator()
        self._render(status=False)

    def _sync_sort_indicator(self):
        # (Qt flips the arrow itself on a click; this sets it to what the list really shows)
        hdr = self.table.horizontalHeader()
        if self._sort is None:
            hdr.setSortIndicatorShown(False)
        else:
            hdr.setSortIndicator(*self._sort)
            hdr.setSortIndicatorShown(True)

    NAME_MAX_WIDTH = 360
    NAME_MIN_WIDTH = 80
    ALIGN = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter  # every column, every layout

    def _layout_columns(self):
        """Size the columns to their texts (the same widths in every layout).
        Left: the last column takes what is left (Qt's stretch-last-section). Spread: the free
        room is shared out as equal gaps after each column but the last, which is aligned to the
        right edge. Right: the empty column before Job ID takes the free room.
        A narrow list cuts the names short first; every title stays whole (else it scrolls)."""
        hdr = self.table.horizontalHeader()
        n = len(self.COLS)
        mode = column_mode()
        right = mode == "right"
        view_w = self.table.viewport().width()
        self._laying_out = True
        try:
            want = self._wanted_widths()
            over = sum(want) - view_w
            if over > 0:  # long names give way first (cut off with …)
                want[1] = max(self.NAME_MIN_WIDTH, want[1] - over)
            if mode == "spread" and over < 0:
                want = [w + (-over) // (n - 1) for w in want[:-1]] + want[-1:]
            if not self._manual_columns:
                for c in range(n - 1):
                    if hdr.sectionSize(c) != want[c]:
                        hdr.resizeSection(c, want[c])
            # the last column fills the room left, but never gets narrower than its title
            room = view_w - sum(hdr.sectionSize(c) for c in range(n - 1))
            stretch = not right and room >= want[-1]
            hdr.setStretchLastSection(stretch)
            if not stretch:
                last = want[-1] if not self._manual_columns else max(hdr.sectionSize(n - 1), want[-1])
                if hdr.sectionSize(n - 1) != last:
                    hdr.resizeSection(n - 1, last)
            free = view_w - sum(hdr.sectionSize(c) for c in range(n))
            hdr.setSectionHidden(self.SPACER, not right or free <= 0)
            if right and free > 0 and hdr.sectionSize(self.SPACER) != free:
                hdr.resizeSection(self.SPACER, free)
        finally:
            self._laying_out = False

    def _wanted_widths(self) -> List[int]:
        hdr = self.table.horizontalHeader()
        n = len(self.COLS)
        titles = [hdr.sectionSizeHint(c) for c in range(n)]
        if hdr.isSortIndicatorShown():
            # Qt makes room for the sort arrow in every title; only the sorted column shows it
            hdr.setSortIndicatorShown(False)
            bare = [hdr.sectionSizeHint(c) for c in range(n)]
            hdr.setSortIndicatorShown(True)
            arrow = hdr.sortIndicatorSection()
            titles = [t if c == arrow else b for c, (t, b) in enumerate(zip(titles, bare))]
        want = []
        for c in range(n):
            w = max(self.table.sizeHintForColumn(c), titles[c]) + 16
            if c == 1:
                w = min(max(w, self.NAME_MIN_WIDTH), self.NAME_MAX_WIDTH)
            want.append(w)
        return want

    def _on_section_resized(self, index: int, _old: int, _new: int):
        # Qt itself resizes the last column (it stretches) and _layout_columns() the empty
        # one; any other change is the user's
        if self._laying_out or index == self.SPACER:
            return
        if index == len(self.COLS) - 1 and column_mode() != "right":
            return
        self._manual_columns = True
        if column_mode() == "right":
            QTimer.singleShot(0, self._layout_columns)  # the free room before Job ID follows

    def _sync_layout_button(self):
        mode = column_mode()
        texts, tip, _menu = COLUMN_MODE_LABELS[mode]
        nxt = COLUMN_MODES[(COLUMN_MODES.index(mode) + 1) % len(COLUMN_MODES)]
        self.header.set_label(self.btn_layout, *texts)
        self.btn_layout.setToolTip(f"{tip}\nClick: {COLUMN_MODE_LABELS[nxt][2].lower().replace('columns ', '')}"
                                   "\n(right-click the column titles for all layouts)")

    def _cycle_column_mode(self):
        mode = column_mode()
        set_column_mode(COLUMN_MODES[(COLUMN_MODES.index(mode) + 1) % len(COLUMN_MODES)])

    def _on_column_mode_changed(self, mode: str):
        self._sync_layout_button()
        self._manual_columns = False  # choosing a layout undoes hand-made widths
        self._layout_columns()

    def _show_header_menu(self, pos):
        menu = QMenu(self)
        mode = column_mode()
        for key in COLUMN_MODES:
            text = COLUMN_MODE_LABELS[key][2]
            act = menu.addAction(text, lambda k=key: self._choose_column_mode(k))
            act.setCheckable(True)
            act.setChecked(mode == key and not self._manual_columns)
        menu.exec(self.table.horizontalHeader().mapToGlobal(pos))

    def _choose_column_mode(self, mode: str):
        if mode == column_mode():
            self._on_column_mode_changed(mode)  # same layout again: back from hand-made widths
        else:
            set_column_mode(mode)

    def eventFilter(self, obj, event):
        if obj is self.table.viewport() and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._layout_columns)  # the free room follows the width
        return super().eventFilter(obj, event)

    def _show_context_menu(self, pos):
        row = self.table.indexAt(pos).row()
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QMenu(self)
        menu.addAction("📂 Go to Job Folder", self._open_selected_job_folder)
        menu.addAction("📈 Analyze Job Folder",
                       lambda: self._with_selected_workdir(self.analyze_folder_requested.emit))
        menu.addAction("💻 Open in SSH Terminal",
                       lambda: self._with_selected_workdir(self.open_terminal_requested.emit))
        menu.addAction("🖥️ Open in Desktop Terminal",
                       lambda: self._with_selected_workdir(self.open_desktop_terminal_requested.emit))
        menu.addAction("ℹ Details", self._show_selected_details)
        id_item = self.table.item(row, 0)
        if id_item is not None and id_item.data(FINISHED_ROLE):
            menu.addSeparator()
            menu.addAction("🗑 Remove from list", self._remove_selected_finished)
        if self._finished:
            menu.addAction("🧹 Clear all finished", self._clear_finished)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    @staticmethod
    def _parse_workdir(scontrol_output: str) -> str:
        m = re.search(r"\bWorkDir=(\S.*?)\s*$", scontrol_output, re.MULTILINE)
        return m.group(1).strip() if m else ""

    def _open_selected_job_folder(self):
        self._with_selected_workdir(self.open_folder_requested.emit)

    def _with_selected_workdir(self, callback):
        """Resolve the selected job's working directory, then call ``callback(path)``."""
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "No selection", "Please select a SLURM job first.")
            return
        id_item = self.table.item(row, 0)
        if id_item is None:
            return
        job_id = id_item.text()
        workdir = (id_item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if workdir:
            callback(workdir)
            return

        # squeue gave no %Z (old SLURM, or the list came from elsewhere): ask scontrol
        gen = self._conn_gen
        origin = self._origin
        cmd = f"scontrol show job {shlex.quote(job_id)}"

        def work():
            _code, out, _err = self.conn.exec_command(cmd, timeout=8)
            return self._parse_workdir(out)

        def done(path):
            if gen != self._conn_gen or origin != self._origin or not self.conn.is_connected:
                return
            if path:
                # Never touch the earlier QTableWidgetItem (a 15s refresh may have replaced it)
                for r in range(self.table.rowCount()):
                    it = self.table.item(r, 0)
                    if it is not None and it.text() == job_id:
                        it.setData(Qt.ItemDataRole.UserRole, path)
                        break
                if job_id in self._finished:
                    self._finished[job_id]["workdir"] = path
                callback(path)
            else:
                QMessageBox.warning(self, "Job folder", f"Could not find the working directory of job {job_id}.")

        def failed(msg):
            if gen != self._conn_gen or origin != self._origin:
                return
            QMessageBox.warning(self, "Job folder", f"Could not read job {job_id}:\n{msg}")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _show_selected_details(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "No selection", "Please select a SLURM job first.")
            return

        item = self.table.item(row, 0)
        if item is None:
            return
        job_id = item.text()
        gen = self._conn_gen
        origin = self._origin
        cmd = f"scontrol show job {shlex.quote(job_id)}"

        def work():
            _code, out, err = self.conn.exec_command(cmd, timeout=8)
            return out if out.strip() else err

        def done(details):
            if gen != self._conn_gen or origin != self._origin:
                return
            dlg = JobDetailsDialog(job_id, details, parent=self.window())
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dlg.show()

        def failed(msg):
            if gen != self._conn_gen or origin != self._origin:
                return
            QMessageBox.warning(self, "Job details", f"Could not read job {job_id}:\n{msg}")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def _send_system_notification(self, title: str, message: str):
        if shutil.which("notify-send"):
            try:
                proc = subprocess.Popen(["notify-send", "-a", "NodeHop", title, message], start_new_session=True)
                threading.Thread(target=proc.wait, name="nodehop-notify-reap", daemon=True).start()
                return
            except Exception:
                pass
        if sys.platform == "darwin" and shutil.which("osascript"):
            try:
                proc = subprocess.Popen(
                    [
                        "osascript",
                        "-e", "on run {t, m}",
                        "-e", "display notification m with title t",
                        "-e", "end run",
                        "--", title, message,
                    ],
                    start_new_session=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                threading.Thread(target=proc.wait, name="nodehop-notify-reap", daemon=True).start()
                return
            except Exception:
                pass
        # Windows / fallback: native OS toast via Qt system tray
        try:
            app = QApplication.instance()
            if app is None or not QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray = getattr(app, "_nodehop_tray_icon", None)
            if tray is None:
                tray = QSystemTrayIcon(app.windowIcon(), app)
                tray.setToolTip("NodeHop")
                app._nodehop_tray_icon = tray
                app.aboutToQuit.connect(tray.hide)
            if not tray.isVisible():
                tray.show()
            tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 6000)
        except Exception:
            pass


class SlurmSwitcher(QWidget):
    """
    The "SLURM Jobs" tab: jobs of the server (right side) and, while the left side shows
    another computer, of that computer too. Both lists keep refreshing (and announcing
    finished jobs); a switch at the start of the header picks the one shown.
    """

    def __init__(self, server_conn, parent=None):
        super().__init__(parent)
        self.right = SlurmJobMonitorWidget(server_conn, self)
        self.left: Optional[SlurmJobMonitorWidget] = None  # created by set_left_connection()
        self.left_active = False  # left list connected and refreshing
        self._left_name = ""
        self._right_name = ""
        self._switches = []  # (left button, right button) in each list's header
        self.stack = QStackedWidget()
        self.stack.addWidget(self.right)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)
        self._add_switch(self.right)
        self._update_switches()

    def set_left_connection(self, host_conn):
        self.left = SlurmJobMonitorWidget(host_conn, self)
        self.stack.addWidget(self.left)
        self._add_switch(self.left)
        self._update_switches()

    def _add_switch(self, mon: SlurmJobMonitorWidget):
        b_left, b_right = QPushButton(), QPushButton()
        for b, which in ((b_left, "left"), (b_right, "right")):
            b.setCheckable(True)
            b.setAutoExclusive(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, w=which: self.show_side(w))
        b_left.setToolTip("SLURM jobs on the computer shown on the left side")
        b_right.setToolTip("SLURM jobs on the server shown on the right side")
        mon.ctrl_bar.insertWidget(0, b_left)
        mon.ctrl_bar.insertWidget(1, b_right)
        mon.ctrl_bar.insertSpacing(2, 8)
        self._switches.append((b_left, b_right))

    @property
    def showing_left(self) -> bool:
        return self.left is not None and self.stack.currentWidget() is self.left

    def monitor(self, which: str) -> SlurmJobMonitorWidget:
        return self.left if (which == "left" and self.left is not None) else self.right

    def set_names(self, right: Optional[str] = None, left: Optional[str] = None):
        if right is not None:
            self._right_name = right
        if left:
            self._left_name = left
        self._update_switches()

    def set_left_available(self, available: bool, name: str = ""):
        """Start / stop the left list when the left side's computer connects / goes away."""
        if name:
            self._left_name = name
        available = bool(available and self.left is not None)
        if available != self.left_active:
            self.left_active = available
            self.left.set_connected_state(available)
            if not available and self.showing_left:
                self.stack.setCurrentWidget(self.right)
        self._update_switches()

    def show_side(self, which: str):
        mon = self.left if (which == "left" and self.left_active) else self.right
        self.stack.setCurrentWidget(mon)
        self._update_switches()

    def _update_switches(self):
        left_on = self.showing_left
        for b_left, b_right in self._switches:
            b_left.setVisible(self.left_active)
            b_right.setVisible(self.left_active)
            b_left.setText("⬅ Left")
            b_right.setText("Right ➡")
            b_left.setToolTip(f"SLURM jobs on the left side: {self._left_name or 'Left'}")
            b_right.setToolTip(f"SLURM jobs on the right side: {self._right_name or 'Server'}")
            b_left.setChecked(left_on)
            b_right.setChecked(not left_on)
            for b in (b_left, b_right):
                b.ensurePolished()
                b.setMinimumWidth(b.sizeHint().width() + 8)
        for mon in (self.right, self.left):  # the switch takes header room
            if mon is not None:
                mon.header.fit()
