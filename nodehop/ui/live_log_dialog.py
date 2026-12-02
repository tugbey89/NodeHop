import codecs
import html
import os
import shlex
import socket
import threading
import time
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QPlainTextEdit, QCheckBox, QLineEdit
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QTextCursor

# The view keeps at most this many lines; older ones are dropped (a log can grow forever).
MAX_LINES = 20000
# The worker hands text to the GUI at most this often, in one piece, instead of a signal
# per 4 KB packet: a fast-growing log used to flood the event queue and freeze the window.
FLUSH_INTERVAL = 0.15
# More than this arriving within one flush interval: only the newest part is shown.
MAX_CHUNK = 512 * 1024

# Running tail workers, kept alive until their thread really ended: a QThread object that
# is garbage-collected while its thread still runs aborts the whole application.
_live_workers = set()


class TailWorker(QThread):
    chunk_received = pyqtSignal(str)
    stopped_signal = pyqtSignal(str)

    def __init__(self, sftp_connection, remote_path: str, initial_lines: int = 100):
        super().__init__()
        self.conn = sftp_connection
        self.remote_path = remote_path
        self.initial_lines = initial_lines
        self.is_paused = False
        self._stop = threading.Event()
        self._channel = None
        self._chan_lock = threading.Lock()

    def run(self):
        channel = None
        try:
            if not self.conn.is_connected:
                self.stopped_signal.emit("Not connected to remote server.")
                return
            transport = self.conn.get_transport()
            if transport is None or not transport.is_active():
                self.stopped_signal.emit("SSH session is no longer active.")
                return
            channel = self.conn.open_session(10, transport)
            with self._chan_lock:
                self._channel = channel
            if self._stop.is_set():
                return
            channel.settimeout(0.2)  # recv() wakes up regularly to check for stop
            # Allocate a PTY so closing the channel delivers SIGHUP to remote tail -F
            # (without a PTY, tail -F stays orphaned on the cluster if the log is idle).
            try:
                channel.get_pty(term="dumb", width=200, height=24)
            except Exception:
                pass
            channel.exec_command(f"tail -n {int(self.initial_lines)} -F -- {shlex.quote(self.remote_path)}")

            buf = []
            size = 0
            last_flush = time.monotonic()
            # keeps a UTF-8 character that is split across two packets intact
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while not self._stop.is_set():
                if self.is_paused:
                    # Not reading lets the SSH window fill up, so the server pauses too
                    self._stop.wait(0.2)
                    continue
                try:
                    data = channel.recv(65536)
                except (socket.timeout, TimeoutError):  # nothing new
                    data = None
                if data == b"":
                    break  # tail ended (file gone, command failed)
                if data:
                    buf.append(data)
                    size += len(data)
                    if size > 4 * MAX_CHUNK:  # far behind: drop what will not be shown anyway
                        joined = b"".join(buf)[-MAX_CHUNK:]
                        buf, size = [joined], len(joined)
                now = time.monotonic()
                if buf and (now - last_flush >= FLUSH_INTERVAL or self._stop.is_set()):
                    raw = b"".join(buf)
                    buf, size = [], 0
                    if len(raw) > MAX_CHUNK:
                        raw = raw[-MAX_CHUNK:]
                        decoder.reset()  # the cut may fall inside a character
                    text = decoder.decode(raw)
                    if text:
                        self.chunk_received.emit(text)
                    last_flush = now
            if not self._stop.is_set():
                # Flush any bytes buffered since the last flush interval before EOF
                raw = b"".join(buf)
                if len(raw) > MAX_CHUNK:
                    raw = raw[-MAX_CHUNK:]
                    decoder.reset()
                tail_text = decoder.decode(raw, final=True)
                if tail_text:
                    self.chunk_received.emit(tail_text)
                err = b""
                try:
                    while channel.recv_stderr_ready():
                        err += channel.recv_stderr(4096)
                except Exception:
                    pass
                msg = err.decode("utf-8", errors="replace").strip()
                self.stopped_signal.emit(f"Stream ended: {msg}" if msg else "Stream ended.")
        except Exception as e:
            if not self._stop.is_set():
                self.stopped_signal.emit(f"Stream error: {e}")
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass

    def stop(self):
        """Non-blocking: the thread notices within ~0.2 s and closes its channel itself."""
        self._stop.set()


def _release_when_finished(worker: TailWorker):
    _live_workers.add(worker)
    worker.finished.connect(lambda w=worker: _live_workers.discard(w))
    if worker.isFinished():
        _live_workers.discard(worker)


class LiveLogDialog(QDialog):
    """
    Live streaming log watcher (tail -F) for remote cluster output files,
    simulation progress, and SLURM stdout logs.
    """
    def __init__(self, file_path: str, sftp_conn, parent=None):
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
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
        top_bar.addWidget(QLabel(f"<b>File:</b> {html.escape(self.filename)}"))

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
        btn_close.clicked.connect(self.close)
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

        # Output text area (QPlainTextEdit: fast appends, bounded line count)
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setUndoRedoEnabled(False)
        self.log_text.setMaximumBlockCount(MAX_LINES)
        self.log_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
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
        _release_when_finished(self.tail_worker)
        self.tail_worker.start()
        self.lbl_status.setText("🟢 Live stream active (watching updates)")

    def _on_chunk_received(self, text: str):
        # tail output of progress bars uses \r: show each update on its own line
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        cursor = QTextCursor(self.log_text.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        if self.chk_autoscroll.isChecked():
            sb = self.log_text.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_stream_stopped(self, msg: str):
        self.btn_pause.setEnabled(False)
        self.tail_worker = None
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
        if query and not self.log_text.find(query):
            # wrap around to the top
            self.log_text.moveCursor(QTextCursor.MoveOperation.Start)
            self.log_text.find(query)

    def _stop_stream(self):
        w, self.tail_worker = self.tail_worker, None
        if w is not None:
            try:
                w.chunk_received.disconnect(self._on_chunk_received)
                w.stopped_signal.disconnect(self._on_stream_stopped)
            except (TypeError, RuntimeError):
                pass
            w.stop()  # never wait here: that blocked the window

    def done(self, result):
        # Esc / accept / reject do not send a closeEvent
        self._stop_stream()
        super().done(result)

    def closeEvent(self, event):
        self._stop_stream()
        event.accept()
