import os
import time
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTextEdit, QCheckBox, QLineEdit, QMessageBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QTextCursor

class TailWorker(QThread):
    chunk_received = pyqtSignal(str)
    stopped_signal = pyqtSignal(str)

    def __init__(self, sftp_connection, remote_path: str, initial_lines: int = 100):
        super().__init__()
        self.conn = sftp_connection
        self.remote_path = remote_path
        self.initial_lines = initial_lines
        self.is_running = True
        self.is_paused = False

    def run(self):
        try:
            if not self.conn.is_connected:
                self.stopped_signal.emit("Not connected to remote server.")
                return

            cmd = f'tail -n {self.initial_lines} -f "{self.remote_path}"'
            
            # Open SSH channel for live tail stream
            channel = None
            if self.conn.ssh_client:
                transport = self.conn.ssh_client.get_transport()
                if transport:
                    channel = transport.open_session(timeout=10)
            elif self.conn.target_transport:
                channel = self.conn.target_transport.open_session(timeout=10)

            if not channel:
                self.stopped_signal.emit("Failed to open remote streaming session.")
                return

            channel.exec_command(cmd)

            while self.is_running:
                if self.is_paused:
                    time.sleep(0.2)
                    continue

                if channel.recv_ready():
                    data = channel.recv(4096)
                    if data:
                        text = data.decode("utf-8", errors="replace")
                        self.chunk_received.emit(text)
                elif channel.exit_status_ready():
                    break
                else:
                    time.sleep(0.1)

            channel.close()
            self.stopped_signal.emit("Stream terminated.")
        except Exception as e:
            self.stopped_signal.emit(f"Stream error: {e}")

    def stop(self):
        self.is_running = False

class LiveLogDialog(QDialog):
    """
    Live streaming log watcher (tail -f) for remote cluster output files,
    simulation progress, and SLURM stdout logs.
    """
    def __init__(self, file_path: str, sftp_conn, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.conn = sftp_conn
        self.filename = os.path.basename(file_path.rstrip("/")) or file_path
        self.tail_worker: Optional[TailWorker] = None

        self.setWindowTitle(f"📜 Live Log: {self.filename} - tail -f")
        self.resize(850, 520)

        self._init_ui()
        self._start_stream()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Header bar
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel(f"<b>File:</b> {self.filename}"))

        self.chk_autoscroll = QCheckBox("Auto-Scroll")
        self.chk_autoscroll.setChecked(True)
        top_bar.addWidget(self.chk_autoscroll)

        self.btn_pause = QPushButton("⏸ Pause")
        self.btn_pause.clicked.connect(self._toggle_pause)
        top_bar.addWidget(self.btn_pause)

        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self._clear_log)
        top_bar.addWidget(btn_clear)

        top_bar.addStretch()

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        top_bar.addWidget(btn_close)

        layout.addLayout(top_bar)

        # Search Bar
        search_bar = QHBoxLayout()
        search_bar.addWidget(QLabel("Find:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter or find text in log...")
        self.search_input.returnPressed.connect(self._search_log)
        search_bar.addWidget(self.search_input)
        layout.addLayout(search_bar)

        # Output text area
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setStyleSheet(
            "font-family: monospace; font-size: 11px; background-color: #1e1e24; color: #a5d6a7;"
        )
        layout.addWidget(self.log_text)

        # Status
        self.lbl_status = QLabel("Connecting to live log stream...")
        self.lbl_status.setStyleSheet("color: #6c757d; font-size: 11px;")
        layout.addWidget(self.lbl_status)

    def _start_stream(self):
        self.tail_worker = TailWorker(self.conn, self.file_path, initial_lines=100)
        self.tail_worker.chunk_received.connect(self._on_chunk_received)
        self.tail_worker.stopped_signal.connect(self._on_stream_stopped)
        self.tail_worker.start()
        self.lbl_status.setText("🟢 Live stream active (watching updates)")

    def _on_chunk_received(self, text: str):
        self.log_text.moveCursor(QTextCursor.MoveOperation.End)
        self.log_text.insertPlainText(text)
        if self.chk_autoscroll.isChecked():
            self.log_text.verticalScrollBar().setValue(
                self.log_text.verticalScrollBar().maximum()
            )

    def _on_stream_stopped(self, msg: str):
        self.lbl_status.setText(f"⚪ {msg}")

    def _toggle_pause(self):
        if not self.tail_worker:
            return
        if self.tail_worker.is_paused:
            self.tail_worker.is_paused = False
            self.btn_pause.setText("⏸ Pause")
            self.lbl_status.setText("🟢 Live stream active")
        else:
            self.tail_worker.is_paused = True
            self.btn_pause.setText("▶ Resume")
            self.lbl_status.setText("🟡 Stream paused")

    def _clear_log(self):
        self.log_text.clear()

    def _search_log(self):
        query = self.search_input.text().strip()
        if query:
            self.log_text.find(query)

    def closeEvent(self, event):
        if self.tail_worker:
            self.tail_worker.stop()
            self.tail_worker.wait(1000)
        event.accept()
