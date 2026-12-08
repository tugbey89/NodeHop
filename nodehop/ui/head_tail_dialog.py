"""
Quick Look for text files: the whole file, or its first / last N lines (head / tail) for a
file of any size (logs, job output, big text files the editor refuses). Only the bytes
needed are read, from this computer or over SFTP.
"""
import os
import posixpath
from typing import Callable, Optional, Tuple

import shlex

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeySequence, QShortcut, QTextCursor, QTextDocument
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout
)

from nodehop.ui import theme
from nodehop.ui.async_utils import run_async
from nodehop.ui.file_editor_dialog import MAX_EDIT_SIZE, CodeEditor, decode_bytes, looks_binary
from nodehop.ui.syntax_highlighter import CodeHighlighter
from nodehop.utils.formatters import format_size

DEFAULT_LINES = 1000
MAX_LINES = 1_000_000
MAX_BYTES = 32 * 1024 * 1024  # never more than this on screen, whatever the line count
AUTO_ALL_BYTES = 4 * 1024 * 1024  # "auto": files up to this size are shown whole, bigger ones head
MODES = ("all", "head", "tail")
HIGHLIGHT_MAX_BYTES = 8 * 1024 * 1024  # colouring more than this would freeze the window
FIRST_BLOCK = 64 * 1024
SFTP_PIECE = 32 * 1024  # one SFTP read request (sent many at once with readv)


def _grow(block: int) -> int:
    return min(block * 4, 8 * 1024 * 1024)


def read_head(read_range: Callable[[int, int], bytes], size: int, lines: int,
              max_bytes: int = MAX_BYTES) -> Tuple[bytes, bool]:
    """First ``lines`` lines. Returns (data, whole file read)."""
    buf = bytearray()
    block = FIRST_BLOCK
    while len(buf) < size and len(buf) < max_bytes and buf.count(b"\n") < lines:
        n = min(block, size - len(buf), max_bytes - len(buf))
        part = read_range(len(buf), n)
        if not part:
            break
        buf += part
        block = _grow(block)
    data = bytes(buf)
    cut = -1
    for _ in range(lines):
        cut = data.find(b"\n", cut + 1)
        if cut < 0:
            break
    if cut >= 0:
        data = data[:cut + 1]
    return data, len(data) >= size


def read_tail(read_range: Callable[[int, int], bytes], size: int, lines: int,
              max_bytes: int = MAX_BYTES) -> Tuple[bytes, bool]:
    """Last ``lines`` lines. Returns (data, whole file read)."""
    buf = b""
    start = size
    block = FIRST_BLOCK
    while start > 0 and len(buf) < max_bytes:
        # a final newline ends the last line, it does not start another one
        body = buf[:-1] if buf.endswith(b"\n") else buf
        if body.count(b"\n") >= lines:
            break
        n = min(block, start, max_bytes - len(buf))
        part = read_range(start - n, n)
        if not part:
            break
        start -= len(part)
        buf = part + buf
        block = _grow(block)
    body = buf[:-1] if buf.endswith(b"\n") else buf
    pos = len(body)
    for _ in range(lines):
        pos = body.rfind(b"\n", 0, pos)
        if pos < 0:
            break
    if pos >= 0:
        buf = buf[pos + 1:]  # drop the earlier lines (and a cut-off first line)
        return buf, False
    return buf, start == 0


class _LocalReader:
    def __init__(self, path: str):
        self.f = open(path, "rb")
        self.size = os.fstat(self.f.fileno()).st_size

    def read_range(self, offset: int, n: int) -> bytes:
        self.f.seek(offset)
        return self.f.read(n)

    def close(self):
        self.f.close()


class _RemoteReader:
    def __init__(self, conn, path: str):
        if not conn or not conn.is_connected:
            raise RuntimeError("The remote server is not connected.")
        self.conn = conn
        self.sftp = conn.acquire_sftp()
        if self.sftp is None:
            raise RuntimeError("Could not open an SFTP session.")
        try:
            self.f = self.sftp.open(path, "rb")
            self.size = self.f.stat().st_size or 0
        except BaseException:
            conn.release_sftp(self.sftp, broken=not conn.check_alive())
            raise

    def read_range(self, offset: int, n: int) -> bytes:
        # many requests in flight at once: one at a time is very slow over a long link
        pieces = [(o, min(SFTP_PIECE, offset + n - o)) for o in range(offset, offset + n, SFTP_PIECE)]
        return b"".join(self.f.readv(pieces))

    def close(self, broken: bool = False):
        try:
            self.f.close()
        except Exception:
            broken = True
        self.conn.release_sftp(self.sftp, broken=broken)


def load_part(path: str, conn, mode: str, lines: int, force: bool = False) -> dict:
    """Read the whole file, or its head or tail (worker thread). ``mode`` "auto": whole when
    small, else head. A file that looks binary is not read further unless ``force``."""
    reader = _RemoteReader(conn, path) if conn is not None else _LocalReader(path)
    broken = False
    try:
        if mode not in MODES:
            mode = "all" if reader.size <= AUTO_ALL_BYTES else "head"
        if not force and reader.size and looks_binary(reader.read_range(0, 8192)):
            return {"data": b"", "whole": False, "size": reader.size, "mode": mode, "binary": True}
        if mode == "tail":
            data, whole = read_tail(reader.read_range, reader.size, lines)
        elif mode == "head":
            data, whole = read_head(reader.read_range, reader.size, lines)
        else:  # all: as much as fits on screen
            data = reader.read_range(0, min(reader.size, MAX_BYTES)) if reader.size else b""
            whole = len(data) >= reader.size
        return {"data": data, "whole": whole, "size": reader.size, "mode": mode}
    except BaseException:
        broken = conn is not None and not conn.check_alive()
        raise
    finally:
        if conn is not None:
            reader.close(broken)
        else:
            reader.close()


def count_newlines(path: str, conn, alive: Callable[[], bool] = lambda: True) -> int:
    """Line breaks in the whole file (worker thread): numbers a tail's lines. Remote files are
    counted on the server (wc -l), so nothing is downloaded."""
    if conn is not None:
        cmd = "sh -c " + shlex.quote("wc -l < " + shlex.quote(path))
        code, out, err = conn.exec_command(cmd, timeout=60)
        first = (out or "").strip().split()
        if code != 0 or not first or not first[0].isdigit():
            raise RuntimeError((err or out or f"exit code {code}").strip()[:200])
        return int(first[0])
    total = 0
    with open(path, "rb") as f:
        while alive():
            chunk = f.read(8 * 1024 * 1024)
            if not chunk:
                return total
            total += chunk.count(b"\n")
    raise RuntimeError("cancelled")


class _SelectingSpinBox(QSpinBox):
    """A click in the number selects all of it, so a new number can be typed at once."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lineEdit().installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.lineEdit() and event.type() == QEvent.Type.MouseButtonRelease:
            if not obj.hasSelectedText():  # (a drag over part of it keeps that selection)
                self.selectAll()
        return super().eventFilter(obj, event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.selectAll()


class HeadTailDialog(QDialog):
    """Quick Look of a text file (read-only): all of it, or its first / last N lines."""

    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None,
                 mode: str = "auto", note: str = "", on_edit=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.file_path = file_path
        self.is_remote = is_remote
        self.conn = sftp_conn if is_remote else None
        base = posixpath.basename if is_remote else os.path.basename
        self.filename = base(file_path.rstrip("/\\")) or file_path
        self.mode = mode if mode in MODES else "auto"
        self.size: Optional[int] = None
        self._on_edit = on_edit  # opens the editor (F4); None: no Edit button
        self._gen = 0
        self._force = False  # show a binary-looking file as text anyway
        self.setWindowTitle(f"{'[Remote]' if is_remote else '[Local]'} {self.filename} - Quick Look")
        self.resize(900, 620)
        self._init_ui(note)
        self.reload()

    def _init_ui(self, note: str):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 10)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        badge = QLabel("REMOTE" if self.is_remote else "LOCAL")
        badge.setObjectName("badge")
        top.addWidget(badge)
        name = QLabel(self.filename)
        name.setObjectName("paneTitle")
        name.setToolTip(self.file_path)
        top.addWidget(name)
        top.addStretch()
        self.btn_all = QPushButton("≡ All")
        self.btn_all.setToolTip(f"The whole file (up to {format_size(MAX_BYTES)})")
        self.btn_head = QPushButton("⤒ Head")
        self.btn_head.setToolTip("The first lines of the file (head -n)")
        self.btn_tail = QPushButton("⤓ Tail")
        self.btn_tail.setToolTip("The last lines of the file (tail -n)")
        for b, m in ((self.btn_all, "all"), (self.btn_head, "head"), (self.btn_tail, "tail")):
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, m=m: self.set_mode(m))
            top.addWidget(b)
        self.spin_lines = _SelectingSpinBox()
        self.spin_lines.setRange(1, MAX_LINES)
        self.spin_lines.setValue(DEFAULT_LINES)
        self.spin_lines.setGroupSeparatorShown(True)
        self.spin_lines.setSuffix(" lines")
        self.spin_lines.setKeyboardTracking(False)  # typed numbers apply on Enter, not per digit
        self.spin_lines.setAccelerated(True)
        self.spin_lines.setMinimumWidth(130)
        self.spin_lines.setToolTip("How many lines Head / Tail shows: type a number and press Enter")
        self.spin_lines.valueChanged.connect(self._on_lines_changed)
        top.addWidget(self.spin_lines)
        self.btn_reload = QPushButton("🔄 Reload")
        self.btn_reload.setToolTip("Read the file again (a growing log shows its new lines)")
        self.btn_reload.clicked.connect(self.reload)
        top.addWidget(self.btn_reload)
        if self._on_edit is not None:
            self.btn_edit = QPushButton("✎ Edit")
            self.btn_edit.setToolTip("Open the file in the editor (F4)")
            self.btn_edit.clicked.connect(self._edit)
            top.addWidget(self.btn_edit)
            QShortcut(QKeySequence("F4"), self, activated=self._edit)
        else:
            self.btn_edit = None
        lay.addLayout(top)

        if note:
            lbl = QLabel(note)
            lbl.setObjectName("mutedLabel")
            lbl.setWordWrap(True)
            lay.addWidget(lbl)

        # the editor's view: line numbers and syntax colours, read-only
        self.view = CodeEditor(self)
        self.view.setReadOnly(True)
        ext = os.path.splitext(self.filename)[1]
        self.highlighter = CodeHighlighter(None, file_extension=ext,
                                           is_dark=theme.current().get("name") == "dark")
        theme.manager.changed.connect(self._on_theme_changed)
        lay.addWidget(self.view, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Find…  (Enter: next · Shift+Enter: previous)")
        self.find_edit.setClearButtonEnabled(True)
        self.find_edit.returnPressed.connect(lambda: self._find(backward=False))
        bottom.addWidget(self.find_edit, 1)
        prev_sc = QShortcut(QKeySequence("Shift+Return"), self.find_edit)
        prev_sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        prev_sc.activated.connect(lambda: self._find(backward=True))
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self.find_edit.setFocus)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("mutedLabel")
        bottom.addWidget(self.lbl_status)
        self.btn_force = QPushButton("Show anyway")
        self.btn_force.setToolTip("Show the bytes as text (unreadable parts are replaced)")
        self.btn_force.clicked.connect(lambda: self.reload(force=True))
        self.btn_force.hide()
        bottom.addWidget(self.btn_force)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        bottom.addWidget(btn_close)
        lay.addLayout(bottom)
        # Enter belongs to the line count and the find box: in a dialog it would also press
        # a "default" button (it switched to All right after a typed line count)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)
        self._update_mode_buttons()

    @property
    def lines(self) -> int:
        return int(self.spin_lines.value())

    def set_lines(self, n: int):
        self.spin_lines.setValue(n)  # reloads (in Head / Tail)

    def _on_lines_changed(self, _n: int):
        if self.mode == "all":
            self.mode = "head"  # a line count means head (head -n 100)
            self._update_mode_buttons()
        self.reload()

    def set_mode(self, mode: str):
        self.mode = mode
        self._update_mode_buttons()
        self.reload()

    def _update_mode_buttons(self):
        for b, m in ((self.btn_all, "all"), (self.btn_head, "head"), (self.btn_tail, "tail")):
            b.setChecked(self.mode == m)
        self.spin_lines.setEnabled(self.mode != "all")
        too_big = self.size is not None and self.size > MAX_BYTES
        self.btn_all.setEnabled(not too_big)
        if self.btn_edit is not None:
            self.btn_edit.setEnabled(self.size is None or self.size <= MAX_EDIT_SIZE)
            self.btn_edit.setToolTip("Open the file in the editor (F4)" if self.btn_edit.isEnabled() else
                                     f"Too large for the editor (over {format_size(MAX_EDIT_SIZE)})")

    def _edit(self):
        if self._on_edit is None or (self.size is not None and self.size > MAX_EDIT_SIZE):
            return
        self._on_edit(self.file_path)
        self.close()

    def reload(self, force: bool = False):
        self._gen += 1
        gen = self._gen
        self._force = self._force or force  # once shown anyway, it stays so
        if self.is_remote and (self.conn is None or not self.conn.is_connected):
            self.lbl_status.setText("Not connected")
            return
        self.lbl_status.setText("Loading…")
        self.btn_reload.setEnabled(False)
        mode, lines = self.mode, self.lines

        def done(res):
            if gen == self._gen:
                self._show(res, mode, lines)

        def failed(msg):
            if gen == self._gen:
                self.btn_reload.setEnabled(True)
                self.lbl_status.setText("Could not read the file")
                self._set_text(f"Could not read {self.file_path}:\n{msg}", colour=False)

        run_async(load_part, self.file_path, self.conn, mode, lines, self._force,
                  on_result=done, on_error=failed, owner=self)

    def _show(self, res: dict, mode: str, lines: int):
        self.btn_reload.setEnabled(True)
        data, size = res["data"], res["size"]
        mode = self.mode = res.get("mode", mode)  # "auto" became all / head
        self.size = size
        self._update_mode_buttons()
        self.btn_force.setVisible(bool(res.get("binary")))
        if res.get("binary"):
            self._set_text(f"'{self.filename}' looks like a binary file, so it is not shown as text.", colour=False)
            self.lbl_status.setText(f"Binary file · {format_size(size)}")
            return
        binary = looks_binary(data)
        text, enc, _lossy = decode_bytes(data)
        text = text.replace("\x00", "␀")  # NUL bytes as a visible symbol
        # Windows line ends: the view turns each \r\n into one line break anyway, but a \r left
        # by the final-newline trim below would show as an empty last line
        text = text.replace("\r\n", "\n")
        tail_part = mode == "tail" and not res["whole"]
        # a tail starts deep in the file: its numbers come once the file's lines are counted
        self.view.first_line_number = None if tail_part else 1
        self._set_text(text[:-1] if text.endswith("\n") else text,
                       colour=len(data) <= HIGHLIGHT_MAX_BYTES and not binary)
        cursor = self.view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End if mode == "tail" else QTextCursor.MoveOperation.Start)
        self.view.setTextCursor(cursor)
        self.view.ensureCursorVisible()
        shown = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        if res["whole"]:
            what = f"Whole file · {shown:,} lines"
        elif mode == "all":
            what = f"First {format_size(MAX_BYTES)} (too large to show whole)"
        else:
            what = f"{'First' if mode == 'head' else 'Last'} {shown:,} lines"
            if shown < lines and len(data) >= MAX_BYTES:
                what += f" (limit {format_size(MAX_BYTES)})"
        status = f"{what} · {format_size(len(data))} of {format_size(size)} · {enc.upper()}"
        if binary:
            status += " · looks binary"
        self.lbl_status.setText(status)
        self._status = status
        if tail_part:
            # a last line without a line break is a line that wc -l does not count
            self._number_tail(data.count(b"\n"), shown, unterminated=bool(data) and not data.endswith(b"\n"))

    def _set_text(self, text: str, colour: bool):
        # colouring is attached only after the text is in, and only for a size that stays smooth
        self.highlighter.setDocument(None)
        self.view.setPlainText(text)
        if colour:
            self.highlighter.setDocument(self.view.document())
        self._refresh_numbers()

    def _refresh_numbers(self):
        self.view.update_line_number_area_width(0)
        self.view.line_number_area.update()

    def _number_tail(self, newlines_shown: int, shown: int, unterminated: bool):
        """Count the file's lines in the background, then number the tail's lines for real."""
        gen = self._gen
        self.lbl_status.setText(self._status + " · counting lines…")

        def done(total_newlines):
            if gen != self._gen:
                return
            self.view.first_line_number = max(1, total_newlines - newlines_shown + 1)
            self._refresh_numbers()
            total = total_newlines + (1 if unterminated else 0)
            self.lbl_status.setText(self._status + f" · {total:,} lines in all")

        def failed(_msg):
            if gen != self._gen:
                return
            self.view.first_line_number = -shown  # numbered back from the end: -100 … -1
            self._refresh_numbers()
            self.lbl_status.setText(self._status + " · numbered from the end")

        run_async(count_newlines, self.file_path, self.conn, lambda: gen == self._gen,
                  on_result=done, on_error=failed, owner=self)

    def _on_theme_changed(self, pal):
        try:
            self.highlighter.set_palette(pal.get("name") == "dark")
        except RuntimeError:  # window already closing
            pass

    def _find(self, backward: bool):
        needle = self.find_edit.text()
        if not needle:
            return
        flags = QTextDocument.FindFlag.FindBackward if backward else QTextDocument.FindFlag(0)
        if self.view.find(needle, flags):
            return
        cursor = self.view.textCursor()  # wrap around
        cursor.movePosition(QTextCursor.MoveOperation.End if backward else QTextCursor.MoveOperation.Start)
        self.view.setTextCursor(cursor)
        if not self.view.find(needle, flags):
            self.lbl_status.setText(f"'{needle}' not found")


def open_head_tail(file_path: str, is_remote: bool, sftp_conn=None, parent=None,
                   mode: str = "auto", note: str = "", on_edit=None) -> Optional[HeadTailDialog]:
    dlg = HeadTailDialog(file_path, is_remote, sftp_conn=sftp_conn, parent=parent, mode=mode, note=note,
                         on_edit=on_edit)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dlg.show()
    return dlg
