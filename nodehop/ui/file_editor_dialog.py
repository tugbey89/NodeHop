import errno
import hashlib
import os
import posixpath
import re
import stat
import tempfile
import time
import uuid
from typing import Any, List, NamedTuple, Optional, Tuple

from PyQt6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QPlainTextEdit, QTextEdit, QLineEdit, QCheckBox, QMessageBox,
    QApplication, QFrame
)
from PyQt6.QtCore import Qt, QRect, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor, QPainter, QTextFormat, QFont, QFontDatabase,
    QTextCursor, QTextDocument, QKeySequence, QShortcut
)

from nodehop.utils.formatters import format_size
from nodehop.ui.syntax_highlighter import CodeHighlighter
from nodehop.ui import theme
from nodehop.ui.async_utils import run_async

class LineNumberArea(QWidget):
    """Line numbers sidebar widget for CodeEditor."""
    def __init__(self, editor: 'CodeEditor'):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self.editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self.editor.line_number_area_paint_event(event)


class CodeEditor(QPlainTextEdit):
    """
    Code / Text editor with line numbers, current line highlighting,
    and tab key conversion to 4 spaces.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.line_number_area = LineNumberArea(self)
        # Number of the first line shown (a tail starts deep in the file); None: not known
        # (yet), the gutter stays empty
        self.first_line_number: Optional[int] = 1
        self.setObjectName("codeEditor")
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)

        # Monospace font configuration
        fixed_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fixed_font.setPointSize(11)
        self.setFont(fixed_font)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(' ') * 4)

        self.blockCountChanged.connect(self.update_line_number_area_width)
        self.updateRequest.connect(self.update_line_number_area)
        self.cursorPositionChanged.connect(self.highlight_current_line)

        self.update_line_number_area_width(0)
        self.highlight_current_line()

    def line_number_area_width(self) -> int:
        first = self.first_line_number or 1
        last = first + self.blockCount() - 1
        digits = max(len(str(first)), len(str(last)))  # (a "-" counts as a digit)
        space = 20 + self.fontMetrics().horizontalAdvance('9') * digits
        return space

    def update_line_number_area_width(self, _):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def update_line_number_area(self, rect: QRect, dy: int):
        if dy:
            self.line_number_area.scroll(0, dy)
        else:
            self.line_number_area.update(0, rect.y(), self.line_number_area.width(), rect.height())

        if rect.contains(self.viewport().rect()):
            self.update_line_number_area_width(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height())
        )

    def highlight_current_line(self):
        extra_selections = []
        if not self.isReadOnly():
            selection = QTextEdit.ExtraSelection()
            # Adaptive subtle highlight
            bg_color = self.palette().base().color()
            is_dark = bg_color.lightness() < 128
            line_color = QColor("#2d3139") if is_dark else QColor("#eef2f7")

            selection.format.setBackground(line_color)
            selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            selection.cursor = self.textCursor()
            selection.cursor.clearSelection()
            extra_selections.append(selection)
        self.setExtraSelections(extra_selections)

    def line_number_area_paint_event(self, event):
        painter = QPainter(self.line_number_area)
        bg_color = self.palette().base().color()
        is_dark = bg_color.lightness() < 128

        area_bg = QColor("#20232a") if is_dark else QColor("#f4f5f7")
        number_color = QColor("#6c7280") if is_dark else QColor("#8c92a4")

        painter.fillRect(event.rect(), area_bg)

        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + int(self.blockBoundingRect(block).height())

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                number_str = "" if self.first_line_number is None else str(block_number + self.first_line_number)
                painter.setPen(number_color)
                painter.drawText(
                    0, top, self.line_number_area.width() - 8,
                    self.fontMetrics().height(),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    number_str
                )
            block = block.next()
            top = bottom
            bottom = top + int(self.blockBoundingRect(block).height())
            block_number += 1

    def keyPressEvent(self, event):
        # Convert Tab to 4 spaces (never mutate a read-only document)
        if event.key() == Qt.Key.Key_Tab and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            if not self.isReadOnly():
                self.insertPlainText("    ")
            return
        super().keyPressEvent(event)


MAX_EDIT_SIZE = 20 * 1024 * 1024  # refuse to open files bigger than this in the editor
TOO_LARGE = "File is too large to edit"  # start of the error (offers Head / Tail instead)
ENCODINGS = ("utf-8", "cp1254")


_UTF16 = {"utf-16": (b"\xff\xfe", "utf-16-le"), "utf-16-be": (b"\xfe\xff", "utf-16-be")}


def encode_text(text: str, encoding: str) -> bytes:
    """The opposite of decode_bytes (a UTF-16 file keeps its byte order and mark)."""
    bom, codec = _UTF16.get(encoding, (b"", encoding))
    return bom + text.encode(codec)


_LINE_END = re.compile(r"\r\n|\r|\n")


class LineEndings:
    """Line endings of a loaded file. The editor works with "\\n" only; saving used to turn
    every line of a Windows (CRLF) file into "\\n", whatever was edited."""

    def __init__(self, text: str):
        self.ends: List[str] = []  # one per line, for files that mix them
        self.main = "\n"  # the usual one: also for new lines
        if "\r" not in text:
            self.plain = text
            return
        crlf, lf, cr = text.count("\r\n"), text.count("\n"), text.count("\r")
        self.main = max((("\r\n", crlf), ("\n", lf - crlf), ("\r", cr - crlf)), key=lambda x: x[1])[0]
        if not (crlf == lf == cr or lf == 0):  # neither all "\r\n" nor all "\r"
            self.ends = _LINE_END.findall(text)
        self.plain = text.replace("\r\n", "\n").replace("\r", "\n")

    def restore(self, text: str) -> str:
        """``text`` (with "\\n") as it is written to the file."""
        if not self.ends:
            return text if self.main == "\n" else text.replace("\n", self.main)
        if text == self.plain:
            ends = self.ends
        else:
            # Lines before and after the edited part keep their own ending
            old, new = self.plain.split("\n"), text.split("\n")
            limit = min(len(old), len(new))
            head = 0
            while head < limit and old[head] == new[head]:
                head += 1
            tail = 0
            while tail < limit - head and old[-1 - tail] == new[-1 - tail]:
                tail += 1
            total = len(new) - 1  # line ends in the new text
            first = self.ends[:min(head, total)]
            last = self.ends[len(self.ends) - tail + 1:] if tail > 1 else []
            last = last[max(0, len(last) - (total - len(first))):]
            count = total - len(first) - len(last)
            edited = self.ends[len(first):len(self.ends) - len(last)]
            ends = first + (edited + [self.main] * count)[:count] + last
        lines = text.split("\n")
        return "".join(x for pair in zip(lines, ends + [""]) for x in pair)


class FileState(NamedTuple):
    """What a file was like when it was read or saved, to notice changes made by others."""
    mtime: Any
    size: Any
    digest: bytes


def _digest(data: bytes) -> bytes:
    return hashlib.sha1(data).digest()


def _local_changed(path: str, known: Optional[FileState]) -> bool:
    if known is None:
        return False
    try:
        st = os.stat(path)
        if (st.st_mtime, st.st_size) == (known.mtime, known.size):
            return False
        if st.st_size != known.size:
            return True
        with open(path, "rb") as f:
            return _digest(f.read()) != known.digest  # only touched: not a change
    except FileNotFoundError:
        return False  # deleted meanwhile: saving creates it again


def _remote_changed(sftp, path: str, known: Optional[FileState]) -> bool:
    if known is None:
        return False
    try:
        st = sftp.stat(path)
    except IOError as e:
        if getattr(e, "errno", None) == errno.ENOENT:
            return False
        raise
    if (getattr(st, "st_mtime", None), st.st_size) == (known.mtime, known.size):
        return False
    return st.st_size != known.size or _digest(_read_from(sftp, path)) != known.digest


def decode_bytes(raw: bytes):
    """Returns (text, encoding_name, lossy)."""
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig", False
        except UnicodeDecodeError:
            pass
    for name, (bom, codec) in _UTF16.items():
        if raw.startswith(bom):
            try:
                return raw[2:].decode(codec), name, False
            except UnicodeDecodeError:
                pass
    for enc in ENCODINGS:
        try:
            return raw.decode(enc), enc, False
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8", True


_TEXT_CONTROLS = {8, 9, 10, 12, 13, 27}  # backspace, tab, LF, FF, CR, ESC (ANSI colors)


def looks_binary(raw: bytes) -> bool:
    """Guess whether raw is binary from its first 8 KB.

    A NUL byte alone is not enough: job output on cluster filesystems (Lustre/NFS)
    often carries runs of NUL bytes while it is being written, yet is plain text.
    """
    sample = raw[:8192]
    if b"\x00" not in sample:
        return False
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):  # UTF-16 BOM
        return False
    rest = sample.replace(b"\x00", b"")
    if not rest:
        return True
    controls = sum(1 for b in rest if b < 32 and b not in _TEXT_CONTROLS)
    if controls / len(rest) > 0.05:
        return True
    high = sum(1 for b in rest if b >= 0x80)
    if high / len(rest) > 0.3:
        try:
            rest.decode("utf-8")
        except UnicodeDecodeError as e:
            # a cut-off multibyte character at the end of the sample is fine
            return e.start < len(rest) - 4
    return False


def _remote_read(conn, path: str) -> Tuple[bytes, FileState]:
    def read(sftp):
        st = sftp.stat(path)  # before reading: a change during it is noticed when saving
        raw = _read_from(sftp, path)
        return raw, FileState(getattr(st, "st_mtime", None), len(raw), _digest(raw))

    if not conn.is_connected:
        raise RuntimeError("Not connected to remote server.")
    sftp = conn.acquire_sftp()
    shared = sftp is None
    broken = False
    try:
        if shared:
            with conn._lock:
                cur = conn.sftp
                if not conn.is_connected or cur is None:
                    raise RuntimeError("Not connected to remote server.")
                return read(cur)
        return read(sftp)
    except BaseException:
        broken = not conn.check_alive()
        raise
    finally:
        if not shared:
            conn.release_sftp(sftp, broken=broken)


def _read_from(sftp, path: str) -> bytes:
    size = sftp.stat(path).st_size or 0
    if size > MAX_EDIT_SIZE:
        raise RuntimeError(f"{TOO_LARGE} ({format_size(size)}).")
    with sftp.open(path, "rb") as f:
        try:
            f.prefetch(min(size, MAX_EDIT_SIZE) if size > 0 else MAX_EDIT_SIZE, max_concurrent_requests=32)
        except TypeError:
            f.prefetch(min(size, MAX_EDIT_SIZE) if size > 0 else MAX_EDIT_SIZE)
        raw = f.read(MAX_EDIT_SIZE + 1)
    if len(raw) > MAX_EDIT_SIZE:
        raise RuntimeError(f"{TOO_LARGE} (>{format_size(MAX_EDIT_SIZE)}).")
    return raw


def _remote_write(conn, path: str, data: bytes, known: Optional[FileState] = None) -> Optional[FileState]:
    """Saves the file; returns its new state, or None (nothing written) when it is no longer
    as ``known`` says."""
    def write(sftp):
        if _remote_changed(sftp, path, known):
            return None
        _write_to(sftp, path, data)
        return FileState(getattr(sftp.stat(path), "st_mtime", None), len(data), _digest(data))

    if not conn.is_connected:
        raise RuntimeError("Not connected to remote server.")
    sftp = conn.acquire_sftp()
    shared = sftp is None
    broken = False
    try:
        if shared:
            with conn._lock:
                cur = conn.sftp
                if not conn.is_connected or cur is None:
                    raise RuntimeError("Not connected to remote server.")
                return write(cur)
        return write(sftp)
    except BaseException:
        broken = not conn.check_alive()
        raise
    finally:
        if not shared:
            conn.release_sftp(sftp, broken=broken)


def _write_to(sftp, path: str, data: bytes):
    """Writes next to the file and swaps it in when complete: a dropped connection while
    saving used to leave the remote file truncated (its old content lost)."""
    from nodehop.sftp_engine import replace_remote_file
    target = path
    mode = None
    try:
        lst = sftp.lstat(path)
        if stat.S_ISLNK(lst.st_mode):
            # Resolve symlinks so saving updates the target rather than replacing the link
            target = sftp.normalize(path)
        mode = stat.S_IMODE(sftp.stat(target).st_mode)
    except IOError:
        pass
    tmp = f"{target}.nodehop-tmp.{uuid.uuid4().hex[:8]}"
    try:
        with sftp.open(tmp, "wb") as f:
            f.set_pipelined(True)
            f.write(data)
        got = sftp.stat(tmp).st_size
        if got != len(data):
            raise IOError(f"incomplete write ({got} of {len(data)} bytes)")
        if mode is not None:
            try:
                sftp.chmod(tmp, mode)
            except IOError:
                pass
        replace_remote_file(sftp, tmp, target)
    except BaseException:
        try:
            sftp.remove(tmp)
        except Exception:
            pass
        raise


class FileEditorDialog(QDialog):
    """
    Direct File Editor for Remote and Local files without manual downloading.
    Supports in-place editing, dirty state tracking, line numbers, search & replace.
    """
    file_saved = pyqtSignal(str, bool) # path, is_remote

    def __init__(self, file_path: str, is_remote: bool, sftp_conn=None, parent=None):
        # A real window, not a dialog: window managers (GNOME) refuse to minimize or
        # maximize dialog-type windows, whatever button hints they carry.
        super().__init__(parent, Qt.WindowType.Window)
        self.file_path = file_path
        self.is_remote = is_remote
        self.conn = sftp_conn
        if is_remote:
            self.filename = posixpath.basename(file_path.rstrip("/")) or file_path
        else:
            self.filename = os.path.basename(file_path.rstrip(os.sep + "/")) or file_path
        self.is_modified = False
        self.original_content = ""
        self.encoding = "utf-8"
        self._endings = LineEndings("")
        self._disk: Optional[FileState] = None  # the file as we last read or wrote it
        self._busy = False
        self._load_gen = 0
        self._pending_save_callbacks = []

        prefix = "[Remote]" if is_remote else "[Local]"
        self.setWindowTitle(f"{prefix} {self.filename} - NodeHop Editor")
        self.resize(850, 600)

        # The size label is updated once typing pauses: encoding the whole document on every
        # key press made editing large files sluggish
        self._size_timer = QTimer(self)
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(400)
        self._size_timer.timeout.connect(self._update_file_size_display)

        self._init_ui()
        self._load_file()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)

        # Header bar
        header = QHBoxLayout()
        header.setSpacing(8)

        # Badge
        self.lbl_badge = QLabel("REMOTE" if self.is_remote else "LOCAL")
        self.lbl_badge.setObjectName("badge")
        header.addWidget(self.lbl_badge)

        self.lbl_path = QLabel(self.file_path)
        self.lbl_path.setObjectName("paneSubtitle")
        self.lbl_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        header.addWidget(self.lbl_path, 1)

        self.lbl_status = QLabel("Loading...")
        self.lbl_status.setObjectName("mutedLabel")
        header.addWidget(self.lbl_status)

        # Action buttons
        self.btn_save = QPushButton("Save")
        self.btn_save.setObjectName("primaryBtn")
        self.btn_save.setToolTip("Save changes in-place (Ctrl+S)")
        self.btn_save.clicked.connect(lambda: self.save_file())
        header.addWidget(self.btn_save)

        self.btn_find = QPushButton("Find")
        self.btn_find.setToolTip("Search and replace (Ctrl+F)")
        self.btn_find.clicked.connect(self._toggle_find_bar)
        header.addWidget(self.btn_find)

        self.btn_reload = QPushButton("Reload")
        self.btn_reload.setToolTip("Reload file from disk/server (discards unsaved edits)")
        self.btn_reload.clicked.connect(self._reload_file)
        header.addWidget(self.btn_reload)

        layout.addLayout(header)

        # Find / Replace Bar (Collapsible)
        self.find_bar = QWidget()
        find_layout = QHBoxLayout(self.find_bar)
        find_layout.setContentsMargins(4, 2, 4, 4)
        find_layout.setSpacing(6)

        find_layout.addWidget(QLabel("Find:"))
        self.edit_find = QLineEdit()
        self.edit_find.setPlaceholderText("Search text...")
        self.edit_find.returnPressed.connect(self._find_next)
        find_layout.addWidget(self.edit_find)

        self.btn_find_next = QPushButton("Next")
        self.btn_find_next.clicked.connect(self._find_next)
        find_layout.addWidget(self.btn_find_next)

        self.btn_find_prev = QPushButton("Previous")
        self.btn_find_prev.clicked.connect(self._find_prev)
        find_layout.addWidget(self.btn_find_prev)

        self.chk_match_case = QCheckBox("Match Case")
        find_layout.addWidget(self.chk_match_case)

        find_layout.addWidget(QLabel("Replace:"))
        self.edit_replace = QLineEdit()
        self.edit_replace.setPlaceholderText("Replacement...")
        find_layout.addWidget(self.edit_replace)

        self.btn_replace = QPushButton("Replace")
        self.btn_replace.clicked.connect(self._replace_one)
        find_layout.addWidget(self.btn_replace)

        self.btn_replace_all = QPushButton("Replace All")
        self.btn_replace_all.clicked.connect(self._replace_all)
        find_layout.addWidget(self.btn_replace_all)

        btn_close_find = QPushButton("✕")
        btn_close_find.setFixedWidth(24)
        btn_close_find.clicked.connect(lambda: self.find_bar.setVisible(False))
        find_layout.addWidget(btn_close_find)

        self.find_bar.setVisible(False)
        layout.addWidget(self.find_bar)

        # Code Editor
        self.editor = CodeEditor(self)
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.cursorPositionChanged.connect(self._update_cursor_pos)

        ext = os.path.splitext(self.filename)[1]
        is_dark = theme.current().get("name") == "dark"
        self.highlighter = CodeHighlighter(self.editor.document(), file_extension=ext, is_dark=is_dark)
        self.highlighter.quiet_widget = self.editor  # coloring is no edit
        # a bound method, not a lambda: PyQt drops it when this window is deleted (a lambda
        # kept firing on every theme change and hit the deleted highlighter)
        theme.manager.changed.connect(self._on_theme_changed)

        layout.addWidget(self.editor)

        # Bottom Info Bar
        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(4, 0, 4, 0)

        self.lbl_cursor_pos = QLabel("Line 1, Col 1")
        self.lbl_cursor_pos.setObjectName("mutedLabel")
        bottom_bar.addWidget(self.lbl_cursor_pos)

        self.lbl_file_size = QLabel("0 B")
        self.lbl_file_size.setObjectName("mutedLabel")
        bottom_bar.addWidget(self.lbl_file_size)

        self.lbl_encoding = QLabel("UTF-8")
        self.lbl_encoding.setObjectName("mutedLabel")
        bottom_bar.addWidget(self.lbl_encoding)

        bottom_bar.addStretch()

        btn_save_close = QPushButton("Save && Close")
        btn_save_close.clicked.connect(self._save_and_close)
        bottom_bar.addWidget(btn_save_close)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.close)
        bottom_bar.addWidget(btn_close)

        layout.addLayout(bottom_bar)

        # Keyboard shortcuts
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self.save_file)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._toggle_find_bar)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self._reload_file)
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)

    def _status_color(self, kind: str):
        pal = theme.current()
        self.lbl_status.setStyleSheet(f"color: {pal.get(kind, pal['text_muted'])}; font-weight: 600;")

    def _toggle_find_bar(self):
        visible = not self.find_bar.isVisible()
        self.find_bar.setVisible(visible)
        if visible:
            selected = self.editor.textCursor().selectedText()
            if selected:
                self.edit_find.setText(selected)
            self.edit_find.setFocus()
            self.edit_find.selectAll()
        else:
            self.editor.setFocus()

    def _on_escape(self):
        if self.find_bar.isVisible():
            self.find_bar.setVisible(False)
            self.editor.setFocus()
        else:
            self.close()

    def _on_text_changed(self):
        if not self.is_modified:
            self.is_modified = True
            prefix = "[Remote]" if self.is_remote else "[Local]"
            self.setWindowTitle(f"*{prefix} {self.filename} - NodeHop Editor")
            self.lbl_status.setText("● Modified")
            self._status_color("warning")
        self._size_timer.start()

    def _on_theme_changed(self, pal):
        try:
            self.highlighter.set_palette(pal.get("name") == "dark")
        except RuntimeError:  # window already closing
            pass

    def _update_cursor_pos(self):
        cursor = self.editor.textCursor()
        line = cursor.blockNumber() + 1
        col = cursor.columnNumber() + 1
        self.lbl_cursor_pos.setText(f"Line {line}, Col {col}")

    def _text(self) -> str:
        """The text as it is. (toPlainText() turns non-breaking spaces into normal ones, so
        saving changed them all over the file.)"""
        return self.editor.document().toRawText().replace("\u2029", "\n")

    def _file_bytes(self, text: str) -> bytes:
        return encode_text(self._endings.restore(text), self.encoding)

    def _update_file_size_display(self):
        try:
            size = len(self._file_bytes(self._text()))
        except UnicodeEncodeError:  # saved as UTF-8 then
            size = len(self._endings.restore(self._text()).encode("utf-8", "replace"))
        self.lbl_file_size.setText(format_size(size))

    def _load_file(self):
        self._load_gen += 1
        gen = self._load_gen
        self.lbl_status.setText("Loading…")
        self._status_color("accent")
        self.editor.setEnabled(False)

        if self.is_remote:
            if not self.conn or not self.conn.is_connected:
                self.lbl_status.setText("Not connected")
                self._status_color("danger")
                self.editor.setEnabled(True)
                QMessageBox.critical(self, "Error", "The remote server is not connected.")
                return
            run_async(_remote_read, self.conn, self.file_path,
                      on_result=lambda res, g=gen: self._on_raw_loaded(*res) if g == self._load_gen else None,
                      on_error=lambda err, g=gen: self._on_load_failed(err) if g == self._load_gen else None,
                      owner=self)
        else:
            try:
                size = os.path.getsize(self.file_path)
                if size > MAX_EDIT_SIZE:
                    raise RuntimeError(f"{TOO_LARGE} ({format_size(size)}).")
                mtime = os.stat(self.file_path).st_mtime
                with open(self.file_path, "rb") as f:
                    raw = f.read(MAX_EDIT_SIZE + 1)
                if len(raw) > MAX_EDIT_SIZE:
                    raise RuntimeError(f"{TOO_LARGE} (>{format_size(MAX_EDIT_SIZE)}).")
                self._on_raw_loaded(raw, FileState(mtime, len(raw), _digest(raw)))
            except Exception as e:  # noqa: BLE001
                self._on_load_failed(str(e))

    def _on_raw_loaded(self, raw: bytes, state: Optional[FileState] = None):
        self._disk = state
        # Reset read-only state before inspecting the newly loaded bytes (important on Reload)
        self.editor.setReadOnly(False)
        self.btn_save.setEnabled(True)
        if looks_binary(raw):
            reply = QMessageBox.question(
                self, "Binary file",
                f"'{self.filename}' looks like a binary file. Editing it may corrupt it.\n\nOpen anyway (read-only)?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                self.close()
                return
            self.editor.setReadOnly(True)
            self.btn_save.setEnabled(False)
        text, enc, lossy = decode_bytes(raw)
        self.encoding = enc
        self.lbl_encoding.setText(enc.upper() + (" (lossy)" if lossy else ""))
        if "\x00" in text:
            # Show NUL bytes as a visible symbol; read-only so saving can't drop them.
            text = text.replace("\x00", "\u2400")
            lossy = True
            self.lbl_encoding.setText(enc.upper() + " (NUL bytes, read-only)")
        if lossy:
            self.editor.setReadOnly(True)
            self.btn_save.setEnabled(False)
        self._endings = LineEndings(text)
        self._set_content(self._endings.plain)
        if not self.editor.isReadOnly() and self._file_bytes(self._text()) != raw:
            # Characters the editor cannot hold (e.g. U+2029): saving would change them
            self.editor.setReadOnly(True)
            self.btn_save.setEnabled(False)
            self.lbl_encoding.setText(enc.upper() + " (unsupported characters, read-only)")
            self.lbl_status.setText("Read-only")

    def _on_load_failed(self, error_msg: str):
        self.editor.setEnabled(True)
        self.lbl_status.setText("Load failed")
        self._status_color("danger")
        if error_msg.startswith(TOO_LARGE):
            # asked once the window is up (a local file fails inside __init__, before show())
            QTimer.singleShot(0, lambda: self._offer_head_tail(error_msg))
            return
        QMessageBox.critical(self, "Load error", f"Could not open the file:\n{error_msg}")

    def _offer_head_tail(self, error_msg: str):
        """Too large to edit: show its first / last lines instead (read-only)."""
        reply = QMessageBox.question(
            self, "File too large",
            f"{error_msg}\n\nOpen it in Quick Look instead (read-only: its first or last lines)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes)
        if reply == QMessageBox.StandardButton.Yes:
            from nodehop.ui.head_tail_dialog import open_head_tail
            open_head_tail(self.file_path, self.is_remote, sftp_conn=self.conn, parent=self.parent())
        self.close()  # nothing to edit either way

    def _set_content(self, text: str):
        self.editor.blockSignals(True)
        with self.highlighter.loading(len(text)):
            self.editor.setPlainText(text)
        self.original_content = text
        self.is_modified = False
        self.editor.blockSignals(False)
        self.editor.update_line_number_area_width(0)
        self.editor.setEnabled(True)

        prefix = "[Remote]" if self.is_remote else "[Local]"
        self.setWindowTitle(f"{prefix} {self.filename} - NodeHop Editor")
        self.lbl_status.setText("Ready" if not self.editor.isReadOnly() else "Read-only")
        self._status_color("success")
        self._update_file_size_display()
        self._update_cursor_pos()
        self.editor.setFocus()

    def _reload_file(self):
        if self._busy:
            return
        if self.is_modified:
            reply = QMessageBox.question(
                self, "Reload File",
                "You have unsaved changes. Discard and reload from server/disk?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._load_file()

    def save_file(self, on_done_callback=None, overwrite: bool = False):
        """``overwrite``: also when someone else changed the file since it was opened."""
        if self.editor.isReadOnly():
            return
        if self._busy:
            if callable(on_done_callback):
                self._pending_save_callbacks.append(on_done_callback)
            return
        if not self.is_modified:
            if callable(on_done_callback):
                on_done_callback()
            return

        content = self._text()
        try:
            data = self._file_bytes(content)
        except UnicodeEncodeError:
            self.encoding = "utf-8"
            self.lbl_encoding.setText("UTF-8")
            data = self._file_bytes(content)
        known = None if overwrite else self._disk
        self.lbl_status.setText("Saving…")
        self._status_color("accent")
        self.btn_save.setEnabled(False)
        self._busy = True
        if callable(on_done_callback):
            self._pending_save_callbacks.append(on_done_callback)

        def ok(state):
            self._busy = False
            self.btn_save.setEnabled(True)
            if state is None:
                self._ask_overwrite()
                return
            self._disk = state
            if self._endings.ends:  # mixed: the line ends as they are in the file now
                usual, self._endings = self._endings.main, LineEndings(self._endings.restore(content))
                self._endings.main = usual
            self._on_save_success(content)
            callbacks, self._pending_save_callbacks = self._pending_save_callbacks, []
            if self.is_modified and callbacks:
                # User made additional edits while the previous save was in flight:
                # save those edits too before running completion callbacks (e.g. closing).
                self._pending_save_callbacks.extend(callbacks)
                self.save_file()
                return
            for cb in callbacks:
                cb()

        def fail(err):
            self._busy = False
            self._pending_save_callbacks.clear()
            self.btn_save.setEnabled(True)
            self.lbl_status.setText("Save failed")
            self._status_color("danger")
            QMessageBox.critical(self, "Save error", f"Could not save the file:\n{err}")

        if self.is_remote:
            if not self.conn or not self.conn.is_connected:
                fail("The remote server is no longer connected.")
                return
            run_async(_remote_write, self.conn, self.file_path, data, known,
                      on_result=ok, on_error=fail, owner=self)
        else:
            target = os.path.realpath(self.file_path) if os.path.islink(self.file_path) else self.file_path
            tmp = None
            try:
                if _local_changed(target, known):
                    ok(None)
                    return
                parent_dir = os.path.dirname(target) or "."
                fd, tmp = tempfile.mkstemp(prefix=os.path.basename(target) + ".", suffix=".nodehop-tmp", dir=parent_dir)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                try:
                    os.chmod(tmp, os.stat(target).st_mode & 0o7777)
                except OSError:
                    pass
                os.replace(tmp, target)
                tmp = None
                ok(FileState(os.stat(target).st_mtime, len(data), _digest(data)))
            except Exception as e:  # noqa: BLE001
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                fail(str(e))

    def _ask_overwrite(self):
        """Another program or person changed the file since it was opened here."""
        callbacks, self._pending_save_callbacks = self._pending_save_callbacks, []
        self.lbl_status.setText("● Modified")
        self._status_color("warning")
        reply = QMessageBox.warning(
            self, "File changed",
            f"'{self.filename}' was changed by another program since you opened it.\n\n"
            "Save anyway and replace those changes? (Cancel keeps your text here, not saved; "
            "Reload shows the other version.)",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply == QMessageBox.StandardButton.Save:
            self._pending_save_callbacks.extend(callbacks)
            self.save_file(overwrite=True)

    def _on_save_success(self, saved_content: str = None):
        text = self._text()
        self.original_content = saved_content if saved_content is not None else text
        self.is_modified = text != self.original_content
        prefix = "[Remote]" if self.is_remote else "[Local]"
        if self.is_modified:
            self.setWindowTitle(f"*{prefix} {self.filename} - NodeHop Editor")
            self.lbl_status.setText("● Modified")
            self._status_color("warning")
        else:
            self.setWindowTitle(f"{prefix} {self.filename} - NodeHop Editor")
            now_str = time.strftime("%H:%M:%S")
            self.lbl_status.setText(f"Saved {now_str}")
            self._status_color("success")
        self.file_saved.emit(self.file_path, self.is_remote)

    def _save_and_close(self):
        if self.is_modified:
            self.save_file(on_done_callback=self.accept)
        else:
            self.accept()

    def closeEvent(self, event):
        if self.is_modified:
            reply = QMessageBox.question(
                self, "Unsaved Changes",
                f"Save changes to '{self.filename}' before closing?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel
            )
            if reply == QMessageBox.StandardButton.Save:
                self.save_file(on_done_callback=self.accept)
                event.ignore()
                return
            elif reply == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
        event.accept()

    # Find & Replace helpers
    def _find_flags(self):
        flags = QTextDocument.FindFlag(0)
        if self.chk_match_case.isChecked():
            flags |= QTextDocument.FindFlag.FindCaseSensitively
        return flags

    def _find_next(self):
        target = self.edit_find.text()
        if not target:
            return
        flags = self._find_flags()
        found = self.editor.find(target, flags)
        if not found:
            # Wrap around
            cursor = self.editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            self.editor.setTextCursor(cursor)
            found = self.editor.find(target, flags)
            if not found:
                QMessageBox.information(self, "Find", f"Pattern '{target}' not found.")

    def _find_prev(self):
        target = self.edit_find.text()
        if not target:
            return
        flags = self._find_flags() | QTextDocument.FindFlag.FindBackward
        found = self.editor.find(target, flags)
        if not found:
            cursor = self.editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.editor.setTextCursor(cursor)
            found = self.editor.find(target, flags)
            if not found:
                QMessageBox.information(self, "Find", f"Pattern '{target}' not found.")

    def _replace_one(self):
        if self.editor.isReadOnly():
            return
        cursor = self.editor.textCursor()
        target = self.edit_find.text()
        replacement = self.edit_replace.text()
        if cursor.hasSelection() and (cursor.selectedText() == target or not self.chk_match_case.isChecked() and cursor.selectedText().lower() == target.lower()):
            cursor.insertText(replacement)
            self._find_next()
        else:
            self._find_next()

    def _replace_all(self):
        if self.editor.isReadOnly():
            return
        target = self.edit_find.text()
        replacement = self.edit_replace.text()
        if not target:
            return
        flags = self._find_flags()
        cursor = self.editor.textCursor()
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.editor.setTextCursor(cursor)
        count = 0
        while self.editor.find(target, flags):
            c = self.editor.textCursor()
            c.insertText(replacement)
            count += 1
        cursor.endEditBlock()
        QMessageBox.information(self, "Replace All", f"Replaced {count} occurrences.")
