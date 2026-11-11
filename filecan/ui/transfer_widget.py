import time
from typing import Dict, Any

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QTableWidget,
    QTableWidgetItem, QHeaderView, QPushButton, QProgressBar,
    QTextEdit, QAbstractItemView, QLabel
)
from PyQt6.QtCore import Qt, pyqtSlot
from PyQt6.QtGui import QColor, QTextCursor

from filecan.utils.formatters import format_size, format_speed, format_eta

class TransferWidget(QWidget):
    """
    Bottom widget with tabs for Active Queue, Completed, Failed, and Session Log.
    """
    def __init__(self, transfer_worker, parent=None):
        super().__init__(parent)
        self.worker = transfer_worker
        self.task_row_map: Dict[str, int] = {}
        self._init_ui()
        self._connect_signals()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()

        # Tab 1: Active / Queued Transfers
        self.queue_tab = QWidget()
        q_layout = QVBoxLayout(self.queue_tab)
        q_layout.setContentsMargins(4, 4, 4, 4)

        # Queue control buttons
        btn_box = QHBoxLayout()
        self.btn_clear_finished = QPushButton("Temizle (Tamamlananlar)")
        self.btn_clear_finished.clicked.connect(self.worker.clear_finished)
        btn_box.addStretch()
        btn_box.addWidget(self.btn_clear_finished)
        q_layout.addLayout(btn_box)

        self.queue_table = QTableWidget()
        self.queue_table.setColumnCount(8)
        self.queue_table.setHorizontalHeaderLabels([
            "Tür", "Dosya", "Boyut", "İlerleme", "Aktarılan", "Hız", "Kalan Süre", "Durum"
        ])
        self.queue_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in [0, 2, 3, 4, 5, 6, 7]:
            self.queue_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        q_layout.addWidget(self.queue_table)

        self.tabs.addTab(self.queue_tab, "🚀 Transfer Kuyruğu (0)")

        # Tab 2: Session Log
        self.log_tab = QWidget()
        l_layout = QVBoxLayout(self.log_tab)
        l_layout.setContentsMargins(4, 4, 4, 4)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        l_layout.addWidget(self.log_text)
        self.tabs.addTab(self.log_tab, "📋 Oturum Günlüğü")

        layout.addWidget(self.tabs)

    def _connect_signals(self):
        self.worker.task_added.connect(self._on_task_added)
        self.worker.task_started.connect(self._on_task_started)
        self.worker.task_progress.connect(self._on_task_progress)
        self.worker.task_completed.connect(self._on_task_completed)
        self.worker.task_failed.connect(self._on_task_failed)
        self.worker.log_event.connect(self.log_message)
        self.worker.queue_cleared.connect(self._on_queue_cleared)

    @pyqtSlot(object)
    def _on_task_added(self, task):
        row = self.queue_table.rowCount()
        self.queue_table.insertRow(row)
        self.task_row_map[task.id] = row

        type_icon = "⬆ Yükle" if task.type == "upload" else "⬇ İndir"
        item_type = QTableWidgetItem(type_icon)
        item_file = QTableWidgetItem(task.filename)
        item_size = QTableWidgetItem(format_size(task.total_size) if task.total_size > 0 else "-")
        item_trans = QTableWidgetItem("0 B")
        item_speed = QTableWidgetItem("-")
        item_eta = QTableWidgetItem("-")
        item_status = QTableWidgetItem("Kuyrukta")

        # Progress bar
        pbar = QProgressBar()
        pbar.setRange(0, 100)
        pbar.setValue(0)
        pbar.setTextVisible(True)

        self.queue_table.setItem(row, 0, item_type)
        self.queue_table.setItem(row, 1, item_file)
        self.queue_table.setItem(row, 2, item_size)
        self.queue_table.setCellWidget(row, 3, pbar)
        self.queue_table.setItem(row, 4, item_trans)
        self.queue_table.setItem(row, 5, item_speed)
        self.queue_table.setItem(row, 6, item_eta)
        self.queue_table.setItem(row, 7, item_status)

        self._update_tab_title()

    @pyqtSlot(str)
    def _on_task_started(self, task_id: str):
        row = self.task_row_map.get(task_id)
        if row is not None and row < self.queue_table.rowCount():
            item_status = self.queue_table.item(row, 7)
            if item_status:
                item_status.setText("Aktarılıyor...")
                item_status.setForeground(QColor("#2979ff"))

    @pyqtSlot(str, int, int, float, float)
    def _on_task_progress(self, task_id: str, trans: int, total: int, speed: float, eta: float):
        row = self.task_row_map.get(task_id)
        if row is not None and row < self.queue_table.rowCount():
            # Update size if wasn't known
            item_size = self.queue_table.item(row, 2)
            if item_size and (item_size.text() == "-" or item_size.text() == "0 B") and total > 0:
                item_size.setText(format_size(total))

            pbar = self.queue_table.cellWidget(row, 3)
            if pbar and total > 0:
                pct = int((trans / total) * 100)
                pbar.setValue(min(100, pct))

            item_trans = self.queue_table.item(row, 4)
            if item_trans:
                item_trans.setText(format_size(trans))

            item_speed = self.queue_table.item(row, 5)
            if item_speed:
                item_speed.setText(format_speed(speed))

            item_eta = self.queue_table.item(row, 6)
            if item_eta:
                item_eta.setText(format_eta(eta))

    @pyqtSlot(str)
    def _on_task_completed(self, task_id: str):
        row = self.task_row_map.get(task_id)
        if row is not None and row < self.queue_table.rowCount():
            pbar = self.queue_table.cellWidget(row, 3)
            if pbar:
                pbar.setValue(100)

            item_speed = self.queue_table.item(row, 5)
            if item_speed:
                item_speed.setText("-")

            item_eta = self.queue_table.item(row, 6)
            if item_eta:
                item_eta.setText("Tamamlandı")

            item_status = self.queue_table.item(row, 7)
            if item_status:
                item_status.setText("✔ Başarılı")
                item_status.setForeground(QColor("#00e676"))

        self._update_tab_title()

    @pyqtSlot(str, str)
    def _on_task_failed(self, task_id: str, err: str):
        row = self.task_row_map.get(task_id)
        if row is not None and row < self.queue_table.rowCount():
            item_status = self.queue_table.item(row, 7)
            if item_status:
                item_status.setText(f"❌ Hata: {err}")
                item_status.setForeground(QColor("#ff5252"))
        self._update_tab_title()

    @pyqtSlot()
    def _on_queue_cleared(self):
        self.queue_table.setRowCount(0)
        self.task_row_map.clear()
        self._update_tab_title()

    def _update_tab_title(self):
        count = sum(1 for t in self.worker.tasks.values() if t.status in ("Queued", "Running"))
        self.tabs.setTabText(0, f"🚀 Transfer Kuyruğu ({count})")

    @pyqtSlot(str, str)
    def log_message(self, level: str, msg: str):
        timestamp = time.strftime("%H:%M:%S")
        color = "#e0e0e0"
        if level == "INFO":
            color = "#64b5f6"
        elif level == "SUCCESS":
            color = "#81c784"
        elif level == "WARNING":
            color = "#ffb74d"
        elif level == "ERROR":
            color = "#e57373"

        html = f"<span style='color: #888888;'>[{timestamp}]</span> <b style='color: {color};'>[{level}]</b> {msg}"
        self.log_text.append(html)
        self.log_text.moveCursor(QTextCursor.MoveOperation.End)
