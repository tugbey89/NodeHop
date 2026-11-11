import stat
import time
from datetime import datetime
from typing import Union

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
