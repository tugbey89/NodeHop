import stat
import sys
import time
import os
import subprocess
from datetime import datetime
from typing import Union, Optional, List

def format_size(size_bytes: Union[int, float]) -> str:
    """Formats bytes to human readable format (e.g. 1.25 MB)."""
    if size_bytes is None or size_bytes < 0:
        return "0 B"
    for unit in ['B', 'KB', 'MB', 'GB', 'TB', 'PB']:
        if abs(size_bytes) < 1024.0:
            if unit == 'B':
                return f"{int(size_bytes)} B"
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} EB"

def format_time(timestamp: Union[int, float]) -> str:
    """Formats unix timestamp to YYYY-MM-DD HH:MM:SS."""
    if not timestamp:
        return "-"
    try:
        dt = datetime.fromtimestamp(timestamp)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "-"

def format_ago(seconds: float) -> str:
    """How long ago, roughly: 'just now', '5 min ago', '3 h ago', '2 days ago'."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    days = seconds // 86400
    return f"{days} day{'' if days == 1 else 's'} ago"

def format_permissions(mode: int) -> str:
    """Converts file mode (stat.st_mode) to rwxrwxrwx string."""
    try:
        return stat.filemode(mode)
    except Exception:
        return "----------"

def format_speed(bytes_per_sec: float) -> str:
    """Formats transfer speed in KB/s or MB/s."""
    if bytes_per_sec < 0:
        return "0 B/s"
    if bytes_per_sec < 1024:
        return f"{bytes_per_sec:.1f} B/s"
    elif bytes_per_sec < 1024 * 1024:
        return f"{bytes_per_sec / 1024:.1f} KB/s"
    elif bytes_per_sec < 1024 * 1024 * 1024:
        return f"{bytes_per_sec / (1024 * 1024):.2f} MB/s"
    else:
        return f"{bytes_per_sec / (1024 * 1024 * 1024):.2f} GB/s"

def format_eta(seconds: float) -> str:
    """Formats remaining seconds into mm:ss or hh:mm:ss."""
    if seconds is None or seconds <= 0 or seconds > 86400 * 7:
        return "--:--"
    seconds = int(seconds)
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"

def _get_windows_explorer_dirs() -> List[str]:
    """Detects directories currently open in Windows File Explorer windows/tabs."""
    ps_cmd = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "(New-Object -ComObject Shell.Application).Windows() | ForEach-Object { "
        "try { $p = $_.Document.Folder.Self.Path; if ($p) { Write-Output $p } } catch {} }"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            text=True, encoding="utf-8", errors="replace", timeout=4,
            stderr=subprocess.DEVNULL, creationflags=creationflags,
        )
    except Exception:
        return []
    dirs: List[str] = []
    seen = set()
    for line in out.splitlines():
        p = line.strip()
        if not p or not os.path.isdir(p):
            continue
        norm = os.path.normpath(p)
        key = os.path.normcase(norm)
        if key not in seen:
            seen.add(key)
            dirs.append(norm)
    return dirs


def _get_macos_finder_dirs() -> List[str]:
    """Detects directories currently open in macOS Finder windows via AppleScript."""
    script = (
        'if application "Finder" is running then\n'
        '  tell application "Finder"\n'
        '    set out to ""\n'
        '    repeat with w in Finder windows\n'
        '      try\n'
        '        set out to out & POSIX path of (target of w as alias) & linefeed\n'
        '      end try\n'
        '    end repeat\n'
        '    return out\n'
        '  end tell\n'
        'end if'
    )
    try:
        out = subprocess.check_output(
            ["osascript", "-e", script],
            text=True, encoding="utf-8", errors="replace", timeout=3,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return []
    dirs: List[str] = []
    for line in out.splitlines():
        p = line.strip()
        if not p:
            continue
        norm = p.rstrip("/") or "/"
        if os.path.isdir(norm) and norm not in dirs:
            dirs.append(norm)
    return dirs


def get_open_file_manager_dirs() -> List[str]:
    """
    Detects directories currently open in desktop file managers (File Explorer on Windows;
    Finder on macOS; Nautilus, Nemo, Thunar, Dolphin, etc. on Linux).
    Returns a list of unique directory paths, ordered with the most relevant first.
    """
    if sys.platform == "win32":
        return _get_windows_explorer_dirs()
    if sys.platform == "darwin":
        return _get_macos_finder_dirs()
    if not hasattr(os, "getuid"):
        return []
    fm_names = ('nautilus', 'nemo', 'thunar', 'dolphin', 'caja', 'pcmanfm')
    try:
        out = subprocess.check_output(['pgrep', '-u', str(os.getuid()), '-d', ' ', '|'.join(fm_names)], text=True, timeout=2, stderr=subprocess.DEVNULL)
        pids = [p.strip() for p in out.split() if p.strip()]
    except Exception:
        pids = []

    # Get active window titles to prioritize
    win_titles = []
    try:
        w_out = subprocess.check_output(['xprop', '-root', '_NET_CLIENT_LIST'], text=True, timeout=2, stderr=subprocess.DEVNULL)
        if '#' in w_out:
            win_ids = w_out.split('#')[1].strip().split(',')
            for wid in win_ids:
                wid = wid.strip()
                try:
                    w_class = subprocess.check_output(['xprop', '-id', wid, 'WM_CLASS'], text=True, timeout=2, stderr=subprocess.DEVNULL).lower()
                    if any(fm in w_class for fm in fm_names):
                        w_name = subprocess.check_output(['xprop', '-id', wid, '_NET_WM_NAME'], text=True, timeout=2, stderr=subprocess.DEVNULL).strip()
                        if '"' in w_name:
                            title = w_name.split('"')[1]
                            win_titles.append(title)
                except Exception:
                    pass
    except Exception:
        pass

    system_prefix = (
        '/proc', '/sys', '/dev', '/run', '/tmp',
        str(os.path.expanduser('~/.local')),
        str(os.path.expanduser('~/.config')),
        str(os.path.expanduser('~/.cache'))
    )

    candidates = []
    for pid in pids:
        fd_dir = f'/proc/{pid}/fd'
        if not os.path.exists(fd_dir):
            continue
        try:
            for fd in os.listdir(fd_dir):
                target = os.path.join(fd_dir, fd)
                try:
                    dest = os.readlink(target)
                    if os.path.isabs(dest) and os.path.isdir(dest):
                        if not any(dest.startswith(pfx) for pfx in system_prefix):
                            if dest not in candidates:
                                candidates.append(dest)
                except Exception:
                    pass
        except Exception:
            pass

    # Order candidates: if matches window title, prioritize
    ordered = []
    for title in win_titles:
        for c in candidates:
            if os.path.basename(c) == title or title in c:
                if c not in ordered:
                    ordered.append(c)
    for c in candidates:
        if c not in ordered:
            ordered.append(c)

    return ordered

def get_local_terminal_cwd() -> Optional[str]:
    """
    Finds the working directory of the most recently active local interactive terminal shell
    (bash, zsh, sh, fish) for the current user.
    """
    if sys.platform in ("win32", "darwin"):
        return None
    script = (
        'for dev in $(ls -t /dev/pts/ 2>/dev/null); do '
        '  case "$dev" in '
        '    ptmx) continue ;; '
        '    [0-9]*) '
        '      tty="pts/$dev"; '
        '      for p in $(pgrep -u "$USER" -t "$tty" 2>/dev/null); do '
        '        c=$(readlink -e "/proc/$p/cwd" 2>/dev/null); '
        '        if [ -n "$c" ] && [ -d "$c" ]; then '
        '          echo "$c"; '
        '          exit 0; '
        '        fi; '
        '      done ;; '
        '  esac; '
        'done; '
        'ps -u "$USER" -o pid=,tty=,comm= 2>/dev/null | while read -r pid tty comm; do '
        '  if [ -n "$tty" ] && [ "$tty" != "?" ]; then '
        '    case "$comm" in '
        '      *bash*|*zsh*|*sh*|*csh*|*tcsh*|*fish*) '
        '        c=$(readlink -e "/proc/$pid/cwd" 2>/dev/null); '
        '        if [ -n "$c" ] && [ -d "$c" ]; then '
        '          echo "$c"; '
        '          exit 0; '
        '        fi ;; '
        '    esac; '
        '  fi; '
        'done'
    )
    try:
        out = subprocess.check_output(["sh", "-c", script], text=True, timeout=3).strip()
        if out and os.path.isabs(out) and os.path.isdir(out):
            return out
    except Exception:
        pass
    return None
