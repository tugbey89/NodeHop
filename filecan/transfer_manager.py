import os
import stat
import time
import uuid
import threading
from queue import Queue, Empty
from typing import Dict, Any, List, Optional
from PyQt6.QtCore import QObject, pyqtSignal

class TransferTask:
    """Represents a single transfer task (file or directory, upload or download)."""
    def __init__(self, task_type: str, src_path: str, dst_path: str, is_dir: bool = False, size: int = 0):
        self.id = str(uuid.uuid4())[:8]
        self.type = task_type  # 'upload' or 'download'
        self.src_path = src_path
        self.dst_path = dst_path
        self.is_dir = is_dir
        self.filename = os.path.basename(src_path.rstrip("/")) or src_path
        self.total_size = size
        self.transferred_size = 0
        self.status = "Queued"  # Queued, Running, Completed, Failed, Cancelled
        self.speed = 0.0  # bytes/sec
        self.eta = 0.0  # seconds
        self.error_msg = ""
        self.start_time = 0.0
        self.cancel_requested = False

class TransferWorker(QObject):
    """
    Background worker managing queued file transfers using the active SFTP session.
    Emits PyQt signals to update GUI in real-time.
    """
    task_added = pyqtSignal(object)
    task_started = pyqtSignal(str)
    task_progress = pyqtSignal(str, int, int, float, float) # id, trans, total, speed, eta
    task_completed = pyqtSignal(str)
    task_failed = pyqtSignal(str, str) # id, error
    log_event = pyqtSignal(str, str) # level ('INFO', 'ERROR', 'SUCCESS'), message
    queue_cleared = pyqtSignal()

    def __init__(self, sftp_connection):
        super().__init__()
        self.conn = sftp_connection
        self.queue: Queue = Queue()
        self.tasks: Dict[str, TransferTask] = {}
        self.is_running = True
        self.current_task: Optional[TransferTask] = None
        self._worker_thread = threading.Thread(target=self._run, daemon=True)
        self._worker_thread.start()

    def add_transfer(self, task_type: str, src: str, dst: str, is_dir: bool = False, size: int = 0):
        task = TransferTask(task_type, src, dst, is_dir, size)
        self.tasks[task.id] = task
        self.queue.put(task)
        self.task_added.emit(task)
        self.log_event.emit("INFO", f"Kuyruğa eklendi: {task.type.upper()} '{task.filename}'")

    def cancel_task(self, task_id: str):
        if task_id in self.tasks:
            task = self.tasks[task_id]
            task.cancel_requested = True
            if task.status == "Queued":
                task.status = "Cancelled"
                self.task_failed.emit(task.id, "Kullanıcı tarafından iptal edildi.")

    def clear_finished(self):
        to_del = [tid for tid, t in self.tasks.items() if t.status in ("Completed", "Failed", "Cancelled")]
        for tid in to_del:
            del self.tasks[tid]
        self.queue_cleared.emit()

    def stop(self):
        self.is_running = False
        if self.current_task:
            self.current_task.cancel_requested = True

    def _run(self):
        while self.is_running:
            try:
                task: TransferTask = self.queue.get(timeout=0.5)
            except Empty:
                continue

            if not self.conn.is_connected or not self.conn.sftp:
                task.status = "Failed"
                task.error_msg = "Sunucu bağlantısı yok."
                self.task_failed.emit(task.id, task.error_msg)
                self.log_event.emit("ERROR", f"Transfer başarısız (Bağlantı yok): {task.filename}")
                continue

            if task.cancel_requested:
                task.status = "Cancelled"
                self.task_failed.emit(task.id, "İptal edildi.")
                continue

            self.current_task = task
            task.status = "Running"
            task.start_time = time.time()
            self.task_started.emit(task.id)
            self.log_event.emit("INFO", f"Transfer başladı: {task.type.upper()} {task.filename}")

            try:
                if task.is_dir:
                    if task.type == "upload":
                        self._upload_dir(task, task.src_path, task.dst_path)
                    else:
                        self._download_dir(task, task.src_path, task.dst_path)
                else:
                    if task.type == "upload":
                        self._upload_file(task, task.src_path, task.dst_path)
                    else:
                        self._download_file(task, task.src_path, task.dst_path)

                if task.cancel_requested:
                    task.status = "Cancelled"
                    self.task_failed.emit(task.id, "Kullanıcı tarafından durduruldu.")
                    self.log_event.emit("WARNING", f"Transfer iptal edildi: {task.filename}")
                else:
                    task.status = "Completed"
                    task.transferred_size = task.total_size
                    self.task_completed.emit(task.id)
                    self.log_event.emit("SUCCESS", f"Transfer tamamlandı: {task.filename}")

            except Exception as e:
                task.status = "Failed"
                task.error_msg = str(e)
                self.task_failed.emit(task.id, str(e))
                self.log_event.emit("ERROR", f"Transfer hatası ({task.filename}): {str(e)}")

            finally:
                self.current_task = None

    def _upload_file(self, task: TransferTask, local_path: str, remote_path: str):
        file_size = os.path.getsize(local_path)
        task.total_size = file_size

        last_time = [time.time()]
        last_bytes = [0]

        def cb(transferred, total):
            if task.cancel_requested:
                raise InterruptedError("Transfer cancelled by user")
            task.transferred_size = transferred
            now = time.time()
            dt = now - last_time[0]
            if dt >= 0.3:
                dbytes = transferred - last_bytes[0]
                task.speed = dbytes / dt if dt > 0 else 0
                remaining = max(0, total - transferred)
                task.eta = (remaining / task.speed) if task.speed > 0 else 0
                last_time[0] = now
                last_bytes[0] = transferred
                self.task_progress.emit(task.id, transferred, total, task.speed, task.eta)

        with self.conn._lock:
            # Check if remote target is a dir; if so append filename
            try:
                st = self.conn.sftp.stat(remote_path)
                if stat.S_ISDIR(st.st_mode):
                    remote_path = remote_path.rstrip("/") + "/" + os.path.basename(local_path)
            except Exception:
                pass
            self.conn.sftp.put(local_path, remote_path, callback=cb)

    def _download_file(self, task: TransferTask, remote_path: str, local_path: str):
        with self.conn._lock:
            st = self.conn.sftp.stat(remote_path)
            total_size = st.st_size
            task.total_size = total_size

            if os.path.isdir(local_path):
                local_path = os.path.join(local_path, os.path.basename(remote_path))

        last_time = [time.time()]
        last_bytes = [0]

        def cb(transferred, total):
            if task.cancel_requested:
                raise InterruptedError("Transfer cancelled by user")
            task.transferred_size = transferred
            now = time.time()
            dt = now - last_time[0]
            if dt >= 0.3:
                dbytes = transferred - last_bytes[0]
                task.speed = dbytes / dt if dt > 0 else 0
                remaining = max(0, total - transferred)
                task.eta = (remaining / task.speed) if task.speed > 0 else 0
                last_time[0] = now
                last_bytes[0] = transferred
                self.task_progress.emit(task.id, transferred, total, task.speed, task.eta)

        with self.conn._lock:
            self.conn.sftp.get(remote_path, local_path, callback=cb)

    def _upload_dir(self, task: TransferTask, local_dir: str, remote_parent: str):
        dir_name = os.path.basename(local_dir.rstrip("/"))
        target_remote_dir = remote_parent.rstrip("/") + "/" + dir_name
        with self.conn._lock:
            try:
                self.conn.sftp.mkdir(target_remote_dir)
            except Exception:
                pass

        for root, dirs, files in os.walk(local_dir):
            if task.cancel_requested:
                break
            rel_path = os.path.relpath(root, local_dir)
            curr_remote_dir = target_remote_dir if rel_path == "." else target_remote_dir + "/" + rel_path.replace("\\", "/")

            with self.conn._lock:
                for d in dirs:
                    try:
                        self.conn.sftp.mkdir(curr_remote_dir + "/" + d)
                    except Exception:
                        pass

            for f in files:
                if task.cancel_requested:
                    break
                loc_file = os.path.join(root, f)
                rem_file = curr_remote_dir + "/" + f
                self._upload_file(task, loc_file, rem_file)

    def _download_dir(self, task: TransferTask, remote_dir: str, local_parent: str):
        dir_name = os.path.basename(remote_dir.rstrip("/"))
        target_local_dir = os.path.join(local_parent, dir_name)
        os.makedirs(target_local_dir, exist_ok=True)

        items = self.conn.list_dir(remote_dir, show_hidden=True)
        for item in items:
            if task.cancel_requested:
                break
            if item["is_dir"]:
                self._download_dir(task, item["path"], target_local_dir)
            else:
                loc_file = os.path.join(target_local_dir, item["name"])
                self._download_file(task, item["path"], loc_file)
