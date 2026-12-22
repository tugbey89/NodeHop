"""
The "Processes" tab: your own running processes (by default only scripts: python, bash,
R, julia, ...) on this computer, on the other computer shown on the left side, and on the
server. Listed with ``ps`` (PowerShell on Windows for this computer), over the existing
SSH connection for the remote ones.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QMessageBox, QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QVBoxLayout, QWidget
)

from nodehop.ui import theme
from nodehop.ui.async_utils import run_async
from nodehop.ui.shrinking_bar import ShrinkingBar

REFRESH_MS = 10000
HIDDEN_EVERY = 3  # while the tab is not on screen: list every 3rd tick (only to notice ended scripts)
NOTIFY_MIN_SECONDS = 60  # scripts that ran shorter than this end without a notification
SORT_ROLE = Qt.ItemDataRole.UserRole + 1

# ----------------------------------------------------------------------------- parsing
_PYTHON = re.compile(r"^(python|pypy)[\d.]*[wmd]?$|^ipython[\d.]*$")
_SHELLS = {"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "fish", "csh", "tcsh"}
_OTHER = re.compile(r"^(perl[\d.]*|ruby[\d.]*|rscript|r|julia|node|nodejs|deno|bun|php[\d.]*|lua[\d.]*|"
                    r"luajit|octave|octave-cli|matlab|tclsh[\d.]*|wish[\d.]*|pwsh|powershell)$")
_SCRIPT_EXT = (".py", ".sh", ".bash", ".zsh", ".pl", ".rb", ".r", ".jl", ".js", ".lua", ".m", ".ps1")
# options (of shells / python) whose value is the next word
_SHELL_ARG_OPTS = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
_PY_ARG_OPTS = {"-W", "-X", "-Q"}
_TOKEN = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')


def _tokens(args: str) -> List[str]:
    return [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'" else t for t in _TOKEN.findall(args or "")]


def _base(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("/\\"))[-1] if path else ""


def classify(args: str) -> Tuple[bool, str, str]:
    """(is it a script, script label, interpreter) for a process command line.

    A script is an interpreter running a program file (``python train.py``,
    ``bash run.sh``, ``Rscript fit.R``, ``python -m pkg``), not an interactive shell or REPL."""
    toks = _tokens(args)
    if not toks:
        return False, "", ""
    exe = _base(toks[0]).lstrip("-")
    low = exe.lower()
    if low.endswith(".exe"):
        low = low[:-4]
    rest = toks[1:]
    if low.endswith(_SCRIPT_EXT):  # started directly (shebang) and listed by its own name
        return True, exe, ""
    if _PYTHON.match(low):
        i = 0
        while i < len(rest):
            t = rest[i]
            if t == "-m" and i + 1 < len(rest):
                return True, f"-m {rest[i + 1]}", exe
            if t.startswith("-m") and len(t) > 2:
                return True, f"-m {t[2:]}", exe
            if t == "-c":
                return True, "-c …", exe
            if t in _PY_ARG_OPTS:
                i += 2
                continue
            if t.startswith("-"):
                i += 1
                continue
            return True, _base(t), exe
        return False, "", exe
    if low in _SHELLS:
        i = 0
        while i < len(rest):
            t = rest[i]
            if t == "-c" or (t.startswith("-") and not t.startswith("--") and "c" in t[1:]):
                return False, "", exe  # `sh -c '…'`: a wrapper; what it runs is listed itself
            if t in _SHELL_ARG_OPTS:
                i += 2
                continue
            if t.startswith(("-", "+")):
                i += 1
                continue
            return True, _base(t), exe
        return False, "", exe  # interactive shell
    if _OTHER.match(low):
        for i, t in enumerate(rest):
            if t.startswith("--file="):
                return True, _base(t[7:]), exe
            if t.lower() in ("-file", "-f", "--file") and low in ("pwsh", "powershell", "r") and i + 1 < len(rest):
                return True, _base(rest[i + 1]), exe
            if t.startswith("-"):
                continue
            if low in ("r", "pwsh", "powershell", "matlab"):
                continue  # these take their program only through an option
            return True, _base(t), exe
        return False, "", exe
    return False, "", ""


def parse_etime(text: str) -> int:
    """ps ELAPSED ([[dd-]hh:]mm:ss) -> seconds."""
    text = (text or "").strip()
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d) if d.isdigit() else 0
    secs = 0
    for part in text.split(":"):
        if not part.isdigit():
            return 0
        secs = secs * 60 + int(part)
    return days * 86400 + secs


def format_duration(secs: int) -> str:
    secs = max(0, int(secs))
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def _row(pid: int, ppid: int, stat: str, secs: int, cpu: str, mem: str, args: str) -> Dict[str, Any]:
    is_script, script, interp = classify(args)
    return {"pid": pid, "ppid": ppid, "stat": stat, "secs": secs, "cpu": cpu, "mem": mem,
            "args": args, "is_script": is_script, "script": script, "interp": interp}


SELF_MARK = "NODEHOP_SELF"
# Runs in `sh` (the login shell may be csh): our own shell, its parent and its children
# (ps) are left out of the list
_LIST_INNER = (f'echo "{SELF_MARK} $$ $PPID"; '
               'ps -ww -x -o pid=,ppid=,stat=,etime=,pcpu=,pmem=,args= 2>/dev/null '
               '|| ps x -o pid=,ppid=,stat=,etime=,pcpu=,pmem=,args=')
LIST_CMD = "sh -c " + shlex.quote(_LIST_INNER)


def parse_ps(out: str, skip_pids=()) -> List[Dict[str, Any]]:
    skip = set(skip_pids)
    me = None
    rows = []
    for line in (out or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(SELF_MARK):
            ids = [int(x) for x in line.split()[1:] if x.isdigit()]
            if ids:
                me = ids[0]
                skip.update(ids)
            continue
        parts = line.split(None, 6)
        if len(parts) < 7 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        rows.append(_row(pid, ppid, parts[2], parse_etime(parts[3]), parts[4], parts[5], parts[6]))
    return [r for r in rows if r["pid"] not in skip and (me is None or r["ppid"] != me)]


def _sh_pid(pid: int) -> str:
    return shlex.quote(str(int(pid)))


def details_cmd(pid: int) -> str:
    p = _sh_pid(pid)
    inner = (f"p={p}; "
             'ps -ww -o pid,ppid,user,stat,lstart,etime,pcpu,pmem,rss,args -p "$p" 2>/dev/null '
             '|| ps -o pid,ppid,stat,etime,args -p "$p"; '
             'echo; echo "Working folder:"; '
             'readlink "/proc/$p/cwd" 2>/dev/null || lsof -a -p "$p" -d cwd -Fn 2>/dev/null | sed -n "s/^n//p"; '
             'echo; echo "Open files:"; '
             '{ ls -l "/proc/$p/fd" 2>/dev/null | sed -n "s/.* -> //p" || lsof -p "$p" -Fn 2>/dev/null | sed -n "s/^n//p"; } '
             '| grep "^/" | grep -v "^/dev/" | sort -u | head -60')
    return "sh -c " + shlex.quote(inner)


def cwd_cmd(pid: int) -> str:
    p = _sh_pid(pid)
    inner = (f'p={p}; readlink "/proc/$p/cwd" 2>/dev/null '
             '|| lsof -a -p "$p" -d cwd -Fn 2>/dev/null | sed -n "s/^n//p"')
    return "sh -c " + shlex.quote(inner)


# ----------------------------------------------------------------------------- sources
class LocalShell:
    """This computer, with the same exec_command() as an SSH connection."""
    is_connected = True
    current_site_info: Dict[str, Any] = {}

    def exec_command(self, cmd: str, timeout: int = 30) -> Tuple[int, str, str]:
        if sys.platform == "win32":
            argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            argv = ["/bin/sh", "-c", cmd]
            flags = 0
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, creationflags=flags)
        return p.returncode, p.stdout, p.stderr


_WIN_LIST = (
    "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | ForEach-Object { "
    "[pscustomobject]@{ pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; "
    "age=$(if ($_.CreationDate) { [int]((Get-Date) - $_.CreationDate).TotalSeconds } else { 0 }); "
    "mem=[long]$_.WorkingSetSize; args=[string]$_.CommandLine } } | ConvertTo-Json -Compress"
)


class ProcessSource:
    """Lists processes of one computer: the server, the left-side computer (both over SSH)
    or this computer."""

    def __init__(self, conn, local: bool = False):
        self.conn = conn
        self.local = local
        self.windows = local and sys.platform == "win32"

    @property
    def available(self) -> bool:
        return bool(self.conn is not None and self.conn.is_connected)

    def origin(self) -> str:
        if self.local:
            return "local"
        site = getattr(self.conn, "current_site_info", None) or {}
        return f"{site.get('username', '')}@{site.get('host', '')}:{site.get('port', 22) or 22}"

    def list(self) -> List[Dict[str, Any]]:
        if self.windows:
            return self._list_windows()
        code, out, err = self.conn.exec_command(LIST_CMD, timeout=15)
        rows = parse_ps(out, skip_pids=(os.getpid(),) if self.local else ())
        if not rows and SELF_MARK not in (out or ""):
            raise RuntimeError((err or out or f"exit code {code}").strip()[:300])
        if not rows and code != 0:
            raise RuntimeError("ps is not available on this computer")
        return rows

    def _list_windows(self) -> List[Dict[str, Any]]:
        try:
            from nodehop.utils.win_processes import list_processes
            data = list_processes()
        except (ImportError, OSError, AttributeError):
            data = []
        if not data:  # (at least NodeHop itself is always listed)
            data = self._list_with_powershell()
        own = os.getpid()
        rows = []
        for d in data:
            try:
                pid = int(d.get("pid"))
            except (TypeError, ValueError):
                continue
            if pid == own:
                continue
            mem = int(d.get("mem") or 0)
            rows.append(_row(pid, int(d.get("ppid") or 0), "", int(d.get("age") or 0), "",
                             f"{mem / (1024 * 1024):.0f} MB", str(d.get("args") or "")))
        return rows

    def _list_with_powershell(self) -> List[Dict[str, Any]]:
        code, out, err = self.conn.exec_command(_WIN_LIST, timeout=20)
        if code != 0 and not out.strip():
            raise RuntimeError((err or f"exit code {code}").strip()[:300])
        data = json.loads(out) if out.strip() else []
        return [data] if isinstance(data, dict) else data

    def details(self, pid: int) -> str:
        if self.windows:
            cmd = (f"Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' | Format-List "
                   "ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine,CreationDate,WorkingSetSize,ThreadCount")
        else:
            cmd = details_cmd(pid)
        _code, out, err = self.conn.exec_command(cmd, timeout=10)
        return (out or "").rstrip() + (f"\n\n{err.strip()}" if err and err.strip() else "")

    def cwd(self, pid: int) -> str:
        if self.windows:
            return ""  # Windows does not tell another process's working folder
        _code, out, _err = self.conn.exec_command(cwd_cmd(pid), timeout=8)
        return next((l.strip() for l in (out or "").splitlines() if l.strip().startswith("/")), "")


# Ended scripts already announced, across all tabs (two tabs on one computer announce once)
_ANNOUNCED: Dict[Tuple[str, int, str], float] = {}


def _first_announcement(key: Tuple[str, int, str]) -> bool:
    now = time.time()
    if key in _ANNOUNCED:
        return False
    if len(_ANNOUNCED) > 2000:
        for k, t in list(_ANNOUNCED.items()):
            if now - t > 3600:
                del _ANNOUNCED[k]
        # Many scripts ending within the hour: still keep only the newest (oldest are first)
        for k in list(_ANNOUNCED)[:max(0, len(_ANNOUNCED) - 2000)]:
            del _ANNOUNCED[k]
    _ANNOUNCED[key] = now
    return True


# ----------------------------------------------------------------------------- widgets
class _SortItem(QTableWidgetItem):
    def __lt__(self, other):
        a, b = self.data(SORT_ROLE), other.data(SORT_ROLE)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


def _num(text: str) -> float:
    try:
        return float(str(text).split()[0].rstrip("%"))
    except (ValueError, IndexError):
        return -1.0


class ProcessDetailsDialog(QDialog):
    def __init__(self, title: str, text: str, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(title)
        self.resize(760, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        txt = QTextEdit()
        txt.setObjectName("console")
        txt.setReadOnly(True)
        txt.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        txt.setPlainText(text or "(no details)")
        lay.addWidget(txt)
        btn = QPushButton("Close")
        btn.clicked.connect(self.accept)
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignRight)


class ProcessMonitorWidget(QWidget):
    """Running processes of one computer, refreshed on a timer while shown."""
    open_folder_requested = pyqtSignal(str)
    open_terminal_requested = pyqtSignal(str)
    process_ended = pyqtSignal(str, str, str)  # title, message, level

    COLS = ["PID", "Script", "Interpreter", "CPU %", "Memory", "Running for", "State", "Command"]
    C_PID, C_SCRIPT, C_INTERP, C_CPU, C_MEM, C_TIME, C_STATE, C_CMD = range(8)

    def __init__(self, source: ProcessSource, parent=None):
        super().__init__(parent)
        self.source = source
        self._rows: List[Dict[str, Any]] = []
        self._scripts: Dict[int, Dict[str, Any]] = {}  # pid -> script seen in the last listing
        self._origin = ""
        self._first = True
        self._gen = 0
        self._busy = False
        self._ticks = 0
        self._error = ""
        self._opened = False  # shown at least once: only then is it watched while off screen
        self.name = "This Computer" if source.local else "Server"
        self._init_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._on_timer)
        if source.local:
            self.set_connected_state(True)

    # ------------------------------------------------------------ UI
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.ctrl_bar = bar  # ProcessSwitcher puts its "which computer" switch first
        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("paneSubtitle")
        self.header = ShrinkingBar(self, bar, self.lbl_status)
        bar.addWidget(self.lbl_status, 1)
        bar.addStretch()
        lbl = self.header.set_label

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setFixedWidth(140)
        self.filter_edit.setToolTip("Show only processes whose command contains this text")
        self.filter_edit.textChanged.connect(lambda _t: self._render())
        bar.addWidget(self.filter_edit)

        self.chk_scripts = QCheckBox()
        lbl(self.chk_scripts, "Scripts only", "Scripts", "📜")
        self.chk_scripts.setToolTip("Only scripts (python, bash, R, julia, perl, node…).\n"
                                    "Untick to see all of your processes.")
        self.chk_scripts.setChecked(True)
        self.chk_scripts.toggled.connect(lambda _c: self._render())
        bar.addWidget(self.chk_scripts)

        self.chk_notify = QCheckBox()
        lbl(self.chk_notify, "Notify when done", "Notify", "🔔")
        self.chk_notify.setToolTip(f"Tell me when a script that ran for over {NOTIFY_MIN_SECONDS} seconds ends")
        self.chk_notify.setChecked(True)
        bar.addWidget(self.chk_notify)

        self.chk_auto = QCheckBox()
        lbl(self.chk_auto, f"Auto-refresh ({REFRESH_MS // 1000}s)", f"Auto ({REFRESH_MS // 1000}s)", "Auto")
        self.chk_auto.setToolTip(f"Refresh the list every {REFRESH_MS // 1000} seconds")
        self.chk_auto.setChecked(True)
        self.chk_auto.toggled.connect(self._toggle_auto)
        bar.addWidget(self.chk_auto)

        self.btn_refresh = QPushButton()
        lbl(self.btn_refresh, "🔄 Refresh", "🔄 Refresh", "🔄")
        self.btn_refresh.setToolTip("Refresh the list now")
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)

        self.btn_folder = QPushButton()
        lbl(self.btn_folder, "📂 Go to Folder", "📂 Folder", "📂")
        self.btn_folder.setToolTip("Show the selected process's working folder in its side's file pane")
        self.btn_folder.clicked.connect(lambda: self._with_cwd(self.open_folder_requested.emit))
        bar.addWidget(self.btn_folder)

        self.btn_term = QPushButton()
        lbl(self.btn_term, "💻 Terminal", "💻 Terminal", "💻")
        self.btn_term.setToolTip("Open the built-in terminal in the selected process's working folder")
        self.btn_term.clicked.connect(lambda: self._with_cwd(self.open_terminal_requested.emit))
        bar.addWidget(self.btn_term)

        self.btn_details = QPushButton()
        lbl(self.btn_details, "ℹ Details", "ℹ Details", "ℹ")
        self.btn_details.setToolTip("Details of the selected process (folder, open files…)")
        self.btn_details.clicked.connect(self._show_details)
        bar.addWidget(self.btn_details)
        self.header.same_width(self.btn_refresh, self.btn_folder, self.btn_term, self.btn_details)
        layout.addLayout(bar)

        self.table = QTableWidget()
        self.table.setColumnCount(len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        hdr = self.table.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)  # titles line up with the texts below
        for c in range(len(self.COLS)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.C_CMD, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(self.C_PID, Qt.SortOrder.AscendingOrder)
        self.table.itemDoubleClicked.connect(lambda _i: self._show_details())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        layout.addWidget(self.table)
        self.header.set_status("Processes: Not connected")

    # ------------------------------------------------------------ state
    def set_connected_state(self, connected: bool):
        self._gen += 1
        self._busy = False
        self.btn_refresh.setEnabled(True)
        self._scripts = {}
        self._first = True
        self._error = ""
        if connected:
            self._origin = self.source.origin()
            if self.chk_auto.isChecked():
                self._timer.start()
            self.header.set_status(f"{self.name}: loading…")
            if self.isVisible():
                self.refresh()
        else:
            self._timer.stop()
            self._rows = []
            self._origin = ""
            self.table.setRowCount(0)
            self.header.set_status("Processes: Not connected")

    def showEvent(self, event):
        super().showEvent(event)
        self._opened = True
        if self.source.available and (self._first or self._error):
            QTimer.singleShot(0, self.refresh)

    def _toggle_auto(self, on: bool):
        if on and self.source.available:
            self._timer.start()
        else:
            self._timer.stop()

    def _on_timer(self):
        if not self.source.available:
            return
        self._ticks += 1
        if not self.isVisible():
            # off screen: only look now and then, to notice scripts that end (and only once
            # the list was opened: no work for those who never use it)
            if not self._opened or not self.chk_notify.isChecked() or self._ticks % HIDDEN_EVERY:
                return
        self.refresh()

    def refresh(self):
        if self._busy or not self.source.available:
            return
        self._busy = True
        self.btn_refresh.setEnabled(False)
        gen = self._gen

        def done(rows):
            if gen != self._gen:
                return
            self._busy = False
            self.btn_refresh.setEnabled(True)
            self._error = ""
            self._update(rows)

        def failed(msg):
            if gen != self._gen:
                return
            self._busy = False
            self.btn_refresh.setEnabled(True)
            self._error = msg
            self.header.set_status(f"{self.name}: could not list processes ({msg})")

        run_async(self.source.list, on_result=done, on_error=failed, owner=self)

    def _update(self, rows: List[Dict[str, Any]]):
        scripts = {r["pid"]: r for r in rows if r["is_script"]}
        if not self._first and self.chk_notify.isChecked():
            for pid, old in self._scripts.items():
                new = scripts.get(pid)
                if new is not None and new["args"] == old["args"]:
                    continue
                parent = self._scripts.get(old["ppid"])
                if parent is not None and parent["args"] == old["args"]:
                    continue  # a worker copy of a script (multiprocessing, data loaders)
                if old["secs"] >= NOTIFY_MIN_SECONDS:
                    self._announce_end(old)
        self._first = False
        self._scripts = scripts
        self._rows = rows
        self._render()

    def _announce_end(self, row: Dict[str, Any]):
        if not _first_announcement((self._origin, row["pid"], row["args"])):
            return
        title = f"Script ended: {row['script'] or row['interp']}"
        cmd = row["args"] if len(row["args"]) <= 160 else row["args"][:157] + "…"
        msg = f"{cmd}\nRan for at least {format_duration(row['secs'])} · PID {row['pid']}"
        self.process_ended.emit(title, msg, "info")

    # ------------------------------------------------------------ table
    def _visible_rows(self) -> List[Dict[str, Any]]:
        rows = self._rows
        if self.chk_scripts.isChecked():
            rows = [r for r in rows if r["is_script"]]
        needle = self.filter_edit.text().strip().lower()
        if needle:
            rows = [r for r in rows if needle in r["args"].lower() or needle == str(r["pid"])]
        return rows

    def _render(self):
        rows = self._visible_rows()
        cur = self.selected_pid()
        pal = theme.current()
        busy = QColor(pal.get("success", "#2e7d32"))
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                cells = [
                    (str(r["pid"]), r["pid"]),
                    (r["script"] or "", (r["script"] or "").lower()),
                    (r["interp"] or "", (r["interp"] or "").lower()),
                    (r["cpu"], _num(r["cpu"])),
                    (r["mem"] if r["mem"].endswith("MB") or not r["mem"] else f"{r['mem']}%", _num(r["mem"])),
                    (format_duration(r["secs"]), r["secs"]),
                    (r["stat"], r["stat"]),
                    (r["args"], r["args"].lower()),
                ]
                for c, (text, key) in enumerate(cells):
                    it = _SortItem(text)
                    it.setData(SORT_ROLE, key)
                    if c == self.C_PID:
                        it.setData(Qt.ItemDataRole.UserRole, r["pid"])
                    if c == self.C_CMD:
                        it.setToolTip(r["args"])
                    if c == self.C_CPU and _num(r["cpu"]) >= 50:
                        it.setForeground(busy)
                    self.table.setItem(i, c, it)
        finally:
            self.table.setSortingEnabled(sorting)
            self.table.setUpdatesEnabled(True)
        if cur is not None:
            for i in range(self.table.rowCount()):
                it = self.table.item(i, self.C_PID)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == cur:
                    self.table.selectRow(i)
                    break
        n_scripts = sum(1 for r in self._rows if r["is_script"])
        text = f"{self.name}: {n_scripts} script(s) running · {len(self._rows)} process(es)"
        if len(rows) != (n_scripts if self.chk_scripts.isChecked() else len(self._rows)):
            text += f" · {len(rows)} shown"
        self.header.set_status(text)

    def selected_pid(self) -> Optional[int]:
        row = self.table.currentRow()
        it = self.table.item(row, self.C_PID) if row >= 0 else None
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _selected_row(self) -> Optional[Dict[str, Any]]:
        pid = self.selected_pid()
        return next((r for r in self._rows if r["pid"] == pid), None)

    def _context_menu(self, pos):
        item = self.table.itemAt(pos)
        if item is None:
            return
        self.table.selectRow(item.row())
        row = self._selected_row()
        menu = QMenu(self)
        menu.addAction("📂 Go to Folder", lambda: self._with_cwd(self.open_folder_requested.emit))
        menu.addAction("💻 Open Terminal There", lambda: self._with_cwd(self.open_terminal_requested.emit))
        menu.addAction("ℹ Details", self._show_details)
        if row is not None:
            menu.addSeparator()
            menu.addAction("Copy Command", lambda: QApplication.clipboard().setText(row["args"]))
            menu.addAction("Copy PID", lambda: QApplication.clipboard().setText(str(row["pid"])))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _require_selection(self) -> Optional[int]:
        pid = self.selected_pid()
        if pid is None:
            QMessageBox.information(self, "No selection", "Please select a process first.")
        return pid

    def _with_cwd(self, callback):
        pid = self._require_selection()
        if pid is None or not self.source.available:
            return
        gen = self._gen

        def done(path):
            if gen != self._gen:
                return
            if path:
                callback(path)
            else:
                QMessageBox.warning(self, "Working folder",
                                    f"Could not find the working folder of process {pid} (it may have ended).")

        def failed(msg):
            if gen == self._gen:
                QMessageBox.warning(self, "Working folder", f"Could not read process {pid}:\n{msg}")

        run_async(self.source.cwd, pid, on_result=done, on_error=failed, owner=self)

    def _show_details(self):
        pid = self._require_selection()
        if pid is None or not self.source.available:
            return
        gen = self._gen

        def done(text):
            if gen != self._gen:
                return
            dlg = ProcessDetailsDialog(f"Process {pid} — {self.name}", text, parent=self.window())
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dlg.show()

        def failed(msg):
            if gen == self._gen:
                QMessageBox.warning(self, "Process details", f"Could not read process {pid}:\n{msg}")

        run_async(self.source.details, pid, on_result=done, on_error=failed, owner=self)


class ProcessSwitcher(QWidget):
    """
    The "Processes" tab: processes of the server (right side) and of the computer on the
    left side (this computer, or the other computer while it is shown there). A switch at
    the start of the header picks the one shown.
    """

    def __init__(self, server_conn, parent=None):
        super().__init__(parent)
        self.right = ProcessMonitorWidget(ProcessSource(server_conn), self)
        self.local = ProcessMonitorWidget(ProcessSource(LocalShell(), local=True), self)
        self.left: Optional[ProcessMonitorWidget] = None  # created by set_left_connection()
        self.left_active = False
        self._left_name = ""
        self._right_name = ""
        self._switches = []
        self.stack = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)
        for mon in (self.local, self.right):
            self.stack.addWidget(mon)
            self._add_switch(mon)
        self.stack.setCurrentWidget(self.local)  # works before any connection
        self._update_switches()

    def set_left_connection(self, host_conn):
        self.left = ProcessMonitorWidget(ProcessSource(host_conn), self)
        self.stack.addWidget(self.left)
        self._add_switch(self.left)
        self._update_switches()

    def monitors(self):
        return [m for m in (self.right, self.left, self.local) if m is not None]

    def monitor(self, which: str) -> Optional[ProcessMonitorWidget]:
        return {"right": self.right, "left": self.left, "local": self.local}.get(which)

    @property
    def left_monitor(self) -> ProcessMonitorWidget:
        return self.left if (self.left_active and self.left is not None) else self.local

    @property
    def showing_left(self) -> bool:
        return self.stack.currentWidget() is not self.right

    def _add_switch(self, mon: ProcessMonitorWidget):
        b_left, b_right = QPushButton(), QPushButton()
        for b, which in ((b_left, "left"), (b_right, "right")):
            b.setCheckable(True)
            b.setAutoExclusive(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, w=which: self.show_side(w))
        mon.ctrl_bar.insertWidget(0, b_left)
        mon.ctrl_bar.insertWidget(1, b_right)
        mon.ctrl_bar.insertSpacing(2, 8)
        self._switches.append((b_left, b_right))

    def set_names(self, right: Optional[str] = None, left: Optional[str] = None):
        if right is not None:
            self._right_name = right
            self.right.name = right
        if left:
            self._left_name = left
            if self.left is not None:
                self.left.name = left
        self._update_switches()

    def set_right_connected(self, connected: bool):
        self.right.set_connected_state(connected)

    def set_left_available(self, available: bool, name: str = ""):
        """Start / stop the other computer's list when it connects on the left side / goes away."""
        if name:
            self._left_name = name
            if self.left is not None:
                self.left.name = name
        available = bool(available and self.left is not None)
        if available != self.left_active:
            on_left = self.showing_left
            self.left_active = available
            self.left.set_connected_state(available)
            if on_left:
                self.stack.setCurrentWidget(self.left_monitor)
        self._update_switches()

    def show_side(self, which: str):
        self.stack.setCurrentWidget(self.left_monitor if which == "left" else self.right)
        self._update_switches()

    def _update_switches(self):
        left_on = self.showing_left
        left_name = (self._left_name or "Left") if self.left_active else "This Computer"
        for b_left, b_right in self._switches:
            b_left.setText("⬅ Left")
            b_right.setText("Right ➡")
            b_left.setToolTip(f"Processes on the left side: {left_name}")
            b_right.setToolTip(f"Processes on the right side: {self._right_name or 'Server'}")
            b_left.setChecked(left_on)
            b_right.setChecked(not left_on)
            for b in (b_left, b_right):
                b.ensurePolished()
                b.setMinimumWidth(b.sizeHint().width() + 8)
        for mon in self.monitors():
            mon.header.fit()
