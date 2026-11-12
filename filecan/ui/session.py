"""
One connection tab: a complete, independent workspace.

Each tab has its own local browser ("This computer"), SSH/SFTP connection, remote
browser, transfer queue and bottom panel (transfers, activity log, SSH terminal,
SLURM jobs), so two clusters can be worked on side by side without mixing
folders, queues or logs. The main window only keeps the list of tabs.
"""
from typing import Any, Dict, Optional, Tuple

from PyQt6.QtCore import QByteArray, Qt, QTimer
from PyQt6.QtWidgets import QSplitter, QVBoxLayout, QWidget

from filecan.sftp_engine import SftpConnection
from filecan.transfer_manager import TransferWorker
from filecan.ui.local_pane import LocalPane
from filecan.ui.remote_pane import RemotePane
from filecan.ui.transfer_widget import TransferWidget


class Session:
    def __init__(self, settings: Dict[str, Any], timer_parent, local_start: Optional[str] = None):
        self.conn = SftpConnection()
        self.conn.keepalive_interval = int(settings.get("keepalive_interval", 30) or 30)
        self.worker = TransferWorker(self.conn, settings.get("max_concurrent_transfers", 4))

        show_hidden = bool(settings.get("show_hidden_files", False))
        auto_refresh = bool(settings.get("auto_refresh", True))
        self.local_pane = LocalPane(initial_path=local_start)
        self.local_pane.show_hidden = show_hidden
        if show_hidden:
            self.local_pane.refresh()
        self.local_pane.set_auto_refresh(auto_refresh)
        self.remote_pane = RemotePane(self.conn)
        self.remote_pane.show_hidden = show_hidden
        self.remote_pane.set_auto_refresh(auto_refresh)
        self.local_pane.remote_pane = self.remote_pane  # Ctrl+V of copied remote files downloads them
        self.transfer_widget = TransferWidget(self.worker, self.conn)
        if self.transfer_widget.terminal_widget is not None:
            # the terminal follows this tab's Remote pane, not whichever tab is on screen
            self.transfer_widget.terminal_widget.remote_pane = self.remote_pane

        # Workspace: [local | remote] above the bottom panel; this widget is the tab page
        self.h_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.h_splitter.setChildrenCollapsible(False)
        self.h_splitter.addWidget(self.local_pane)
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
        self.user_disconnected = True
        self.closed = False

        self.status: Tuple[str, str, str] = ("idle", "Not connected", "")
        self.quota_text = ""

        # Debounced refreshes after transfers finish (avoids one listing per file)
        self.refresh_remote_timer = self._debounce(timer_parent, self.remote_pane)
        self.refresh_local_timer = self._debounce(timer_parent, self.local_pane)

    def _debounce(self, parent, pane) -> QTimer:
        t = QTimer(parent)
        t.setSingleShot(True)
        t.setInterval(700)
        t.timeout.connect(lambda: None if self.closed else pane.refresh())
        return t

    @property
    def is_busy(self) -> bool:
        """Connected or connecting: a new connection should open in another tab."""
        return self.connecting or self.conn.is_connected or self.site is not None

    def tab_title(self) -> str:
        # While connecting, or after a failed attempt, the tab keeps the name of the site it tried
        site = self.site or (self.pending_site if (self.connecting or self.status[0] == "error") else None)
        if site:
            return site.get("name") or site.get("host") or "Connection"
        return "Not connected"

    def shutdown(self):
        """Stop everything owned by this tab (transfers, shell, connection, watchers)."""
        self.closed = True
        self.refresh_remote_timer.stop()
        self.refresh_local_timer.stop()
        self.remote_pane.set_auto_refresh(False)
        self.local_pane.set_auto_refresh(False)
        self.transfer_widget.set_connected_state(False)
        self.worker.stop()
        self.conn.close_async()  # never block the window on a slow or dead link
