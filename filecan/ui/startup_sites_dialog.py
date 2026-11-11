"""Pick which saved sites NodeHop connects to by itself at launch (each in its own tab)."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout
)

from filecan.ui import icons, theme


class StartupSitesDialog(QDialog):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.cfg = config_manager
        self.setWindowTitle("Startup connections")
        self.resize(460, 440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        title = QLabel("Open at startup")
        title.setObjectName("paneTitle")
        hint = QLabel("Checked sites are connected automatically when NodeHop starts, each in its own tab.")
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(hint)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(True)
        pal = theme.current()
        for site in self.cfg.sites:
            folder = site.get("folder") if isinstance(site.get("folder"), str) else ""
            label = f"{folder} / {site.get('name', 'Unnamed')}" if folder else site.get("name", "Unnamed")
            it = QListWidgetItem(icons.icon("route" if site.get("use_jump") else "server", pal["accent"]), label)
            it.setToolTip(f"{site.get('username', '')}@{site.get('host', '')}")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if site.get("open_at_startup") else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, site.get("id"))
            self.list.addItem(it)
        lay.addWidget(self.list, 1)

        if not self.cfg.sites:
            empty = QLabel("No saved sites yet. Add them in Site Manager first.")
            empty.setObjectName("mutedLabel")
            lay.addWidget(empty)

        quick = QHBoxLayout()
        b_all = QPushButton("Select all")
        b_all.setObjectName("ghostBtn")
        b_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        b_none = QPushButton("Clear")
        b_none.setObjectName("ghostBtn")
        b_none.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        quick.addWidget(b_all)
        quick.addWidget(b_none)
        quick.addStretch()
        lay.addLayout(quick)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _set_all(self, state):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(state)

    def selected_ids(self):
        return {self.list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.CheckState.Checked}

    def _save(self):
        chosen = self.selected_ids()
        for site in self.cfg.sites:
            site["open_at_startup"] = site.get("id") in chosen
        self.cfg.save_sites(self.cfg.sites)
        self.accept()
