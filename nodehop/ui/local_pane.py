import os
import shutil
import stat
import string
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QFile, QFileSystemWatcher, QMimeData, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from nodehop import structure_viewer
from nodehop.file_kind import kind_of
from nodehop.sftp_engine import SEARCH_SKIP
from nodehop.ui import theme
from nodehop.ui.async_utils import call_later, run_async
from nodehop.ui.file_editor_dialog import FileEditorDialog
from nodehop.ui.head_tail_dialog import open_head_tail
from nodehop.ui.analysis_dialog import open_analysis
from nodehop.ui.quick_look_dialog import ImagePreviewDialog, DataTableDialog
from nodehop.ui.file_table import (
    MIME_GNOME_COPIED, MIME_LOCAL, MIME_REMOTE, MIME_REMOTE_ORIGIN, BrowserPane, decode_entries, listing_signature,
    make_icon_button, paths_to_urls, repeated_names, urls_to_paths, without_nested
)
from nodehop.utils.formatters import get_open_file_manager_dirs


def _local_entry(de: os.DirEntry, show_hidden: bool) -> Optional[Dict[str, Any]]:
    """The row of a file or folder; None when it is hidden and hidden ones are not shown."""
    name = de.name
    if not show_hidden and name.startswith("."):
        return None
    try:
        is_link = de.is_symlink()
        is_dir = de.is_dir(follow_symlinks=True)
        st = de.stat(follow_symlinks=True)
        if (not show_hidden and sys.platform == "win32"
                and (getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0))):
            return None
        size, mtime = (0 if is_dir else st.st_size), st.st_mtime
    except OSError:
        is_link, is_dir, size, mtime = True, False, 0, 0
    if is_dir:
        type_str = "Folder"
    else:
        ext = os.path.splitext(name)[1].lower()
        type_str = f"{ext[1:].upper()} file" if ext else "File"
    return {"name": name, "path": de.path, "is_dir": is_dir, "is_link": is_link,
            "size": size, "mtime": mtime, "_col2": type_str}


def _scan_local_dir(path: str, show_hidden: bool) -> List[Dict[str, Any]]:
    with os.scandir(path) as it:
        return [e for e in (_local_entry(de, show_hidden) for de in it) if e is not None]


def _search_local(root: str, query: str, show_hidden: bool, on_found, cancel) -> bool:
    """See BrowserPane.search_tree. Nearest folders first; links to folders are not followed."""
    partial = False
    folders = deque([root])
    while folders and not cancel.is_set():
        folder = folders.popleft()
        found = []
        try:
            with os.scandir(folder) as it:
                for de in it:
                    if cancel.is_set():
                        break
                    if not show_hidden and de.name.startswith("."):
                        continue
                    matches = query in de.name.lower()
                    try:
                        is_folder = (de.is_dir(follow_symlinks=False)
                                     and not getattr(de, "is_junction", lambda: False)())
                    except OSError:
                        is_folder = False
                    if not matches and not is_folder:
                        continue
                    entry = _local_entry(de, show_hidden)
                    if entry is None:
                        continue
                    if matches:
                        found.append(entry)
                    if is_folder and not (root == "/" and de.path in SEARCH_SKIP):
                        folders.append(de.path)
        except OSError:
            if folder == root:
                raise
            partial = True
        if found and not on_found(found):
            break
    return partial


def _count_local_dir(path: str, show_hidden: bool) -> tuple:
    """(folders, files) directly inside ``path``, hidden ones left out as in the listing."""
    n_dirs = n_files = 0
    with os.scandir(path) as it:
        for de in it:
            if not show_hidden and de.name.startswith("."):
                continue
            try:
                if not show_hidden and sys.platform == "win32":
                    st = de.stat(follow_symlinks=True)
                    if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0):
                        continue
                is_dir = de.is_dir(follow_symlinks=True)
            except OSError:
                is_dir = False
            if is_dir:
                n_dirs += 1
            else:
                n_files += 1
    return n_dirs, n_files


LOCAL_SIZE_DEPTH = 3  # like du -d 3 on a server: subfolders this deep get their own size


def _local_dir_size(path: str, cancel, depth: int = LOCAL_SIZE_DEPTH) -> Optional[Dict[str, Dict[str, Any]]]:
    """Bytes of all files under ``path`` (symlinks inside are not followed) and the newest change
    among them and their folders, like ``du -b --time``:
    {path: info, subfolder: info (with "child": True) up to ``depth`` levels down}, info as in
    BrowserPane.compute_dir_sizes. None when ``cancel`` is set."""
    since = time.time()
    totals: Dict[str, int] = {path: 0}
    newest: Dict[str, float] = {}
    unreadable: set = set()
    first_error: Dict[str, str] = {}
    # (folder, the folders whose total its files add to: itself if shallow enough, and those above)
    stack = [(path, (path,), 0)]
    while stack:
        if cancel.is_set():
            return None
        folder, chain, level = stack.pop()
        try:
            changed = os.stat(folder).st_mtime
            for p in chain:
                newest[p] = max(newest.get(p, changed), changed)
            with os.scandir(folder) as it:
                for de in it:
                    try:
                        is_junction = getattr(de, "is_junction", lambda: False)()
                        if de.is_dir(follow_symlinks=False) and not is_junction:
                            sub = chain
                            if level + 1 <= depth:
                                sub = chain + (de.path,)
                                totals[de.path] = 0
                            stack.append((de.path, sub, level + 1))
                        else:
                            st = de.stat(follow_symlinks=False)
                            for p in chain:
                                totals[p] += st.st_size
                                newest[p] = max(newest.get(p, st.st_mtime), st.st_mtime)
                    except OSError as ex:
                        unreadable.update(chain)
                        first_error.setdefault(path, str(ex))
        except OSError as ex:
            if folder == path:
                return {path: {"bytes": None, "partial": False, "approx": False, "error": str(ex),
                               "since": since}}
            unreadable.update(chain)
            first_error.setdefault(path, str(ex))
    return {p: {"bytes": n, "partial": p in unreadable, "approx": False, "since": since,
                "error": first_error.get(path, "") if p == path else "",
                **({"newest": newest[p]} if p in newest else {}), **({"child": True} if p != path else {})}
            for p, n in totals.items()}


def unique_copy_name(name: str, taken) -> str:
    """'report.pdf' -> 'report (copy).pdf', then 'report (copy 2).pdf', ... until not in ``taken``."""
    if name not in taken:
        return name
    stem, ext = os.path.splitext(name)
    if stem.startswith(".") and not ext:  # dotfiles such as '.bashrc'
        stem, ext = name, ""
    n = 1
    while True:
        cand = f"{stem} (copy){ext}" if n == 1 else f"{stem} (copy {n}){ext}"
        if cand not in taken:
            return cand
        n += 1


class _NamesInFolder:
    """``name in _NamesInFolder(folder)``, as the file system sees it: "Report.txt" is taken by
    "report.txt" on Windows and macOS (a set of names said it was free, and the copy replaced it)."""

    def __init__(self, folder: str):
        self.folder = folder

    def __contains__(self, name: str) -> bool:
        return os.path.lexists(os.path.join(self.folder, name))


def _writable_and_retry(func, path, exc_info):
    """shutil.rmtree error handler: Windows does not delete read-only files (every object in a
    .git folder is one), which left the folder half deleted."""
    if sys.platform != "win32" or func not in (os.unlink, os.remove, os.rmdir) or os.path.islink(path):
        raise exc_info[1] if isinstance(exc_info, tuple) else exc_info
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _delete_tree(path: str):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_writable_and_retry)
    else:
        shutil.rmtree(path, onerror=_writable_and_retry)


def _delete_file(path: str):
    try:
        os.remove(path)
    except PermissionError as e:
        _writable_and_retry(os.remove, path, e)


def _copy_local_items(paths: List[str], dest_dir: str):
    """Copy files/folders into ``dest_dir``; returns (errors, created_names). Never overwrites."""
    errors = []
    created = []
    dest_real = os.path.realpath(dest_dir)
    try:
        os.stat(dest_dir)
    except OSError as e:
        return [f"{dest_dir}: {e}"], created
    taken = _NamesInFolder(dest_dir)
    for src in paths:
        name = os.path.basename(src.rstrip(os.sep + "/")) or src
        try:
            is_dir = os.path.isdir(src) and not os.path.islink(src)
            if is_dir:
                src_real = os.path.realpath(src)
                src_norm = os.path.normcase(src_real).rstrip(os.sep)
                dest_norm = os.path.normcase(dest_real).rstrip(os.sep)
                if (os.path.dirname(src_real) == src_real or dest_norm == src_norm
                        or dest_norm.startswith(src_norm + os.sep)):
                    errors.append(f"{name}: cannot copy a folder into itself")
                    continue
            new_name = unique_copy_name(name, taken)
            target = os.path.join(dest_dir, new_name)
            if is_dir:
                shutil.copytree(src, target, symlinks=True)
            elif os.path.islink(src):
                os.symlink(os.readlink(src), target)
            else:
                shutil.copy2(src, target)
            created.append(new_name)
        except (OSError, shutil.Error) as e:
            errors.append(f"{name}: {e}")
    return errors, created


def _plan_local_move(paths: List[str], dest_dir: str):
    """Validate local move targets and find name collisions without modifying disk.
    Returns (valid_jobs, conflicts, errors), where each job is (src_clean, target, name)."""
    valid_jobs = []
    conflicts = []
    errors = []
    dest_real = os.path.realpath(dest_dir)
    dest_real_norm = os.path.normcase(dest_real).rstrip(os.sep)
    for src in paths:
        src_clean = src.rstrip(os.sep + "/") or src
        name = os.path.basename(src_clean) or src
        try:
            if not os.path.lexists(src_clean):
                errors.append(f"{name}: source not found")
                continue
            src_parent_real = os.path.realpath(os.path.dirname(src_clean))
            if os.path.normcase(src_parent_real).rstrip(os.sep) == dest_real_norm:
                continue  # already in dest_dir (including via symlinked dir)
            is_dir = os.path.isdir(src_clean) and not os.path.islink(src_clean)
            if is_dir:
                src_real = os.path.realpath(src_clean)
                src_real_norm = os.path.normcase(src_real).rstrip(os.sep)
                if (os.path.dirname(src_real) == src_real or dest_real_norm == src_real_norm
                        or dest_real_norm.startswith(src_real_norm + os.sep)):
                    errors.append(f"{name}: cannot move a folder into itself")
                    continue
            target = os.path.join(dest_dir, name)
            valid_jobs.append((src_clean, target, name))
            if os.path.lexists(target):
                conflicts.append((src_clean, name))
        except OSError as e:
            errors.append(f"{name}: {e}")
    return valid_jobs, conflicts, errors


def _replace_local(src: str, target: str):
    """Moves ``src`` over the existing ``target``. ``target`` is only deleted once the move
    worked: if it fails (no permission, disk full, ...), ``target`` is left as it was."""
    target_is_dir = os.path.isdir(target) and not os.path.islink(target)
    src_is_dir = os.path.isdir(src) and not os.path.islink(src)
    if not target_is_dir and not src_is_dir:
        try:
            os.replace(src, target)  # atomic on the same filesystem
            return
        except OSError:
            pass  # another filesystem (EXDEV) or a locked file: the slower way below
    backup = f"{target}.nodehop-old-{os.urandom(4).hex()}"
    os.rename(target, backup)  # same folder: a plain rename
    try:
        shutil.move(src, target)
    except BaseException as e:
        if not os.path.lexists(target):
            try:
                os.rename(backup, target)
            except OSError:
                pass
            raise
        # A copy to another filesystem failed half-way (the source may be partly removed
        # already): delete nothing, keep both
        raise OSError(f"{e} (the item that was to be replaced is kept as "
                      f"{os.path.basename(backup)})") from e
    try:
        if target_is_dir:
            _delete_tree(backup)
        else:
            _delete_file(backup)
    except OSError as e:
        raise OSError(f"moved, but the replaced item could not be deleted; it is kept as "
                      f"{os.path.basename(backup)} ({e})") from e


def _move_local_items(paths: List[str], dest_dir: str, overwrite: bool = False):
    """Move files/folders into ``dest_dir``; returns (errors, moved_names).
    Refuses to overwrite existing targets unless ``overwrite=True``."""
    valid_jobs, _conflicts, errors = _plan_local_move(paths, dest_dir)
    moved = []
    for src_clean, target, name in valid_jobs:
        try:
            if os.path.lexists(target):
                if not overwrite:
                    errors.append(f"{name}: already exists in destination")
                    continue
                if os.path.normcase(os.path.realpath(src_clean)) == os.path.normcase(os.path.realpath(target)):
                    continue
                _replace_local(src_clean, target)
            else:
                shutil.move(src_clean, target)
            moved.append(name)
        except (OSError, shutil.Error) as e:
            errors.append(f"{name}: {e}")
    return errors, moved


def _list_windows_drives() -> List[str]:
    """Returns available Windows drive roots such as ['C:\\\\', 'D:\\\\']."""
    drives: List[str] = []
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << i):
                drives.append(f"{letter}:\\")
        if drives:
            return drives
    except Exception:
        pass
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if os.path.exists(root):
            drives.append(root)
    return drives


def open_local_desktop_terminal(folder: str) -> bool:
    """Launch the OS desktop terminal emulator in ``folder``. Returns True if started."""
    folder = folder if folder and os.path.isdir(folder) else os.path.expanduser("~")
    if sys.platform == "win32":
        norm = os.path.normpath(folder)
        if shutil.which("wt"):
            try:
                subprocess.Popen(["wt", "-d", norm])
                return True
            except OSError:
                pass
        create_new = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        for ps in ("pwsh", "powershell"):
            if shutil.which(ps):
                escaped = norm.replace("'", "''")
                try:
                    subprocess.Popen(
                        [ps, "-NoExit", "-Command", f"Set-Location -LiteralPath '{escaped}'"],
                        cwd=norm, creationflags=create_new,
                    )
                    return True
                except OSError:
                    continue
        if shutil.which("cmd"):
            try:
                subprocess.Popen(["cmd", "/K"], cwd=norm, creationflags=create_new)
                return True
            except OSError:
                pass
        return False
    if sys.platform == "darwin":
        try:
            subprocess.Popen(["open", "-a", "Terminal", folder], start_new_session=True)
            return True
        except OSError:
            return False
    for term_cmd in (
        ["gnome-terminal", f"--working-directory={folder}"],
        ["kgx", f"--working-directory={folder}"],
        ["konsole", f"--workdir={folder}"],
        ["xfce4-terminal", f"--working-directory={folder}"],
        ["x-terminal-emulator"],
        ["xterm"],
    ):
        if shutil.which(term_cmd[0]) is None:
            continue
        try:
            subprocess.Popen(term_cmd, cwd=folder, start_new_session=True)
            return True
        except OSError:
            continue
    return False


class LocalPane(BrowserPane):
    """Local filesystem browser with in-place editing and desktop folder syncing."""
    upload_requested = pyqtSignal(list, str)  # list of local paths, target remote dir
    download_drop_requested = pyqtSignal(list, str)  # remote entries dropped here, target local dir

    def __init__(self, initial_path: Optional[str] = None, parent=None, show_hidden: bool = False):
        super().__init__("This computer", "laptop", accept_formats=[MIME_REMOTE], own_format=MIME_LOCAL,
                         parent=parent)
        self.show_hidden = bool(show_hidden)
        self.remote_connected = False
        self.remote_pane = None  # this tab's RemotePane (set by Session); used for pasting remote files
        self.btn_open_fm = make_icon_button("external", "Open this folder in your file manager",
                                            lambda: self.open_in_file_manager())
        self.btn_sync = make_icon_button("compass", "Jump to folder open in your file manager (Ctrl+L)",
                                         self.sync_with_open_folder)
        self.btn_new_folder = make_icon_button("folder-plus", "New folder (Ctrl+Shift+N)", self.create_folder)
        self.btn_upload = make_icon_button("upload", "Upload selected to the remote folder", self._upload_selected)
        self.btn_upload.setProperty("iconColor", "accent")
        for b in (self.btn_upload, self.btn_new_folder, self.btn_open_fm, self.btn_sync):
            self.actions_layout.addWidget(b)
        if sys.platform == "win32":
            self.btn_drives = make_icon_button("server", "Switch drive (C:\\, D:\\…)", self._show_drives_menu)
            self.path_row.insertWidget(2, self.btn_drives)
        self._on_theme_changed(theme.current())
        self.set_remote_connected(False)

        # Instant refresh when files appear/disappear (inotify); the shared timer in
        # BrowserPane also polls, for mounts that send no change events (NFS, sshfs).
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_dir_changed)
        self._watch_debounce = QTimer(self)
        self._watch_debounce.setSingleShot(True)
        self._watch_debounce.setInterval(300)
        self._watch_debounce.timeout.connect(self._on_auto_refresh_timer)

        start = initial_path if initial_path and os.path.isdir(initial_path) else str(Path.home())
        self.navigate_to(start)

    def set_remote_connected(self, connected: bool):
        self.remote_connected = connected
        self.btn_upload.setEnabled(connected)

    # ----------------------------------------------------------- navigation
    # The folder is read on a worker thread. The window waits this long for it, so an ordinary
    # folder still shows at once (callers may rely on that); a slow one (network mount, a huge
    # folder, a disk waking up) shows "Loading…" and appears when ready, without a freeze.
    NAV_WAIT_S = 0.15
    _nav_busy = False  # "Loading…" shown for a slow navigation

    def navigate_to(self, path: str, quiet: bool = False):
        path = os.path.abspath(os.path.expanduser(path))
        self._nav_request = getattr(self, "_nav_request", 0) + 1
        req = self._nav_request
        show_hidden = self.show_hidden
        ready = threading.Event()
        state = {"handled": False}
        result_box = []

        def work():
            try:
                if not os.path.isdir(path):
                    res = ("missing", None)
                else:
                    res = ("ok", _scan_local_dir(path, show_hidden))
            except OSError as e:
                res = ("error", e)
            result_box.append(res)
            ready.set()
            return res

        def deliver(res):
            if state["handled"]:
                return
            state["handled"] = True
            if req != self._nav_request:
                return  # a newer navigation superseded this one
            if self._nav_busy:
                self._nav_busy = False
                self.set_busy("")
            self._show_listing(path, res, quiet)

        run_async(work, on_result=deliver, owner=self)
        if ready.wait(self.NAV_WAIT_S):
            deliver(result_box[0])
        else:
            self._nav_busy = True
            self.set_busy("Loading…")

    def _show_listing(self, path: str, res, quiet: bool):
        kind, value = res
        if kind != "ok":
            if not quiet:
                if kind == "missing":
                    QMessageBox.warning(self, "Folder not found", f"Directory not found:\n{path}")
                elif isinstance(value, PermissionError):
                    QMessageBox.warning(self, "Access denied", f"You do not have permission to open:\n{path}")
                else:
                    QMessageBox.warning(self, "Error", f"Could not read directory:\n{value}")
            self.path_edit.setText(self.current_path)
            return
        entries = value

        changed = path != self.current_path
        self.current_path = path
        self.path_edit.setText(path)
        if changed:
            self._watch(path)
        parent = os.path.dirname(path)
        self.populate(entries, parent if parent != path else None)
        if changed:
            self.path_changed.emit(path)

    def refresh(self):
        if self.current_path:
            self.navigate_to(self.current_path, quiet=True)

    def refresh_in_background(self):
        """Re-read the folder on a worker thread and redraw it if it changed. Used after
        transfers end (often, while downloads run): a big folder or a network mount must not
        freeze the window each time."""
        path = self.current_path
        if not path or getattr(self, "_bg_refresh_busy", False):
            return
        self._bg_refresh_busy = True

        def done(entries):
            self._bg_refresh_busy = False
            if path != self.current_path:
                return  # navigated meanwhile (that listed the new folder already)
            if self._results is not None:
                self._listing_stale = True  # read again when the search is closed
                return
            if self._user_is_interacting():
                call_later(self, 500, self.refresh_in_background)  # not under the user's mouse
                return
            if listing_signature(entries) != self.table.entries_signature():
                parent = os.path.dirname(path)
                self.populate(entries, parent if parent != path else None)

        def failed(_msg):
            self._bg_refresh_busy = False

        run_async(_scan_local_dir, path, self.show_hidden, on_result=done, on_error=failed, owner=self)

    # ----------------------------------------------------------- auto-refresh
    def _watch(self, path: str):
        if not hasattr(self, "_watcher"):
            return  # first navigation runs before the watcher exists; set_auto_refresh adds it
        old = self._watcher.directories()
        if old:
            self._watcher.removePaths(old)
        if self.auto_refresh:
            self._watcher.addPath(path)

    def set_auto_refresh(self, enabled: bool):
        super().set_auto_refresh(enabled)
        self._watch(self.current_path)

    def _on_dir_changed(self, path: str):
        if os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(self.current_path)):
            self._watch_debounce.start()  # a copy creates many events; refresh once

    def auto_refresh_tick(self):
        """Scan on a worker thread: a slow disk or network mount (NFS, sshfs) must not
        freeze the window every few seconds."""
        if getattr(self, "_auto_in_flight", False):
            return
        path = self.current_path
        self._auto_in_flight = True

        def done(entries):
            self._auto_in_flight = False
            if path != self.current_path:
                return  # navigated meanwhile
            parent = os.path.dirname(path)
            self.apply_listing_if_changed(entries, parent if parent != path else None)

        def failed(_msg):
            self._auto_in_flight = False  # folder vanished or unreadable: next manual action

        run_async(_scan_local_dir, path, self.show_hidden, on_result=done, on_error=failed, owner=self)

    def compute_dir_sizes(self, paths: List[str], cancel) -> Optional[Dict[str, Dict[str, Any]]]:
        results = {}
        for p in paths:
            res = _local_dir_size(p, cancel)
            if res is None:
                return None
            for k, info in res.items():
                if not (info.get("child") and k in results and not results[k].get("child")):
                    results[k] = info  # (a folder asked for itself is not replaced by a subfolder result)
        return results

    def search_tree(self, root: str, query: str, on_found, cancel) -> bool:
        return _search_local(root, query, self.show_hidden, on_found, cancel)

    def count_dir_entries(self, path: str) -> tuple:
        return _count_local_dir(path, self.show_hidden)

    def go_up(self):
        parent = os.path.dirname(self.current_path)
        if parent and parent != self.current_path:
            self.navigate_to(parent)

    def go_home(self):
        self.navigate_to(str(Path.home()))

    def _show_drives_menu(self):
        menu = QMenu(self)
        cur_drive = os.path.normcase(os.path.splitdrive(self.current_path)[0])
        for drv in _list_windows_drives():
            act = menu.addAction(drv)
            act.setCheckable(True)
            act.setChecked(os.path.normcase(os.path.splitdrive(drv)[0]) == cur_drive)
            act.triggered.connect(lambda _=False, d=drv: self.navigate_to(d))
        if hasattr(self, "btn_drives"):
            menu.exec(self.btn_drives.mapToGlobal(self.btn_drives.rect().bottomLeft()))

    def home_path(self) -> Optional[str]:
        return str(Path.home())

    def on_file_activated(self, entry: Dict[str, Any]):
        if self.remote_connected:
            self.upload_requested.emit([entry["path"]], "")
        else:
            self.status_message_requested.emit("Connect to a server to upload files (double-click uploads).")

    # ----------------------------------------------------------- drag & drop
    def _make_drag_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        md = QMimeData()
        md.setUrls(paths_to_urls([e["path"] for e in entries]))
        md.setData(MIME_LOCAL, b"1")
        return md

    # ----------------------------------------------------------- clipboard
    def make_clipboard_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        paths = [e["path"] for e in entries]
        md = QMimeData()
        urls = paths_to_urls(paths)
        md.setUrls(urls)  # text/uri-list: Dolphin, Thunar, the Remote pane
        md.setData(MIME_GNOME_COPIED, ("copy\n" + "\n".join(u.toString(QUrl.ComponentFormattingOption.FullyEncoded)
                                                             for u in urls)).encode("utf-8"))
        md.setText("\n".join(paths))
        md.setData(MIME_LOCAL, b"1")
        return md

    def can_paste(self, md: Optional[QMimeData]) -> bool:
        if md is None:
            return False
        return md.hasFormat(MIME_REMOTE) or bool(urls_to_paths(md))

    def paste_clipboard(self):
        md = QApplication.clipboard().mimeData()
        if md is None:
            return
        dest = self.current_path
        if md.hasFormat(MIME_REMOTE):
            entries = decode_entries(md.data(MIME_REMOTE))
            rp = self.remote_pane
            if not entries:
                return
            if rp is None or not rp.conn.is_connected:
                self.status_message_requested.emit("Connect to the server the files were copied from to paste them.")
                return
            origin = bytes(md.data(MIME_REMOTE_ORIGIN)).decode("utf-8", "replace")
            if origin and origin != rp.origin_id():
                self.status_message_requested.emit(
                    "Those files were copied on another server. Paste them in that server's tab.")
                return
            self.download_drop_requested.emit(entries, dest)
            return
        paths = urls_to_paths(md)
        if not paths:
            self.status_message_requested.emit("Nothing to paste: copy files or folders first (Ctrl+C).")
            return
        if not os.access(dest, os.W_OK):
            QMessageBox.warning(self, "Paste", f"This folder is not writable:\n{dest}")
            return
        self.set_busy(f"Copying {len(paths)} item(s)…")
        first = os.path.basename(paths[0].rstrip(os.sep + "/"))
        op_id = self.op_begin("copy", self.op_label([os.path.basename(p.rstrip(os.sep + "/")) or p for p in paths]),
                              "\n".join(f"{p} → {dest}" for p in paths[:10]))

        def done(res):
            errors, created = res
            self.op_end(op_id, "\n".join(errors) if errors else None)
            self.set_busy("")
            if self.current_path == dest and created:
                self._reveal_name = created[0]
            self.refresh()
            if errors:
                QMessageBox.warning(self, "Paste", "Some items could not be copied:\n\n" + "\n".join(errors[:10]))
            else:
                self.status_message_requested.emit(f"Pasted {len(paths)} item(s) into {dest}")

        def failed(msg):
            self.op_end(op_id, msg or "failed")
            self.set_busy("")
            self.refresh()
            QMessageBox.warning(self, "Paste", msg)

        run_async(_copy_local_items, paths, dest, on_result=done, on_error=failed, owner=self, dedicated=True)

    def _on_files_dropped(self, md: QMimeData, target: str):
        if md.hasFormat(MIME_LOCAL):
            if target:
                paths = urls_to_paths(md)
                if paths:
                    self._move_local_entries(paths, target)
            return
        entries = decode_entries(md.data(MIME_REMOTE))
        if entries:
            self.download_drop_requested.emit(entries, target or self.current_path)

    def _move_local_entries(self, paths: List[str], dest: str):
        if not dest or not os.path.isdir(dest):
            QMessageBox.warning(self, "Move", f"Destination folder not found:\n{dest}")
            return
        if not os.access(dest, os.W_OK):
            QMessageBox.warning(self, "Move", f"This folder is not writable:\n{dest}")
            return
        paths = without_nested(paths, os.sep)
        same = repeated_names([os.path.normcase(os.path.basename(p.rstrip(os.sep + "/"))) for p in paths])
        if same:
            self.warn_same_names("Move", same)
            return
        self.set_busy(f"Preparing to move {len(paths)} item(s)…")

        def planned(res):
            self.set_busy("")
            valid_jobs, conflicts, plan_errors = res
            if not valid_jobs:
                if plan_errors:
                    QMessageBox.warning(self, "Move", "\n".join(plan_errors[:10]))
                return
            overwrite = False
            move_paths = [j[0] for j in valid_jobs]
            if conflicts:
                choice = self.confirm_move_conflicts([c[1] for c in conflicts], len(valid_jobs), dest)
                if choice == "cancel":
                    return
                if choice == "skip":
                    conflict_set = {c[0] for c in conflicts}
                    move_paths = [p for p in move_paths if p not in conflict_set]
                    if not move_paths:
                        return
                elif choice == "replace":
                    overwrite = True
            self._execute_local_move(move_paths, dest, overwrite=overwrite, prior_errors=plan_errors)

        def plan_failed(msg):
            self.set_busy("")
            QMessageBox.warning(self, "Move", msg)

        run_async(_plan_local_move, paths, dest, on_result=planned, on_error=plan_failed, owner=self)

    def _execute_local_move(self, paths: List[str], dest: str, overwrite: bool = False,
                            prior_errors: Optional[List[str]] = None):
        self.set_busy(f"Moving {len(paths)} item(s)…")
        names = [os.path.basename(p.rstrip(os.sep + "/")) or p for p in paths]
        op_id = self.op_begin("move", self.op_label(names),
                              "\n".join(f"{p} → {dest}" for p in paths[:10]))

        def done(res):
            errors, moved = res
            all_errors = list(prior_errors or []) + list(errors)
            self.op_end(op_id, "\n".join(all_errors) if all_errors else None)
            self.set_busy("")
            self.refresh()
            dest_name = os.path.basename(dest.rstrip(os.sep + "/")) or dest
            if all_errors:
                QMessageBox.warning(self, "Move", "Some items could not be moved:\n\n" + "\n".join(all_errors[:10]))
            elif moved:
                self.status_message_requested.emit(f"Moved {len(moved)} item(s) into {dest_name}")

        def failed(msg):
            self.op_end(op_id, msg or "failed")
            self.set_busy("")
            self.refresh()
            QMessageBox.warning(self, "Move", msg)

        run_async(_move_local_items, paths, dest, overwrite, on_result=done, on_error=failed, owner=self, dedicated=True)

    # ----------------------------------------------------------- context menu
    def build_context_menu(self, menu: QMenu, selected: List[Dict[str, Any]]):
        if selected:
            act = self.add_menu_action(menu, "Upload", "upload", lambda: self._upload_selected())
            act.setEnabled(self.remote_connected)
            menu.addSeparator()
            if len(selected) == 1:
                e = selected[0]
                if not e["is_dir"]:
                    self.add_menu_action(menu, "Quick Look (Preview)", "search", lambda: self.open_quick_look(e), "Space")
                    self.add_menu_action(menu, "Edit", "edit", lambda: self.open_file_editor(e["path"]), "F4")
                self.add_menu_action(menu, "Open with default app", "external", lambda: self._open_file(e["path"]))
                self.add_menu_action(menu, "Rename", "rename", lambda: self.rename_entry(e), "F2")
            self.add_structure_viewer_action(menu, selected)
            self.add_analysis_action(menu, selected)
            self.add_selected_size_action(menu, selected)
            if len(selected) == 1 and selected[0]["is_dir"]:
                d = selected[0]["path"]
                self.add_menu_action(menu, "Open in file manager", "external", lambda: self.open_in_file_manager(d))
            else:
                self.add_menu_action(menu, "Show in file manager", "external",
                                     lambda: self.open_in_file_manager(select=[x["path"] for x in selected]))
            menu.addSeparator()
            self.add_clipboard_actions(menu, selected)
            self.add_menu_action(menu, "Copy path", "copy",
                                 lambda: QApplication.clipboard().setText("\n".join(x["path"] for x in selected)))
            menu.addSeparator()
            self.add_menu_action(menu, "Delete", "trash", lambda: self.delete_entries(selected), "Delete",
                                 danger=True)
            menu.addSeparator()
        if not selected:
            self.add_clipboard_actions(menu, selected)
            menu.addSeparator()
        self.add_menu_action(menu, "New folder", "folder-plus", self.create_folder, "Ctrl+Shift+N")
        self.add_menu_action(menu, "New file", "file-plus", self.create_file, "Ctrl+Alt+N")
        self.add_menu_action(menu, "Open this folder in file manager", "external", lambda: self.open_in_file_manager())
        self.add_menu_action(menu, "Open terminal here", "terminal", self._open_terminal_here)
        self.add_menu_action(menu, "Jump to file manager folder", "compass", self.sync_with_open_folder, "Ctrl+L")
        if not selected:
            self.add_analysis_action(menu, selected)
        self.add_folder_size_actions(menu)
        self.add_menu_action(menu, "Refresh", "refresh", self.refresh, "F5")

    def _upload_selected(self):
        sel = self.table.selected_entries()
        if not sel:
            self.status_message_requested.emit("Select files or folders to upload.")
            return
        self.upload_requested.emit([e["path"] for e in sel], "")

    # ----------------------------------------------------------- actions
    def open_quick_look(self, entry: Dict[str, Any]):
        if entry.get("is_dir"):
            return
        path = entry["path"]
        ext = os.path.splitext(path)[1].lower()
        if ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".ico"):
            dlg = ImagePreviewDialog(path, is_remote=False, parent=self.window())
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dlg.show()
        elif ext in (".csv", ".tsv", ".dat"):
            # Shows itself once parsed; opens the text editor instead if it is not a table.
            from nodehop.ui.async_utils import _alive
            dlg = DataTableDialog(path, is_remote=False, parent=self.window(),
                                  on_not_tabular=lambda p: self.open_text_quick_look(p) if _alive(self) else None)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        else:
            self.open_text_quick_look(path)

    def open_text_quick_look(self, file_path: str, mode: str = "auto"):
        """Read-only look at a text file: whole, or its head / tail (any size); Edit opens F4."""
        open_head_tail(file_path, is_remote=False, parent=self.window(), mode=mode,
                       on_edit=self.open_file_editor)

    def open_analysis(self, path: str, is_dir: bool):
        open_analysis(path, is_dir, parent=self.window())

    def holds_structure(self, path: str) -> bool:
        return bool(kind_of(path))

    def analyse_in_latix(self, command: List[str], entry: Dict[str, Any]):
        self.start_latix(command, entry["path"])

    def open_in_structure_viewer(self, viewer: str, entries: List[Dict[str, Any]], live: bool = False,
                                 compare: bool = False):
        files = [e["path"] for e in entries]
        if compare:
            try:
                files = structure_viewer.structures_of(entries, structure_viewer.local_size)
            except (structure_viewer.NoStructure, OSError) as e:
                QMessageBox.information(self, structure_viewer.NAME, str(e))
                return
        self.start_structure_viewer(viewer, files, live=live, compare=compare)

    def _on_editor_saved(self, _path: str, _is_remote: bool):
        self.refresh()

    def open_file_editor(self, file_path: str):
        editor = FileEditorDialog(file_path, is_remote=False, parent=self.window())
        editor.file_saved.connect(self._on_editor_saved)
        self._track_editor(editor)
        editor.show()

    def sync_with_open_folder(self):
        """Jumps to a folder open in the desktop file manager; cycles if several are open."""
        self.set_busy("Looking for open folders…")

        def done(open_dirs):
            self.set_busy("")
            if not open_dirs:
                if sys.platform == "win32":
                    msg = "No open File Explorer window was found."
                elif sys.platform == "darwin":
                    msg = "No open Finder window was found."
                else:
                    msg = "No open file manager window (Nautilus, Nemo, Dolphin…) was found."
                self.status_message_requested.emit(msg)
                return
            cur_norm = os.path.normcase(os.path.normpath(self.current_path))
            norm_dirs = [os.path.normcase(os.path.normpath(d)) for d in open_dirs]
            if cur_norm in norm_dirs:
                idx = (norm_dirs.index(cur_norm) + 1) % len(open_dirs)
            else:
                idx = 0
            target = open_dirs[idx]
            self.navigate_to(target)
            suffix = f" ({idx + 1}/{len(open_dirs)})" if len(open_dirs) > 1 else ""
            self.status_message_requested.emit(f"Local folder synced to file manager{suffix}: {target}")

        run_async(get_open_file_manager_dirs, on_result=done,
                  on_error=lambda m: (self.set_busy(""), self.status_message_requested.emit(m)), owner=self)

    def open_in_file_manager(self, folder: Optional[str] = None, select: Optional[List[str]] = None):
        """Open ``folder`` (default: the current one) in the desktop file manager. With ``select``,
        open their folder with those items highlighted, falling back to just opening the folder."""
        if select:
            fallback = os.path.dirname(select[0].rstrip(os.sep + "/")) or self.current_path
        else:
            fallback = folder or self.current_path

        def work():
            if sys.platform == "win32":
                if select:
                    subprocess.Popen(["explorer.exe", f"/select,{os.path.normpath(select[0])}"])
                else:
                    os.startfile(os.path.normpath(fallback))
                return
            if sys.platform == "darwin":
                if select:
                    subprocess.Popen(["open", "-R", select[0]], start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    subprocess.Popen(["open", fallback], start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            if select and shutil.which("gdbus"):
                uris = ", ".join('"%s"' % QUrl.fromLocalFile(p).toString(QUrl.ComponentFormattingOption.FullyEncoded)
                                 for p in select)
                try:
                    r = subprocess.run(
                        ["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
                         "--object-path", "/org/freedesktop/FileManager1",
                         "--method", "org.freedesktop.FileManager1.ShowItems", f"[{uris}]", ""],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
                    if r.returncode == 0:
                        return
                except (OSError, subprocess.TimeoutExpired):
                    pass
            subprocess.Popen(["xdg-open", fallback], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        run_async(work, on_error=lambda m: self.status_message_requested.emit(f"Could not open the file manager: {m}"),
                  owner=self)
        self.status_message_requested.emit(f"Opening in file manager: {fallback}")

    def _open_terminal_here(self):
        if not open_local_desktop_terminal(self.current_path):
            QMessageBox.information(self, "Terminal", "No supported terminal emulator was found.")

    def _open_file(self, path: str):
        try:
            if sys.platform == "win32":
                os.startfile(os.path.normpath(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path], start_new_session=True)
            else:
                subprocess.Popen(["xdg-open", path], start_new_session=True)
        except OSError as e:
            QMessageBox.warning(self, "Open error", f"Could not open file:\n{e}")

    def create_folder(self):
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name or (os.name == "nt" and "\\" in name):
            QMessageBox.warning(self, "Invalid name", "Folder names cannot contain path separators.")
            return
        try:
            os.makedirs(os.path.join(self.current_path, name), exist_ok=False)
            self.refresh()
        except OSError as e:
            QMessageBox.critical(self, "Error", f"Could not create folder:\n{e}")

    def create_file(self):
        name, ok = QInputDialog.getText(self, "New file", "File name:")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name or (os.name == "nt" and "\\" in name):
            QMessageBox.warning(self, "Invalid name", "File names cannot contain path separators.")
            return
        try:
            # "x" = create only; never truncate an existing file with the same name
            with open(os.path.join(self.current_path, name), "x"):
                pass
            self._reveal_name = name
            self.refresh()
        except FileExistsError:
            QMessageBox.warning(self, "New file", f"'{name}' already exists.")
        except OSError as e:
            QMessageBox.critical(self, "Error", f"Could not create file:\n{e}")

    def rename_entry(self, entry: Dict[str, Any]):
        old_path = entry["path"]
        old_name = os.path.basename(old_path)
        new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=old_name)
        new_name = new_name.strip()
        if not ok or not new_name or new_name == old_name:
            return
        if "/" in new_name or (os.name == "nt" and "\\" in new_name):
            QMessageBox.warning(self, "Invalid name", "Names cannot contain path separators.")
            return
        new_path = os.path.join(os.path.dirname(old_path), new_name)
        try:
            # "File.txt" -> "file.txt": on Windows and macOS the new name "exists", but it is
            # the same file. Only a listed name is really another one.
            if os.path.lexists(new_path) and (new_name in os.listdir(os.path.dirname(old_path))
                                              or not os.path.samestat(os.lstat(old_path), os.lstat(new_path))):
                QMessageBox.warning(self, "Rename", f"'{new_name}' already exists.")
                return
            os.rename(old_path, new_path)
            self.refresh()
        except OSError as e:
            QMessageBox.critical(self, "Error", f"Could not rename:\n{e}")

    def delete_entries(self, entries: List[Dict[str, Any]]):
        names = ", ".join(e["name"] for e in entries[:3]) + ("…" if len(entries) > 3 else "")
        box = QMessageBox(QMessageBox.Icon.Question, "Delete",
                          f"Delete {len(entries)} item(s) from this computer?\n\n{names}", parent=self)
        btn_trash = box.addButton("Move to Trash", QMessageBox.ButtonRole.AcceptRole)
        btn_perm = box.addButton("Delete permanently", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(btn_trash)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (btn_trash, btn_perm):
            return
        to_trash = clicked is btn_trash
        paths = without_nested([e["path"] for e in entries], os.sep)
        self.set_busy(f"{'Moving' if to_trash else 'Deleting'} {len(paths)} item(s)…")
        label = self.op_label([e["name"] for e in entries])
        op_id = self.op_begin("delete", f"{label} → Trash" if to_trash else label, "\n".join(paths[:10]))

        def work():
            errors = []
            for p in paths:
                try:
                    if to_trash:
                        ok, _where = QFile.moveToTrash(p)
                        if not ok:
                            raise OSError("could not move it to the Trash (try 'Delete permanently')")
                    elif os.path.isdir(p) and not os.path.islink(p):
                        _delete_tree(p)
                    else:
                        _delete_file(p)
                except OSError as e:
                    errors.append(f"{os.path.basename(p)}: {e}")
            return errors

        def done(errors):
            self.op_end(op_id, "\n".join(errors) if errors else None)
            self.set_busy("")
            self.refresh()
            if errors:
                QMessageBox.warning(self, "Delete", "Some items could not be deleted:\n\n" + "\n".join(errors[:10]))

        def failed(msg):
            self.op_end(op_id, msg or "failed")
            self.set_busy("")
            self.refresh()

        run_async(work, on_result=done, on_error=failed, owner=self)
