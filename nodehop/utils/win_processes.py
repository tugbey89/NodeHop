"""Process list of this Windows computer, asked from Windows directly.

Starting PowerShell for every refresh cost about half a second of CPU each time, and its
output lost letters outside the console's code page in command lines.
"""
import ctypes
import sys
import time
from typing import Any, Dict, List

TH32CS_SNAPPROCESS = 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_COMMAND_LINE_INFORMATION = 60  # NtQueryInformationProcess, since Windows 8.1
FILETIME_UNIX_EPOCH = 116444736000000000  # 1970-01-01 in 100 ns steps since 1601

if sys.platform == "win32":
    from ctypes import wintypes

    class _ProcessEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    class _MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                    ("Buffer", ctypes.c_void_p)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _nt = ctypes.WinDLL("ntdll")
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.K32GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_MemoryCounters), wintypes.DWORD]
    _nt.NtQueryInformationProcess.restype = wintypes.LONG
    _nt.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]


def _command_line(handle) -> str:
    need = wintypes.ULONG(0)
    _nt.NtQueryInformationProcess(handle, PROCESS_COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(need))
    if not need.value:
        return ""
    buf = ctypes.create_string_buffer(need.value)
    if _nt.NtQueryInformationProcess(handle, PROCESS_COMMAND_LINE_INFORMATION, buf, need.value,
                                     ctypes.byref(need)) < 0:
        return ""
    text = _UnicodeString.from_buffer(buf)
    return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else ""


def list_processes() -> List[Dict[str, Any]]:
    """[{pid, ppid, age (seconds), mem (bytes), args}] of the processes whose command line this
    user may read (others are left out)."""
    snapshot = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    pids = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = _k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            pids.append((entry.th32ProcessID, entry.th32ParentProcessID))
            more = _k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snapshot)

    now = time.time()
    out = []
    for pid, ppid in pids:
        handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid) if pid else None
        if not handle:
            continue
        try:
            args = _command_line(handle)
            if not args:
                continue
            created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
            age = 0
            if _k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended),
                                    ctypes.byref(kernel), ctypes.byref(user)):
                ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
                age = max(0, int(now - (ticks - FILETIME_UNIX_EPOCH) / 1e7))
            mem = _MemoryCounters()
            mem.cb = ctypes.sizeof(mem)
            _k32.K32GetProcessMemoryInfo(handle, ctypes.byref(mem), mem.cb)
            out.append({"pid": pid, "ppid": ppid, "age": age, "mem": mem.WorkingSetSize, "args": args})
        finally:
            _k32.CloseHandle(handle)
    return out
