"""
Small helpers for running blocking work (network I/O, recursive deletes, ...)
off the GUI thread without leaking or prematurely destroying QThread objects.

Usage:
    run_async(fn, args..., on_result=callback, on_error=callback)

Callbacks are always invoked on the GUI thread. If the optional ``owner``
QObject is destroyed before the job finishes, callbacks are silently dropped,
so closing a dialog while a job is running can never crash the application.
"""
import queue
import threading
import time
import traceback
from typing import Any, Callable, Optional

from PyQt6.QtCore import QCoreApplication, QObject, Qt, QTimer, pyqtSignal

try:
    from PyQt6 import sip
except ImportError:  # pragma: no cover
    import sip  # type: ignore


class _JobSignals(QObject):
    result = pyqtSignal(object)
    error = pyqtSignal(str)


class _DaemonPool:
    """Bounded pool of daemon threads. Unlike QThreadPool, its destructor never blocks
    process exit forever when a background network/disk call is still stuck."""

    def __init__(self, max_threads: int = 32):
        self._max_threads = max_threads
        self._q: "queue.Queue" = queue.Queue()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._workers = 0
        self._idle = 0
        self._pending = 0  # queued + running
        self._unclaimed = 0  # queued jobs no worker has taken yet
        self._starting = 0  # workers started that are not waiting for a job yet

    def start(self, job: Callable[[], None]):
        with self._lock:
            self._pending += 1
            self._unclaimed += 1
            self._q.put(job)
            # One free worker per queued job: with two jobs and one idle worker, the second
            # job used to wait until the first ended (a delete or compress may take hours)
            if self._unclaimed > self._idle + self._starting and self._workers < self._max_threads:
                self._workers += 1
                self._starting += 1
                t = threading.Thread(target=self._run_worker, name=f"nodehop-async-{self._workers}", daemon=True)
                t.start()

    def start_dedicated(self, job: Callable[[], None]):
        """Runs ``job`` on a new thread (counted by wait_for_done, outside the pool's limit)."""
        with self._lock:
            self._pending += 1

        def run():
            try:
                job()
            finally:
                with self._cond:
                    self._pending -= 1
                    if self._pending == 0:
                        self._cond.notify_all()

        threading.Thread(target=run, name="nodehop-async-long", daemon=True).start()

    def _run_worker(self):
        first = True
        while True:
            try:
                with self._lock:
                    self._idle += 1
                    if first:
                        self._starting -= 1
                        first = False
                job = None
                try:
                    job = self._q.get(timeout=30.0)
                finally:
                    with self._lock:
                        self._idle -= 1
                        if job is not None:
                            self._unclaimed -= 1
            except queue.Empty:
                with self._lock:
                    if self._q.empty():
                        self._workers -= 1
                        return
                continue
            try:
                job()
            finally:
                with self._cond:
                    self._pending -= 1
                    if self._pending == 0:
                        self._cond.notify_all()

    def wait_for_done(self, timeout_ms: int = 2000) -> bool:
        deadline = time.monotonic() + max(0.0, timeout_ms / 1000.0)
        with self._cond:
            while self._pending > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True


# Keep strong references to signal objects until their job finished,
# otherwise Python may garbage-collect them while the job is still queued.
_live_signals = set()
_live_lock = threading.Lock()
_pool: Optional[_DaemonPool] = None


def _get_pool() -> _DaemonPool:
    global _pool
    if _pool is None:
        _pool = _DaemonPool(max_threads=32)  # shared by every connection tab
    return _pool


def _alive(obj: Optional[QObject]) -> bool:
    if obj is None:
        return True
    try:
        return not sip.isdeleted(obj)
    except Exception:
        return False


def call_later(owner: QObject, msec: int, fn: Callable[[], Any]) -> None:
    """Runs ``fn`` on the GUI thread after ``msec`` ms, unless ``owner`` was deleted by then.
    PyQt6 has no QTimer.singleShot(msec, context, slot) overload, so use this instead."""
    def _fire():
        if _alive(owner):
            fn()
    QTimer.singleShot(msec, _fire)


def run_async(fn: Callable, *args,
              on_result: Optional[Callable[[Any], None]] = None,
              on_error: Optional[Callable[[str], None]] = None,
              owner: Optional[QObject] = None,
              dedicated: bool = False,
              **kwargs) -> None:
    """Runs ``fn(*args, **kwargs)`` on a daemon worker thread.

    ``dedicated``: on a thread of its own instead of the shared pool. For jobs that may take
    minutes or hours (compressing, copying or deleting on a server, folder sizes): enough of
    them at once used to take every pool thread, so folder listings waited behind them."""
    sig = _JobSignals()
    app = QCoreApplication.instance()
    if app is not None and sig.thread() is not app.thread():
        sig.moveToThread(app.thread())
    with _live_lock:
        _live_signals.add(sig)

    def _release():
        with _live_lock:
            _live_signals.discard(sig)
        try:
            sig.deleteLater()
        except RuntimeError:
            pass

    def _done_ok(res):
        _release()
        if on_result and _alive(owner):
            on_result(res)

    def _done_err(msg):
        _release()
        if on_error and _alive(owner):
            on_error(msg)

    sig.result.connect(_done_ok, Qt.ConnectionType.QueuedConnection)
    sig.error.connect(_done_err, Qt.ConnectionType.QueuedConnection)

    def _job():
        try:
            res = fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            traceback.print_exc()
            try:
                sig.error.emit(msg)
            except RuntimeError:
                _release()
            return
        except BaseException:
            _release()
            raise
        try:
            sig.result.emit(res)
        except RuntimeError:
            _release()

    if dedicated:
        _get_pool().start_dedicated(_job)
    else:
        _get_pool().start(_job)


def wait_for_all(timeout_ms: int = 2000):
    """Waits (bounded) for background jobs to finish; used on shutdown."""
    if _pool is not None:
        _pool.wait_for_done(timeout_ms)
