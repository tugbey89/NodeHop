import html
import time
from typing import Dict, List, Optional

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu, QPushButton,
    QStyledItemDelegate, QTableView, QTabWidget, QTextEdit, QVBoxLayout, QWidget, QStyle
)

from nodehop.transfer_manager import CANCELLED, COMPLETED, FAILED, QUEUED, RUNNING
from nodehop.ui import icons, theme
from nodehop.ui.embedded_terminal import EmbeddedTerminalWidget, TerminalSwitcher
from nodehop.ui.process_monitor import ProcessSwitcher
from nodehop.ui.slurm_monitor import SlurmJobMonitorWidget, SlurmSwitcher
from nodehop.utils.formatters import format_eta, format_size, format_speed

COLS = ["", "File", "Size", "Progress", "Speed", "ETA", "Status"]
COL_TYPE, COL_FILE, COL_SIZE, COL_PROGRESS, COL_SPEED, COL_ETA, COL_STATUS = range(7)
TASK_ROLE = Qt.ItemDataRole.UserRole + 10
# File operations (compress, extract, delete, copy, move) listed next to transfers
OP_ICONS = {"compress": "archive", "extract": "folder", "delete": "trash", "copy": "copy", "move": "folder"}
OP_RUNNING = {"compress": "Compressing…", "extract": "Extracting…", "delete": "Deleting…",
              "copy": "Copying…", "move": "Moving…"}


class TransferModel(QAbstractTableModel):
    """Table model over the worker's tasks. Refreshed on a timer instead of per-signal."""

    def __init__(self, worker, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.ids: List[str] = []
        self.row_of: Dict[str, int] = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.ids)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLS[section].upper()
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None

    def add_task(self, task_id: str):
        self.add_tasks([task_id])

    def add_tasks(self, task_ids: List[str]):
        """Appends rows in one insert (queueing a folder adds thousands of tasks at once)."""
        new = []
        seen = set()
        with self.worker._lock:
            for tid in task_ids:
                if tid not in self.row_of and tid not in seen and tid in self.worker.tasks:
                    new.append(tid)
                    seen.add(tid)
        if not new:
            return
        first = len(self.ids)
        self.beginInsertRows(QModelIndex(), first, first + len(new) - 1)
        for i, tid in enumerate(new):
            self.ids.append(tid)
            self.row_of[tid] = first + i
        self.endInsertRows()

    def rebuild(self):
        with self.worker._lock:
            new_ids = list(self.worker.tasks.keys())
        self.beginResetModel()
        self.ids = new_ids
        self.row_of = {tid: i for i, tid in enumerate(self.ids)}
        self.endResetModel()

    def refresh_all(self):
        if self.ids:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.ids) - 1, len(COLS) - 1))

    def task_at(self, row: int):
        if 0 <= row < len(self.ids):
            with self.worker._lock:
                return self.worker.tasks.get(self.ids[row])
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        task = self.task_at(index.row())
        if task is None:
            return None
        col = index.column()
        pal = theme.current()

        if role == TASK_ROLE:
            return task
        if role == Qt.ItemDataRole.DecorationRole and col == COL_TYPE:
            if task.is_op:
                return icons.icon(OP_ICONS.get(task.type, "file"),
                                  pal["danger"] if task.type == "delete" else pal["accent"], 16)
            return icons.icon("upload" if task.type in ("upload", "push") else "download", pal["accent"], 16)
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_STATUS and task.error_msg:
                return task.error_msg
            if col == COL_FILE:
                if task.is_op:
                    return task.src_path
                arrow = "→"
                return f"{task.src_path}\n{arrow} {task.dst_path}"
            return None
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (COL_SIZE, COL_SPEED, COL_ETA):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == COL_STATUS:
                return QColor({
                    RUNNING: pal["accent"], COMPLETED: pal["success"], FAILED: pal["danger"],
                    CANCELLED: pal["text_faint"], QUEUED: pal["text_muted"],
                }.get(task.status, pal["text_muted"]))
            if col in (COL_SIZE, COL_SPEED, COL_ETA):
                return QColor(pal["text_muted"])
            return None
        if role != Qt.ItemDataRole.DisplayRole:
            return None

        if col == COL_FILE:
            return task.filename
        if col == COL_SIZE:
            return format_size(task.total_size) if task.total_size else "–"
        if col == COL_SPEED:
            return format_speed(task.speed) if task.status == RUNNING and task.speed > 0 else ""
        if col == COL_ETA:
            if task.is_op:  # time taken, once done
                done = task.status in (COMPLETED, FAILED) and task.end_time
                return format_eta(task.end_time - task.start_time) if done else ""
            return format_eta(task.eta) if task.status == RUNNING else ""
        if col == COL_STATUS:
            if task.status == RUNNING and task.is_op:
                return OP_RUNNING.get(task.type, "Working…")
            if task.status == RUNNING:
                verb = "Copying server to server" if getattr(task, "direct", False) else "Transferring"
                return verb + (f" (try {task.attempts})" if task.attempts > 1 else "")
            if task.status == FAILED:
                return "Failed: " + (task.error_msg.splitlines()[0][:80] if task.error_msg else "error")
            if task.status == COMPLETED:
                return "Done"
            return task.status
        return None


class ProgressDelegate(QStyledItemDelegate):
    """Paints a slim rounded progress bar with percentage, no per-row widgets needed."""

    def paint(self, painter: QPainter, option, index):
        task = index.data(TASK_ROLE)
        if task is None:
            return super().paint(painter, option, index)
        pal = theme.current()
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, QColor(pal["selection"]))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(8, 0, -8, 0)
        bar_h = 6
        text_w = 40
        bar = QRectF(r.left(), r.center().y() - bar_h / 2, max(10, r.width() - text_w - 6), bar_h)

        path = QPainterPath()
        path.addRoundedRect(bar, 3, 3)
        painter.fillPath(path, QColor(pal["surface_hover"]))

        frac = task.progress
        if task.is_op and task.status == RUNNING:
            # No byte count for these: a short block sweeps along the bar while it runs
            span = bar.width() * 0.3
            phase = (time.monotonic() % 2.4) / 2.4
            x = bar.left() + (bar.width() + span) * phase - span
            seg = QRectF(max(bar.left(), x), bar.top(), 0, bar_h)
            seg.setRight(min(bar.right(), x + span))
            if seg.width() > 0:
                spath = QPainterPath()
                spath.addRoundedRect(seg, 3, 3)
                painter.fillPath(spath, QColor(pal["accent"]))
            painter.restore()
            return
        color = {
            COMPLETED: pal["success"], FAILED: pal["danger"], CANCELLED: pal["text_faint"]
        }.get(task.status, pal["accent"])
        if frac > 0:
            fill = QRectF(bar.left(), bar.top(), max(bar_h, bar.width() * frac), bar_h)
            fpath = QPainterPath()
            fpath.addRoundedRect(fill, 3, 3)
            painter.fillPath(fpath, QColor(color))

        painter.setPen(QColor(pal["text_muted"]))
        txt_rect = QRectF(bar.right() + 6, r.top(), text_w, r.height())
        painter.drawText(txt_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), f"{int(frac * 100)}%")
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(160, 28)


class TransferWidget(QFrame):
    """Bottom card with the transfer queue, the session log, SSH terminal, and SLURM jobs."""

    def __init__(self, transfer_worker, sftp_connection=None, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.worker = transfer_worker
        self.conn = sftp_connection
        self.terminal_widget: Optional[EmbeddedTerminalWidget] = None  # the server's terminal
        self.terminal_box: Optional[TerminalSwitcher] = None  # tab page: server / left-side terminals
        self.slurm_widget: Optional[SlurmJobMonitorWidget] = None  # the server's jobs
        self.slurm_box: Optional[SlurmSwitcher] = None  # tab page: server / left-side jobs
        self.process_box: Optional[ProcessSwitcher] = None  # tab page: processes (left / right)
        self.model = TransferModel(transfer_worker, self)
        self._init_ui()
        self._connect_signals()

        self._added: List[str] = []  # tasks waiting to be shown (added in batches)
        self._add_timer = QTimer(self)
        self._add_timer.setSingleShot(True)
        self._add_timer.setInterval(60)
        self._add_timer.timeout.connect(self._flush_added)
        self._seen_version = -1

        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_sftp_conn(self, sftp_conn):
        self.conn = sftp_conn
        if self.terminal_widget:
            self.terminal_widget.conn = sftp_conn
        if self.slurm_widget:
            self.slurm_widget.conn = sftp_conn

    def set_connected_state(self, is_connected: bool):
        if self.slurm_widget:
            self.slurm_widget.set_connected_state(is_connected)
        if self.process_box is not None:
            self.process_box.set_right_connected(is_connected)
        if not is_connected and self.terminal_widget:
            self.terminal_widget.close_shell()
        elif is_connected and self.terminal_widget:
            if self.tabs.currentWidget() is self.terminal_box and not self.terminal_box.showing_left:
                self.terminal_widget.start_shell()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(0)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        # Corner: summary + actions (transfers only: hidden on the other tabs)
        self.corner = QWidget()
        cl = QHBoxLayout(self.corner)
        cl.setContentsMargins(0, 0, 4, 0)
        cl.setSpacing(4)
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("mutedLabel")
        cl.addWidget(self.summary_label)
        cl.addSpacing(8)
        self.btn_retry = self._mk_btn("Retry failed", "retry", self.worker.retry_failed)
        self.btn_cancel_all = self._mk_btn("Cancel all", "x", self._confirm_cancel_all)
        self.btn_clear_finished = self._mk_btn("Clear finished", "broom", self.worker.clear_finished)
        for b in (self.btn_retry, self.btn_cancel_all, self.btn_clear_finished):
            cl.addWidget(b)
        self.tabs.setCornerWidget(self.corner, Qt.Corner.TopRightCorner)

        # Queue
        self.queue_table = QTableView()
        self.queue_table.setModel(self.model)
        self.queue_table.setItemDelegateForColumn(COL_PROGRESS, ProgressDelegate(self.queue_table))
        hdr = self.queue_table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setSectionResizeMode(COL_TYPE, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(COL_TYPE, 34)
        hdr.setSectionResizeMode(COL_FILE, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(COL_SIZE, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(COL_SIZE, 90)
        hdr.setSectionResizeMode(COL_PROGRESS, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(COL_PROGRESS, 190)
        hdr.setSectionResizeMode(COL_SPEED, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(COL_SPEED, 95)
        hdr.setSectionResizeMode(COL_ETA, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(COL_ETA, 70)
        hdr.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(COL_STATUS, 200)
        vh = self.queue_table.verticalHeader()
        vh.setVisible(False)
        vh.setDefaultSectionSize(28)
        self.queue_table.setShowGrid(False)
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.setWordWrap(False)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.queue_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queue_table.customContextMenuRequested.connect(self._queue_menu)
        self.tabs.addTab(self.queue_table, "Transfers")

        # Log
        self.log_text = QTextEdit()
        self.log_text.setObjectName("logView")
        self.log_text.setReadOnly(True)
        self.log_text.document().setMaximumBlockCount(5000)
        self.tabs.addTab(self.log_text, "Activity log")

        # SSH Terminal
        if self.conn is not None:
            self.terminal_box = TerminalSwitcher(self.conn, self)
            self.terminal_widget = self.terminal_box.right
            self.tabs.addTab(self.terminal_box, "SSH Terminal")

            # SLURM Monitor
            self.slurm_box = SlurmSwitcher(self.conn, self)
            self.slurm_widget = self.slurm_box.right
            self.tabs.addTab(self.slurm_box, "SLURM Jobs")

            # Running processes / scripts (this or the other computer, and the server)
            self.process_box = ProcessSwitcher(self.conn, self)
            self.tabs.addTab(self.process_box, "Processes")
        else:
            self.terminal_widget = None
            self.slurm_widget = None

        layout.addWidget(self.tabs)
        theme.manager.changed.connect(self._on_theme_changed)
        self._on_theme_changed(theme.current())
        self._update_summary()

    def _mk_btn(self, text, icon_name, fn):
        b = QPushButton(text)
        b.setObjectName("ghostBtn")
        b.setProperty("iconName", icon_name)
        b.setIcon(icons.icon(icon_name))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(fn)
        return b

    def _on_theme_changed(self, pal):
        from nodehop.ui.file_table import retint_buttons
        retint_buttons(self)
        self.tabs.setTabIcon(0, icons.icon("list", pal["text_muted"], 16))
        self.tabs.setTabIcon(1, icons.icon("terminal", pal["text_muted"], 16))
        if self.terminal_widget is not None:
            self.tabs.setTabIcon(2, icons.icon("cpu", pal["text_muted"], 16))
        if self.slurm_widget is not None:
            self.tabs.setTabIcon(3, icons.icon("server", pal["text_muted"], 16))
        if self.process_box is not None:
            self.tabs.setTabIcon(self.tabs.indexOf(self.process_box), icons.icon("zap", pal["text_muted"], 16))
        self.model.refresh_all()

    def _connect_signals(self):
        self.worker.task_added.connect(self._on_task_added)
        self.worker.log_event.connect(self.log_message)
        self.worker.queue_cleared.connect(self._on_queue_cleared)
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _on_tab_changed(self, index: int):
        current_widget = self.tabs.widget(index)
        self.corner.setVisible(current_widget is self.queue_table)
        if current_widget is self.terminal_box and self.terminal_box is not None:
            term = self.terminal_box.current  # server's or left-side computer's terminal
            if term.conn and term.conn.is_connected:
                if not (term.channel and not term.channel.closed):
                    term.start_shell()

    @pyqtSlot(object)
    def _on_task_added(self, task):
        self._added.append(task.id)
        if not self._add_timer.isActive():
            self._add_timer.start()

    def _flush_added(self):
        ids, self._added = self._added, []
        if not ids:
            return
        sb = self.queue_table.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        before = len(self.model.ids)
        self.model.add_tasks(ids)
        if at_bottom and len(self.model.ids) > before:
            self.queue_table.scrollToBottom()
        self._update_summary()

    @pyqtSlot()
    def _on_queue_cleared(self):
        self._added = []
        self.model.rebuild()
        self._update_summary()

    def _tick(self):
        # read-only peeks: running transfers, and file operations (their bar animates)
        with self.worker._lock:
            running = bool(self.worker._active or self.worker.running_ops)
            version = self.worker.version
        if not running and version == self._seen_version:
            return  # idle and nothing changed: no repaint, no summary scan over all tasks
        self._seen_version = version
        if self.model.ids and self.queue_table.isVisible():
            # Only repaint what is visible
            top = self.queue_table.rowAt(0)
            bottom = self.queue_table.rowAt(self.queue_table.viewport().height() - 1)
            if top < 0:
                top = 0
            if bottom < 0:
                bottom = len(self.model.ids) - 1
            self.model.dataChanged.emit(self.model.index(top, 0), self.model.index(bottom, len(COLS) - 1))
        self._update_summary()

    def _update_summary(self):
        running, queued, failed, speed = self.worker.stats()
        parts = []
        if running:
            # file operations have no speed: show it only while bytes are moving
            parts.append(f"{running} active · {format_speed(speed)}" if speed > 0 else f"{running} active")
        if queued:
            parts.append(f"{queued} queued")
        if failed:
            parts.append(f"{failed} failed")
        self.summary_label.setText("   ".join(parts) if parts else "Idle")
        active = running + queued
        self.tabs.setTabText(0, f"Transfers ({active})" if active else "Transfers")
        self.btn_retry.setVisible(failed > 0)
        self.btn_cancel_all.setEnabled(active > 0)

    def _selected_tasks(self):
        rows = sorted({i.row() for i in self.queue_table.selectionModel().selectedRows()})
        return [t for t in (self.model.task_at(r) for r in rows) if t is not None]

    def _queue_menu(self, pos):
        tasks = self._selected_tasks()
        menu = QMenu(self)
        pal = theme.current()
        if tasks:
            cancellable = [t for t in tasks if t.status in (QUEUED, RUNNING) and not t.is_op]
            retryable = [t for t in tasks if t.status in (FAILED, CANCELLED) and not t.is_op]
            a = menu.addAction(icons.icon("x", pal["danger"]), f"Cancel ({len(cancellable)})")
            a.setEnabled(bool(cancellable))
            a.triggered.connect(lambda: [self.worker.cancel_task(t.id) for t in cancellable])
            b = menu.addAction(icons.icon("retry"), f"Retry ({len(retryable)})")
            b.setEnabled(bool(retryable))
            b.triggered.connect(lambda: [self.worker.retry_task(t.id) for t in retryable])
            if len(tasks) == 1 and tasks[0].error_msg:
                c = menu.addAction(icons.icon("copy"), "Copy error message")
                from PyQt6.QtWidgets import QApplication
                c.triggered.connect(lambda: QApplication.clipboard().setText(tasks[0].error_msg))
            menu.addSeparator()
        menu.addAction(icons.icon("retry"), "Retry all failed", self.worker.retry_failed)
        menu.addAction(icons.icon("broom"), "Clear finished", self.worker.clear_finished)
        menu.exec(self.queue_table.viewport().mapToGlobal(pos))

    def _confirm_cancel_all(self):
        from PyQt6.QtWidgets import QMessageBox
        n = self.worker.active_count()
        if n and QMessageBox.question(self, "Cancel transfers", f"Cancel {n} queued/active transfer(s)?",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.worker.cancel_all()

    @pyqtSlot(str, str)
    def log_message(self, level: str, msg: str):
        pal = theme.current()
        timestamp = time.strftime("%H:%M:%S")
        color = {
            "INFO": pal["accent"], "SUCCESS": pal["success"], "WARNING": pal["warning"], "ERROR": pal["danger"]
        }.get(level, pal["text_muted"])
        # Omit inline color on the message body so it inherits QTextEdit#logView's current
        # theme color (hardcoding LIGHT['text'] made logs invisible after switching to dark mode).
        entry = (f"<span style='color:{pal['text_muted']}'>{timestamp}</span>&nbsp;&nbsp;"
                 f"<span style='color:{color}; font-weight:600'>{html.escape(level):<7}</span>&nbsp;&nbsp;"
                 f"{html.escape(str(msg))}")
        sb = self.log_text.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.log_text.append(entry)
        if at_bottom:
            self.log_text.moveCursor(QTextCursor.MoveOperation.End)
