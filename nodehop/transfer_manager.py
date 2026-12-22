import hashlib
import os
import platform
import posixpath
import re
import stat
import sys
import time
import uuid
import errno
import socket
import threading
from collections import Counter, deque
from contextlib import contextmanager
from typing import Dict, List, Optional, Tuple

import paramiko
from PyQt6.QtCore import QObject, pyqtSignal

from nodehop import direct_copy
from nodehop.sftp_engine import replace_remote_file
from nodehop.utils.formatters import format_size

LARGE_FILE_THRESHOLD = 100 * 1024 * 1024  # 100 MB: runs alone, for full single-stream speed
SMALL_FILE_THRESHOLD = 8 * 1024 * 1024    # 8 MB: per-file setup dominates, so many run at once
MAX_CONCURRENT_SMALL = 10                 # Parallel transfers for small files (also the overall cap)
MAX_CONCURRENT_DEFAULT = 4                # Parallel mid-size files ("max_concurrent_transfers" setting)
MAX_RETRIES = 2                          # Automatic retries on transient network errors
PART_SUFFIX = ".nodehop-part"

# Remote-to-remote copies between the two sides of a tab, streamed through this computer:
# 'push' = left computer (peer) -> server, 'pull' = server -> left computer (peer)
RELAY_TYPES = ("push", "pull")
# File operations shown in the transfer list next to transfers (they run in the panes, not here)
OP_TYPES = ("compress", "extract", "delete", "copy", "move")

# Statuses
QUEUED, RUNNING, COMPLETED, FAILED, CANCELLED = "Queued", "Running", "Completed", "Failed", "Cancelled"
FINISHED_STATES = (COMPLETED, FAILED, CANCELLED)


def _local_basename(path: str) -> str:
    return os.path.basename(path.rstrip(os.sep + "/")) or path


_WIN_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)", re.IGNORECASE)


def local_name_for(remote_path: str) -> str:
    """Name a remote file or folder gets on this computer.

    Always one plain name inside the target folder. Windows refuses some characters that are
    fine on a server, and worse: "run_12:30.log" would write to a hidden stream of "run_12",
    and "..\\x" would leave the folder. They are written as %XX (":" -> "%3A"), so two
    different names never end up as the same file."""
    name = posixpath.basename(remote_path.rstrip("/"))
    if name in ("", ".", ".."):
        return "_" if name else "root"
    if sys.platform != "win32":
        return name
    safe = _WIN_BAD_CHARS.sub(lambda m: f"%{ord(m.group()):02X}", name)
    if safe[-1] in ". ":  # Windows drops them silently
        safe = f"{safe[:-1]}%{ord(safe[-1]):02X}"
    if _WIN_RESERVED.match(safe):
        safe = f"%{ord(safe[0]):02X}{safe[1:]}"
    return safe


def _host_id(conn) -> str:
    """Which computer ``conn`` is connected to."""
    site = getattr(conn, "current_site_info", None) or {}
    return f"{site.get('host', '')}:{site.get('port', 22) or 22}" if isinstance(site, dict) else str(id(conn))


def part_path_for(target: str, *source) -> str:
    """The temporary file a transfer to ``target`` is written to. Its name carries a short hash
    of the source (computer, path, size, modification time), so only the same, unchanged file
    is ever resumed: a leftover of another file with the same name used to be continued into a
    silent mix of both."""
    tag = hashlib.sha1("|".join(str(x) for x in source).encode("utf-8", "surrogatepass")).hexdigest()[:8]
    end = f".{tag}{PART_SUFFIX}"
    cut = max(target.rfind("/"), target.rfind(os.sep)) + 1
    folder, name = target[:cut], target[cut:]
    while name and len((name + end).encode("utf-8", "surrogatepass")) > 255:  # file name limit
        name = name[:-1]
    return folder + name + end


# Targets being written right now, over all tabs: two transfers to one file wait for each other
_BUSY_TARGETS: set = set()
_BUSY_COND = threading.Condition()


class TransferCancelled(Exception):
    pass


class TransferTask:
    """Represents a single file transfer (upload or download)."""

    def __init__(self, task_type: str, src_path: str, dst_path: str, size: int = 0, label: str = ""):
        self.id = uuid.uuid4().hex[:10]
        # 'upload', 'download', 'push' or 'pull' (see RELAY_TYPES), or a file operation (OP_TYPES)
        self.type = task_type
        self.is_op = task_type in OP_TYPES
        self.src_path = src_path
        self.dst_path = dst_path  # destination folder (a transfer) or the folder an operation works in
        if label:
            self.filename = label
        elif task_type == "upload":
            self.filename = _local_basename(src_path)
        else:
            self.filename = posixpath.basename(src_path.rstrip("/")) or src_path
        self.total_size = max(0, int(size or 0))
        self.transferred_size = 0
        self.on_status = None  # callable(task, old, new): the worker keeps its counts with it
        self.status = QUEUED
        self.speed = 0.0  # bytes/sec
        self.eta = 0.0  # seconds
        self.error_msg = ""
        self.start_time = 0.0
        self.end_time = 0.0
        self.attempts = 0
        self.cancel_requested = False
        self.is_large = self.total_size >= LARGE_FILE_THRESHOLD
        # Relays open two fresh channels per file, so only plain up/downloads get the wide lane
        self.is_small = self.total_size < SMALL_FILE_THRESHOLD and task_type not in RELAY_TYPES
        self.direct = False  # relay copy currently sent server to server (not through this computer)
        # Lane the dispatcher started it in ("large", "mid" or "small"). Fixed at the start: the
        # real size read later may move the file to another class, and the large lane must still
        # be freed when it ends (it used to stay blocked, stopping the whole queue).
        self.lane = ""
        self.run = None  # token of the current run (set by the dispatcher)
        self._seq = 0  # position in the queue
        self.transient_failure = False  # failed on a network problem (retried after a reconnect)
        self.part_path = ""  # temporary file of the last attempt

    @property
    def status(self) -> str:
        return self._status

    @status.setter
    def status(self, value: str):
        old = getattr(self, "_status", None)
        self._status = value
        cb = self.on_status
        if cb is not None and old != value:
            cb(self, old, value)

    def update_size(self, size: int):
        """Update total_size and recompute lane classification once the real size is known."""
        self.total_size = max(0, int(size or 0))
        self.is_large = self.total_size >= LARGE_FILE_THRESHOLD
        self.is_small = self.total_size < SMALL_FILE_THRESHOLD and self.type not in RELAY_TYPES

    @property
    def progress(self) -> float:
        if self.status == COMPLETED:
            return 1.0
        if self.total_size <= 0:
            return 0.0
        return min(1.0, self.transferred_size / self.total_size)


def _is_transient(exc: BaseException) -> bool:
    """True for network-level errors worth retrying (not permission / missing file errors)."""
    if isinstance(exc, (TransferCancelled, InterruptedError)):
        return False
    if isinstance(exc, (EOFError, socket.timeout, TimeoutError, ConnectionError, paramiko.SSHException)):
        return True
    if isinstance(exc, (IOError, OSError)):
        code = getattr(exc, "errno", None)
        if code in (errno.EACCES, errno.EPERM, errno.ENOENT, errno.ENOSPC, errno.EISDIR, errno.ENOTDIR):
            return False
        msg = str(exc).lower()
        if "permission" in msg or "no such file" in msg:
            return False
        return any(k in msg for k in ("socket", "closed", "reset", "timed out", "size mismatch"))
    return False


class TransferWorker(QObject):
    """
    Background transfer queue with adaptive concurrency:
    - Files >= 100 MB run exclusively (one at a time) for maximum single-stream throughput.
    - Files < 8 MB run up to ``MAX_CONCURRENT_SMALL`` (10) at once on pooled SFTP sessions.
    - Files in between run up to ``max_concurrent`` (the setting) at once, alongside small ones.
    If the server refuses more SFTP channels, the worker lowers its limit to what it got.
    Transient network errors are retried automatically; downloads are written to a
    temporary ``.nodehop-part`` file and only renamed when complete (see part_path_for).
    """
    task_added = pyqtSignal(object)
    task_started = pyqtSignal(str)
    task_progress = pyqtSignal(str, object, object, float, float)  # id, trans, total, speed, eta
    task_completed = pyqtSignal(str)
    task_failed = pyqtSignal(str, str)  # id, error
    task_requeued = pyqtSignal(str)
    log_event = pyqtSignal(str, str)  # level ('INFO', 'ERROR', 'SUCCESS', 'WARNING'), message
    queue_cleared = pyqtSignal()

    def __init__(self, sftp_connection, max_concurrent: int = MAX_CONCURRENT_DEFAULT):
        super().__init__()
        self.conn = sftp_connection
        # The other computer shown on the left of the tab (instead of this one), if any:
        # 'push' / 'pull' tasks stream between it and ``conn``
        self.peer = None
        # Relay copies: let the servers send to each other when they can (agent forwarding)
        self.direct_enabled = True
        self.direct_routes = direct_copy.DirectRoutes()
        self.max_concurrent = max(1, min(MAX_CONCURRENT_SMALL, int(max_concurrent or MAX_CONCURRENT_DEFAULT)))
        # Lowered when the server refuses another SFTP channel (OpenSSH: MaxSessions, 10 by default)
        self.channel_cap = MAX_CONCURRENT_SMALL
        self._cap_warned = False
        self.tasks: Dict[str, TransferTask] = {}
        # Queued tasks, one queue per lane, each in queue order (``_seq`` numbers the order across
        # lanes). The dispatcher only looks at the heads, so a queue of 100 000 files costs no
        # more per round than a short one (scanning the whole list used to make queueing a big
        # folder of mid-size files quadratic). Cancelled tasks stay until they reach the head.
        self._lanes: Dict[str, deque] = {"small": deque(), "mid": deque(), "large": deque()}
        self._pending_ids: set = set()  # ids in the lane queues
        self._seq = 0
        self._counts: Counter = Counter()  # (status, is_op) -> number of tasks, kept by _status_changed
        self._active: Dict[str, TransferTask] = {}
        self.running_ops: set = set()  # ids of file operations still running (the list animates them)
        self._large_running = False
        self._sessions_held = 0  # active transfers currently holding a dedicated SFTP session
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._mkdir_sessions = threading.local()  # .map: id(conn) -> a folder walk's own session
        self.is_running = True
        self.version = 0  # bumped on every status change (the UI skips refreshes while unchanged)

        self._dispatcher_thread = threading.Thread(target=self._dispatcher_loop, name="nodehop-dispatcher", daemon=True)
        self._dispatcher_thread.start()

    # ------------------------------------------------------------------ public API
    def add_transfer(self, task_type: str, src: str, dst: str, is_dir: bool = False, size: int = 0):
        if is_dir:
            # Expand directories in the background so the GUI never blocks
            threading.Thread(target=self._expand_directory_safe, args=(task_type, src, dst),
                             name="nodehop-expand", daemon=True).start()
            return
        self._enqueue(task_type, src, dst, size)

    def start_operation(self, kind: str, label: str, folder: str, detail: str = "") -> str:
        """Adds a running file operation (compress, extract, delete, copy) to the list.
        The caller does the work and reports back with ``finish_operation``."""
        task = TransferTask(kind, detail or folder, folder, label=label)
        task.status = RUNNING
        task.start_time = time.time()
        with self._lock:
            self.tasks[task.id] = task
            self._track(task)
            self.running_ops.add(task.id)
            self.version += 1
        self.task_added.emit(task)
        return task.id

    def finish_operation(self, task_id: str, error: Optional[str] = None):
        with self._lock:
            self.running_ops.discard(task_id)
            task = self.tasks.get(task_id)
            if not task or not task.is_op or task.status in FINISHED_STATES:
                return
            task.end_time = time.time()
            task.status = FAILED if error else COMPLETED
            task.error_msg = error or ""
            self.version += 1
        verb = {"compress": "Compressed", "extract": "Extracted", "delete": "Deleted", "copy": "Copied",
                "move": "Moved"}
        if error:
            self.log_event.emit("ERROR", f"{task.filename}: {error.strip().splitlines()[0] if error.strip() else 'failed'}")
        else:
            took = task.end_time - task.start_time
            self.log_event.emit("SUCCESS", f"{verb.get(task.type, 'Done')}: {task.filename} ({took:.1f}s)")

    def cancel_task(self, task_id: str):
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.is_op or task.status in FINISHED_STATES:
                return  # operations run on the server / in the pane and cannot be stopped from here
            task.cancel_requested = True
            self.version += 1
            if task.status == QUEUED:
                task.status = CANCELLED  # the dispatcher drops it from its lane queue (no O(n) removal here)
                emit = True
            else:
                emit = False
        if emit:
            self.task_failed.emit(task.id, "Cancelled")

    def cancel_all(self):
        with self._lock:
            ids = [t.id for t in self.tasks.values() if t.status in (QUEUED, RUNNING) and not t.is_op]
        for tid in ids:
            self.cancel_task(tid)
        if ids:
            self.log_event.emit("WARNING", f"Cancelled {len(ids)} transfer(s).")

    def retry_task(self, task_id: str):
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task.is_op or task.status not in (FAILED, CANCELLED):
                return
            task.status = QUEUED
            task.cancel_requested = False
            task.error_msg = ""
            task.transferred_size = 0
            task.speed = task.eta = 0.0
            task.attempts = 0
            task.transient_failure = False
            if task.id not in self._pending_ids:  # a cancelled task may still be listed there
                self._push_pending(task)
            self.version += 1
        self.task_requeued.emit(task.id)
        self._wake.set()

    def retry_failed(self, *_):
        with self._lock:
            ids = [t.id for t in self.tasks.values() if t.status == FAILED and not t.is_op]
        for tid in ids:
            self.retry_task(tid)
        if ids:
            self.log_event.emit("INFO", f"Retrying {len(ids)} failed transfer(s).")

    def retry_interrupted(self):
        """After a reconnect: retries the transfers the lost connection broke, not those that
        failed for another reason (no permission, file missing, disk full)."""
        with self._lock:
            ids = [t.id for t in self.tasks.values()
                   if t.status == FAILED and not t.is_op and t.transient_failure]
        for tid in ids:
            self.retry_task(tid)
        if ids:
            self.log_event.emit("INFO", f"Retrying {len(ids)} interrupted transfer(s).")

    def clear_finished(self):
        with self._lock:
            for tid in [tid for tid, t in self.tasks.items() if t.status in FINISHED_STATES]:
                t = self.tasks.pop(tid)
                t.on_status = None
                self._counts[(t.status, t.is_op)] -= 1
            self.version += 1
        self.queue_cleared.emit()

    def active_count(self) -> int:
        """Queued or running transfers (file operations cannot be cancelled, so not counted)."""
        with self._lock:
            return self._counts[(QUEUED, False)] + self._counts[(RUNNING, False)]

    def stats(self) -> Tuple[int, int, int, float]:
        """Returns (running, queued, failed, total_speed_bytes_per_sec). Kept as counts, so the
        list's refresh does not walk every task of a queue with 100 000 files."""
        with self._lock:
            c = self._counts
            running = c[(RUNNING, False)] + c[(RUNNING, True)]
            queued = c[(QUEUED, False)] + c[(QUEUED, True)]
            failed = c[(FAILED, False)]  # "N failed" offers a retry, which operations do not have
            speed = sum(t.speed for t in self._active.values())
            return running, queued, failed, speed

    def _track(self, task: TransferTask):
        """Counts ``task`` from now on (call with ``_lock`` held, once it is in ``tasks``)."""
        task.on_status = self._status_changed
        self._counts[(task.status, task.is_op)] += 1

    def _status_changed(self, task: TransferTask, old: str, new: str):
        with self._lock:
            if self.tasks.get(task.id) is task:
                self._counts[(old, task.is_op)] -= 1
                self._counts[(new, task.is_op)] += 1

    def stop(self):
        self.is_running = False
        with self._lock:
            for task in self.tasks.values():
                task.cancel_requested = True
        self._wake.set()

    # ------------------------------------------------------------------ internals
    def _enqueue(self, task_type: str, src: str, dst: str, size: int = 0):
        if size <= 0 and task_type == "upload":
            try:
                size = os.path.getsize(src)
            except OSError:
                size = 0
        task = TransferTask(task_type, src, dst, size=size)
        with self._lock:
            self.tasks[task.id] = task
            self._track(task)
            self._push_pending(task)
            self.version += 1
        self.task_added.emit(task)
        self._wake.set()

    def _push_pending(self, task: TransferTask):
        """Queues ``task`` at the end of its lane (call with ``_lock`` held)."""
        lane = "large" if task.is_large else ("small" if task.is_small else "mid")
        self._seq += 1
        task._seq = self._seq
        self._lanes[lane].append(task)
        self._pending_ids.add(task.id)

    def _has_pending(self) -> bool:
        return bool(self._pending_ids)

    def _lane_head(self, lane: str) -> Optional[TransferTask]:
        """First task of ``lane`` still waiting; drops cancelled ones on the way (``_lock`` held)."""
        q = self._lanes[lane]
        while q:
            t = q[0]
            if t.cancel_requested or t.status != QUEUED:
                q.popleft()
                self._pending_ids.discard(t.id)
                continue
            return t
        return None

    def _next_to_start(self) -> Tuple[Optional[TransferTask], str]:
        """The task the dispatcher starts next and its lane, or (None, "") (``_lock`` held).

        Same order as one queue: files queued after a large one wait for it, a full mid-size
        lane lets small files further back go first, and a large file runs alone."""
        small, mid, large = self._lane_head("small"), self._lane_head("mid"), self._lane_head("large")
        barrier = large._seq if large is not None else float("inf")
        best, lane = None, ""
        if small is not None and small._seq < barrier:
            best, lane = small, "small"
        if (mid is not None and mid._seq < barrier and self._mid_active() < self.max_concurrent
                and (best is None or mid._seq < best._seq)):
            best, lane = mid, "mid"
        if best is not None:
            return best, lane
        waiting_before = any(t is not None and t._seq < barrier for t in (small, mid))
        if large is not None and not self._active and not waiting_before:
            return large, "large"
        return None, ""

    def _dispatcher_loop(self):
        while self.is_running:
            self._wake.wait(0.25)
            self._wake.clear()
            if not self.is_running:
                break
            with self._lock:
                if not self._has_pending() or not self.conn.is_connected:
                    continue
                limit = min(MAX_CONCURRENT_SMALL, self.channel_cap)
                while not self._large_running and len(self._active) < limit:
                    nxt, lane = self._next_to_start()
                    if nxt is None:
                        break
                    if not all(c is not None and c.is_connected for c in self._task_conns(nxt)):
                        break  # the left computer is (re)connecting: keep the queue order
                    self._lanes[lane].popleft()
                    self._pending_ids.discard(nxt.id)
                    if lane == "large":
                        self._large_running = True
                    self._start_task(nxt, lane)

    def _mid_active(self) -> int:
        return sum(1 for t in self._active.values() if t.lane == "mid")

    def _start_task(self, task: TransferTask, lane: str = "mid"):
        task.lane = lane
        task.status = RUNNING
        run = task.run = object()  # this run (a retry may start the next one before it ends)
        self._active[task.id] = task
        self.version += 1
        threading.Thread(target=self._run_task, args=(task, run), name=f"nodehop-xfer-{task.id}",
                         daemon=True).start()

    def _on_task_finished(self, task: TransferTask, run=None):
        with self._lock:
            if run is not None and task.run is not run:
                # Retried right after it failed: the new run owns the task now (it used to be
                # dropped from the active ones here, and a large one unblocked the queue)
                self._wake.set()
                return
            task.end_time = time.time()
            self._active.pop(task.id, None)
            if task.lane == "large":
                self._large_running = False
            if not self._active and not self._has_pending():
                self.channel_cap = MAX_CONCURRENT_SMALL  # free channels may differ next time
            self.version += 1
        self._wake.set()

    def _acquire_sftp(self, task: TransferTask):
        """A dedicated SFTP session for ``task``. When the server refuses another channel
        while other transfers run, lower the limit and wait for one of theirs, instead of
        falling back to the shared session (which would also stall folder browsing)."""
        sftp = self.conn.acquire_sftp()
        if sftp is not None:
            with self._lock:
                self._sessions_held += 1
            return sftp
        with self._lock:
            holding = self._sessions_held
            if 0 < holding < self.channel_cap:
                self.channel_cap = holding
                if not self._cap_warned:
                    self._cap_warned = True
                    self.log_event.emit("WARNING", f"The server allows only {holding} parallel SFTP "
                                                   f"session(s) here; transferring {holding} at a time.")
        while True:
            with self._lock:
                # Only wait if another task actually holds a dedicated session that will be
                # returned to the pool; otherwise waiting would livelock when no task got one.
                others_holding = self._sessions_held > 0
            if not others_holding or task.cancel_requested or not self.conn.is_connected:
                sftp = self.conn.acquire_sftp()  # None: use the shared session
                if sftp is not None:
                    with self._lock:
                        self._sessions_held += 1
                return sftp
            time.sleep(0.2)
            sftp = self.conn.acquire_sftp(open_new=False)
            if sftp is not None:
                with self._lock:
                    self._sessions_held += 1
                return sftp

    def _task_conns(self, task: TransferTask) -> tuple:
        """Connections a task needs: (source, destination) for relays, (server,) otherwise."""
        if task.type == "push":
            return self.peer, self.conn
        if task.type == "pull":
            return self.conn, self.peer
        return (self.conn,)

    def _target_key(self, task: TransferTask) -> tuple:
        """The file ``task`` writes, the same for every task that writes it."""
        if task.type == "download":
            path = os.path.join(task.dst_path, local_name_for(task.src_path))
            return "local", os.path.normcase(os.path.abspath(path))
        name = _local_basename(task.src_path) if task.type == "upload" else posixpath.basename(task.src_path.rstrip("/"))
        return _host_id(self._task_conns(task)[-1]), task.dst_path.rstrip("/") + "/" + name

    @contextmanager
    def _own_target(self, task: TransferTask):
        """Waits until no other transfer writes the same file, then keeps others away from it."""
        key = self._target_key(task)
        with _BUSY_COND:
            while key in _BUSY_TARGETS:
                if task.cancel_requested or not self.is_running:
                    raise TransferCancelled()
                _BUSY_COND.wait(0.2)
            _BUSY_TARGETS.add(key)
        try:
            yield
        finally:
            with _BUSY_COND:
                _BUSY_TARGETS.discard(key)
                _BUSY_COND.notify_all()

    def _run_task(self, task: TransferTask, run=None):
        task.start_time = time.time()
        self.task_started.emit(task.id)
        try:
            with self._own_target(task):
                self._run_attempts(task)
            task.status = COMPLETED
            task.transferred_size = task.total_size
            task.speed = 0.0
            task.eta = 0.0
            self.task_completed.emit(task.id)
            elapsed = max(0.001, time.time() - task.start_time)
            verb = {"upload": "Uploaded", "download": "Downloaded"}.get(task.type, "Copied")
            how = ", server to server" if task.direct else ""
            self.log_event.emit("SUCCESS", f"{verb} "
                                           f"'{task.filename}' ({_fmt_size(task.total_size)} in {elapsed:.1f} s{how})")
        except TransferCancelled:
            task.status = CANCELLED
            task.speed = 0.0
            self.task_failed.emit(task.id, "Cancelled")
            self.log_event.emit("WARNING", f"Transfer cancelled: {task.filename}")
        except Exception as e:  # noqa: BLE001
            task.transient_failure = _is_transient(e)
            task.speed = 0.0
            task.error_msg = str(e) or e.__class__.__name__
            task.status = FAILED
            self.task_failed.emit(task.id, task.error_msg)
            self.log_event.emit("ERROR", f"Transfer failed ({task.filename}): {task.error_msg}")
        finally:
            self._on_task_finished(task, run)

    def _run_attempts(self, task: TransferTask):
        """Transfers ``task``, again after a network error; raises when it did not work."""
        while True:
            if task.cancel_requested:
                raise TransferCancelled()
            conns = self._task_conns(task)
            if not all(c is not None and c.is_connected for c in conns):
                raise ConnectionError("Not connected to server.")
            task.attempts += 1
            try:
                if task.type in RELAY_TYPES:
                    with _dedicated_sftp(conns[0]) as src, _dedicated_sftp(conns[1]) as dst:
                        task.transferred_size = 0
                        self._exec_relay(task, src, dst, conns[0], conns[1])
                    break
                sftp = self._acquire_sftp(task)
                shared = sftp is None
                broken = False
                try:
                    if shared:
                        if not self.conn.sftp:
                            raise ConnectionError("Not connected to server.")
                        with self.conn._lock:
                            self._transfer(task, self.conn.sftp)
                    else:
                        self._transfer(task, sftp)
                except BaseException:
                    broken = True
                    raise
                finally:
                    if not shared:
                        with self._lock:
                            self._sessions_held = max(0, self._sessions_held - 1)
                        self.conn.release_sftp(sftp, broken=broken)
                break
            except Exception as e:
                if task.cancel_requested or isinstance(e, (TransferCancelled, InterruptedError)):
                    raise TransferCancelled() from e
                if task.attempts <= MAX_RETRIES and _is_transient(e) and all(c.check_alive() for c in conns):
                    self.log_event.emit("WARNING", f"Retrying '{task.filename}' after error: {e}")
                    time.sleep(1.0 * task.attempts)
                    continue
                raise

    def _make_callback(self, task: TransferTask):
        last = {"t": time.time(), "b": 0}

        def cb(transferred, total):
            if task.cancel_requested or not self.is_running:
                raise TransferCancelled()
            task.transferred_size = transferred
            if total:
                task.total_size = total
            now = time.time()
            dt = now - last["t"]
            if dt >= 0.3:
                inst = (transferred - last["b"]) / dt
                # Exponential smoothing gives a calmer speed / ETA readout
                task.speed = inst if task.speed <= 0 else (0.6 * task.speed + 0.4 * inst)
                remaining = max(0, (total or task.total_size) - transferred)
                task.eta = (remaining / task.speed) if task.speed > 0 else 0
                last["t"] = now
                last["b"] = transferred
                self.task_progress.emit(task.id, transferred, total, task.speed, task.eta)
        return cb

    def _transfer(self, task: TransferTask, sftp: paramiko.SFTPClient):
        task.transferred_size = 0
        if task.type == "upload":
            self._exec_upload(task, sftp)
        else:
            self._exec_download(task, sftp)

    @staticmethod
    def _drop_old_part(task: TransferTask, part_path: str, remove):
        """The source changed since the last attempt of ``task``: its old part is of no use."""
        old, task.part_path = task.part_path, part_path
        if old and old != part_path:
            try:
                remove(old)
            except Exception:  # noqa: BLE001 - only leftovers
                pass

    RESUME_CHUNK = 256 * 1024
    PREFETCH_MAX_REQUESTS = 64

    @classmethod
    def _bounded_prefetch(cls, rf, file_size: int):
        """Prefetch with bounded concurrent requests so slow writers cannot trigger OOM."""
        try:
            rf.prefetch(file_size, max_concurrent_requests=cls.PREFETCH_MAX_REQUESTS)
        except TypeError:
            rf.prefetch(file_size)

    @classmethod
    def _bounded_sftp_get(cls, sftp: paramiko.SFTPClient, remote_path: str, local_path: str, cb):
        try:
            sftp.get(remote_path, local_path, callback=cb,
                     max_concurrent_prefetch_requests=cls.PREFETCH_MAX_REQUESTS)
        except TypeError:
            sftp.get(remote_path, local_path, callback=cb)

    def _exec_upload(self, task: TransferTask, sftp: paramiko.SFTPClient):
        local_path = task.src_path
        remote_path = task.dst_path
        lst = os.stat(local_path)
        task.update_size(lst.st_size)

        existing_mode = None
        try:
            rst = sftp.stat(remote_path)
        except IOError as e:
            if getattr(e, "errno", None) != errno.ENOENT:
                raise
            # Every caller passes the destination folder: when it is gone, never create a file
            # under the folder's name
            raise IOError(errno.ENOENT, f"Remote folder not found: {remote_path}") from e
        try:
            if stat.S_ISDIR(rst.st_mode):
                remote_path = remote_path.rstrip("/") + "/" + os.path.basename(local_path)
                rst = sftp.stat(remote_path)  # IOError: the file does not exist there yet
            if not stat.S_ISDIR(rst.st_mode):
                existing_mode = stat.S_IMODE(rst.st_mode)
        except IOError:
            pass

        cb = self._make_callback(task)
        # Written to a ".nodehop-part" file and renamed when complete: an interrupted upload
        # never leaves a truncated file under the real name, and an existing (older, shorter)
        # file is never mistaken for a partial upload and "resumed" into a corrupt mix.
        part_path = part_path_for(remote_path, platform.node(), os.path.abspath(local_path),
                                  lst.st_size, lst.st_mtime)
        self._drop_old_part(task, part_path, sftp.remove)

        resume_offset = 0
        try:
            part_st = sftp.stat(part_path)
            part_size = part_st.st_size or 0
            # Do not resume from a stale partial file older than the current source file
            stale = bool(part_st.st_mtime and lst.st_mtime and lst.st_mtime > part_st.st_mtime + 2)
            if not stale and 0 < part_size < task.total_size:
                resume_offset = part_size
        except IOError:
            pass

        try:
            if resume_offset > 0:
                self.log_event.emit("INFO", f"Resuming upload of '{task.filename}' from {format_size(resume_offset)}...")
                with open(local_path, "rb") as lf:
                    lf.seek(resume_offset)
                    with sftp.open(part_path, "r+b") as rf:
                        rf.seek(resume_offset)
                        rf.set_pipelined(True)  # do not wait for an ACK per chunk
                        transferred = resume_offset
                        cb(transferred, task.total_size)
                        while transferred < task.total_size:
                            if task.cancel_requested or not self.is_running:
                                raise TransferCancelled()
                            chunk = lf.read(self.RESUME_CHUNK)
                            if not chunk:
                                break
                            rf.write(chunk)
                            transferred += len(chunk)
                            cb(transferred, task.total_size)
                got = sftp.stat(part_path).st_size
                if got != task.total_size:
                    raise IOError(f"size mismatch after resume ({got} of {task.total_size} bytes) - socket closed?")
            else:
                sftp.put(local_path, part_path, callback=cb, confirm=True)
        except BaseException:
            if task.cancel_requested:
                try:
                    sftp.remove(part_path)
                except Exception:
                    pass
            raise

        try:
            # keep the modification time, so the folder comparison and make-like tools see
            # the same file on both sides
            sftp.utime(part_path, (lst.st_atime, lst.st_mtime))
            # an overwritten file keeps its permissions; a new one gets the local ones
            # (scripts stay executable), never group/world-writable
            mode = existing_mode if existing_mode is not None else (stat.S_IMODE(lst.st_mode) & ~0o022)
            sftp.chmod(part_path, mode)
        except IOError:
            pass
        replace_remote_file(sftp, part_path, remote_path)

    def _exec_download(self, task: TransferTask, sftp: paramiko.SFTPClient):
        remote_path = task.src_path
        local_path = task.dst_path
        if not os.path.isdir(local_path):
            # Every caller passes the destination folder: when it is gone (deleted while the
            # file waited in the queue), never write a file under the folder's name
            raise IOError(errno.ENOENT, f"Local folder not found: {local_path}")
        name = local_name_for(remote_path)
        if name != posixpath.basename(remote_path.rstrip("/")):
            self.log_event.emit("INFO", f"'{task.filename}' is not a valid file name here; saved as '{name}'.")
        local_path = os.path.join(local_path, name)

        remote_mtime = None
        try:
            rst = sftp.stat(remote_path)
            if isinstance(rst.st_size, (int, float)):
                task.update_size(int(rst.st_size))
            remote_mtime = rst.st_mtime
        except Exception:
            pass

        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        part_path = part_path_for(local_path, _host_id(self.conn), remote_path, task.total_size, remote_mtime)
        self._drop_old_part(task, part_path, os.remove)
        cb = self._make_callback(task)

        # Check for resumable download (ignore partial files older than the remote source, and
        # never resume when the server does not tell the time: the file may be another one)
        resume_offset = 0
        if remote_mtime and os.path.exists(part_path) and task.total_size > 0:
            try:
                pst = os.stat(part_path)
                stale = bool(remote_mtime and pst.st_mtime and remote_mtime > pst.st_mtime + 2)
                if not stale and 0 < pst.st_size < task.total_size:
                    resume_offset = pst.st_size
            except OSError:
                pass

        try:
            if resume_offset > 0:
                self.log_event.emit("INFO", f"Resuming download of '{task.filename}' from {format_size(resume_offset)}...")
                with sftp.open(remote_path, "rb") as rf:
                    rf.seek(resume_offset)
                    # bounded read-ahead of the rest of the file
                    self._bounded_prefetch(rf, task.total_size)
                    with open(part_path, "ab") as lf:
                        transferred = resume_offset
                        cb(transferred, task.total_size)
                        while transferred < task.total_size:
                            if task.cancel_requested or not self.is_running:
                                raise TransferCancelled()
                            chunk = rf.read(min(self.RESUME_CHUNK, task.total_size - transferred))
                            if not chunk:
                                break
                            lf.write(chunk)
                            transferred += len(chunk)
                            cb(transferred, task.total_size)
                got = os.path.getsize(part_path)
                if got != task.total_size:
                    raise IOError(f"size mismatch after resume ({got} of {task.total_size} bytes) - socket closed?")
            else:
                self._bounded_sftp_get(sftp, remote_path, part_path, cb)
        except BaseException:
            if task.cancel_requested:
                try:
                    if os.path.exists(part_path):
                        os.remove(part_path)
                except OSError:
                    pass
            raise
        if remote_mtime:
            try:
                os.utime(part_path, (time.time(), remote_mtime))
            except OSError:
                pass
        os.replace(part_path, local_path)

    RELAY_CHUNK = 1024 * 1024

    def _exec_relay(self, task: TransferTask, src_sftp: paramiko.SFTPClient, dst_sftp: paramiko.SFTPClient,
                    src_conn=None, dst_conn=None):
        """Server-to-server copy: directly between the servers when they can reach each other
        (see nodehop.direct_copy), else streamed through this computer (nothing is written to
        its disk)."""
        src_path = task.src_path
        dst_path = task.dst_path
        sst = src_sftp.stat(src_path)
        task.update_size(int(sst.st_size or 0))

        existing_mode = None
        try:
            dstst = dst_sftp.stat(dst_path)
            if stat.S_ISDIR(dstst.st_mode):
                dst_path = dst_path.rstrip("/") + "/" + posixpath.basename(src_path.rstrip("/"))
                dstst = dst_sftp.stat(dst_path)  # IOError: not there yet
            if not stat.S_ISDIR(dstst.st_mode):
                existing_mode = stat.S_IMODE(dstst.st_mode)
        except IOError:
            pass

        # Same ".nodehop-part" + rename scheme as uploads: never a truncated file under the real name
        part_path = part_path_for(dst_path, _host_id(src_conn), src_path, task.total_size, sst.st_mtime)
        self._drop_old_part(task, part_path, dst_sftp.remove)
        resume_offset = 0
        try:
            part_st = dst_sftp.stat(part_path)
            part_size = part_st.st_size or 0
            stale = bool(part_st.st_mtime and sst.st_mtime and sst.st_mtime > part_st.st_mtime + 2)
            if sst.st_mtime and not stale and 0 < part_size < task.total_size:
                resume_offset = part_size
        except IOError:
            pass
        if resume_offset:
            self.log_event.emit("INFO", f"Resuming copy of '{task.filename}' from {format_size(resume_offset)}...")

        cb = self._make_callback(task)
        try:
            if (self.direct_enabled and src_conn is not None and dst_conn is not None
                    and task.total_size - resume_offset >= direct_copy.DIRECT_MIN_SIZE):
                resume_offset = self._try_direct(task, src_conn, dst_conn, src_path, part_path,
                                                 resume_offset, dst_sftp, cb)
            if task.cancel_requested or not self.is_running:
                raise TransferCancelled()
            if resume_offset < task.total_size:  # (the direct copy may have sent it all)
                with src_sftp.open(src_path, "rb") as rf:
                    rf.seek(resume_offset)
                    if task.total_size > resume_offset:
                        self._bounded_prefetch(rf, task.total_size)  # bounded read-ahead: no OOM
                    with dst_sftp.open(part_path, "r+b" if resume_offset else "wb") as wf:
                        wf.seek(resume_offset)
                        wf.set_pipelined(True)
                        transferred = resume_offset
                        cb(transferred, task.total_size)
                        while transferred < task.total_size:
                            if task.cancel_requested or not self.is_running:
                                raise TransferCancelled()
                            chunk = rf.read(min(self.RELAY_CHUNK, task.total_size - transferred))
                            if not chunk:
                                break
                            wf.write(chunk)
                            transferred += len(chunk)
                            cb(transferred, task.total_size)
        except BaseException:
            if task.cancel_requested:
                try:
                    dst_sftp.remove(part_path)
                except Exception:
                    pass
            raise
        got = dst_sftp.stat(part_path).st_size
        if got != task.total_size:
            raise IOError(f"size mismatch after copy ({got} of {task.total_size} bytes) - socket closed?")
        try:
            dst_sftp.utime(part_path, (sst.st_atime or time.time(), sst.st_mtime))
            mode = existing_mode if existing_mode is not None else (stat.S_IMODE(sst.st_mode or 0o644) & ~0o022)
            dst_sftp.chmod(part_path, mode)
        except IOError:
            pass
        replace_remote_file(dst_sftp, part_path, dst_path)

    def _try_direct(self, task: TransferTask, src_conn, dst_conn, src_path: str, part_path: str,
                    offset: int, dst_sftp: paramiko.SFTPClient, cb) -> int:
        """Send the file server to server if possible. Returns the offset the copy through this
        computer continues from (the full size when the direct copy finished)."""
        mode, _note = self.direct_routes.route(src_conn, dst_conn, self.log_event.emit)
        if mode is None:
            return offset
        task.direct = True

        def check_cancelled():
            if task.cancel_requested or not self.is_running:
                raise TransferCancelled()

        try:
            direct_copy.copy_direct(mode, src_conn, dst_conn, src_path, part_path, offset,
                                    lambda: dst_sftp.stat(part_path).st_size or 0,
                                    lambda size: cb(size, task.total_size),
                                    check_cancelled=check_cancelled)
        except direct_copy.DirectUnavailable as e:
            task.direct = False
            self.log_event.emit("WARNING", f"Direct copy of '{task.filename}' stopped ({e}); "
                                           f"continuing through this computer.")
        except Exception:
            task.direct = False
            raise
        try:
            done = dst_sftp.stat(part_path).st_size or 0
        except IOError:
            return 0
        # Continue from what arrived (a longer file than expected is copied again)
        return done if done <= task.total_size else 0

    def _expand_directory_safe(self, task_type: str, src: str, dst: str):
        # Folders are created on a pooled session of their own (where the server gives one),
        # so creating a big tree does not hold up browsing on the shared session
        mkdir_conn = self.conn if task_type == "upload" else (
            self._task_conns(TransferTask(task_type, src, dst))[1] if task_type in RELAY_TYPES else None)
        mkdir_sftp = None
        if mkdir_conn is not None and hasattr(mkdir_conn, "acquire_sftp"):
            try:
                mkdir_sftp = mkdir_conn.acquire_sftp()
            except Exception:  # noqa: BLE001
                mkdir_sftp = None
        self._mkdir_sessions.map = {id(mkdir_conn): mkdir_sftp} if mkdir_sftp is not None else {}
        try:
            self._expand_directory_queue(task_type, src, dst)
        finally:
            self._mkdir_sessions.map = {}
            if mkdir_sftp is not None:
                mkdir_conn.release_sftp(mkdir_sftp, broken=not mkdir_conn.check_alive())

    def _expand_directory_queue(self, task_type: str, src: str, dst: str):
        try:
            if task_type == "upload":
                count = self._expand_directory(task_type, src, dst, visited=set(), depth=0)
            else:
                src_conn = self.conn if task_type == "download" else \
                    self._task_conns(TransferTask(task_type, src, dst))[0]
                if src_conn is None:
                    raise ConnectionError("Not connected to both computers.")
                lister, release = self._open_lister(src_conn)
                try:
                    count = self._expand_directory(task_type, src, dst, visited=set(), depth=0, lister=lister)
                finally:
                    release()
            label = _local_basename(src) if task_type == "upload" else (posixpath.basename(src.rstrip("/")) or src)
            self.log_event.emit("INFO", f"Queued folder '{label}' ({count} file(s)).")
        except Exception as e:  # noqa: BLE001
            self.log_event.emit("ERROR", f"Could not queue folder '{src}': {e}")

    @staticmethod
    def _open_lister(conn):
        """(list function, release function) for walking a remote folder tree. Lists on a
        pooled SFTP session of its own, so a big tree never holds up browsing on the shared
        one; each folder costs one request pair (the listing also returns the resolved path)."""
        sftp = conn.acquire_sftp() if hasattr(conn, "acquire_sftp") else None
        if sftp is None:
            return (lambda path: conn.list_dir_resolved(path, show_hidden=True)), (lambda: None)
        broken = [False]

        def lister(path: str):
            try:
                return conn.list_with(sftp, path, True)
            except IOError:
                raise  # a missing or unreadable folder: the session itself is fine
            except Exception:
                broken[0] = True
                raise

        return lister, (lambda: conn.release_sftp(sftp, broken=broken[0]))

    def _expand_directory(self, task_type: str, src: str, dst: str, visited: set, depth: int,
                          lister=None) -> int:
        """Recursively traverses folders and queues individual file tasks. Returns number of files queued.
        ``lister(path) -> (resolved path, entries)`` lists remote folders (downloads and relays)."""
        if depth > 64 or not self.is_running:
            return 0
        count = 0
        if task_type in RELAY_TYPES:
            return self._expand_relay_directory(task_type, src, dst, visited, depth, lister)
        if task_type == "upload":
            dir_name = _local_basename(src)
            target_remote_dir = dst.rstrip("/") + "/" + dir_name
            self._remote_mkdir(target_remote_dir)

            for root, dirs, files in os.walk(src):
                rel_path = os.path.relpath(root, src)
                curr_remote_dir = target_remote_dir if rel_path == "." else target_remote_dir + "/" + rel_path.replace("\\", "/")
                for d in dirs:
                    self._remote_mkdir(curr_remote_dir + "/" + d)
                for f in files:
                    loc_file = os.path.join(root, f)
                    try:
                        f_size = os.path.getsize(loc_file)
                    except OSError:
                        self.log_event.emit("WARNING", f"Skipped unreadable file: {loc_file}")
                        continue
                    self._enqueue("upload", loc_file, curr_remote_dir, size=f_size)
                    count += 1
        else:  # download
            if lister is None:
                lister = lambda path: self.conn.list_dir_resolved(path, show_hidden=True)  # noqa: E731
            try:
                real, items = lister(src)
            except Exception as e:
                self.log_event.emit("WARNING", f"Could not list remote folder '{src}': {e}")
                return 0
            if real in visited:
                self.log_event.emit("WARNING", f"Skipped symlink loop: {src}")
                return 0
            visited.add(real)

            target_local_dir = os.path.join(dst, local_name_for(src))
            os.makedirs(target_local_dir, exist_ok=True)

            for item in items:
                if item["is_dir"]:
                    count += self._expand_directory("download", item["path"], target_local_dir, visited,
                                                    depth + 1, lister)
                else:
                    self._enqueue("download", item["path"], target_local_dir, size=item["size"])
                    count += 1
        return count

    def _expand_relay_directory(self, task_type: str, src: str, dst: str, visited: set, depth: int,
                                lister=None) -> int:
        if depth > 64 or not self.is_running:
            return 0
        src_conn, dst_conn = self._task_conns(TransferTask(task_type, src, dst))
        if src_conn is None or dst_conn is None:
            raise ConnectionError("Not connected to both computers.")
        if lister is None:
            lister = lambda path: src_conn.list_dir_resolved(path, show_hidden=True)  # noqa: E731
        try:
            real, items = lister(src)
        except Exception as e:
            self.log_event.emit("WARNING", f"Could not list folder '{src}': {e}")
            return 0
        if real in visited:
            self.log_event.emit("WARNING", f"Skipped symlink loop: {src}")
            return 0
        visited.add(real)
        target_dir = dst.rstrip("/") + "/" + posixpath.basename(src.rstrip("/"))
        self._remote_mkdir(target_dir, dst_conn)
        count = 0
        for item in items:
            if item["is_dir"]:
                count += self._expand_relay_directory(task_type, item["path"], target_dir, visited,
                                                      depth + 1, lister)
            else:
                self._enqueue(task_type, item["path"], target_dir, size=item["size"])
                count += 1
        return count

    def _remote_mkdir(self, path: str, conn=None):
        conn = conn or self.conn
        own = getattr(self._mkdir_sessions, "map", {}).get(id(conn))
        if own is not None:  # the folder walk's own session: no lock needed
            self._mkdir_with(own, path)
            return
        with conn._lock:
            if not conn.sftp:
                raise ConnectionError("Not connected to server.")
            self._mkdir_with(conn.sftp, path)

    @staticmethod
    def _mkdir_with(sftp, path: str):
        try:
            sftp.mkdir(path)
        except IOError as mkdir_err:
            # Most likely "already exists" - verify it really is a directory
            try:
                st = sftp.stat(path)
            except IOError:
                raise IOError(f"Could not create remote folder '{path}': {mkdir_err}") from mkdir_err
            if not stat.S_ISDIR(st.st_mode):
                raise IOError(f"Remote path exists and is not a folder: {path}")


@contextmanager
def _dedicated_sftp(conn):
    """An SFTP session from ``conn``'s pool for one relay copy. Never falls back to the shared
    session: holding two connections' locks at once could deadlock a push against a pull."""
    sftp = conn.acquire_sftp()
    if sftp is None:
        raise ConnectionError("Could not open an SFTP session - socket closed?")
    broken = False
    try:
        yield sftp
    except BaseException:
        broken = True
        raise
    finally:
        conn.release_sftp(sftp, broken=broken)


def _fmt_size(n: int) -> str:
    return format_size(n)
