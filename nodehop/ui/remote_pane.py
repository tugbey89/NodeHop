import os
import shutil
import subprocess
import sys
import posixpath
import shlex
import time
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QMimeData, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox, QProgressDialog

from nodehop import latix, places, structure_viewer
from nodehop.ui import icons, theme
from nodehop.ui.async_utils import run_async
from nodehop.ui.file_editor_dialog import FileEditorDialog
from nodehop.ui.head_tail_dialog import open_head_tail
from nodehop.ui.quick_look_dialog import ImagePreviewDialog, DataTableDialog
from nodehop.ui.analysis_dialog import open_analysis
from nodehop.ui.live_log_dialog import LiveLogDialog
from nodehop.ui.file_table import (
    AUTO_REFRESH_MS,
    MIME_HOST, MIME_LOCAL, MIME_REMOTE, MIME_REMOTE_ORIGIN, BrowserPane, decode_entries, encode_entries,
    make_icon_button, repeated_names, urls_to_paths, without_nested
)
from nodehop.ui.local_pane import unique_copy_name
from nodehop.sftp_engine import SizeCancelled
from nodehop.utils.formatters import format_size
from nodehop.utils.password_pipes import PasswordPipes


def _is_archive(filename: str) -> bool:
    lower = filename.lower()
    return any(lower.endswith(ext) for ext in [".tar.gz", ".tgz", ".tar", ".zip", ".tar.bz2", ".tbz2", ".tar.xz", ".txz"])


class RemotePane(BrowserPane):
    """
    Remote server/cluster browser. All network operations run in the background so a
    slow or stalled connection never freezes the window.
    """
    download_requested = pyqtSignal(list, str)  # list of remote dicts, target local dir
    upload_drop_requested = pyqtSignal(list, str)  # local paths dropped here, target remote dir
    # entries of the other remote side of the tab (dropped or pasted here), target folder here
    peer_copy_requested = pyqtSignal(list, str)
    connection_problem = pyqtSignal(str)

    COLUMNS = ["Name", "Size", "Permissions", "Modified"]
    POSIX_PATHS = True
    SEARCH_DELAY_MS = 500
    PANE_TITLE, PANE_ICON = "Remote", "server"
    ACCEPT_FORMATS = [MIME_LOCAL, MIME_HOST, "text/uri-list"]
    OWN_FORMAT = MIME_REMOTE
    PEER_FORMAT = MIME_HOST  # drag format of the other remote side (HostPane)
    SEND_TEXT, SEND_ICON = "Download", "download"
    SEND_TIP = "Download selected to the local folder"
    EMPTY_TEXT = "Not connected\n\nOpen the Site Manager (Ctrl+S) to connect."

    def __init__(self, sftp_connection, parent=None):
        super().__init__(self.PANE_TITLE, self.PANE_ICON, accept_formats=self.ACCEPT_FORMATS,
                         own_format=self.OWN_FORMAT, parent=parent)
        self.conn = sftp_connection
        self.table.own_origin_fn = self.origin_id
        self.peer_pane: Optional["RemotePane"] = None  # the other remote side of the tab, if any
        self.current_path = "/"
        self.bookmark_kind = "remote"
        self._request_id = 0
        self._sync_busy = False
        self._busy_ops = 0
        self._remote_home: Optional[str] = None  # shown as "Home" in the breadcrumb bar

        self.btn_terminal_sync = make_icon_button("compass", "Jump to your SSH terminal's folder (Ctrl+G)",
                                                  self.sync_with_terminal_path)
        self.btn_open_ssh_terminal = make_icon_button("terminal", "Open SSH terminal here",
                                                      self.open_ssh_terminal_here)
        self.btn_new_folder = make_icon_button("folder-plus", "New folder (Ctrl+Shift+N)", self.create_folder)
        self.btn_download = make_icon_button(self.SEND_ICON, self.SEND_TIP, self._download_selected)
        self.btn_download.setProperty("iconColor", "accent")
        for b in (self.btn_download, self.btn_new_folder, self.btn_open_ssh_terminal, self.btn_terminal_sync):
            self.actions_layout.addWidget(b)
        self._on_theme_changed(theme.current())
        self.set_connected_state(False)

    # ----------------------------------------------------------- state
    def set_connected_state(self, is_connected: bool, host_label: str = ""):
        for w in (self.path_edit, self.btn_up, self.btn_home, self.btn_refresh, self.btn_terminal_sync,
                  self.btn_open_ssh_terminal, self.btn_new_folder, self.btn_download):
            w.setEnabled(is_connected)
        if is_connected:
            if getattr(self, "_dir_size_origin", None) != self.origin_id():
                self.reset_dir_sizes()  # sizes are per server
                self._dir_size_origin = self.origin_id()
            self._auto_timer.setInterval(AUTO_REFRESH_MS)
            self.subtitle_label.setText(host_label)
        else:
            self._remote_home = None
            self.stop_dir_sizes()  # (sizes are kept for a reconnect to the same server)
            self._request_id += 1  # drop any in-flight listing
            self._busy_ops = 0
            self._forget_search()
            self._auto_timer.setInterval(AUTO_REFRESH_MS)
            self.subtitle_label.setText("not connected")
            self.path_edit.setText("")
            self.table.set_entries([], None)
            self.footer_label.setText("")
            self.set_busy("")
            self.show_empty(self.EMPTY_TEXT)

    def show_connecting(self, label: str):
        self.subtitle_label.setText(label)
        self.show_empty(f"Connecting to {label}…")

    # ----------------------------------------------------------- navigation
    def navigate_to(self, path: str, quiet: bool = False):
        if not self.conn.is_connected:
            return
        path = path.strip() or "/"
        self._request_id += 1
        req = self._request_id
        self._auto_timer.setInterval(AUTO_REFRESH_MS)
        self.set_busy("Loading…")
        self.path_edit.setEnabled(False)

        need_home = self._remote_home is None

        def work():
            home = self.conn.get_home_dir() if need_home else None
            real, items = self.conn.list_dir_resolved(path, show_hidden=self.show_hidden)
            return real, items, home

        def done(res):
            if req != self._request_id:
                return  # a newer navigation superseded this one
            real, items, home = res
            if home and self._remote_home is None:
                self._remote_home = home
            self.set_busy("")
            self.path_edit.setEnabled(True)
            changed = real != self.current_path
            self.current_path = real
            self.path_edit.setText(real)
            for e in items:
                e["_col2"] = e.get("permissions", "")
            parent = posixpath.dirname(real.rstrip("/")) or "/"
            self.populate(items, parent if real != "/" else None)
            if changed:
                self.path_changed.emit(real)

        def failed(msg):
            if req != self._request_id:
                return
            self.set_busy("")
            self.path_edit.setEnabled(True)
            self.path_edit.setText(self.current_path)
            if not self.conn.check_alive():
                self.connection_problem.emit(msg)
                return
            if not quiet:
                QMessageBox.warning(self, "Remote folder", f"Could not open '{path}':\n{msg}")
            else:
                self.status_message_requested.emit(f"Could not list {path}: {msg}")

        run_async(work, on_result=done, on_error=failed, owner=self)

    def refresh(self):
        if self.conn.is_connected:
            self.navigate_to(self.current_path, quiet=True)

    def auto_refresh_tick(self):
        """Quietly re-list the folder; redraw only if files were added, removed or changed."""
        if not self.conn.is_connected or getattr(self, "_auto_in_flight", False) or self.busy_label.text():
            return
        path, req = self.current_path, self._request_id
        self._auto_in_flight = True
        started = time.monotonic()

        def work():
            return self.conn.list_dir(path, show_hidden=self.show_hidden)

        def done(items):
            self._auto_in_flight = False
            # Slow links / huge folders: poll less often (at most ~25% of the time spent listing)
            took_ms = int((time.monotonic() - started) * 1000)
            self._auto_timer.setInterval(max(AUTO_REFRESH_MS, took_ms * 4))
            if req != self._request_id or path != self.current_path or self.busy_label.text():
                return  # the user navigated meanwhile
            for e in items:
                e["_col2"] = e.get("permissions", "")
            parent = posixpath.dirname(path.rstrip("/")) or "/"
            self.apply_listing_if_changed(items, parent if path != "/" else None)

        def failed(_msg):
            self._auto_in_flight = False  # connection problems are handled by the watchdog

        run_async(work, on_result=done, on_error=failed, owner=self)

    def go_home(self):
        if not self.conn.is_connected:
            return
        self._request_id += 1
        req = self._request_id

        def on_home(home_path: str):
            if req == self._request_id and self.conn.is_connected:
                self.navigate_to(home_path)

        run_async(self.conn.get_home_dir, on_result=on_home, owner=self)

    def home_path(self) -> Optional[str]:
        return self._remote_home

    DIR_SIZE_HOW = "Calculating with du on the server…"

    def compute_dir_sizes(self, paths: List[str], cancel) -> Optional[Dict[str, Dict[str, Any]]]:
        try:
            return self.conn.dir_sizes(paths, cancel=cancel)
        except SizeCancelled:
            return None

    def can_search(self) -> bool:
        return self.conn.is_connected

    def search_tree(self, root: str, query: str, on_found, cancel) -> bool:
        def found(entries):
            for e in entries:
                e["_col2"] = e.get("permissions", "")
            return on_found(entries)

        try:
            return self.conn.search_tree(root, query, found, show_hidden=self.show_hidden, cancel=cancel)
        except SizeCancelled:
            return False

    def count_dir_entries(self, path: str) -> tuple:
        items = self.conn.list_dir(path, show_hidden=self.show_hidden)
        n_dirs = sum(1 for e in items if e.get("is_dir"))
        return n_dirs, len(items) - n_dirs

    def go_up(self):
        if not self.conn.is_connected or self.current_path in ("/", ""):
            return
        self.navigate_to(posixpath.dirname(self.current_path.rstrip("/")) or "/")

    def on_file_activated(self, entry: Dict[str, Any]):
        self.download_requested.emit([entry], "")

    def get_selected_entries(self) -> List[Dict[str, Any]]:
        return self.table.selected_entries()

    def _download_selected(self):
        sel = self.table.selected_entries()
        if not sel:
            self.status_message_requested.emit(f"Select files or folders to {self.SEND_TEXT.lower()}.")
            return
        self.download_requested.emit(sel, "")

    # ----------------------------------------------------------- terminal sync
    def bookmark_site(self) -> str:
        """Remote bookmarks are kept per server: "user@host" (":port" when not 22)."""
        info = getattr(self.conn, "current_site_info", None) or {}
        host = str(info.get("host") or "").strip()
        if not host:
            return ""  # not connected: the bookmarks saved for all servers
        user = str(info.get("username") or "").strip()
        port = info.get("port") or 22
        key = f"{user}@{host}" if user else host
        return key if str(port) == "22" else f"{key}:{port}"

    def sync_with_terminal_path(self):
        """Jumps to the working directory of an SSH shell open on this server; cycles if several."""
        if not self.conn.is_connected:
            self.status_message_requested.emit("Connect to a server first.")
            return
        if self._sync_busy:
            return
        self._sync_busy = True
        self.set_busy("Looking for terminal sessions…")

        def done(term_cwds):
            self._sync_busy = False
            self.set_busy("")
            if not term_cwds:
                self.status_message_requested.emit(
                    "No interactive shell found on this server. Open an SSH terminal to it first.")
                return
            if self.current_path in term_cwds:
                idx = (term_cwds.index(self.current_path) + 1) % len(term_cwds)
            else:
                idx = 0
            target = term_cwds[idx]
            self.navigate_to(target)
            suffix = f" ({idx + 1}/{len(term_cwds)})" if len(term_cwds) > 1 else ""
            self.status_message_requested.emit(f"Remote folder synced to terminal{suffix}: {target}")

        def failed(msg):
            self._sync_busy = False
            self.set_busy("")
            self.status_message_requested.emit(f"Terminal sync failed: {msg}")

        run_async(self.conn.get_active_terminal_cwds, on_result=done, on_error=failed, owner=self)

    # ----------------------------------------------------------- drag & drop
    def _make_drag_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        md = QMimeData()
        md.setData(self.OWN_FORMAT, encode_entries(entries))
        md.setData(MIME_REMOTE_ORIGIN, self.origin_id().encode("utf-8"))
        return md

    # ----------------------------------------------------------- clipboard
    def origin_id(self) -> str:
        """Identifies the server, so remote files copied in one tab are not pasted via another."""
        site = self.conn.current_site_info or {}
        return f"{site.get('username', '')}@{site.get('host', '')}:{site.get('port', 22) or 22}"

    def make_clipboard_payload(self, entries: List[Dict[str, Any]]) -> QMimeData:
        md = QMimeData()
        md.setData(MIME_REMOTE, encode_entries(entries))
        md.setData(MIME_REMOTE_ORIGIN, self.origin_id().encode("utf-8"))
        md.setText("\n".join(e["path"] for e in entries))  # pasting into a text editor gives the paths
        return md

    def can_paste(self, md: Optional[QMimeData]) -> bool:
        if md is None or not self.conn.is_connected:
            return False
        return md.hasFormat(MIME_REMOTE) or bool(urls_to_paths(md))

    def paste_clipboard(self):
        if not self.conn.is_connected:
            self.status_message_requested.emit("Connect to a server before pasting.")
            return
        md = QApplication.clipboard().mimeData()
        if md is None:
            return
        dest = self.current_path
        if md.hasFormat(MIME_REMOTE):
            entries = decode_entries(md.data(MIME_REMOTE))
            if not entries:
                return
            origin = bytes(md.data(MIME_REMOTE_ORIGIN)).decode("utf-8", "replace")
            peer = self.peer_pane
            if origin and origin != self.origin_id() and peer is not None and peer.conn.is_connected \
                    and origin == peer.origin_id():
                self.peer_copy_requested.emit(entries, dest)  # copied on the other side of this tab
                return
            if origin and origin != self.origin_id():
                self.status_message_requested.emit(
                    "Those files were copied on another server. Download them first, then paste here.")
                return
            self._paste_remote_copy(entries, dest)
            return
        paths = urls_to_paths(md)
        if paths:
            self.upload_drop_requested.emit(paths, dest)
        else:
            self.status_message_requested.emit("Nothing to paste: copy files or folders first (Ctrl+C).")

    def _paste_remote_copy(self, entries: List[Dict[str, Any]], dest: str):
        """Copy on the server itself (cp -a): nothing goes through this computer."""
        dest_norm = dest.rstrip("/") or "/"
        taken = {e["name"] for e in self.folder_entries()}
        jobs = []
        for e in entries:
            src = e["path"].rstrip("/") or "/"
            if e.get("is_dir") and not e.get("is_link") and (
                src == "/" or dest_norm == src or dest_norm.startswith(src + "/")
            ):
                QMessageBox.warning(self, "Paste", f"Cannot copy the folder '{e['name']}' into itself.")
                return
            name = unique_copy_name(e["name"], taken)
            taken.add(name)
            jobs.append((src, posixpath.join(dest_norm, name), name))

        def work():
            errors = []
            for src, target, name in jobs:
                # Guard against pre-existing hidden/new target so cp never silently skips or copies into a dir
                q_src, q_dst = shlex.quote(src), shlex.quote(target)
                cmd = f"if [ -e {q_dst} ] || [ -L {q_dst} ]; then echo 'already exists' >&2; exit 1; fi; cp -a -- {q_src} {q_dst}"
                code, out, err = self.conn.exec_command(cmd, timeout=3600)
                if code != 0:
                    errors.append(f"{name}: {err.strip() or out.strip() or f'exit code {code}'}")
            if errors:
                raise RuntimeError("Some items could not be copied:\n\n" + "\n".join(errors[:10]))

        reveal = jobs[0][2] if len(jobs) == 1 else None
        self._run_remote_op(f"Copying {len(jobs)} item(s) on the server…", work, "Paste", reveal=reveal,
                            op=("copy", self.op_label([j[2] for j in jobs]),
                                "\n".join(f"{j[0]} → {j[1]}" for j in jobs[:10])))

    def _on_files_dropped(self, md: QMimeData, target: str):
        if not self.conn.is_connected:
            self.status_message_requested.emit("Connect to a server before uploading.")
            return
        if md.hasFormat(self.OWN_FORMAT):
            origin = (bytes(md.data(MIME_REMOTE_ORIGIN)).decode("utf-8", "replace")
                      if md.hasFormat(MIME_REMOTE_ORIGIN) else "")
            if origin and origin != self.origin_id():
                return
            entries = decode_entries(md.data(self.OWN_FORMAT))
            if entries and target:
                self._move_remote_entries(entries, target)
            return
        if md.hasFormat(self.PEER_FORMAT):
            entries = decode_entries(md.data(self.PEER_FORMAT))
            if entries:
                self.peer_copy_requested.emit(entries, target or self.current_path)
            return
        paths = urls_to_paths(md)
        if paths:
            self.upload_drop_requested.emit(paths, target or self.current_path)

    def _move_remote_entries(self, entries: List[Dict[str, Any]], dest: str):
        """Move files/folders to ``dest`` on the remote server itself (SFTP rename / mv)."""
        if not self.conn.is_connected or not entries or not dest:
            return
        dest_norm = posixpath.normpath(dest.rstrip("/") or "/")
        jobs = []
        for e in entries:
            raw_path = (e.get("path") or "").rstrip("/") or "/"
            src = posixpath.normpath(raw_path)
            name = e.get("name") or posixpath.basename(src)
            if not name or posixpath.dirname(src) == dest_norm:
                continue
            is_real_dir = bool(e.get("is_dir") and not e.get("is_link"))
            if is_real_dir and (src == "/" or dest_norm == src or dest_norm.startswith(src + "/")):
                QMessageBox.warning(self, "Move", f"Cannot move the folder '{name}' into itself.")
                return
            jobs.append((src, posixpath.join(dest_norm, name), name, is_real_dir))
        if not jobs:
            return
        kept = set(without_nested([j[0] for j in jobs]))
        jobs = [j for j in jobs if j[0] in kept]
        same = repeated_names([j[2] for j in jobs])
        if same:
            self.warn_same_names("Move", same)
            return

        self._busy_ops += 1
        self.set_busy(f"Preparing to move {len(jobs)} item(s)…")

        def _finish_busy():
            self._busy_ops = max(0, self._busy_ops - 1)
            if self._busy_ops == 0:
                self.set_busy("")

        def preflight():
            try:
                dest_real = posixpath.normpath(self.conn.normalize_path(dest_norm))
            except Exception:
                dest_real = dest_norm
            parent_cache: Dict[str, str] = {}
            valid_jobs = []
            conflicts = []
            plan_errors = []
            for src, dst, name, is_real_dir in jobs:
                src_parent = posixpath.dirname(src) or "/"
                if src_parent not in parent_cache:
                    try:
                        parent_cache[src_parent] = posixpath.normpath(self.conn.normalize_path(src_parent))
                    except Exception:
                        parent_cache[src_parent] = src_parent
                if parent_cache[src_parent] == dest_real:
                    continue  # same real directory (e.g. symlink to current folder)
                if is_real_dir:
                    try:
                        src_real = posixpath.normpath(self.conn.normalize_path(src))
                    except Exception:
                        src_real = src
                    if src_real == "/" or dest_real == src_real or dest_real.startswith(src_real + "/"):
                        plan_errors.append(f"{name}: cannot move a folder into itself")
                        continue
                valid_jobs.append((src, dst, name))
                if self.conn.lstat(dst) is not None:
                    conflicts.append((src, dst, name))
            return valid_jobs, conflicts, plan_errors

        def preflight_done(res):
            _finish_busy()
            if not self.conn.is_connected:
                return
            valid_jobs, conflicts, plan_errors = res
            if not valid_jobs:
                if plan_errors:
                    QMessageBox.warning(self, "Move", "\n".join(plan_errors[:10]))
                return
            overwrite = False
            run_jobs = list(valid_jobs)
            if conflicts:
                choice = self.confirm_move_conflicts([c[2] for c in conflicts], len(valid_jobs), dest_norm)
                if choice == "cancel":
                    return
                if choice == "skip":
                    conflict_srcs = {c[0] for c in conflicts}
                    run_jobs = [j for j in valid_jobs if j[0] not in conflict_srcs]
                    if not run_jobs:
                        return
                elif choice == "replace":
                    overwrite = True

            def work():
                errors = list(plan_errors)
                for src, dst, name in run_jobs:
                    try:
                        self.conn.move_entry(src, dst, overwrite=overwrite)
                    except Exception as ex:  # noqa: BLE001
                        errors.append(f"{name}: {ex}")
                if errors:
                    raise RuntimeError("Some items could not be moved:\n\n" + "\n".join(errors[:10]))

            dest_name = posixpath.basename(dest_norm.rstrip("/")) or dest_norm
            self._run_remote_op(
                f"Moving {len(run_jobs)} item(s) on the server…", work, "Move",
                op=("move", self.op_label([j[2] for j in run_jobs]),
                    "\n".join(f"{j[0]} → {j[1]}" for j in run_jobs[:10])),
                on_success=lambda: self.status_message_requested.emit(
                    f"Moved {len(run_jobs)} item(s) into {dest_name}"
                ),
            )

        def preflight_failed(msg):
            _finish_busy()
            QMessageBox.critical(self, "Move", msg)

        run_async(preflight, on_result=preflight_done, on_error=preflight_failed, owner=self)

    # ----------------------------------------------------------- context menu
    def build_context_menu(self, menu: QMenu, selected: List[Dict[str, Any]]):
        if not self.conn.is_connected:
            return
        if selected:
            self.add_menu_action(menu, self.SEND_TEXT, self.SEND_ICON,
                                 lambda: self.download_requested.emit(selected, ""))
            menu.addSeparator()
            if len(selected) == 1:
                e = selected[0]
                if not e["is_dir"]:
                    self.add_menu_action(menu, "Quick Look (Preview)", "search", lambda: self.open_quick_look(e), "Space")
                    self.add_menu_action(menu, "Edit", "edit", lambda: self.open_file_editor(e["path"]), "F4")
                    self.add_menu_action(menu, "Live Output (tail -f)", "terminal", lambda: self.open_live_log(e["path"]))
                    if _is_archive(e["name"]):
                        self.add_menu_action(menu, "Extract Archive Here (Remote)", "folder", lambda: self._extract_remote_archive(e))
                self.add_menu_action(menu, "Rename", "rename", lambda: self.rename_entry(e), "F2")
            self.add_structure_viewer_action(menu, selected)
            self.add_analysis_action(menu, selected)
            self.add_selected_size_action(menu, selected)

            compress_menu = menu.addMenu(icons.icon("archive", theme.current()["text_muted"]), "Compress (Remote)")
            self.add_menu_action(compress_menu, ".tar.gz", "archive", lambda: self._compress_selected_remote("tar.gz"))
            self.add_menu_action(compress_menu, ".zip", "archive", lambda: self._compress_selected_remote("zip"))
            self.add_menu_action(compress_menu, ".tar.bz2", "archive", lambda: self._compress_selected_remote("tar.bz2"))
            self.add_menu_action(compress_menu, ".tar.xz", "archive", lambda: self._compress_selected_remote("tar.xz"))

            self.add_clipboard_actions(menu, selected)
            self.add_menu_action(menu, "Copy remote path", "copy",
                                 lambda: QApplication.clipboard().setText("\n".join(x["path"] for x in selected)))
            menu.addSeparator()
            self.add_menu_action(menu, "Delete", "trash", lambda: self.delete_entries(selected), "Delete",
                                 danger=True)
            menu.addSeparator()
        else:
            self.add_clipboard_actions(menu, selected)
            menu.addSeparator()
        self.add_menu_action(menu, "New folder", "folder-plus", self.create_folder, "Ctrl+Shift+N")
        self.add_menu_action(menu, "New file", "file-plus", self.create_file, "Ctrl+Alt+N")
        self.add_menu_action(menu, "Open SSH terminal here", "terminal", self.open_ssh_terminal_here)
        self.add_menu_action(menu, "Jump to terminal folder", "compass", self.sync_with_terminal_path, "Ctrl+G")
        self.add_menu_action(menu, "Copy current path", "copy",
                             lambda: QApplication.clipboard().setText(self.current_path))
        if not selected:
            self.add_analysis_action(menu, selected)
        self.add_folder_size_actions(menu)
        self.add_menu_action(menu, "Refresh", "refresh", self.refresh, "F5")

    # ----------------------------------------------------------- actions
    def open_quick_look(self, entry: Dict[str, Any]):
        if entry.get("is_dir"):
            return
        path = entry["path"]
        ext = posixpath.splitext(path)[1].lower()
        if ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".ico"):
            dlg = ImagePreviewDialog(path, is_remote=True, sftp_conn=self.conn, parent=self.window())
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dlg.show()
        elif ext in (".csv", ".tsv", ".dat"):
            # Shows itself once parsed; opens the text editor instead if it is not a table.
            from nodehop.ui.async_utils import _alive
            dlg = DataTableDialog(path, is_remote=True, sftp_conn=self.conn, parent=self.window(),
                                  on_not_tabular=lambda p: self.open_text_quick_look(p) if _alive(self) else None)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        else:
            self.open_text_quick_look(path)

    def open_text_quick_look(self, file_path: str, mode: str = "auto"):
        """Read-only look at a text file: whole, or its head / tail (any size); Edit opens F4."""
        if self.conn.is_connected:
            open_head_tail(file_path, is_remote=True, sftp_conn=self.conn, parent=self.window(), mode=mode,
                           on_edit=self.open_file_editor)

    def open_analysis(self, path: str, is_dir: bool):
        if self.conn.is_connected:
            open_analysis(path, is_dir, sftp_conn=self.conn, parent=self.window())

    def open_in_structure_viewer(self, viewer: str, entries: List[Dict[str, Any]], live: bool = False,
                                 compare: bool = False):
        """Copies the files to this computer first (a copy for looking; the server's files stay as they are)."""
        def done(copies):
            if live:
                for e, (copy, _place) in zip(entries, copies):
                    structure_viewer.follow(self.conn, e["path"], copy)
            self.start_structure_viewer(viewer, [c for c, _ in copies], [s for _, s in copies], live=live, compare=compare,
                                        server=places.server_text(self.conn.current_site_info))

        self._copy_for(structure_viewer.NAME, entries, done,
                       structure_viewer.fetch_compared if compare else structure_viewer.fetch,
                       entries if compare else [e["path"] for e in entries],
                       trouble="Nothing to compare" if compare else "Could not open the file")

    def analyse_in_latix(self, command: List[str], entry: Dict[str, Any]):
        """Copies the file with its INCAR, KPOINTS … first."""
        def done(got):
            self.start_latix(command, *got, server=places.server_text(self.conn.current_site_info))

        self._copy_for(latix.NAME, [entry], done, latix.fetch, entry["path"])

    def _copy_for(self, program: str, entries: List[Dict[str, Any]], then, fetch, wanted, trouble: str = "Could not open the file"):
        """Runs ``fetch(conn, wanted, progress, cancelled)`` with a box that shows its progress, and ``then`` with what
        it gives. A big copy is asked about first."""
        size = sum(int(e.get("size") or 0) for e in entries if not e["is_dir"])
        if size > structure_viewer.ASK_ABOVE:
            what = entries[0]["name"] if len(entries) == 1 else f"{len(entries)} files"
            if QMessageBox.question(
                    self, f"Open in {program}",
                    f"{what}: {format_size(size)} will be copied to this computer before it opens. Continue?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes) != QMessageBox.StandardButton.Yes:
                return
        state = {"done": 0, "total": size, "stop": False}
        box = QProgressDialog(f"Copying for {program}…", "Cancel", 0, 1000, self)
        box.setWindowTitle(program)
        box.setMinimumDuration(1200)  # small files are there before it would appear
        box.setAutoClose(False)
        box.setAutoReset(False)
        timer = QTimer(box)

        def tick():
            box.setValue(min(999, int(1000 * state["done"] / max(1, state["total"]))))
            box.setLabelText(f"Copying for {program}…\n"
                             f"{format_size(state['done'])} of {format_size(state['total'])}")

        def finish():
            timer.stop()
            box.canceled.disconnect()
            box.close()
            box.deleteLater()
            self.set_busy("")

        def progress(done, total):
            state.update(done=done, total=total)

        def done(got):
            finish()
            if not state["stop"]:
                then(got)

        def failed(msg):
            finish()
            if not state["stop"]:
                QMessageBox.warning(self, program, f"{trouble}:\n{msg}")

        box.canceled.connect(lambda: state.update(stop=True))
        timer.timeout.connect(tick)
        timer.start(200)
        self.set_busy(f"Copying for {program}…")
        run_async(fetch, self.conn, wanted, progress, lambda: state["stop"],
                  on_result=done, on_error=failed, owner=self, dedicated=True)

    def open_live_log(self, remote_path: str):
        dlg = LiveLogDialog(remote_path, self.conn, parent=self.window())
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.show()

    def _compress_selected_remote(self, fmt: str = "tar.gz"):
        selected = self.get_selected_entries()
        if not selected or not self.conn.is_connected:
            return
        default_name = selected[0]["name"] if len(selected) == 1 else "archive"
        if not (len(selected) == 1 and selected[0].get("is_dir")):
            # 'data.tar.gz' -> 'data', 'run.log' -> 'run' (a folder name is kept as it is)
            lower = default_name.lower()
            for arc_ext in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar", ".zip"):
                if lower.endswith(arc_ext):
                    default_name = default_name[:-len(arc_ext)]
                    break
            else:
                default_name = os.path.splitext(default_name)[0] or default_name

        if fmt == "tar.gz":
            ext = ".tar.gz"
            tar_flag = "-czf"
        elif fmt == "tar.bz2":
            ext = ".tar.bz2"
            tar_flag = "-cjf"
        elif fmt == "tar.xz":
            ext = ".tar.xz"
            tar_flag = "-cJf"
        elif fmt == "zip":
            ext = ".zip"
            tar_flag = None
        else:
            ext = ".tar.gz"
            tar_flag = "-czf"

        archive_name, ok = QInputDialog.getText(
            self, f"Compress to {ext}", "Archive file name:", text=f"{default_name}{ext}"
        )
        archive_name = archive_name.strip()
        if not ok or not archive_name:
            return
        if "/" in archive_name or archive_name in (".", ".."):
            QMessageBox.warning(self, "Invalid name", "Archive name cannot contain '/' or be '.' / '..'.")
            return
        if not archive_name.endswith(ext):
            archive_name += ext

        # (search results are in subfolders of the open folder)
        item_names = " ".join(shlex.quote(e["name"] if self._results is None
                                          else posixpath.relpath(e["path"], self.current_path)) for e in selected)
        # Prefix with './' so GNU tar never interprets colons (e.g. timestamps) as host:file
        # and neither tar nor zip treats a leading '-' as an option.
        safe_archive = "./" + archive_name

        if tar_flag:
            cmd = f"cd -- {shlex.quote(self.current_path)} && tar {tar_flag} {shlex.quote(safe_archive)} -- {item_names}"
        else:
            # Info-ZIP requires '--' *after* the archive name (before it exits with code 16).
            cmd = f"cd -- {shlex.quote(self.current_path)} && zip -qr {shlex.quote(safe_archive)} -- {item_names}"

        def work():
            # big result folders on a cluster take a while: 5 minutes used to abort them
            code, out, err = self.conn.exec_command(cmd, timeout=6 * 3600)
            if code != 0:
                raise RuntimeError(err.strip() or out.strip() or f"Command exited with code {code}")
            return out.strip()

        names = [e["name"] for e in selected]
        self._run_remote_op("Compressing archive...", work, "Compression error", reveal=archive_name,
                            op=("compress", archive_name,
                                f"{posixpath.join(self.current_path, archive_name)}\n← {self.op_label(names)}"))

    def _extract_remote_archive(self, entry: Dict[str, Any]):
        if not self.conn.is_connected:
            return
        archive_path = entry["path"]
        name = entry["name"]
        confirm = QMessageBox.question(
            self, "Extract Archive",
            f"Extract archive '{name}' into current folder?\n\n{self.current_path}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        lower = name.lower()
        # Use './name' inside current_path so GNU tar does not treat ':' in filenames as remote host:file
        local_archive = "./" + name if posixpath.dirname(archive_path.rstrip("/")) == self.current_path.rstrip("/") else archive_path
        if lower.endswith(".zip"):
            cmd = f"cd -- {shlex.quote(self.current_path)} && unzip -oq -- {shlex.quote(local_archive)}"
        else:
            cmd = f"cd -- {shlex.quote(self.current_path)} && tar -xf {shlex.quote(local_archive)}"

        def work():
            code, out, err = self.conn.exec_command(cmd, timeout=6 * 3600)
            if code != 0:
                raise RuntimeError(err.strip() or out.strip() or f"Command exited with code {code}")
            return out.strip()

        self._run_remote_op("Extracting archive...", work, "Extraction error",
                            op=("extract", name, f"{archive_path}\n→ {self.current_path}"))

    def open_ssh_terminal_here(self, path: Optional[str] = None):
        """Open a desktop terminal with an SSH session in ``path`` (default: this pane's folder)."""
        if not self.conn.is_connected or not self.conn.current_site_info:
            self.status_message_requested.emit("Connect to a server first.")
            return
        if sys.platform == "win32":
            self._open_ssh_terminal_windows(path)
            return
        if sys.platform == "darwin":
            self._open_ssh_terminal_macos(path)
            return

        import tempfile
        import stat
        import shlex

        site = self.conn.current_site_info
        host = site.get("host", "")
        port = int(site.get("port", 22) or 22)
        username = site.get("username", "")
        password = site.get("password", "")
        auth_type = site.get("auth_type", "password")
        key_path = site.get("key_path", "") if auth_type == "key" else ""

        use_jump = site.get("use_jump", False)
        jump_host = site.get("jump_host", "")
        jump_port = int(site.get("jump_port", 22) or 22)
        jump_user = site.get("jump_user", "")
        jump_pass = site.get("jump_password", "")
        jump_auth_type = site.get("jump_auth_type", "password")
        jump_key_path = site.get("jump_key_path", "") if jump_auth_type == "key" else ""

        terminal_specs = [
            ("gnome-terminal", ["--"]),
            ("kgx", ["-e"]),
            ("konsole", ["-e"]),
            ("xfce4-terminal", ["-e"]),
            ("x-terminal-emulator", ["-e"]),
            ("xterm", ["-e"]),
        ]
        available_terms = [(bin_name, flags) for bin_name, flags in terminal_specs if shutil.which(bin_name) is not None]
        if not available_terms:
            QMessageBox.information(self, "Terminal", "No supported terminal emulator was found on this system.")
            return

        has_sshpass = bool(shutil.which("sshpass")) and hasattr(os, "mkfifo")
        target = f"{username}@{host}" if username else host

        script_lines = [
            "#!/bin/bash",
            "# NodeHop SSH Terminal Launcher",
        ]
        # "sshpass -p" would show the password in `ps`, and a file or the script would keep it
        pipes = PasswordPipes()
        temp_files = []

        proxy_clause = ""
        if use_jump and jump_host:
            jump_target = f"{jump_user}@{jump_host}" if jump_user else jump_host
            if jump_pass and has_sshpass and jump_auth_type == "password":
                pass_file = pipes.add("jump", jump_pass)
                proxy_cmd = (f"sshpass -f {shlex.quote(pass_file)} ssh -W %h:%p -p {jump_port} "
                             f"-o StrictHostKeyChecking=accept-new -- {shlex.quote(jump_target)}")
            else:
                key_arg = f"-i {shlex.quote(jump_key_path)}" if jump_key_path else ""
                proxy_cmd = f"ssh -W %h:%p -p {jump_port} {key_arg} -o StrictHostKeyChecking=accept-new -- {shlex.quote(jump_target)}"
            user_proxy = (site.get("proxy_command") or "").strip()
            if user_proxy:
                # The site's own proxy command opens the jump host connection. "%%" keeps its
                # %h/%p for the inner ssh instead of letting the outer one expand them.
                inner = f"-o ProxyCommand={shlex.quote(user_proxy.replace('%', '%%'))}"
                proxy_cmd = proxy_cmd.replace("ssh -W ", f"ssh {inner} -W ", 1)
            proxy_clause = f"-o ProxyCommand={shlex.quote(proxy_cmd)}"
        elif (site.get("proxy_command") or "").strip():
            proxy_clause = f"-o ProxyCommand={shlex.quote(site['proxy_command'].strip())}"

        ssh_parts = ["ssh", "-t", "-o", "StrictHostKeyChecking=accept-new"]
        if port != 22:
            ssh_parts.extend(["-p", str(port)])
        if key_path and os.path.exists(key_path):
            ssh_parts.extend(["-i", shlex.quote(key_path)])
        if proxy_clause:
            ssh_parts.append(proxy_clause)

        ssh_parts.append("--")
        ssh_parts.append(shlex.quote(target))
        start_dir = path or self.current_path
        # the user's own login shell on the server (zsh / tcsh users too); sshd always sets
        # $SHELL, and plain "$SHELL" (no ${:-}) also parses in csh-family shells
        cd_cmd = f"cd -- {shlex.quote(start_dir)}" if start_dir.startswith("-") else f"cd {shlex.quote(start_dir)}"
        ssh_parts.append(shlex.quote(f"{cd_cmd} && exec $SHELL -l"))

        ssh_full_line = " ".join(ssh_parts)

        if password and has_sshpass and auth_type == "password":
            script_lines.append(f"sshpass -f {shlex.quote(pipes.add('target', password))} {ssh_full_line}")
        else:
            script_lines.append(ssh_full_line)

        script_lines.append("if [ $? -ne 0 ]; then")
        script_lines.append("    echo ''")
        script_lines.append("    echo 'SSH session closed or failed to connect.'")
        script_lines.append("    read -p 'Press Enter to exit...' _")
        script_lines.append("fi")

        # Use a shell function for cleanup so quoted paths never break an outer single-quoted trap
        cleanup_args = " ".join(['"$0"'] + ([shlex.quote(pipes.folder)] if pipes.folder else []))
        script_lines[2:2] = [
            f"_nodehop_cleanup() {{ rm -rf {cleanup_args}; }}",
            "trap _nodehop_cleanup EXIT HUP INT TERM",
        ]
        script_content = "\n".join(script_lines) + "\n"

        fd, script_path = tempfile.mkstemp(prefix="nodehop_ssh_", suffix=".sh")
        with os.fdopen(fd, "w") as f:
            f.write(script_content)
        os.chmod(script_path, stat.S_IRWXU)
        temp_files.append(script_path)

        for bin_name, flags in available_terms:
            try:
                subprocess.Popen([bin_name, *flags, script_path], start_new_session=True)
                self.status_message_requested.emit(f"Launched SSH terminal to {start_dir}")
                return
            except OSError:
                continue

        pipes.close()
        for tmp_path in temp_files:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        QMessageBox.information(self, "Terminal", "No supported terminal emulator was found on this system.")

    def _open_ssh_terminal_windows(self, path: Optional[str] = None):
        """Windows desktop SSH terminal launcher using OpenSSH (ssh.exe) + Windows Terminal / PowerShell."""
        import tempfile

        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            QMessageBox.information(
                self, "Terminal",
                "OpenSSH client (ssh.exe) was not found on PATH.\n\n"
                "Enable the Windows 'OpenSSH Client' optional feature or use the built-in SSH Terminal tab.",
            )
            return

        ps_bin = shutil.which("pwsh") or shutil.which("powershell")
        wt_bin = shutil.which("wt")
        if not ps_bin:
            QMessageBox.information(self, "Terminal", "No supported terminal emulator was found on this system.")
            return

        site = self.conn.current_site_info
        host = site.get("host", "")
        port = int(site.get("port", 22) or 22)
        username = site.get("username", "")
        auth_type = site.get("auth_type", "password")
        key_path = site.get("key_path", "") if auth_type == "key" else ""

        use_jump = site.get("use_jump", False)
        jump_host = site.get("jump_host", "")
        jump_port = int(site.get("jump_port", 22) or 22)
        jump_user = site.get("jump_user", "")
        jump_auth_type = site.get("jump_auth_type", "password")
        jump_key_path = site.get("jump_key_path", "") if jump_auth_type == "key" else ""

        target = f"{username}@{host}" if username else host
        start_dir = path or self.current_path

        ssh_args = ["-t", "-o", "StrictHostKeyChecking=accept-new"]
        if port != 22:
            ssh_args.extend(["-p", str(port)])
        if key_path and os.path.exists(key_path):
            ssh_args.extend(["-i", key_path])
        if use_jump and jump_host:
            jump_target = f"{jump_user}@{jump_host}" if jump_user else jump_host
            if jump_key_path and os.path.exists(jump_key_path):
                quoted_key = f'"{jump_key_path}"'
                proxy_cmd = (f"ssh -W %h:%p -p {jump_port} -i {quoted_key} "
                             f"-o StrictHostKeyChecking=accept-new -- {jump_target}")
                ssh_args.extend(["-o", f"ProxyCommand={proxy_cmd}"])
            else:
                jump_spec = f"{jump_target}:{jump_port}" if jump_port != 22 else jump_target
                ssh_args.extend(["-J", jump_spec])
        elif (site.get("proxy_command") or "").strip():
            ssh_args.extend(["-o", f"ProxyCommand={site['proxy_command'].strip()}"])

        ssh_args.append("--")
        ssh_args.append(target)
        cd_cmd = f"cd -- {shlex.quote(start_dir)}" if start_dir.startswith("-") else f"cd {shlex.quote(start_dir)}"
        ssh_args.append(f"{cd_cmd} && exec $SHELL -l")

        def _ps_quote(s: str) -> str:
            return "'" + s.replace("'", "''") + "'"

        ps_args_literal = ", ".join(_ps_quote(a) for a in ssh_args)
        script_content = (
            "# NodeHop SSH Terminal Launcher\n"
            "try {\n"
            f"    $sshArgs = @({ps_args_literal})\n"
            f"    & {_ps_quote(ssh_bin)} @sshArgs\n"
            "    if ($LASTEXITCODE -ne 0) {\n"
            "        Write-Host ''\n"
            "        Write-Host 'SSH session closed or failed to connect.'\n"
            "        Read-Host 'Press Enter to exit'\n"
            "    }\n"
            "} finally {\n"
            "    Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue\n"
            "}\n"
        )

        fd, script_path = tempfile.mkstemp(prefix="nodehop_ssh_", suffix=".ps1")
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            f.write(script_content)

        ps_cmd = [ps_bin, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path]
        launch_attempts = []
        if wt_bin:
            launch_attempts.append(([wt_bin, "--", *ps_cmd], 0))
        launch_attempts.append((ps_cmd, getattr(subprocess, "CREATE_NEW_CONSOLE", 0)))

        for cmd, flags in launch_attempts:
            try:
                subprocess.Popen(cmd, creationflags=flags)
                self.status_message_requested.emit(f"Launched SSH terminal to {start_dir}")
                return
            except OSError:
                continue

        try:
            os.remove(script_path)
        except OSError:
            pass
        QMessageBox.information(self, "Terminal", "No supported terminal emulator was found on this system.")

    def _open_ssh_terminal_macos(self, path: Optional[str] = None):
        """macOS desktop SSH terminal launcher using Terminal.app (.command script)."""
        import stat
        import tempfile

        site = self.conn.current_site_info
        host = site.get("host", "")
        port = int(site.get("port", 22) or 22)
        username = site.get("username", "")
        password = site.get("password", "")
        auth_type = site.get("auth_type", "password")
        key_path = site.get("key_path", "") if auth_type == "key" else ""

        use_jump = site.get("use_jump", False)
        jump_host = site.get("jump_host", "")
        jump_port = int(site.get("jump_port", 22) or 22)
        jump_user = site.get("jump_user", "")
        jump_pass = site.get("jump_password", "")
        jump_auth_type = site.get("jump_auth_type", "password")
        jump_key_path = site.get("jump_key_path", "") if jump_auth_type == "key" else ""

        has_sshpass = bool(shutil.which("sshpass")) and hasattr(os, "mkfifo")
        target = f"{username}@{host}" if username else host
        start_dir = path or self.current_path

        script_lines = [
            "#!/usr/bin/env bash",
            "# NodeHop SSH Terminal Launcher (macOS)",
        ]
        # "sshpass -p" would show the password in `ps`, and a file or the script would keep it
        pipes = PasswordPipes()
        temp_files = []

        proxy_clause = ""
        if use_jump and jump_host:
            jump_target = f"{jump_user}@{jump_host}" if jump_user else jump_host
            if jump_pass and has_sshpass and jump_auth_type == "password":
                pass_file = pipes.add("jump", jump_pass)
                proxy_cmd = (f"sshpass -f {shlex.quote(pass_file)} ssh -W %h:%p -p {jump_port} "
                             f"-o StrictHostKeyChecking=accept-new -- {shlex.quote(jump_target)}")
            else:
                key_arg = f"-i {shlex.quote(jump_key_path)}" if jump_key_path else ""
                proxy_cmd = f"ssh -W %h:%p -p {jump_port} {key_arg} -o StrictHostKeyChecking=accept-new -- {shlex.quote(jump_target)}"
            user_proxy = (site.get("proxy_command") or "").strip()
            if user_proxy:
                # The site's own proxy command opens the jump host connection. "%%" keeps its
                # %h/%p for the inner ssh instead of letting the outer one expand them.
                inner = f"-o ProxyCommand={shlex.quote(user_proxy.replace('%', '%%'))}"
                proxy_cmd = proxy_cmd.replace("ssh -W ", f"ssh {inner} -W ", 1)
            proxy_clause = f"-o ProxyCommand={shlex.quote(proxy_cmd)}"
        elif (site.get("proxy_command") or "").strip():
            proxy_clause = f"-o ProxyCommand={shlex.quote(site['proxy_command'].strip())}"

        ssh_parts = ["ssh", "-t", "-o", "StrictHostKeyChecking=accept-new"]
        if port != 22:
            ssh_parts.extend(["-p", str(port)])
        if key_path and os.path.exists(key_path):
            ssh_parts.extend(["-i", shlex.quote(key_path)])
        if proxy_clause:
            ssh_parts.append(proxy_clause)

        ssh_parts.append("--")
        ssh_parts.append(shlex.quote(target))
        cd_cmd = f"cd -- {shlex.quote(start_dir)}" if start_dir.startswith("-") else f"cd {shlex.quote(start_dir)}"
        ssh_parts.append(shlex.quote(f"{cd_cmd} && exec $SHELL -l"))

        ssh_full_line = " ".join(ssh_parts)
        if password and has_sshpass and auth_type == "password":
            script_lines.append(f"sshpass -f {shlex.quote(pipes.add('target', password))} {ssh_full_line}")
        else:
            script_lines.append(ssh_full_line)

        script_lines.extend([
            "if [ $? -ne 0 ]; then",
            "    echo ''",
            "    echo 'SSH session closed or failed to connect.'",
            "    read -p 'Press Enter to exit...' _",
            "fi",
        ])

        cleanup_args = " ".join(['"$0"'] + ([shlex.quote(pipes.folder)] if pipes.folder else []))
        script_lines[2:2] = [
            f"_nodehop_cleanup() {{ rm -rf {cleanup_args}; }}",
            "trap _nodehop_cleanup EXIT HUP INT TERM",
        ]
        script_content = "\n".join(script_lines) + "\n"

        fd, script_path = tempfile.mkstemp(prefix="nodehop_ssh_", suffix=".command")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(script_content)
        os.chmod(script_path, stat.S_IRWXU)
        temp_files.append(script_path)

        try:
            subprocess.Popen(["open", "-a", "Terminal", script_path], start_new_session=True)
            self.status_message_requested.emit(f"Launched SSH terminal to {start_dir}")
            return
        except OSError:
            pass

        pipes.close()
        for tmp_path in temp_files:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        QMessageBox.information(self, "Terminal", "Could not open Terminal.app on this Mac.")

    def _on_editor_saved(self, _path: str, _is_remote: bool):
        self.refresh()

    def open_file_editor(self, remote_path: str):
        editor = FileEditorDialog(remote_path, is_remote=True, sftp_conn=self.conn, parent=self.window())
        # Bound method: Qt auto-disconnects if this pane/tab is closed before the editor saves
        editor.file_saved.connect(self._on_editor_saved)
        self._track_editor(editor)
        editor.show()

    def _run_remote_op(self, busy_text: str, fn, error_title: str, reveal: Optional[str] = None,
                       op: Optional[Tuple[str, str, str]] = None, on_success=None):
        """``op`` = (kind, label, detail): also list it in the Transfers tab until it ends."""
        self._busy_ops += 1
        self.set_busy(busy_text)
        folder = self.current_path
        req_at_start = self._request_id
        op_id = self.op_begin(*op) if op else None

        def _finish_busy():
            self._busy_ops = max(0, self._busy_ops - 1)
            if self._busy_ops == 0:
                self.set_busy("")

        def done(_):
            self.op_end(op_id)
            _finish_busy()
            if on_success is not None:
                on_success()
            if self.current_path == folder and self._request_id == req_at_start:
                if reveal:
                    self._reveal_name = reveal  # show the new file once the list is refreshed
                self.refresh()

        def failed(msg):
            self.op_end(op_id, msg or "failed")
            _finish_busy()
            QMessageBox.critical(self, error_title, msg)
            if self.current_path == folder and self._request_id == req_at_start:
                self.refresh()

        run_async(fn, on_result=done, on_error=failed, owner=self, dedicated=True)

    def create_folder(self):
        if not self.conn.is_connected:
            return
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name:
            QMessageBox.warning(self, "Invalid name", "Folder names cannot contain '/'.")
            return
        new_path = posixpath.join(self.current_path, name)
        self._run_remote_op("Creating folder…", lambda: self.conn.mkdir(new_path), "Could not create folder",
                            reveal=name)

    def create_file(self):
        if not self.conn.is_connected:
            return
        name, ok = QInputDialog.getText(self, "New file", "File name:")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name:
            QMessageBox.warning(self, "Invalid name", "File names cannot contain '/'.")
            return
        new_path = posixpath.join(self.current_path, name)
        self._run_remote_op("Creating file…", lambda: self.conn.create_file(new_path), "Could not create file",
                            reveal=name)

    def rename_entry(self, entry: Dict[str, Any]):
        old_path = entry["path"]
        old_name = entry["name"]
        new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=old_name)
        new_name = new_name.strip()
        if not ok or not new_name or new_name == old_name:
            return
        if "/" in new_name:
            QMessageBox.warning(self, "Invalid name", "Names cannot contain '/'.")
            return
        new_path = posixpath.join(posixpath.dirname(old_path), new_name)
        self._run_remote_op("Renaming…", lambda: self.conn.rename(old_path, new_path), "Could not rename",
                            reveal=new_name)

    def delete_entries(self, entries: List[Dict[str, Any]]):
        if not self.conn.is_connected:
            return
        names = ", ".join(e["name"] for e in entries[:3]) + ("…" if len(entries) > 3 else "")
        reply = QMessageBox.question(
            self, "Delete from server",
            f"Permanently delete {len(entries)} item(s) from the remote server?\n\n{names}\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        kept = set(without_nested([e["path"] for e in entries]))
        items = [e for e in entries if e["path"] in kept]

        def work():
            errors = []
            for e in items:
                try:
                    if e["is_dir"] and not e.get("is_link"):
                        self.conn.remove_tree(e["path"])
                    else:
                        self.conn.remove_file(e["path"])  # symlinks are unlinked, never followed
                except Exception as ex:  # noqa: BLE001
                    errors.append(f"{e['name']}: {ex}")
            if errors:
                raise RuntimeError("Some items could not be deleted:\n\n" + "\n".join(errors[:10]))

        self._run_remote_op(f"Deleting {len(items)} item(s)…", work, "Delete",
                            op=("delete", self.op_label([e["name"] for e in items]),
                                "\n".join(e["path"] for e in items[:10])))



class HostPane(RemotePane):
    """
    The left side of a tab when it shows another computer (over SSH/SFTP) instead of this
    one, e.g. a PC at home. Files go between it and the server on the right through this
    computer's memory (never its disk); everything else works like the Remote pane.
    """
    back_to_local_requested = pyqtSignal()

    PANE_TITLE, PANE_ICON = "Other computer", "laptop"
    ACCEPT_FORMATS = [MIME_REMOTE]
    OWN_FORMAT = MIME_HOST
    PEER_FORMAT = MIME_REMOTE
    SEND_TEXT, SEND_ICON = "Send to server", "upload"
    SEND_TIP = "Copy selected to the server folder on the right"
    EMPTY_TEXT = "Not connected to the other computer\n\nPick one with the plug button above, or use the laptop button " \
                 "to go back to this computer."

    def __init__(self, sftp_connection, parent=None):
        super().__init__(sftp_connection, parent)
        self.btn_back_local = make_icon_button("laptop", "Back to this computer", self.back_to_local_requested.emit)
        self.actions_layout.addWidget(self.btn_back_local)
        self._on_theme_changed(theme.current())

    def set_site_name(self, name: str):
        self.title_label.setText(name or self.PANE_TITLE)

    def can_paste(self, md: Optional[QMimeData]) -> bool:
        # files from this computer cannot be uploaded to the left side (one transfer queue per tab)
        return md is not None and self.conn.is_connected and md.hasFormat(MIME_REMOTE)

    def paste_clipboard(self):
        md = QApplication.clipboard().mimeData()
        if md is not None and not md.hasFormat(MIME_REMOTE) and urls_to_paths(md):
            self.status_message_requested.emit(
                "Files from this computer can't be pasted on the other computer. Switch the left side back "
                "to this computer to upload them.")
            return
        super().paste_clipboard()
