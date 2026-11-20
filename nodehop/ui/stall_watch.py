"""
Freeze detector: if the GUI thread stops processing events for a few seconds
("Not responding"), write what it was doing to the log, once per freeze.

The Python stack shows Python code that blocks. When the GUI thread is stuck
inside Qt itself (the Python stack then only shows app.exec()), the native
stacks of all threads are also captured with gdb, if it is installed, so the
log shows which Qt / Chromium / library call was hanging.
"""
import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback

from PyQt6.QtCore import QTimer

STALL_SECONDS = 3.0
MAX_NATIVE_DUMPS = 2  # gdb pauses the process for a moment: only for the first freezes
_PR_SET_PTRACER = 0x59616D61


def _native_stacks(timeout: float = 25.0) -> str:
    gdb = shutil.which("gdb")
    if not gdb or not sys.platform.startswith("linux"):
        return ""
    cmd = [gdb, "-p", str(os.getpid()), "-batch", "-nx",
           "-ex", "set pagination off", "-ex", "set print thread-events off",
           "-ex", "info threads", "-ex", "thread apply all bt 25"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except OSError as e:
        return f"(gdb could not start: {e})"
    libc = None
    try:
        # Yama ptrace_scope=1 only lets ancestors attach: allow this one gdb process, for now
        libc = ctypes.CDLL(None)
        libc.prctl(_PR_SET_PTRACER, proc.pid, 0, 0, 0)
    except Exception:
        pass
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=2)
        except Exception:
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
        out = "(gdb timed out)"
    finally:
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        if libc is not None:
            try:
                libc.prctl(_PR_SET_PTRACER, 0, 0, 0, 0)
            except Exception:
                pass
    return out[-40000:]


def start(log_fn, parent) -> QTimer:
    beat = {"t": time.monotonic()}
    stop_ev = threading.Event()
    timer = QTimer(parent)
    timer.setInterval(200)
    timer.timeout.connect(lambda: beat.__setitem__("t", time.monotonic()))
    timer.start()
    if parent is not None:
        parent.destroyed.connect(stop_ev.set)
    gui_thread = threading.get_ident()

    def watch():
        reported = False
        native_dumps = 0
        while not stop_ev.wait(0.5):
            age = time.monotonic() - beat["t"]
            if age >= STALL_SECONDS and not reported:
                reported = True
                frame = sys._current_frames().get(gui_thread)
                stack = "".join(traceback.format_stack(frame)) if frame else "(no stack)"
                others = []
                for tid, fr in sys._current_frames().items():
                    if tid != gui_thread:
                        others.append(f"--- thread {tid}\n" + "".join(traceback.format_stack(fr)[-6:]))
                text = (f"GUI froze for {age:.1f}s+ (Not responding). GUI thread was in:\n{stack}\n"
                        f"Other Python threads:\n" + "\n".join(others))
                # Write the Python stacks first: if the app is killed while gdb runs
                # (the user closes the "Not responding" window), they are not lost
                log_fn(text)
                if native_dumps < MAX_NATIVE_DUMPS and not stop_ev.is_set():
                    native_dumps += 1
                    native = _native_stacks(timeout=12.0)
                    if native:
                        log_fn("Native stacks (gdb) of the freeze above:\n" + native)
            elif age < 1.0:
                reported = False

    threading.Thread(target=watch, name="nodehop-stall-watch", daemon=True).start()
    return timer
