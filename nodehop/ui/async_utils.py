"""
Small helpers for running blocking work (network I/O, recursive deletes, ...)
off the GUI thread without leaking or prematurely destroying QThread objects.

Usage:
    run_async(fn, args..., on_result=callback, on_error=callback)

Callbacks are always invoked on the GUI thread. If the optional ``owner``
QObject is destroyed before the job finishes, callbacks are silently dropped,
so closing a dialog while a job is running can never crash the application.
"""
import traceback
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot

try:
    from PyQt6 import sip
except ImportError:  # pragma: no cover
    import sip  # type: ignore


class _JobSignals(QObject):
    result = pyqtSignal(object)
    error = pyqtSignal(str)


class _Job(QRunnable):
    def __init__(self, fn: Callable, args, kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = _JobSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self):
        try:
            res = self.fn(*self.args, **self.kwargs)
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            traceback.print_exc()
            try:
                self.signals.error.emit(msg)
            except RuntimeError:
                pass
            return
        try:
            self.signals.result.emit(res)
        except RuntimeError:
            pass


# Keep strong references to signal objects until their job finished,
# otherwise Python may garbage-collect them while the job is still queued.
_live_signals = set()

_pool: Optional[QThreadPool] = None


def _get_pool() -> QThreadPool:
    global _pool
    if _pool is None:
        _pool = QThreadPool()
        _pool.setMaxThreadCount(16)  # shared by every connection tab
    return _pool


def _alive(obj: Optional[QObject]) -> bool:
    if obj is None:
        return True
    try:
        return not sip.isdeleted(obj)
    except Exception:
        return False


def run_async(fn: Callable, *args,
              on_result: Optional[Callable[[Any], None]] = None,
              on_error: Optional[Callable[[str], None]] = None,
              owner: Optional[QObject] = None,
              **kwargs) -> None:
    """Runs ``fn(*args, **kwargs)`` on a worker thread."""
    job = _Job(fn, args, kwargs)
    sig = job.signals
    _live_signals.add(sig)

    def _done_ok(res):
        _live_signals.discard(sig)
        if on_result and _alive(owner):
            on_result(res)

    def _done_err(msg):
        _live_signals.discard(sig)
        if on_error and _alive(owner):
            on_error(msg)

    sig.result.connect(_done_ok)
    sig.error.connect(_done_err)
    _get_pool().start(job)


def wait_for_all(timeout_ms: int = 2000):
    """Waits (bounded) for background jobs to finish; used on shutdown."""
    if _pool is not None:
        _pool.waitForDone(timeout_ms)
