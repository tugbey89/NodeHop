"""
Windows taskbar identity, relaunch properties, and multi-resolution ICO builder.

Why this exists:
Calling ``SetCurrentProcessExplicitAppUserModelID`` alone separates a running Python
GUI window from ``python.exe`` on the Windows taskbar, but if the user right-clicks
the taskbar button and chooses "Pin to taskbar", Windows Explorer still inspects the
window's COM ``IPropertyStore`` for relaunch properties. Without them, Explorer pins
``pythonw.exe`` with Python's own icon and no script argument.

Setting ``PKEY_AppUserModel_RelaunchCommand``, ``RelaunchDisplayNameResource``,
``RelaunchIconResource`` (pointing to a real ``.ico`` file), and ``PKEY_AppUserModel_ID``
on the main window's HWND makes taskbar pinning preserve the NodeHop icon, name,
launch target, and grouping.
"""
from __future__ import annotations

import os
import struct
import sys
import uuid
from typing import Dict, Iterable, Optional, Sequence, Tuple

APP_USER_MODEL_ID = "NodeHopApp.NodeHop"
APP_DISPLAY_NAME = "NodeHop"
ICO_SIZES: Tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)

_IID_IPROPERTYSTORE_STR = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
_FMTID_APPUSERMODEL_STR = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"

_PID_RELAUNCH_COMMAND = 2
_PID_RELAUNCH_ICON = 3
_PID_RELAUNCH_DISPLAY_NAME = 4
_PID_APP_USER_MODEL_ID = 5

_VT_EMPTY = 0
_VT_LPWSTR = 31


def set_process_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Sets the process-wide Windows AppUserModelID. Must be called before QApplication."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        hr = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return hr == 0
    except Exception:
        return False


def resolve_relaunch_command(
    main_script: str,
    executable: Optional[str] = None,
    frozen: Optional[bool] = None,
) -> str:
    """
    Returns the quoted Windows command line Explorer should store when pinning NodeHop.

    Prefers ``pythonw.exe`` next to ``sys.executable`` so launching from the pinned
    taskbar icon opens NodeHop cleanly without a console window.
    """
    exe = os.path.abspath(executable or sys.executable)
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if is_frozen:
        return f'"{exe}"'

    exe_dir, exe_name = os.path.split(exe)
    if exe_name.lower() == "python.exe":
        pythonw = os.path.join(exe_dir, "pythonw.exe")
        if os.path.isfile(pythonw):
            exe = pythonw

    script = os.path.abspath(main_script)
    return f'"{exe}" "{script}"'


def _png_dimensions(png_bytes: bytes) -> Tuple[int, int]:
    """Reads (width, height) from a PNG header."""
    if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a valid PNG image")
    return struct.unpack(">II", png_bytes[16:24])


def _png_to_dib_icon_entry(png_path: str) -> Optional[Tuple[int, int, bytes]]:
    """
    Encodes a PNG file as a 32-bit BGRA DIB + 1-bpp AND mask for maximum Windows
    ICO compatibility at small sizes (<= 48 px). Returns None if PyQt6 is unavailable.
    """
    try:
        from PyQt6.QtGui import QImage
    except Exception:
        return None

    img = QImage(png_path)
    if img.isNull():
        return None
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    stride = img.bytesPerLine()
    raw = memoryview(img.constBits().asarray(stride * h))

    xor_rows = []
    and_rows = []
    and_stride = ((w + 31) // 32) * 4
    for y in range(h - 1, -1, -1):
        row = bytes(raw[y * stride : y * stride + w * 4])
        xor_rows.append(row)
        mask = bytearray(and_stride)
        for x in range(w):
            # Format_ARGB32 is [B, G, R, A] in memory on little-endian CPUs
            if row[x * 4 + 3] == 0:
                mask[x >> 3] |= 0x80 >> (x & 7)
        and_rows.append(bytes(mask))

    xor_data = b"".join(xor_rows)
    and_data = b"".join(and_rows)
    bmp_header = struct.pack(
        "<IiiHHIIiiII",
        40,  # biSize
        w,
        h * 2,  # biHeight = XOR + AND
        1,  # biPlanes
        32,  # biBitCount
        0,  # BI_RGB
        len(xor_data) + len(and_data),
        0,
        0,
        0,
        0,
    )
    return w, h, bmp_header + xor_data + and_data


def build_ico_from_pngs(png_paths: Sequence[str], out_ico_path: str) -> bool:
    """
    Builds a multi-resolution Windows ``.ico`` file from PNG images.

    Sizes <= 48 px are stored as 32-bit BGRA DIBs (when PyQt6 is available) for full
    compatibility with all Windows Shell APIs; larger sizes are stored as PNG entries.
    """
    entries = []
    for path in png_paths:
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            png_bytes = f.read()
        w, h = _png_dimensions(png_bytes)
        if w > 256 or h > 256:
            continue
        payload = png_bytes
        if w <= 48 and h <= 48:
            dib = _png_to_dib_icon_entry(path)
            if dib is not None:
                w, h, payload = dib
        entries.append((w, h, payload))

    if not entries:
        return False

    os.makedirs(os.path.dirname(os.path.abspath(out_ico_path)), exist_ok=True)
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    dir_entries = []
    payloads = []
    for w, h, data in entries:
        bw = 0 if w >= 256 else w
        bh = 0 if h >= 256 else h
        dir_entries.append(struct.pack("<BBBBHHII", bw, bh, 0, 0, 1, 32, len(data), offset))
        payloads.append(data)
        offset += len(data)

    tmp_path = out_ico_path + ".tmp"
    try:
        with open(tmp_path, "wb") as f:
            f.write(header)
            for de in dir_entries:
                f.write(de)
            for data in payloads:
                f.write(data)
        os.replace(tmp_path, out_ico_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return True


def ensure_ico_file(base_dir: str, sizes: Iterable[int] = ICO_SIZES) -> Optional[str]:
    """Returns the path to ``assets/icons/nodehop.ico``, building it from PNGs if missing."""
    icons_dir = os.path.join(os.path.abspath(base_dir), "assets", "icons")
    ico_path = os.path.join(icons_dir, "nodehop.ico")
    if os.path.isfile(ico_path) and os.path.getsize(ico_path) > 0:
        return ico_path

    png_paths = [os.path.join(icons_dir, f"nodehop-{s}.png") for s in sizes]
    try:
        if build_ico_from_pngs(png_paths, ico_path):
            return ico_path
    except Exception:
        pass
    return None


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text: str) -> "_GUID":
            return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    class _PROPERTYKEY(ctypes.Structure):
        _fields_ = [
            ("fmtid", _GUID),
            ("pid", ctypes.c_uint32),
        ]

    class _PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", ctypes.c_uint16),
            ("wReserved1", ctypes.c_uint16),
            ("wReserved2", ctypes.c_uint16),
            ("wReserved3", ctypes.c_uint16),
            ("pwszVal", ctypes.c_void_p),
            ("_pad", ctypes.c_void_p),
        ]

    _IID_IPROPERTYSTORE = _GUID.from_str(_IID_IPROPERTYSTORE_STR)
    _FMTID_APPUSERMODEL = _GUID.from_str(_FMTID_APPUSERMODEL_STR)

    _PKEY_RELAUNCH_COMMAND = _PROPERTYKEY(_FMTID_APPUSERMODEL, _PID_RELAUNCH_COMMAND)
    _PKEY_RELAUNCH_ICON = _PROPERTYKEY(_FMTID_APPUSERMODEL, _PID_RELAUNCH_ICON)
    _PKEY_RELAUNCH_DISPLAY_NAME = _PROPERTYKEY(_FMTID_APPUSERMODEL, _PID_RELAUNCH_DISPLAY_NAME)
    _PKEY_APP_USER_MODEL_ID = _PROPERTYKEY(_FMTID_APPUSERMODEL, _PID_APP_USER_MODEL_ID)

    _RELEASE_PROTO = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _GET_VALUE_PROTO = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(_PROPERTYKEY),
        ctypes.POINTER(_PROPVARIANT),
    )
    _SET_VALUE_PROTO = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(_PROPERTYKEY),
        ctypes.POINTER(_PROPVARIANT),
    )
    _COMMIT_PROTO = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _shell32.SHGetPropertyStoreForWindow.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long

    _shlwapi = ctypes.WinDLL("shlwapi", use_last_error=True)
    _shlwapi.SHStrDupW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    _shlwapi.SHStrDupW.restype = ctypes.c_long

    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _ole32.PropVariantClear.argtypes = [ctypes.POINTER(_PROPVARIANT)]
    _ole32.PropVariantClear.restype = ctypes.c_long

    def _get_window_property_store(hwnd: int) -> Optional[ctypes.c_void_p]:
        store = ctypes.c_void_p()
        hr = _shell32.SHGetPropertyStoreForWindow(
            wintypes.HWND(int(hwnd)),
            ctypes.byref(_IID_IPROPERTYSTORE),
            ctypes.byref(store),
        )
        if hr != 0 or not store.value:
            return None
        return store

    def _vtable(store: ctypes.c_void_p):
        return ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

    def _set_string_prop(store: ctypes.c_void_p, pkey: _PROPERTYKEY, value: Optional[str]) -> bool:
        vtbl = _vtable(store)
        set_value = _SET_VALUE_PROTO(vtbl[6])
        pv = _PROPVARIANT()
        try:
            if value is None:
                pv.vt = _VT_EMPTY
            else:
                buf = ctypes.c_void_p()
                if _shlwapi.SHStrDupW(value, ctypes.byref(buf)) != 0:
                    return False
                pv.vt = _VT_LPWSTR
                pv.pwszVal = buf.value
            return set_value(store, ctypes.byref(pkey), ctypes.byref(pv)) == 0
        finally:
            _ole32.PropVariantClear(ctypes.byref(pv))

    def _get_string_prop(store: ctypes.c_void_p, pkey: _PROPERTYKEY) -> Optional[str]:
        vtbl = _vtable(store)
        get_value = _GET_VALUE_PROTO(vtbl[5])
        pv = _PROPVARIANT()
        try:
            if get_value(store, ctypes.byref(pkey), ctypes.byref(pv)) != 0:
                return None
            if pv.vt == _VT_LPWSTR and pv.pwszVal:
                return ctypes.wstring_at(pv.pwszVal)
            return None
        finally:
            _ole32.PropVariantClear(ctypes.byref(pv))

    def _release_store(store: ctypes.c_void_p) -> None:
        vtbl = _vtable(store)
        _RELEASE_PROTO(vtbl[2])(store)


def apply_window_taskbar_properties(
    hwnd: int,
    *,
    relaunch_command: str,
    display_name: str = APP_DISPLAY_NAME,
    icon_path: Optional[str] = None,
    app_id: str = APP_USER_MODEL_ID,
) -> bool:
    """
    Sets Windows taskbar relaunch properties on ``hwnd`` so right-clicking the
    taskbar button and choosing "Pin to taskbar" pins NodeHop with its own icon,
    name, and command instead of ``pythonw.exe``.

    Per Microsoft docs, the relaunch properties are written *before* setting the
    explicit ``PKEY_AppUserModel_ID`` on the window.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        store = _get_window_property_store(hwnd)
        if store is None:
            return False
        try:
            ok = True
            ok &= _set_string_prop(store, _PKEY_RELAUNCH_COMMAND, relaunch_command)
            ok &= _set_string_prop(store, _PKEY_RELAUNCH_DISPLAY_NAME, display_name)
            if icon_path and os.path.isfile(icon_path):
                icon_resource = f"{os.path.abspath(icon_path)},0"
                ok &= _set_string_prop(store, _PKEY_RELAUNCH_ICON, icon_resource)
            # Set explicit AppUserModelID last so Windows commits the relaunch metadata together
            ok &= _set_string_prop(store, _PKEY_APP_USER_MODEL_ID, app_id)
            return bool(ok)
        finally:
            _release_store(store)
    except Exception:
        return False


def clear_window_taskbar_properties(hwnd: int) -> bool:
    """
    Clears all taskbar properties previously set on ``hwnd`` (setting each to
    ``VT_EMPTY``). Microsoft docs require doing this before the window is destroyed
    to release shell resources.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        store = _get_window_property_store(hwnd)
        if store is None:
            return False
        try:
            ok = True
            for pkey in (
                _PKEY_APP_USER_MODEL_ID,
                _PKEY_RELAUNCH_ICON,
                _PKEY_RELAUNCH_DISPLAY_NAME,
                _PKEY_RELAUNCH_COMMAND,
            ):
                ok &= _set_string_prop(store, pkey, None)
            return bool(ok)
        finally:
            _release_store(store)
    except Exception:
        return False


def read_window_taskbar_properties(hwnd: int) -> Dict[str, Optional[str]]:
    """Reads back the taskbar AppUserModel properties currently attached to ``hwnd``."""
    if sys.platform != "win32" or not hwnd:
        return {}
    try:
        store = _get_window_property_store(hwnd)
        if store is None:
            return {}
        try:
            return {
                "app_id": _get_string_prop(store, _PKEY_APP_USER_MODEL_ID),
                "relaunch_command": _get_string_prop(store, _PKEY_RELAUNCH_COMMAND),
                "display_name": _get_string_prop(store, _PKEY_RELAUNCH_DISPLAY_NAME),
                "icon_resource": _get_string_prop(store, _PKEY_RELAUNCH_ICON),
            }
        finally:
            _release_store(store)
    except Exception:
        return {}
