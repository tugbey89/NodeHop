import posixpath
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QMimeData, pyqtSignal
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from filecan.ui import theme
from filecan.ui.async_utils import run_async
from filecan.ui.file_editor_dialog import FileEditorDialog
from filecan.ui.file_table import (
    MIME_LOCAL, MIME_REMOTE, BrowserPane, encode_entries, make_icon_button, urls_to_paths
)


class RemotePane(BrowserPane):
    """
    Remote server/cluster browser. All network operations run in the background so a
    slow or stalled connection never freezes the window.
    """
    download_requested = pyqtSignal(list, str)  # list of remote dicts, target local dir
    upload_drop_requested = pyqtSignal(list, str)  # local paths dropped here, target remote dir
    connection_problem = pyqtSignal(str)

    COLUMNS = ["Name", "Size", "Permissions", "Modified"]

    def __init__(self, sftp_connection, parent=None):
        super().__init__("Remote", "server", accept_formats=[MIME_LOCAL, "text/uri-list"], own_format=MIME_REMOTE,
                         parent=parent)
        self.conn = sftp_connection
        self.current_path = "/"
        self._request_id = 0
        self._sync_busy = False

        self.btn_terminal_sync = make_icon_button("compass", "Jump to your SSH terminal's folder (Ctrl+G)",
                                                  self.sync_with_terminal_path)
        self.btn_new_folder = make_icon_button("folder-plus", "New folder (Ctrl+Shift+N)", self.create_folder)
        self.btn_download = make_icon_button("download", "Download selected to the local folder",
                                             self._download_selected)
        self.btn_download.setProperty("iconColor", "accent")
        for b in (self.btn_download, self.btn_new_folder, self.btn_terminal_sync):
            self.actions_layout.addWidget(b)
        self._on_theme_changed(theme.current())
        self.set_connected_state(False)

    # ----------------------------------------------------------- state
    def set_connected_state(self, is_connected: bool, host_label: str = ""):
        for w in (self.path_edit, self.btn_up, self.btn_home, self.btn_refresh, self.btn_terminal_sync,
                  self.btn_new_folder, self.btn_download):
            w.setEnabled(is_connected)
        if is_connected:
            self.subtitle_label.setText(host_label)
        else:
            self._request_id += 1  # drop any in-flight listing
            self.subtitle_label.setText("not connected")
            self.path_edit.setText("")
            self.table.set_entries([], None, self.build_row)
            self.footer_label.setText("")
            self.set_busy("")
            self.show_empty("Not connected\n\nOpen Sites (Ctrl+S) or use the quick connect bar above.")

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
        self.set_busy("Loading…")
        self.path_edit.setEnabled(False)

        def work():
            with self.conn._lock:
                real = self.conn.sftp.normalize(path) if self.conn.sftp else path
            return real, self.conn.list_dir(real, show_hidden=self.show_hidden)

        def done(res):
            if req != self._request_id:
                return  # a newer navigation superseded this one
            real, items = res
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

    def go_home(self):
        if not self.conn.is_connected:
            return
        run_async(self.conn.get_home_dir, on_result=self.navigate_to, owner=self)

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
            self.status_message_requested.emit("Select files or folders to download.")
            return
        self.download_requested.emit(sel, "")

    # ----------------------------------------------------------- terminal sync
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
        md.setData(MIME_REMOTE, encode_entries(entries))
        return md

    def _on_files_dropped(self, md: QMimeData, target: str):
        if not self.conn.is_connected:
            self.status_message_requested.emit("Connect to a server before uploading.")
            return
        paths = urls_to_paths(md)
        if paths:
            self.upload_drop_requested.emit(paths, target or self.current_path)

    # ----------------------------------------------------------- context menu
    def build_context_menu(self, menu: QMenu, selected: List[Dict[str, Any]]):
        if not self.conn.is_connected:
            return
        if selected:
            self.add_menu_action(menu, "Download", "download", lambda: self.download_requested.emit(selected, ""))
            menu.addSeparator()
            if len(selected) == 1:
                e = selected[0]
                if not e["is_dir"]:
                    self.add_menu_action(menu, "Edit", "edit", lambda: self.open_file_editor(e["path"]), "F4")
                self.add_menu_action(menu, "Rename", "rename", lambda: self.rename_entry(e), "F2")
            self.add_menu_action(menu, "Copy remote path", "copy",
                                 lambda: QApplication.clipboard().setText("\n".join(x["path"] for x in selected)))
            menu.addSeparator()
            self.add_menu_action(menu, "Delete", "trash", lambda: self.delete_entries(selected), "Delete",
                                 danger=True)
            menu.addSeparator()
        self.add_menu_action(menu, "New folder", "folder-plus", self.create_folder, "Ctrl+Shift+N")
        self.add_menu_action(menu, "Jump to terminal folder", "compass", self.sync_with_terminal_path, "Ctrl+G")
        self.add_menu_action(menu, "Copy current path", "copy",
                             lambda: QApplication.clipboard().setText(self.current_path))
        self.add_menu_action(menu, "Refresh", "refresh", self.refresh, "F5")

    # ----------------------------------------------------------- actions
    def open_file_editor(self, remote_path: str):
        editor = FileEditorDialog(remote_path, is_remote=True, sftp_conn=self.conn, parent=self.window())
        editor.file_saved.connect(lambda p, r: self.refresh())
        self._track_editor(editor)
        editor.show()

    def _run_remote_op(self, busy_text: str, fn, error_title: str):
        self.set_busy(busy_text)

        def done(_):
            self.set_busy("")
            self.refresh()

        def failed(msg):
            self.set_busy("")
            QMessageBox.critical(self, error_title, msg)
            self.refresh()

        run_async(fn, on_result=done, on_error=failed, owner=self)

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
        self._run_remote_op("Creating folder…", lambda: self.conn.mkdir(new_path), "Could not create folder")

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
        self._run_remote_op("Renaming…", lambda: self.conn.rename(old_path, new_path), "Could not rename")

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
        items = list(entries)

        def work():
            errors = []
            for e in items:
                try:
                    if e["is_dir"] and not e.get("is_link"):
                        self.conn.remove_dir_recursive(e["path"])
                    else:
                        self.conn.remove_file(e["path"])  # symlinks are unlinked, never followed
                except Exception as ex:  # noqa: BLE001
                    errors.append(f"{e['name']}: {ex}")
            if errors:
                raise RuntimeError("Some items could not be deleted:\n\n" + "\n".join(errors[:10]))

        self._run_remote_op(f"Deleting {len(items)} item(s)…", work, "Delete")
