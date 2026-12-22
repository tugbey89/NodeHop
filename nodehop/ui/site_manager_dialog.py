import os
import re
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional

from PyQt6.QtWidgets import (
    QListWidget, QListWidgetItem, QDialogButtonBox, QPlainTextEdit,
    QDialog, QVBoxLayout, QHBoxLayout, QSplitter, QTreeWidget,
    QTreeWidgetItem, QWidget, QFormLayout, QLineEdit, QSpinBox,
    QComboBox, QCheckBox, QPushButton, QLabel, QGroupBox,
    QFileDialog, QMessageBox, QTabWidget, QTextEdit, QInputDialog,
    QAbstractItemView, QMenu, QGridLayout, QStyledItemDelegate, QStyle, QStyleOptionViewItem
)
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal, QPoint, QPointF, QSize
from PyQt6.QtGui import QColor, QDropEvent, QTextLayout, QTextOption

from nodehop.sftp_engine import SftpConnection
from nodehop.ui import icons, theme
from nodehop.ui.async_utils import call_later, run_async
from nodehop.ui.widgets import PortEdit

# Logon type combo order <-> stored auth_type values
AUTH_TYPES = ["password", "key", "agent", "ask_password", "interactive"]
AUTH_LABELS = [
    "Password",
    "SSH Key (Private Key)",
    "SSH Agent",
    "Ask for password",
    "Interactive (2FA / verification code)",
]
AUTH_TIP = (
    "Password: saved with the site.\n"
    "Ask for password: asked at the first login, kept in memory only (never saved).\n"
    "SSH Key: a private key file (a matching <key>-cert.pub certificate is used too).\n"
    "    Without a key file, the SSH agent and ~/.ssh/id_* keys are tried.\n"
    "SSH Agent: only the keys loaded in your SSH agent (e.g. with ssh-add).\n"
    "Interactive: every question of the server (password, one-time code …)\n"
    "    is asked in a window at each login. For clusters with two-factor auth.\n\n"
    "If a server accepts the key and then asks for a code, the code is asked too.")


def _auth_index(auth_type: str) -> int:
    return AUTH_TYPES.index(auth_type) if auth_type in AUTH_TYPES else 0


def _test_connection_job(site_data: Dict[str, Any]):
    conn = SftpConnection()
    success, msg = conn.connect(site_data)
    if success:
        try:
            home = conn.get_home_dir()
            items = conn.list_dir(home)
            msg += f"\n\nSFTP works. Home directory: {home} ({len(items)} items)"
        except Exception as e:
            msg += f"\n\nSSH connected but listing the SFTP directory failed: {e}"
        finally:
            conn.close()
    return success, msg


def _wrapped_layout(text: str, font, width: float) -> QTextLayout:
    """Lay out text over several lines: break at spaces, "/" or "-" when possible,
    anywhere otherwise (names like "UHeM_user/Twisted-Moire-…" have few spaces)."""
    layout = QTextLayout(text, font)
    opt = QTextOption()
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(opt)
    layout.beginLayout()
    y = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        line.setPosition(QPointF(0, y))
        y += line.height()
    layout.endLayout()
    return layout


class WrappingItemDelegate(QStyledItemDelegate):
    """Draws item text over several lines instead of eliding it with "…"."""
    V_PAD = 4

    def _text_width(self, option, index) -> int:
        view = self.parent()
        depth = 0
        parent = index.parent()
        while parent.isValid():
            depth += 1
            parent = parent.parent()
        width = view.viewport().width() - view.indentation() * (depth + 1)
        icon_w = option.decorationSize.width() + 8 if index.data(Qt.ItemDataRole.DecorationRole) is not None else 0
        return max(40, width - icon_w - 12)

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        h = _wrapped_layout(text, option.font, self._text_width(option, index)).boundingRect().height()
        return QSize(base.width(), max(base.height(), int(h + 0.999) + 2 * self.V_PAD))

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""  # let the style draw background, selection and icon only
        widget = opt.widget
        style = widget.style() if widget else None
        if style is None:
            return super().paint(painter, option, index)
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, widget).adjusted(2, 0, -2, 0)
        layout = _wrapped_layout(text, opt.font, rect.width())
        h = layout.boundingRect().height()
        pal = theme.current()
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setClipRect(rect)
        painter.setPen(QColor(pal["selection_text"] if selected else pal["text"]))
        layout.draw(painter, QPointF(rect.left(), rect.top() + max(0.0, (rect.height() - h) / 2)))
        painter.restore()


class SiteTreeWidget(QTreeWidget):
    """
    Hierarchical site tree supporting drag-and-drop:
    - Moving sites into groups (as children)
    - Moving sites out of groups to root level
    - Moving sites between different groups
    - Reordering sites and groups
    """
    item_dropped = pyqtSignal()
    # Emitted right after a drop has been applied, with the id of the moved item,
    # so the dialog can redraw the tree from the saved config.
    drag_finished = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._moved_id: Optional[str] = None
        self.setHeaderHidden(True)
        self.setIndentation(18)
        self.setAnimated(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._default_delegate = self.itemDelegate()
        self._wrap_delegate = WrappingItemDelegate(self)
        self._wrap = False

    def set_wrap_names(self, wrap: bool):
        """Show long site names on several lines (True) or elided with "…" (False)."""
        self._wrap = bool(wrap)
        self.setUniformRowHeights(False)
        self.setWordWrap(self._wrap)
        self.setTextElideMode(Qt.TextElideMode.ElideNone if self._wrap else Qt.TextElideMode.ElideRight)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if self._wrap else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setItemDelegate(self._wrap_delegate if self._wrap else self._default_delegate)
        self.scheduleDelayedItemsLayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._wrap:
            # Row heights depend on the width: re-measure after the splitter moves
            self.scheduleDelayedItemsLayout()

    def mousePressEvent(self, event):
        # Deselect any item when clicking on empty viewport space
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        if item is None:
            self.clearSelection()
            self.setCurrentItem(None)
        super().mousePressEvent(event)

    def dragEnterEvent(self, event):
        if event.source() == self:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.source() == self:
            event.acceptProposedAction()
            super().dragMoveEvent(event)
        else:
            event.ignore()

    def dropEvent(self, event):
        if event.source() != self:
            event.ignore()
            return
        selected = self.selectedItems()
        if not selected:
            event.ignore()
            return
        dragged_item = selected[0]
        pos = event.position().toPoint()
        target_item = self.itemAt(pos)
        indicator = self.dropIndicatorPosition()
        self._moved_id = str(dragged_item.data(0, Qt.ItemDataRole.UserRole) or "")
        self.execute_move(dragged_item, target_item, indicator)
        # The move is fully handled above. If the drop is reported as accepted, Qt's
        # QAbstractItemView.startDrag() afterwards "removes the source", i.e. the
        # selected (= just moved) item, and the site vanished from the group until the
        # list was rebuilt (seen on X11 even when reporting CopyAction). Reporting the
        # drop as ignored stops that, and the tree is then redrawn from the saved config.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.ignore()
        moved = self._moved_id or ""
        self._moved_id = None
        if moved:
            call_later(self, 0, lambda: self.drag_finished.emit(moved))

    def execute_move(self, dragged_item: QTreeWidgetItem, target_item: Optional[QTreeWidgetItem], indicator):
        if not dragged_item or target_item == dragged_item:
            return

        # Avoid dropping into one's own descendants
        p = target_item
        while p:
            if p == dragged_item:
                return
            p = p.parent()

        dragged_type = dragged_item.data(0, Qt.ItemDataRole.UserRole + 1)

        # Detach dragged item from old parent
        old_parent = dragged_item.parent()
        if old_parent:
            old_parent.removeChild(dragged_item)
        else:
            old_idx = self.indexOfTopLevelItem(dragged_item)
            if old_idx != -1:
                self.takeTopLevelItem(old_idx)

        if target_item is None or indicator == QAbstractItemView.DropIndicatorPosition.OnViewport:
            # Dropped onto empty area of viewport -> move to root level at end
            self.addTopLevelItem(dragged_item)
            dragged_item.setHidden(False)
            self.setCurrentItem(dragged_item)
            self.scrollToItem(dragged_item)
            self.viewport().update()
            self.item_dropped.emit()
            return

        target_type = target_item.data(0, Qt.ItemDataRole.UserRole + 1)
        if dragged_type == "site":
            if target_type == "group":
                # Dropping a site onto a group always places it inside that group!
                target_item.addChild(dragged_item)
                target_item.setExpanded(True)
                self.expandItem(target_item)
            elif target_type == "site":
                target_parent = target_item.parent()
                if target_parent:  # Inside a group
                    idx = target_parent.indexOfChild(target_item)
                    if indicator == QAbstractItemView.DropIndicatorPosition.AboveItem:
                        target_parent.insertChild(idx, dragged_item)
                    else:  # BelowItem or OnItem
                        target_parent.insertChild(idx + 1, dragged_item)
                    target_parent.setExpanded(True)
                    self.expandItem(target_parent)
                else:  # At root level
                    idx = self.indexOfTopLevelItem(target_item)
                    if indicator == QAbstractItemView.DropIndicatorPosition.AboveItem:
                        self.insertTopLevelItem(max(0, idx), dragged_item)
                    else:  # BelowItem or OnItem
                        self.insertTopLevelItem(idx + 1, dragged_item)
        elif dragged_type == "group":
            # Groups always stay at root level
            target_top = target_item
            while target_top.parent():
                target_top = target_top.parent()
            target_idx = self.indexOfTopLevelItem(target_top)
            if indicator == QAbstractItemView.DropIndicatorPosition.AboveItem:
                self.insertTopLevelItem(max(0, target_idx), dragged_item)
            else:
                self.insertTopLevelItem(target_idx + 1, dragged_item)

        dragged_item.setHidden(False)
        self.setCurrentItem(dragged_item)
        self.scrollToItem(dragged_item)
        self.viewport().update()
        self.item_dropped.emit()


class SiteManagerDialog(QDialog):
    """
    Site / Profile Manager dialog supporting direct and Jump Host configurations,
    hierarchical folder/group organization, site duplication, interactive drag-and-drop
    organization, and an asynchronous connection tester.
    """
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.cfg = config_manager
        self.selected_site: Optional[Dict[str, Any]] = None
        self._testing = False
        self.connect_requested = False
        self.target_site_to_connect: Optional[Dict[str, Any]] = None

        self.setWindowTitle("Site Manager")
        self.resize(920, 620)
        self._init_ui()
        self._load_sites_list()

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 16, 16, 16)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left Column: Site List and actions
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        lbl_sites = QLabel("Saved sites")
        lbl_sites.setObjectName("paneTitle")
        left_layout.addWidget(lbl_sites)
        self.site_filter = QLineEdit()
        self.site_filter.setPlaceholderText("Filter…")
        self.site_filter.setClearButtonEnabled(True)
        self.site_filter.textChanged.connect(self._apply_filter)
        left_layout.addWidget(self.site_filter)

        self.chk_wrap_names = QCheckBox("Wrap long names")
        self.chk_wrap_names.setToolTip("Show long site names on several lines instead of cutting them off with …")
        self.chk_wrap_names.setChecked(bool(self.cfg.settings.get("site_tree_wrap_names", True)))
        left_layout.addWidget(self.chk_wrap_names)

        self.site_tree = SiteTreeWidget()
        self.site_tree.set_wrap_names(self.chk_wrap_names.isChecked())
        self.chk_wrap_names.toggled.connect(self._toggle_wrap_names)
        self.site_tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self.site_tree.itemDoubleClicked.connect(self._on_tree_double_clicked)
        self.site_tree.item_dropped.connect(self._on_tree_item_dropped)
        self.site_tree.drag_finished.connect(self._on_tree_drag_finished)
        self.site_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.site_tree.customContextMenuRequested.connect(self._show_tree_context_menu)
        left_layout.addWidget(self.site_tree)

        btn_grid = QGridLayout()
        btn_grid.setSpacing(4)
        self.btn_new = QPushButton("New site")
        self.btn_new.setIcon(icons.icon("plus"))
        self.btn_new.clicked.connect(lambda: self._create_new_site())

        self.btn_new_group = QPushButton("New group")
        self.btn_new_group.setIcon(icons.icon("folder-plus"))
        self.btn_new_group.clicked.connect(self._create_new_group)

        self.btn_duplicate = QPushButton("Duplicate")
        self.btn_duplicate.setIcon(icons.icon("copy"))
        self.btn_duplicate.setShortcut("Ctrl+D")
        self.btn_duplicate.setToolTip("Duplicate selected site profile (Ctrl+D)")
        self.btn_duplicate.clicked.connect(self._duplicate_current_site)
        self.btn_duplicate.setEnabled(False)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setObjectName("dangerBtn")
        self.btn_delete.setIcon(icons.icon("trash", theme.current()["danger"]))
        self.btn_delete.clicked.connect(self._delete_current)

        btn_grid.addWidget(self.btn_new, 0, 0)
        btn_grid.addWidget(self.btn_new_group, 0, 1)
        btn_grid.addWidget(self.btn_duplicate, 1, 0)
        btn_grid.addWidget(self.btn_delete, 1, 1)
        left_layout.addLayout(btn_grid)

        self.btn_import_fz = QPushButton("Import from SFTP app")
        self.btn_import_fz.setIcon(icons.icon("import"))
        self.btn_import_fz.setToolTip("Add the sites and passwords another SFTP client saved on this computer")
        self.btn_import_fz.clicked.connect(self._import_from_filezilla)
        self.btn_import_sshcfg = QPushButton("Import ~/.ssh/config")
        self.btn_import_sshcfg.setIcon(icons.icon("import"))
        self.btn_import_sshcfg.setToolTip(
            "Add a site for every Host entry of your ~/.ssh/config (aliases, ProxyJump, keys)")
        self.btn_import_sshcfg.clicked.connect(self._import_from_ssh_config)
        import_row = QHBoxLayout()
        import_row.addWidget(self.btn_import_fz)
        import_row.addWidget(self.btn_import_sshcfg)
        left_layout.addLayout(import_row)

        io_row = QHBoxLayout()
        self.btn_export = QPushButton("Export…")
        self.btn_export.setIcon(icons.icon("export"))
        self.btn_export.setToolTip("Save your sites and groups to a file, e.g. to move them to another computer")
        self.btn_export.clicked.connect(self._export_sites)
        self.btn_import_file = QPushButton("Import…")
        self.btn_import_file.setIcon(icons.icon("import"))
        self.btn_import_file.setToolTip("Add sites from a file exported by NodeHop")
        self.btn_import_file.clicked.connect(self._import_sites_file)
        io_row.addWidget(self.btn_export)
        io_row.addWidget(self.btn_import_file)
        left_layout.addLayout(io_row)

        self.btn_restore = QPushButton("Restore from backup…")
        self.btn_restore.setIcon(icons.icon("retry"))
        self.btn_restore.setToolTip("Sites and groups are backed up automatically on every change")
        self.btn_restore.clicked.connect(self._restore_from_backup)
        left_layout.addWidget(self.btn_restore)

        splitter.addWidget(left_widget)

        # Right Column: Details & Tabs
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(12, 0, 0, 0)

        self.tabs = QTabWidget()

        # Tab 1: Target Server (Cluster / Host)
        tab_general = QWidget()
        form_gen = QFormLayout(tab_general)
        form_gen.setContentsMargins(4, 14, 4, 4)
        form_gen.setVerticalSpacing(10)
        form_gen.setHorizontalSpacing(14)

        self.edit_name = QLineEdit()
        self.combo_folder = QComboBox()
        self.combo_folder.setEditable(True)
        self.combo_folder.setPlaceholderText("Group / Folder name (e.g. UHeM, TRUBA)")

        self.edit_host = QLineEdit()
        self.spin_port = PortEdit(22, 90)
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(22)

        self.edit_user = QLineEdit()
        self.check_ssh_config = QCheckBox("Apply ~/.ssh/config for this host")
        self.check_ssh_config.setToolTip(
            "Like the ssh command: when the host matches a Host entry in ~/.ssh/config, its\n"
            "HostName, User, Port, IdentityFile, CertificateFile, ProxyJump and ProxyCommand\n"
            "are used for whatever this site leaves empty. Read again at every connect.")
        self.combo_auth = QComboBox()
        self.combo_auth.addItems(AUTH_LABELS)
        self.combo_auth.setToolTip(AUTH_TIP)
        self.combo_auth.currentIndexChanged.connect(self._toggle_auth_fields)

        self.edit_pass = QLineEdit()
        self.edit_pass.setEchoMode(QLineEdit.EchoMode.Password)

        # Key file selection with Browse and Clear buttons
        key_widget = QWidget()
        k_layout = QHBoxLayout(key_widget)
        k_layout.setContentsMargins(0, 0, 0, 0)
        k_layout.setSpacing(4)
        self.edit_key = QLineEdit()
        self.edit_key.setPlaceholderText("Path to private key (~/.ssh/id_rsa)")
        self.btn_browse_key = QPushButton("Browse…")
        self.btn_browse_key.clicked.connect(lambda: self._browse_file(self.edit_key))
        self.btn_clear_key = QPushButton("Clear")
        self.btn_clear_key.setToolTip("Remove selected SSH key")
        self.btn_clear_key.clicked.connect(lambda: self.edit_key.clear())
        k_layout.addWidget(self.edit_key)
        k_layout.addWidget(self.btn_browse_key)
        k_layout.addWidget(self.btn_clear_key)

        self.edit_remote_dir = QLineEdit()
        self.edit_remote_dir.setPlaceholderText("/home/username/project · empty = remote home")

        # Local start folder with Browse and Clear buttons
        local_widget = QWidget()
        l_layout = QHBoxLayout(local_widget)
        l_layout.setContentsMargins(0, 0, 0, 0)
        l_layout.setSpacing(4)
        self.edit_local_dir = QLineEdit()
        self.edit_local_dir.setPlaceholderText("~/Projects/cluster-data · empty = keep current folder")
        self.btn_browse_local = QPushButton("Browse…")
        self.btn_browse_local.clicked.connect(self._browse_local_dir)
        self.btn_clear_local = QPushButton("Clear")
        self.btn_clear_local.setToolTip("Do not change the local folder when connecting")
        self.btn_clear_local.clicked.connect(lambda: self.edit_local_dir.clear())
        l_layout.addWidget(self.edit_local_dir)
        l_layout.addWidget(self.btn_browse_local)
        l_layout.addWidget(self.btn_clear_local)

        form_gen.addRow("Profile Name:", self.edit_name)
        form_gen.addRow("Folder / Group:", self.combo_folder)
        form_gen.addRow("Target Host / IP:", self.edit_host)
        form_gen.addRow("SSH Port:", self.spin_port)
        form_gen.addRow("Username:", self.edit_user)
        form_gen.addRow("SSH config:", self.check_ssh_config)
        form_gen.addRow("Logon Type:", self.combo_auth)
        form_gen.addRow("Password:", self.edit_pass)
        self.lbl_pass = form_gen.labelForField(self.edit_pass)
        form_gen.addRow("SSH Key:", key_widget)
        form_gen.addRow("Remote directory:", self.edit_remote_dir)
        form_gen.addRow("Local directory:", local_widget)

        self.check_startup = QCheckBox("Open this site automatically when NodeHop starts (in its own tab)")
        form_gen.addRow("Startup:", self.check_startup)

        self.tabs.addTab(tab_general, "Server")

        # Tab 2: Jump Host (ProxyJump / Bastion)
        tab_jump = QWidget()
        form_jump = QVBoxLayout(tab_jump)
        form_jump.setContentsMargins(4, 14, 4, 4)
        form_jump.setSpacing(10)

        self.check_use_jump = QCheckBox("Connect through Intermediate Host (Jump Host / ProxyJump)")
        self.check_use_jump.toggled.connect(self._toggle_jump_fields)
        form_jump.addWidget(self.check_use_jump)

        self.grp_jump = QGroupBox("Intermediate Host (Jump / Bastion PC) Information")
        grp_layout = QFormLayout(self.grp_jump)
        grp_layout.setVerticalSpacing(10)
        grp_layout.setHorizontalSpacing(14)

        self.edit_jump_host = QLineEdit()
        self.edit_jump_host.setPlaceholderText("Lab/Jump PC IP (e.g. 192.168.x.x or Tailscale 100.x.y.z)")
        self.spin_jump_port = PortEdit(22, 90)
        self.spin_jump_port.setRange(1, 65535)
        self.spin_jump_port.setValue(22)

        self.edit_jump_user = QLineEdit()
        self.combo_jump_auth = QComboBox()
        self.combo_jump_auth.addItems(AUTH_LABELS)
        self.combo_jump_auth.setToolTip(self.combo_auth.toolTip())
        self.combo_jump_auth.currentIndexChanged.connect(self._toggle_jump_auth_fields)

        self.edit_jump_pass = QLineEdit()
        self.edit_jump_pass.setEchoMode(QLineEdit.EchoMode.Password)

        jump_key_w = QWidget()
        jk_layout = QHBoxLayout(jump_key_w)
        jk_layout.setContentsMargins(0, 0, 0, 0)
        jk_layout.setSpacing(4)
        self.edit_jump_key = QLineEdit()
        self.edit_jump_key.setPlaceholderText("Path to private key (~/.ssh/id_ed25519)")
        self.btn_jump_key_browse = QPushButton("Browse…")
        self.btn_jump_key_browse.clicked.connect(lambda: self._browse_file(self.edit_jump_key))
        self.btn_jump_key_clear = QPushButton("Clear")
        self.btn_jump_key_clear.clicked.connect(lambda: self.edit_jump_key.clear())
        jk_layout.addWidget(self.edit_jump_key)
        jk_layout.addWidget(self.btn_jump_key_browse)
        jk_layout.addWidget(self.btn_jump_key_clear)

        grp_layout.addRow("Jump Host / IP:", self.edit_jump_host)
        grp_layout.addRow("Jump SSH Port:", self.spin_jump_port)
        grp_layout.addRow("Jump Username:", self.edit_jump_user)
        grp_layout.addRow("Jump Logon Type:", self.combo_jump_auth)
        grp_layout.addRow("Jump Password:", self.edit_jump_pass)
        self.lbl_jump_pass = grp_layout.labelForField(self.edit_jump_pass)
        grp_layout.addRow("Jump SSH Key:", jump_key_w)

        form_jump.addWidget(self.grp_jump)

        self.grp_proxy = QGroupBox("Proxy command (optional)")
        proxy_layout = QVBoxLayout(self.grp_proxy)
        self.edit_proxy_cmd = QLineEdit()
        self.edit_proxy_cmd.setPlaceholderText("e.g.  ssh -W %h:%p gateway.example.edu")
        self.edit_proxy_cmd.setToolTip(
            "Run this command and talk SSH through its input/output, like OpenSSH's ProxyCommand.\n"
            "%h = host, %p = port, %r = user, %% = %. With a jump host it opens the connection\n"
            "to the jump host. The command cannot ask questions: use keys or the SSH agent in it.")
        proxy_layout.addWidget(self.edit_proxy_cmd)
        form_jump.addWidget(self.grp_proxy)

        # Info Box
        info_label = QLabel(
            "<b>How the jump host works</b><br>"
            "Your local computer establishes a secure SSH tunnel to the intermediate computer. "
            "Through that tunnel, NodeHop connects directly to the target HPC cluster. "
            "Files do not consume storage on the intermediate host; they stream directly between home and cluster."
        )
        info_label.setWordWrap(True)
        info_label.setObjectName("hintBox")
        form_jump.addWidget(info_label)
        form_jump.addStretch()

        self.tabs.addTab(tab_jump, "Jump host / Proxy")

        right_layout.addWidget(self.tabs)

        # Status & Test Output
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("mutedLabel")
        self.lbl_status.setWordWrap(True)
        right_layout.addWidget(self.lbl_status)

        # Bottom buttons
        bottom_box = QHBoxLayout()
        self.btn_test = QPushButton("Test connection")
        self.btn_test.setIcon(icons.icon("zap"))
        self.btn_test.clicked.connect(self._test_connection)

        self.btn_save = QPushButton("Save")
        self.btn_save.setIcon(icons.icon("save"))
        self.btn_save.clicked.connect(self._save_current_site)

        self.btn_connect = QPushButton("Connect")
        self.btn_connect.setObjectName("primaryBtn")
        self.btn_connect.setIcon(icons.icon("plug", theme.current()["accent_text"]))
        self.btn_connect.setDefault(True)
        self.btn_connect.clicked.connect(self._connect_site)

        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.reject)

        bottom_box.addWidget(self.btn_test)
        bottom_box.addStretch()
        bottom_box.addWidget(self.btn_save)
        bottom_box.addWidget(self.btn_connect)
        bottom_box.addWidget(self.btn_close)
        right_layout.addLayout(bottom_box)

        splitter.addWidget(right_widget)
        splitter.setSizes([280, 640])
        main_layout.addWidget(splitter)

    def _browse_file(self, target_line_edit):
        fn, _ = QFileDialog.getOpenFileName(self, "Select SSH Key", str(Path.home() / ".ssh"))
        if fn:
            target_line_edit.setText(fn)

    def _toggle_wrap_names(self, checked: bool):
        self.site_tree.set_wrap_names(checked)
        self.cfg.settings["site_tree_wrap_names"] = bool(checked)
        self.cfg.save_settings()

    def _browse_local_dir(self):
        current = os.path.expanduser(self.edit_local_dir.text().strip()) or str(Path.home())
        if not os.path.isdir(current):
            current = str(Path.home())
        path = QFileDialog.getExistingDirectory(self, "Select local start folder", current)
        if path:
            home = str(Path.home())
            # Store paths under the home folder as ~/… so profiles stay portable
            if path == home or path.startswith(home + os.sep):
                path = "~" + path[len(home):]
            self.edit_local_dir.setText(path)

    def _ensure_groups(self) -> List[str]:
        raw_groups = self.cfg.settings.get("site_groups")
        if not isinstance(raw_groups, list):
            raw_groups = []
        groups = list(raw_groups)
        changed = False
        for s in self.cfg.sites:
            f = (s.get("folder") or "").strip()
            if f and f not in groups:
                groups.append(f)
                changed = True
        if changed or "site_groups" not in self.cfg.settings:
            self.cfg.settings["site_groups"] = groups
            self.cfg.save_settings()
        return groups

    def _update_folder_combobox(self):
        all_groups = sorted(self._ensure_groups())
        curr_folder = self.combo_folder.currentText()
        self.combo_folder.blockSignals(True)
        self.combo_folder.clear()
        self.combo_folder.addItem("")
        for g in all_groups:
            self.combo_folder.addItem(g)
        self.combo_folder.setCurrentText(curr_folder)
        self.combo_folder.blockSignals(False)

    def _load_sites_list(self):
        self.site_tree.blockSignals(True)
        try:
            first_site_item = self._populate_tree()
        finally:
            # Never leave the tree with blocked signals (selection would stop updating the form)
            self.site_tree.blockSignals(False)
        self._apply_filter(self.site_filter.text())
        chosen = first_site_item
        if chosen is not None and chosen.isHidden():
            chosen = self._first_visible_site_item()
        if chosen:
            self.site_tree.setCurrentItem(chosen)
        else:
            self._on_tree_selection_changed()

    def _first_visible_site_item(self) -> Optional[QTreeWidgetItem]:
        for idx in range(self.site_tree.topLevelItemCount()):
            top = self.site_tree.topLevelItem(idx)
            if top.isHidden():
                continue
            if top.data(0, Qt.ItemDataRole.UserRole + 1) == "site":
                return top
            for c_idx in range(top.childCount()):
                child = top.child(c_idx)
                if not child.isHidden() and child.data(0, Qt.ItemDataRole.UserRole + 1) == "site":
                    return child
        return None

    def _populate_tree(self) -> Optional[QTreeWidgetItem]:
        self.site_tree.clear()
        pal = theme.current()

        all_groups = self._ensure_groups()
        self._update_folder_combobox()

        # Build group map
        group_items: Dict[str, QTreeWidgetItem] = {}
        for g in all_groups:
            g_item = QTreeWidgetItem(self.site_tree)
            g_item.setText(0, g)
            g_item.setIcon(0, icons.icon("folder", pal["accent"]))
            g_item.setData(0, Qt.ItemDataRole.UserRole, g)
            g_item.setData(0, Qt.ItemDataRole.UserRole + 1, "group")
            g_item.setExpanded(True)
            group_items[g] = g_item

        # Populate sites
        first_site_item: Optional[QTreeWidgetItem] = None
        for s in self.cfg.sites:
            folder = s.get("folder") if isinstance(s.get("folder"), str) else ""
            folder = folder.strip()
            parent_widget = group_items.get(folder) or self.site_tree
            item = QTreeWidgetItem(parent_widget)
            item.setText(0, s.get("name", "Unnamed"))
            item.setIcon(0, icons.icon("route" if s.get("use_jump") else "server", pal["accent"]))
            sub = f"{s.get('username', '')}@{s.get('host', '')}"
            if s.get("use_jump"):
                sub += f" via {s.get('jump_host', '')}"
            if s.get("open_at_startup"):
                sub += "\nOpens automatically at startup"
                f = item.font(0)
                f.setBold(True)  # startup sites stand out in the list
                item.setFont(0, f)
            item.setToolTip(0, sub)
            item.setData(0, Qt.ItemDataRole.UserRole, s.get("id"))
            item.setData(0, Qt.ItemDataRole.UserRole + 1, "site")
            if first_site_item is None:
                first_site_item = item
        return first_site_item

    def _on_tree_selection_changed(self):
        items = self.site_tree.selectedItems()
        if not items:
            self.selected_site = None
            self.tabs.setEnabled(False)
            self.btn_save.setEnabled(False)
            self.btn_connect.setEnabled(False)
            self.btn_test.setEnabled(False)
            self.btn_duplicate.setEnabled(False)
            self.btn_delete.setEnabled(False)
            self._clear_form_fields()
            self.lbl_status.setText("")
            return

        item = items[0]
        item_type = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if item_type == "group":
            group_name = item.data(0, Qt.ItemDataRole.UserRole)
            self.selected_site = None
            self.tabs.setEnabled(False)
            self.btn_save.setEnabled(False)
            self.btn_connect.setEnabled(False)
            self.btn_test.setEnabled(False)
            self.btn_duplicate.setEnabled(False)
            self.btn_delete.setEnabled(True)
            self.lbl_status.setText(f"Group: {group_name} ({item.childCount()} site(s))")
            return

        site_id = item.data(0, Qt.ItemDataRole.UserRole)
        site = self.cfg.get_site_by_id(site_id)
        if not site:
            return

        self.selected_site = site
        self.tabs.setEnabled(True)
        self.btn_save.setEnabled(True)
        self.btn_connect.setEnabled(True)
        self.btn_test.setEnabled(True)
        self.btn_duplicate.setEnabled(True)
        self.btn_delete.setEnabled(True)

        self.edit_name.setText(site.get("name", ""))
        self.combo_folder.setCurrentText(site.get("folder", ""))
        self.edit_host.setText(site.get("host", ""))
        self.spin_port.setValue(int(site.get("port", 22) or 22))
        self.edit_user.setText(site.get("username", ""))
        self.check_ssh_config.setChecked(bool(site.get("use_ssh_config", False)))
        self.edit_proxy_cmd.setText(site.get("proxy_command", ""))

        auth = site.get("auth_type", "password")
        self.combo_auth.setCurrentIndex(_auth_index(auth))
        self.edit_pass.setText(site.get("password", ""))
        self.edit_key.setText(site.get("key_path", "") if auth == "key" else "")
        self.edit_remote_dir.setText(site.get("remote_dir", ""))
        self.edit_local_dir.setText(site.get("local_dir", ""))
        self.check_startup.setChecked(bool(site.get("open_at_startup", False)))

        use_jump = site.get("use_jump", False)
        self.check_use_jump.setChecked(use_jump)
        self.edit_jump_host.setText(site.get("jump_host", ""))
        self.spin_jump_port.setValue(int(site.get("jump_port", 22) or 22))
        self.edit_jump_user.setText(site.get("jump_user", ""))

        j_auth = site.get("jump_auth_type", "password")
        self.combo_jump_auth.setCurrentIndex(_auth_index(j_auth))
        self.edit_jump_pass.setText(site.get("jump_password", ""))
        self.edit_jump_key.setText(site.get("jump_key_path", "") if j_auth == "key" else "")

        self._toggle_auth_fields()
        self._toggle_jump_fields()
        self._toggle_jump_auth_fields()
        self.lbl_status.setText("")

    def _show_tree_context_menu(self, pos: QPoint):
        item = self.site_tree.itemAt(pos)
        menu = QMenu(self)
        if item:
            item_type = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if item_type == "site":
                act_conn = menu.addAction(icons.icon("plug"), "Connect")
                act_conn.triggered.connect(self._connect_site)
                act_dup = menu.addAction(icons.icon("copy"), "Duplicate (Ctrl+D)")
                act_dup.triggered.connect(self._duplicate_current_site)
                site = self.cfg.get_site_by_id(item.data(0, Qt.ItemDataRole.UserRole)) or {}
                act_start = menu.addAction("Open at startup")
                act_start.setCheckable(True)
                act_start.setChecked(bool(site.get("open_at_startup")))
                act_start.toggled.connect(
                    lambda on, sid=site.get("id"): self._set_open_at_startup(sid, on))
                menu.addSeparator()
                act_del = menu.addAction(icons.icon("trash", theme.current()["danger"]), "Delete")
                act_del.triggered.connect(self._delete_current)
            elif item_type == "group":
                grp_name = item.data(0, Qt.ItemDataRole.UserRole)
                act_new_in_grp = menu.addAction(icons.icon("plus"), f"New site in '{item.text(0)}'")
                act_new_in_grp.triggered.connect(lambda: self._create_new_site(default_folder=grp_name))
                menu.addSeparator()
                act_del = menu.addAction(icons.icon("trash", theme.current()["danger"]), "Delete group")
                act_del.triggered.connect(self._delete_current)
        else:
            self.site_tree.clearSelection()
            self.site_tree.setCurrentItem(None)
            act_new = menu.addAction(icons.icon("plus"), "New site")
            act_new.triggered.connect(lambda: self._create_new_site(default_folder=""))
            act_new_grp = menu.addAction(icons.icon("folder-plus"), "New group")
            act_new_grp.triggered.connect(self._create_new_group)
        menu.exec(self.site_tree.viewport().mapToGlobal(pos))

    def _on_tree_double_clicked(self, item: QTreeWidgetItem, column: int):
        if not item:
            return
        item_type = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if item_type == "site":
            self._connect_site()
        # Groups already expand/collapse natively via QTreeWidget.expandsOnDoubleClick()

    def _on_tree_item_dropped(self):
        if self.selected_site:
            try:
                form_data = self._get_form_site_data()
                for i, s in enumerate(self.cfg.sites):
                    if s.get("id") == form_data.get("id"):
                        self.cfg.sites[i].update(form_data)
                        break
            except Exception:
                pass

        new_sites_order: List[Dict[str, Any]] = []
        site_map = {s.get("id"): dict(s) for s in self.cfg.sites}
        groups_in_tree: List[str] = []

        for idx in range(self.site_tree.topLevelItemCount()):
            top = self.site_tree.topLevelItem(idx)
            item_type = top.data(0, Qt.ItemDataRole.UserRole + 1)
            if item_type == "group":
                grp_name = top.data(0, Qt.ItemDataRole.UserRole)
                groups_in_tree.append(grp_name)
                for c_idx in range(top.childCount()):
                    child = top.child(c_idx)
                    sid = child.data(0, Qt.ItemDataRole.UserRole)
                    if sid in site_map:
                        site = site_map[sid]
                        site["folder"] = grp_name
                        new_sites_order.append(site)
            elif item_type == "site":
                sid = top.data(0, Qt.ItemDataRole.UserRole)
                if sid in site_map:
                    site = site_map[sid]
                    site["folder"] = ""
                    new_sites_order.append(site)

        # Include any sites not rendered in tree (e.g. if filtered)
        seen_ids = {s.get("id") for s in new_sites_order}
        for s in self.cfg.sites:
            if s.get("id") not in seen_ids:
                new_sites_order.append(s)

        self.cfg.sites = new_sites_order
        self.cfg.save_sites(self.cfg.sites)

        # Preserve all groups from tree plus any existing empty groups from settings
        known_groups = self.cfg.settings.get("site_groups", [])
        if not isinstance(known_groups, list):
            known_groups = []
        all_groups = list(dict.fromkeys(groups_in_tree + known_groups))
        self.cfg.settings["site_groups"] = all_groups
        self.cfg.save_settings()

        self._update_folder_combobox()

        current_item = self.site_tree.currentItem()
        if current_item and current_item.data(0, Qt.ItemDataRole.UserRole + 1) == "site":
            sid = current_item.data(0, Qt.ItemDataRole.UserRole)
            site = self.cfg.get_site_by_id(sid)
            if site:
                self.selected_site = site
                self.combo_folder.setCurrentText(site.get("folder", ""))
                loc_str = f"group '{site.get('folder')}'" if site.get("folder") else "root level"
                self.lbl_status.setText(f"Moved '{site.get('name')}' to {loc_str}.")
            current_item.setHidden(False)
            parent = current_item.parent()
            if parent:
                parent.setExpanded(True)
                self.site_tree.expandItem(parent)
            self.site_tree.scrollToItem(current_item)

        self.site_tree.viewport().update()
        self.site_tree.update()

    def _on_tree_drag_finished(self, moved_id: str):
        """Redraw the tree from the saved order so the moved site is always visible."""
        status = self.lbl_status.text()
        self._load_sites_list()
        if moved_id:
            self._select_moved_item(moved_id)
        self.lbl_status.setText(status)

    def _select_moved_item(self, item_id: str):
        it = self.site_tree.invisibleRootItem()
        stack = [it.child(i) for i in range(it.childCount())]
        while stack:
            cur = stack.pop()
            if cur.data(0, Qt.ItemDataRole.UserRole) == item_id:
                parent = cur.parent()
                if parent is not None:
                    parent.setExpanded(True)
                self.site_tree.setCurrentItem(cur)
                self.site_tree.scrollToItem(cur)
                return
            stack.extend(cur.child(i) for i in range(cur.childCount()))

    def _set_open_at_startup(self, site_id: str, on: bool):
        site = self.cfg.get_site_by_id(site_id)
        if not site:
            return
        site["open_at_startup"] = bool(on)
        self.cfg.save_sites(self.cfg.sites)
        if self.selected_site and self.selected_site.get("id") == site_id:
            self.check_startup.setChecked(bool(on))
        self._load_sites_list()
        self._select_site_id(site_id)
        self.lbl_status.setText(f"'{site.get('name')}' will {'open' if on else 'no longer open'} at startup.")

    def _duplicate_current_site(self):
        if not self.selected_site:
            return
        orig_data = self._get_form_site_data()
        orig_name = orig_data.get("name", "Site")

        m = re.match(r"^(.*?)\s*\(Copy(?: (\d+))?\)$", orig_name)
        if m:
            base = m.group(1)
            num = int(m.group(2) or 1) + 1
            new_name = f"{base} (Copy {num})"
        else:
            new_name = f"{orig_name} (Copy)"

        new_site = dict(orig_data)
        new_site["id"] = str(uuid.uuid4())[:8]
        new_site["open_at_startup"] = False  # a copy should not open a second session at startup
        new_site["name"] = new_name

        idx = next((i for i, s in enumerate(self.cfg.sites) if s.get("id") == self.selected_site.get("id")), -1)
        if idx != -1:
            self.cfg.sites.insert(idx + 1, new_site)
            self.cfg.save_sites(self.cfg.sites)
        else:
            self.cfg.upsert_site(new_site)

        self._load_sites_list()
        self._select_site_id(new_site["id"])
        self.lbl_status.setText(f"Duplicated '{orig_name}' as '{new_name}'.")
        self.edit_name.setFocus()
        self.edit_name.selectAll()

    def _clear_form_fields(self):
        self.edit_name.clear()
        self.combo_folder.setCurrentText("")
        self.edit_host.clear()
        self.spin_port.setValue(22)
        self.edit_user.clear()
        self.check_ssh_config.setChecked(False)
        self.edit_proxy_cmd.clear()
        self.combo_auth.setCurrentIndex(0)
        self.edit_pass.clear()
        self.edit_key.clear()
        self.edit_remote_dir.clear()
        self.edit_local_dir.clear()
        self.check_startup.setChecked(False)
        self.check_use_jump.setChecked(False)
        self.edit_jump_host.clear()
        self.spin_jump_port.setValue(22)
        self.edit_jump_user.clear()
        self.combo_jump_auth.setCurrentIndex(0)
        self.edit_jump_pass.clear()
        self.edit_jump_key.clear()

    INTERACTIVE_PASS_HINT = "Optional: answers the password question; codes are always asked"

    PASS_HINTS = {
        "key": "Optional passphrase for encrypted key",
        "interactive": INTERACTIVE_PASS_HINT,
        "ask_password": "Asked at login, not saved",
        "agent": "Not needed: the agent holds the key",
    }

    @classmethod
    def _apply_auth_fields(cls, auth: str, label, edit_pass, key_widgets, prefix: str = ""):
        is_key = auth == "key"
        uses_pass = auth not in ("ask_password", "agent")
        edit_pass.setEnabled(uses_pass)
        if not uses_pass:
            edit_pass.clear()
        if label is not None:
            label.setText(f"{prefix}Key Passphrase:" if is_key else f"{prefix}Password:")
        edit_pass.setPlaceholderText(cls.PASS_HINTS.get(auth, ""))
        for w in key_widgets:
            w.setEnabled(is_key)

    def _toggle_auth_fields(self):
        self._apply_auth_fields(AUTH_TYPES[self.combo_auth.currentIndex()], self.lbl_pass,
                                self.edit_pass,
                                (self.edit_key, self.btn_browse_key, self.btn_clear_key))

    def _toggle_jump_fields(self):
        enabled = self.check_use_jump.isChecked()
        self.grp_jump.setEnabled(enabled)

    def _toggle_jump_auth_fields(self):
        self._apply_auth_fields(AUTH_TYPES[self.combo_jump_auth.currentIndex()], self.lbl_jump_pass,
                                self.edit_jump_pass,
                                (self.edit_jump_key, self.btn_jump_key_browse, self.btn_jump_key_clear),
                                prefix="Jump ")

    def _get_form_site_data(self) -> Dict[str, Any]:
        site_id = self.selected_site.get("id") if self.selected_site else str(uuid.uuid4())[:8]
        auth = AUTH_TYPES[self.combo_auth.currentIndex()]
        jump_auth = AUTH_TYPES[self.combo_jump_auth.currentIndex()]
        is_key = auth == "key"
        is_jump_key = jump_auth == "key"
        folder = self.combo_folder.currentText().strip()
        # Preserve non-form keys (such as "notes") stored on the site profile
        data = dict(self.selected_site) if isinstance(self.selected_site, dict) else {}
        data.update({
            "id": site_id,
            "name": self.edit_name.text().strip() or "New Site",
            "folder": folder,
            "host": self.edit_host.text().strip(),
            "port": self.spin_port.value(),
            "username": self.edit_user.text().strip(),
            "use_ssh_config": self.check_ssh_config.isChecked(),
            "proxy_command": self.edit_proxy_cmd.text().strip(),
            "auth_type": auth,
            "password": self.edit_pass.text(),
            "key_path": self.edit_key.text().strip() if is_key else "",
            "remote_dir": self.edit_remote_dir.text().strip(),
            "local_dir": self.edit_local_dir.text().strip(),
            "open_at_startup": self.check_startup.isChecked(),
            "use_jump": self.check_use_jump.isChecked(),
            "jump_host": self.edit_jump_host.text().strip(),
            "jump_port": self.spin_jump_port.value(),
            "jump_user": self.edit_jump_user.text().strip(),
            "jump_auth_type": jump_auth,
            "jump_password": self.edit_jump_pass.text(),
            "jump_key_path": self.edit_jump_key.text().strip() if is_jump_key else "",
        })
        return data

    def _save_current_site(self):
        data = self._get_form_site_data()
        folder = data.get("folder", "")
        if folder:
            groups = self.cfg.settings.get("site_groups", [])
            if folder not in groups:
                groups.append(folder)
                self.cfg.settings["site_groups"] = groups
                self.cfg.save_settings()
        self.cfg.upsert_site(data)
        self._load_sites_list()
        self._select_site_id(data["id"])
        self.lbl_status.setText("Site saved.")

    def _select_site_id(self, site_id: str):
        def _find_in_tree(item: QTreeWidgetItem):
            if item.data(0, Qt.ItemDataRole.UserRole + 1) == "site" and item.data(0, Qt.ItemDataRole.UserRole) == site_id:
                return item
            for i in range(item.childCount()):
                res = _find_in_tree(item.child(i))
                if res:
                    return res
            return None

        for idx in range(self.site_tree.topLevelItemCount()):
            top = self.site_tree.topLevelItem(idx)
            found = _find_in_tree(top)
            if found:
                self.site_tree.setCurrentItem(found)
                return

    def _apply_filter(self, text: str):
        t = (text or "").strip().lower()
        for idx in range(self.site_tree.topLevelItemCount()):
            top = self.site_tree.topLevelItem(idx)
            item_type = top.data(0, Qt.ItemDataRole.UserRole + 1)
            if item_type == "group":
                grp_name = top.text(0).lower()
                grp_matches = (t in grp_name) if t else True
                any_child_visible = False
                for c_idx in range(top.childCount()):
                    child = top.child(c_idx)
                    child_matches = not t or (
                        t in child.text(0).lower() or
                        t in (child.toolTip(0) or "").lower()
                    )
                    child.setHidden(not child_matches and not grp_matches)
                    if child_matches or grp_matches:
                        any_child_visible = True
                if not t:
                    # When no search query is active, groups (even empty ones) must stay visible!
                    top.setHidden(False)
                elif grp_matches:
                    # When query matches group name, keep group visible
                    top.setHidden(False)
                    top.setExpanded(True)
                else:
                    top.setHidden(not any_child_visible)
                    if any_child_visible:
                        top.setExpanded(True)
            else:
                matches = not t or (
                    t in top.text(0).lower() or
                    t in (top.toolTip(0) or "").lower()
                )
                top.setHidden(not matches)

    def _create_new_group(self):
        name, ok = QInputDialog.getText(self, "New Group", "Enter group / folder name (e.g. UHeM):")
        if not ok or not name.strip():
            return
        group_name = name.strip()
        groups = self._ensure_groups()
        if group_name not in groups:
            groups.append(group_name)
            self.cfg.settings["site_groups"] = groups
            self.cfg.save_settings()

        self.site_filter.clear()
        self._load_sites_list()
        for idx in range(self.site_tree.topLevelItemCount()):
            it = self.site_tree.topLevelItem(idx)
            if it.data(0, Qt.ItemDataRole.UserRole + 1) == "group" and it.data(0, Qt.ItemDataRole.UserRole) == group_name:
                self.site_tree.setCurrentItem(it)
                break
        self.lbl_status.setText(f"Created group '{group_name}'. Drag sites here or click 'New site'.")

    def _create_new_site(self, default_folder: Optional[str] = None):
        if not isinstance(default_folder, str):
            # Follow the tree selection: a group, or a site inside a group, puts the new
            # site in that group; nothing selected (clicked on empty space) -> root level.
            default_folder = ""
            items = self.site_tree.selectedItems()
            if items:
                item = items[0]
                if item.data(0, Qt.ItemDataRole.UserRole + 1) == "site":
                    item = item.parent()
                if item is not None and item.data(0, Qt.ItemDataRole.UserRole + 1) == "group":
                    default_folder = item.data(0, Qt.ItemDataRole.UserRole) or ""

        new_site = {
            "id": str(uuid.uuid4())[:8],
            "name": "New Connection",
            "folder": default_folder,
            "host": "",
            "port": 22,
            "username": "",
            "auth_type": "password",
            "password": "",
            "key_path": "",
            "remote_dir": "",
            "local_dir": "",
            "use_jump": False,
            "jump_host": "",
            "jump_port": 22,
            "jump_user": "",
            "jump_auth_type": "password",
            "jump_password": "",
            "jump_key_path": ""
        }
        self.site_filter.clear()
        self.cfg.upsert_site(new_site)
        self._load_sites_list()
        self._select_site_id(new_site["id"])
        self.edit_name.setFocus()
        self.edit_name.selectAll()

    def _delete_current(self):
        items = self.site_tree.selectedItems()
        if not items:
            return
        item = items[0]
        item_type = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if item_type == "site":
            if not self.selected_site:
                return
            reply = QMessageBox.question(
                self, "Confirm Delete",
                f"Are you sure you want to delete profile '{self.selected_site.get('name')}'?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.cfg.delete_site(self.selected_site.get("id"))
                self._load_sites_list()
        elif item_type == "group":
            group_name = item.data(0, Qt.ItemDataRole.UserRole)
            reply = QMessageBox.question(
                self, "Confirm Delete Group",
                f"Are you sure you want to delete group '{group_name}' and all sites within it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                groups = self.cfg.settings.get("site_groups", [])
                if group_name in groups:
                    groups.remove(group_name)
                    self.cfg.settings["site_groups"] = groups
                    self.cfg.save_settings()
                remaining = [
                    s for s in self.cfg.sites
                    if (s.get("folder") or "").strip() != group_name
                ]
                from nodehop.config import AUTO_IMPORT_ID_PREFIX
                self.cfg.dismiss_imported([
                    s["id"] for s in self.cfg.sites
                    if s not in remaining and str(s.get("id") or "").startswith(AUTO_IMPORT_ID_PREFIX)])
                self.cfg.save_sites(remaining)
                self._load_sites_list()

    def _restore_from_backup(self):
        from nodehop.config import list_backups
        backups = list_backups()
        if not backups:
            QMessageBox.information(self, "No backups",
                                    "No backups yet. They are made automatically whenever sites or groups change.")
            return
        dlg = RestoreBackupDialog(backups, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected is None:
            return
        b = dlg.selected
        if QMessageBox.question(
                self, "Restore backup",
                f"Replace your current sites and groups with the backup from {b['saved_at']} "
                f"({len(b['sites'])} sites, {len(b['site_groups'])} groups)?\n\n"
                "The current state is kept as a backup too, so this can be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.cfg.restore_backup(b["path"])
        except Exception as e:
            QMessageBox.critical(self, "Restore failed", str(e))
            return
        self._ensure_groups()
        self._update_folder_combobox()
        self._load_sites_list()
        QMessageBox.information(self, "Restored", f"Sites and groups restored from {b['saved_at']}.")

    def _export_sites(self):
        from nodehop.config import export_sites
        import time as _time
        if self.selected_site is not None:
            self._save_current_site()  # include edits not saved yet
        sites = self.cfg.sites
        if not sites:
            QMessageBox.information(self, "Nothing to export", "There are no saved sites yet.")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Export sites")
        lay = QVBoxLayout(dlg)
        groups = self._ensure_groups()
        lay.addWidget(QLabel(f"Export {len(sites)} site(s) and {len(groups)} group(s) to a file."))
        chk = QCheckBox("Include passwords and key passphrases")
        lay.addWidget(chk)
        warn = QLabel("The file stores them as plain text. Anyone who gets the file can log in "
                      "to these servers, so keep it private and delete it once imported.")
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {theme.current()['danger']};")
        warn.setVisible(False)
        chk.toggled.connect(warn.setVisible)
        lay.addWidget(warn)
        note = QLabel("SSH key files are not copied, only their paths.")
        note.setWordWrap(True)
        lay.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Export…", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        default = str(Path.home() / f"nodehop-sites-{_time.strftime('%Y%m%d')}.json")
        path, _ = QFileDialog.getSaveFileName(self, "Export sites", default, "NodeHop sites (*.json);;All files (*)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".json"
        try:
            n = export_sites(path, sites, groups, include_secrets=chk.isChecked())
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return
        self.lbl_status.setText(f"Exported {n} site(s) to {path}")
        QMessageBox.information(self, "Export finished", f"{n} site(s) exported to:\n{path}")

    def _import_sites_file(self):
        from nodehop.config import read_sites_file
        path, _ = QFileDialog.getOpenFileName(self, "Import sites", str(Path.home()),
                                              "NodeHop sites (*.json);;All files (*)")
        if not path:
            return
        try:
            data = read_sites_file(path)
        except Exception as e:
            QMessageBox.critical(self, "Import failed", f"Could not read {os.path.basename(path)}:\n{e}")
            return
        sites, groups = data["sites"], data["site_groups"]
        if not sites and not groups:
            QMessageBox.information(self, "Nothing to import", "The file contains no sites.")
            return
        if QMessageBox.question(
                self, "Import sites",
                f"Import {len(sites)} site(s) and {len(groups)} group(s) from {os.path.basename(path)}?\n\n"
                "Sites you already have (same host, port and username) are updated; the rest are added. "
                "Your saved passwords are kept when the file has none. Your current sites are backed "
                "up first, so this can be undone with “Restore from backup…”.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.selected_site is not None:
            self._save_current_site()
        try:
            c = self.cfg.import_sites(sites, groups)
        except Exception as e:
            QMessageBox.critical(self, "Import failed", str(e))
            return
        self._ensure_groups()
        self._update_folder_combobox()
        self._load_sites_list()
        missing_keys = sorted({
            p for s in sites for p in (s.get("key_path"), s.get("jump_key_path"))
            if p and not os.path.exists(os.path.expanduser(p))
        })
        msg = (f"{c['added']} new site(s), {c['updated']} updated, "
               f"{c['unchanged']} already up to date.")
        if missing_keys:
            msg += ("\n\nThese SSH key files are not on this computer; copy them over or pick "
                    "other keys in the sites:\n" + "\n".join(missing_keys[:8]))
            if len(missing_keys) > 8:
                msg += f"\n… and {len(missing_keys) - 8} more"
        QMessageBox.information(self, "Import finished", msg)

    def _import_from_filezilla(self):
        from nodehop.config import _site_match_key, parse_filezilla_sites
        fz_sites = parse_filezilla_sites()
        if not fz_sites:
            QMessageBox.information(self, "Notice", "No saved sites of another SFTP client were found on this computer.")
            return

        added = updated = 0
        self.cfg.undismiss_imported([fz["id"] for fz in fz_sites])  # imported on purpose now
        for fz in fz_sites:
            existing = (next((x for x in self.cfg.sites if x.get("id") == fz.get("id")), None)
                        or next((x for x in self.cfg.sites
                                 if _site_match_key(x) == _site_match_key(fz)), None))
            if existing:
                # Never overwrite a site switched to SSH key authentication
                if fz.get("password") and existing.get("auth_type", "password") == "password":
                    if existing.get("password") != fz["password"]:
                        existing["password"] = fz["password"]
                        updated += 1
            else:
                self.cfg.sites.append(fz)
                added += 1
        self.cfg.save_sites(self.cfg.sites)
        self._load_sites_list()
        QMessageBox.information(
            self, "Import finished",
            f"Import finished: {added} new site(s), {updated} existing site(s) updated."
        )

    def _import_from_ssh_config(self):
        from nodehop.config import parse_ssh_config_sites
        from nodehop.sftp_engine import ssh_config_path
        sites = parse_ssh_config_sites()
        if not sites:
            QMessageBox.information(
                self, "Notice", f"No Host entries found in {ssh_config_path()}.")
            return
        added = 0
        for site in sites:
            if any(x.get("id") == site["id"] or
                   (x.get("host") == site["host"] and x.get("username") == site["username"])
                   for x in self.cfg.sites):
                continue
            self.cfg.sites.append(site)
            added += 1
        if added:
            groups = self.cfg.settings.get("site_groups") or []
            if "SSH config" not in groups:
                groups.append("SSH config")
                self.cfg.settings["site_groups"] = groups
                self.cfg.save_settings()
        self.cfg.save_sites(self.cfg.sites)
        self._load_sites_list()
        QMessageBox.information(
            self, "Import finished",
            f"~/.ssh/config import finished: {added} new site(s), "
            f"{len(sites) - added} already present.")

    def _test_connection(self):
        if self._testing:
            return
        data = self._get_form_site_data()
        self.lbl_status.setText("Testing connection…")
        self.btn_test.setEnabled(False)
        self._testing = True
        run_async(_test_connection_job, data,
                  on_result=lambda res: self._on_test_finished(*res),
                  on_error=lambda msg: self._on_test_finished(False, msg),
                  owner=self)

    def _on_test_finished(self, success: bool, message: str):
        self._testing = False
        self.btn_test.setEnabled(self.selected_site is not None)
        if not self.isVisible():
            return  # dialog was closed while the test was running
        if success:
            self.lbl_status.setText("Connection successful.")
            QMessageBox.information(self, "Connection successful", message)
        else:
            self.lbl_status.setText("Connection failed.")
            QMessageBox.critical(self, "Connection error", message)

    def _connect_site(self):
        if not self.edit_host.text().strip() or not self.edit_user.text().strip():
            QMessageBox.warning(self, "Missing information", "Enter at least a host and a username.")
            return
        self._save_current_site()
        self.target_site_to_connect = self._get_form_site_data()
        self.connect_requested = True
        self.accept()


class RestoreBackupDialog(QDialog):
    """Lists the automatic backups of sites + groups; shows what each one contains."""

    def __init__(self, backups: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Restore sites from backup")
        self.resize(640, 420)
        self.backups = backups
        self.selected: Optional[Dict[str, Any]] = None

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Backups are made automatically whenever sites or groups change (newest first)."))
        row = QHBoxLayout()
        self.list = QListWidget()
        for b in backups:
            item = QListWidgetItem(f"{b['saved_at']}   ·   {len(b['sites'])} sites, {len(b['site_groups'])} groups")
            self.list.addItem(item)
        row.addWidget(self.list, 1)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        row.addWidget(self.preview, 1)
        lay.addLayout(row, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.btn_ok = buttons.addButton("Restore", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        self.list.currentRowChanged.connect(self._show)
        self.list.itemDoubleClicked.connect(lambda *_: self._accept())
        self.list.setCurrentRow(0)

    def _show(self, row: int):
        if row < 0:
            self.preview.clear()
            return
        b = self.backups[row]
        by_group: Dict[str, List[str]] = {}
        for s in b["sites"]:
            folder = s.get("folder") if isinstance(s.get("folder"), str) else ""
            by_group.setdefault(folder or "(no group)", []).append(s.get("name") or s.get("host") or "?")
        for g in b["site_groups"]:
            by_group.setdefault(g, [])
        lines = []
        for g in sorted(by_group, key=lambda x: (x == "(no group)", x.lower())):
            lines.append(f"{g}/")
            lines.extend(f"    {n}" for n in by_group[g])
        self.preview.setPlainText("\n".join(lines))

    def _accept(self):
        row = self.list.currentRow()
        if row >= 0:
            self.selected = self.backups[row]
            self.accept()
