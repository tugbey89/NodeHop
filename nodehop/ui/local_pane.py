import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QFile, QFileSystemWatcher, QMimeData, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from nodehop.ui import theme
from nodehop.ui.async_utils import run_async
from nodehop.ui.file_editor_dialog import FileEditorDialog
from nodehop.ui.quick_look_dialog import ImagePreviewDialog, DataTableDialog
from nodehop.ui.file_table import (
    MIME_GNOME_COPIED, MIME_LOCAL, MIME_REMOTE, MIME_REMOTE_ORIGIN, BrowserPane, decode_entries,
    make_icon_button, paths_to_urls, urls_to_paths
)
from nodehop.utils.formatters import get_open_file_manager_dirs


def _scan_local_dir(path: str, show_hidden: bool) -> List[Dict[str, Any]]:
    entries = []
    with os.scandir(path) as it:
        for de in it:
            name = de.name
            if not show_hidden and name.startswith("."):
                continue
            try:
                is_link = de.is_symlink()
                is_dir = de.is_dir(follow_symlinks=True)
                st = de.stat(follow_symlinks=True)
                size, mtime = (0 if is_dir else st.st_size), st.st_mtime
            except OSError:
                is_link, is_dir, size, mtime = True, False, 0, 0
            if is_dir:
                type_str = "Folder"
            else:
                ext = os.path.splitext(name)[1].lower()
                type_str = f"{ext[1:].upper()} file" if ext else "File"
            entries.append({
                "name": name, "path": de.path, "is_dir": is_dir, "is_link": is_link,
                "size": size, "mtime": mtime, "_col2": type_str,
            })
    return entries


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


def _copy_local_items(paths: List[str], dest_dir: str):
    """Copy files/folders into ``dest_dir``; returns (errors, created_names). Never overwrites."""
    errors = []
    created = []
    dest_real = os.path.realpath(dest_dir)
    try:
        taken = set(os.listdir(dest_dir))
    except OSError as e:
        return [f"{dest_dir}: {e}"], created
    for src in paths:
        name = os.path.basename(src.rstrip(os.sep + "/")) or src
        try:
            is_dir = os.path.isdir(src) and not os.path.islink(src)
            if is_dir:
                src_real = os.path.realpath(src)
                if src_real == os.sep or dest_real == src_real or dest_real.startswith(src_real + os.sep):
                    errors.append(f"{name}: cannot copy a folder into itself")
                    continue
            new_name = unique_copy_name(name, taken)
            taken.add(new_name)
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
    def navigate_to(self, path: str, quiet: bool = False):
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            if not quiet:
                QMessageBox.warning(self, "Folder not found", f"Directory not found:\n{path}")
            self.path_edit.setText(self.current_path)
            return
        try:
            entries = _scan_local_dir(path, self.show_hidden)
        except PermissionError:
            if not quiet:
                QMessageBox.warning(self, "Access denied", f"You do not have permission to open:\n{path}")
            self.path_edit.setText(self.current_path)
            return
        except OSError as e:
            if not quiet:
                QMessageBox.warning(self, "Error", f"Could not read directory:\n{e}")
            self.path_edit.setText(self.current_path)
            return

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
        if path == self.current_path:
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

    def go_up(self):
        parent = os.path.dirname(self.current_path)
        if parent and parent != self.current_path:
            self.navigate_to(parent)

    def go_home(self):
        self.navigate_to(str(Path.home()))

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

        run_async(_copy_local_items, paths, dest, on_result=done, on_error=failed, owner=self)

    def _on_files_dropped(self, md: QMimeData, target: str):
        entries = decode_entries(md.data(MIME_REMOTE))
        if entries:
            self.download_drop_requested.emit(entries, target or self.current_path)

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
                                  on_not_tabular=lambda p: self.open_file_editor(p) if _alive(self) else None)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        else:
            self.open_file_editor(path)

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
                self.status_message_requested.emit("No open file manager window (Nautilus, Nemo, Dolphin…) was found.")
                return
            if self.current_path in open_dirs:
                idx = (open_dirs.index(self.current_path) + 1) % len(open_dirs)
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
        open their folder with those items highlighted (FileManager1 D-Bus API; Nautilus, Nemo,
        Dolphin, Caja, Thunar...), falling back to just opening the folder."""
        if select:
            fallback = os.path.dirname(select[0].rstrip(os.sep + "/")) or self.current_path
        else:
            fallback = folder or self.current_path

        def xdg_open():
            subprocess.Popen(["xdg-open", fallback], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def work():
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
            xdg_open()

        run_async(work, on_error=lambda m: self.status_message_requested.emit(f"Could not open the file manager: {m}"),
                  owner=self)
        self.status_message_requested.emit(f"Opening in file manager: {fallback}")

    def _open_terminal_here(self):
        for term_cmd in (
            ["gnome-terminal", f"--working-directory={self.current_path}"],
            ["kgx", f"--working-directory={self.current_path}"],
            ["konsole", f"--workdir={self.current_path}"],
            ["xfce4-terminal", f"--working-directory={self.current_path}"],
            ["x-terminal-emulator"],
            ["xterm"],
        ):
            if shutil.which(term_cmd[0]) is None:
                continue
            try:
                subprocess.Popen(term_cmd, cwd=self.current_path, start_new_session=True)
                return
            except OSError:
                continue
        QMessageBox.information(self, "Terminal", "No supported terminal emulator was found.")

    def _open_file(self, path: str):
        try:
            subprocess.Popen(["xdg-open", path], start_new_session=True)
        except OSError as e:
            QMessageBox.warning(self, "Open error", f"Could not open file:\n{e}")

    def create_folder(self):
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name:
            QMessageBox.warning(self, "Invalid name", "Folder names cannot contain '/'.")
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
        if "/" in name:
            QMessageBox.warning(self, "Invalid name", "File names cannot contain '/'.")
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
        if "/" in new_name:
            QMessageBox.warning(self, "Invalid name", "Names cannot contain '/'.")
            return
        new_path = os.path.join(os.path.dirname(old_path), new_name)
        if os.path.lexists(new_path):
            QMessageBox.warning(self, "Rename", f"'{new_name}' already exists.")
            return
        try:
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
        paths = [e["path"] for e in entries]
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
                        shutil.rmtree(p)
                    else:
                        os.remove(p)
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
