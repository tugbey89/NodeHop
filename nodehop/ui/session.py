"""
One connection tab: a complete, independent workspace.

Each tab has its own local browser ("This computer", or another computer reached over
SSH shown in its place, e.g. a PC at home), SSH/SFTP connection, remote
browser, transfer queue and bottom panel (transfers, activity log, SSH terminal,
SLURM jobs, processes), so two clusters can be worked on side by side without mixing
folders, queues or logs. The main window only keeps the list of tabs.
"""
from typing import Any, Dict, Optional, Tuple

from PyQt6.QtCore import QByteArray, Qt, QTimer
from PyQt6.QtWidgets import QSplitter, QStackedWidget, QVBoxLayout, QWidget

from nodehop import structure_viewer
from nodehop.sftp_engine import SftpConnection
from nodehop.transfer_manager import MAX_CONCURRENT_DEFAULT, TransferWorker
from nodehop.ui.local_pane import LocalPane
from nodehop.ui.remote_pane import HostPane, RemotePane
from nodehop.ui.transfer_widget import TransferWidget


class Session:
    def __init__(self, settings: Dict[str, Any], timer_parent, local_start: Optional[str] = None):
        self.conn = SftpConnection()
        self.conn.keepalive_interval = int(settings.get("keepalive_interval", 30) or 30)
        self.worker = TransferWorker(self.conn, settings.get("max_concurrent_transfers", MAX_CONCURRENT_DEFAULT))
        self.worker.direct_enabled = bool(settings.get("direct_server_copy", True))

        show_hidden = bool(settings.get("show_hidden_files", False))
        auto_refresh = bool(settings.get("auto_refresh", True))
        self.local_pane = LocalPane(initial_path=local_start, show_hidden=show_hidden)
        self.local_pane.set_auto_refresh(auto_refresh)
        self.remote_pane = RemotePane(self.conn)
        self.remote_pane.show_hidden = show_hidden
        self.remote_pane.set_auto_refresh(auto_refresh)
        self.local_pane.remote_pane = self.remote_pane  # Ctrl+V of copied remote files downloads them
        # Left side alternative: another computer over SSH, shown instead of this one
        self.host_conn = SftpConnection()
        self.host_conn.keepalive_interval = self.conn.keepalive_interval
        self.worker.peer = self.host_conn
        self.host_pane = HostPane(self.host_conn)
        self.host_pane.show_hidden = show_hidden
        self.host_pane.set_auto_refresh(auto_refresh)
        for pane in (self.local_pane, self.remote_pane, self.host_pane):
            pane.op_tracker = self.worker  # compress / extract / delete / copy show up in Transfers
        self.host_pane.peer_pane = self.remote_pane
        self.remote_pane.peer_pane = self.host_pane
        self.left_stack = QStackedWidget()
        self.left_stack.addWidget(self.local_pane)
        self.left_stack.addWidget(self.host_pane)
        self.transfer_widget = TransferWidget(self.worker, self.conn)
        if self.transfer_widget.terminal_widget is not None:
            # the terminal follows this tab's Remote pane, not whichever tab is on screen
            self.transfer_widget.terminal_widget.remote_pane = self.remote_pane
            # second shell on the left-side computer, switchable in the same tab
            self.transfer_widget.terminal_box.set_left_connection(self.host_conn, self.host_pane)
            self.transfer_widget.terminal_box.set_local_pane(self.local_pane)  # shell on this computer
        if self.transfer_widget.slurm_box is not None:
            self.transfer_widget.slurm_box.set_left_connection(self.host_conn)  # left computer's jobs
        if self.transfer_widget.process_box is not None:
            self.transfer_widget.process_box.set_left_connection(self.host_conn)  # left computer's processes

        # Workspace: [local | remote] above the bottom panel; this widget is the tab page
        self.h_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.h_splitter.setChildrenCollapsible(False)
        self.h_splitter.addWidget(self.left_stack)
        self.h_splitter.addWidget(self.remote_pane)
        self.h_splitter.setSizes([640, 640])
        self.v_splitter = QSplitter(Qt.Orientation.Vertical)
        self.v_splitter.setChildrenCollapsible(False)
        self.v_splitter.addWidget(self.h_splitter)
        self.v_splitter.addWidget(self.transfer_widget)
        self.v_splitter.setStretchFactor(0, 3)
        self.v_splitter.setStretchFactor(1, 1)
        self.v_splitter.setSizes([560, 230])
        for key, splitter in (("h_splitter", self.h_splitter), ("v_splitter", self.v_splitter)):
            state = settings.get(key)
            if state:
                try:
                    splitter.restoreState(QByteArray.fromBase64(state.encode("ascii")))
                except Exception:
                    pass
        self.workspace = QWidget()
        lay = QVBoxLayout(self.workspace)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.addWidget(self.v_splitter)

        # Connection state (one set per tab)
        self.site: Optional[Dict[str, Any]] = None  # site we are (or should stay) connected to
        self.pending_site: Optional[Dict[str, Any]] = None  # site of a fresh attempt in progress
        self.connecting = False
        self.gen = 0  # bumps on every attempt / cancel so stale results are ignored
        self.reconnect_attempts = 0
        self.reconnect_refusals = 0  # attempts the server turned down (login, host key)
        self.next_reconnect_at = 0.0  # time.monotonic() of the next automatic attempt
        self.user_disconnected = True
        self.closed = False

        # Left-side computer (HostPane): same idea, own attempt counter
        self.host_site: Optional[Dict[str, Any]] = None
        self.host_connecting = False
        self.host_gen = 0
        self.host_reconnect_attempts = 0
        self.host_reconnect_refusals = 0
        self.host_next_reconnect_at = 0.0

        self.status: Tuple[str, str, str] = ("idle", "Not connected", "")
        self.quota_text = ""

        # Debounced refreshes after transfers finish (avoids one listing per file)
        self.refresh_remote_timer = self._debounce(timer_parent, self.remote_pane)
        self.refresh_local_timer = self._debounce(timer_parent, self.local_pane)
        self.refresh_host_timer = self._debounce(timer_parent, self.host_pane)

    def _debounce(self, parent, pane) -> QTimer:
        t = QTimer(parent)
        t.setSingleShot(True)
        t.setInterval(700)
        # this computer's folder is re-read on a worker thread (remote panes list in the background anyway)
        refresh = getattr(pane, "refresh_in_background", pane.refresh)
        t.timeout.connect(lambda: None if self.closed else refresh())
        return t

    @property
    def is_busy(self) -> bool:
        """Connected or connecting: a new connection should open in another tab."""
        return self.connecting or self.conn.is_connected or self.site is not None

    @property
    def uses_host(self) -> bool:
        """The left side shows another computer instead of this one."""
        return self.left_stack.currentWidget() is self.host_pane

    @property
    def left_pane(self):
        return self.host_pane if self.uses_host else self.local_pane

    def tab_title(self) -> str:
        # While connecting, or after a failed attempt, the tab keeps the name of the site it tried
        site = self.site or (self.pending_site if (self.connecting or self.status[0] == "error") else None)
        title = (site.get("name") or site.get("host") or "Connection") if site else "Not connected"
        if self.uses_host and self.host_site:
            host = self.host_site.get("name") or self.host_site.get("host") or "Other computer"
            title = f"{host} ⇄ {title}" if site else host
        return title

    def shutdown(self):
        """Stop everything owned by this tab (transfers, shell, connection, watchers)."""
        self.closed = True
        self.refresh_remote_timer.stop()
        self.refresh_local_timer.stop()
        self.refresh_host_timer.stop()
        self.refresh_remote_timer.deleteLater()
        self.refresh_local_timer.deleteLater()
        self.refresh_host_timer.deleteLater()
        for pane in (self.local_pane, self.remote_pane, self.host_pane):
            pane.stop_search()
        self.host_pane.set_auto_refresh(False)
        self.remote_pane.set_auto_refresh(False)
        self.local_pane.set_auto_refresh(False)
        self.transfer_widget.set_connected_state(False)
        if self.transfer_widget.terminal_box is not None:
            self.transfer_widget.terminal_box.close_all()  # left-side and local shells
        if self.transfer_widget.slurm_box is not None:
            self.transfer_widget.slurm_box.set_left_available(False)
        if self.transfer_widget.process_box is not None:
            self.transfer_widget.process_box.set_left_available(False)
            for mon in self.transfer_widget.process_box.monitors():
                mon.set_connected_state(False)  # this computer's list too
        self.worker.stop()
        structure_viewer.stop_following(self.conn)
        structure_viewer.stop_following(self.host_conn)
        self.conn.close_async()  # never block the window on a slow or dead link
        self.host_gen += 1
        self.host_conn.close_async()
