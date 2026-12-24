"""
NodeHop Interactive Hands-On Onboarding Tutorial (13 Steps).

Highlights real UI controls with a click-through pulsing spotlight ring, guides
first-time users to try NodeHop's features and HPC conveniences live, adapts to
light/dark themes and daily accent colors, and can be replayed anytime from
Help -> Interactive Tutorial (F1).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QTextEdit, QToolButton,
    QVBoxLayout, QWidget,
)

from nodehop.ui import icons, theme

CARD_WIDTH = 376
WELCOME_WIDTH = 372
RING_GLOW_PAD = 12
RING_TARGET_PAD = 5
EDGE_MARGIN = 16


@dataclass
class TourStep:
    id: str
    title: str
    desc: str
    action: str
    after_desc: str
    target_fn: Callable[[object], Optional[Tuple[QWidget, QRect]]]
    interact_widgets_fn: Optional[Callable[[object], List[QWidget]]] = None
    interact_check_fn: Optional[Callable[[object], bool]] = None
    placement: str = "below"  # preferred side: below | above | right | left
    quick_label: Optional[str] = None
    quick_run: Optional[Callable[[object], None]] = None
    keep_quick_when_done: bool = False
    is_final: bool = False


def _widget_rect_in_window(mw: QWidget, widget: Optional[QWidget]) -> Optional[Tuple[QWidget, QRect]]:
    if widget is None or not widget.isVisible():
        return None
    if widget.width() <= 2 or widget.height() <= 2:
        return None
    tl = mw.mapFromGlobal(widget.mapToGlobal(QPoint(0, 0)))
    return widget, QRect(tl, widget.size())


def _union_rect_in_window(mw: QWidget, widgets: List[Optional[QWidget]]) -> Optional[Tuple[QWidget, QRect]]:
    first: Optional[QWidget] = None
    combined: Optional[QRect] = None
    for w in widgets:
        res = _widget_rect_in_window(mw, w)
        if res is None:
            continue
        ww, rect = res
        if first is None:
            first = ww
            combined = QRect(rect)
        else:
            combined = combined.united(rect)
    if first is None or combined is None:
        return None
    return first, combined


def _tab_rects_in_window(mw: QWidget, tab_widget, indices: List[int]) -> Optional[Tuple[QWidget, QRect]]:
    if tab_widget is None or not tab_widget.isVisible():
        return None
    bar = tab_widget.tabBar()
    if bar is None or not bar.isVisible():
        return None
    combined: Optional[QRect] = None
    for idx in indices:
        if 0 <= idx < bar.count():
            r = bar.tabRect(idx)
            if r.width() > 2 and r.height() > 2:
                tl = mw.mapFromGlobal(bar.mapToGlobal(r.topLeft()))
                mapped = QRect(tl, r.size())
                combined = mapped if combined is None else combined.united(mapped)
    if combined is None:
        return None
    return bar, combined


def _active_left_pane(mw):
    return mw.session.left_pane


def _build_steps() -> List[TourStep]:
    def _left_other_btn(mw):
        s = mw.session
        if s.uses_host:
            return getattr(s.host_pane, "btn_back_local", None)
        return getattr(s.local_pane, "btn_other_host", None)

    def _sync_target(mw):
        s = mw.session
        if s.conn.is_connected:
            return _union_rect_in_window(mw, [s.remote_pane.btn_open_ssh_terminal, s.remote_pane.btn_terminal_sync])
        lp = s.local_pane
        return _union_rect_in_window(mw, [lp.btn_open_fm, lp.btn_sync])

    def _sync_interact_widgets(mw):
        s = mw.session
        out = [s.remote_pane.btn_terminal_sync, s.remote_pane.btn_open_ssh_terminal]
        if not s.uses_host:
            out.extend([s.local_pane.btn_sync, s.local_pane.btn_open_fm])
        return [w for w in out if w is not None]

    def _toggle_filter(mw):
        pane = _active_left_pane(mw)
        if not pane.filter_container.isVisible():
            pane._toggle_filter_bar()
        else:
            pane.filter_edit.setFocus()

    def _switch_bottom_tab(mw, idx: int):
        tw = mw.session.transfer_widget
        if 0 <= idx < tw.tabs.count():
            tw.tabs.setCurrentIndex(idx)

    def _view_menu_target(mw):
        mb = mw.menuBar() if hasattr(mw, "menuBar") else None
        vm = getattr(mw, "view_menu", None)
        if mb is not None and vm is not None and mb.isVisible() and not mb.isNativeMenuBar():
            r = mb.actionGeometry(vm.menuAction())
            if r.width() > 2 and r.height() > 2:
                tl = mw.mapFromGlobal(mb.mapToGlobal(r.topLeft()))
                return mb, QRect(tl, r.size())
        return _widget_rect_in_window(mw, getattr(mw, "brand_box", None))

    def _cycle_accent(mw):
        keys = list(theme.ACCENTS.keys())
        cur = theme.current().get("accent_name")
        nxt = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
        mw.set_accent(nxt)

    return [
        TourStep(
            id="site_manager",
            title="Site Manager & Multi-Hop Jump Hosts",
            desc=(
                "Welcome to NodeHop! Save direct clusters, multi-hop SSH Jump Host (ProxyJump) "
                "profiles, and folder groups here. You "
                "can export/import profiles or auto-connect favorites via File → Startup connections…"
            ),
            action=(
                "Click Site Manager (or press Ctrl+S) to explore saved clusters, Jump Host setup, "
                "and automatic backups — or click Next to continue."
            ),
            after_desc=(
                "Great! Transfers through a Jump Host stream purely in memory and never touch "
                "the intermediate computer's disk."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, mw.btn_site_manager),
            interact_widgets_fn=lambda mw: [mw.btn_site_manager],
            placement="below",
        ),
        TourStep(
            id="session_tabs",
            title="Multi-Server Connection Tabs",
            desc=(
                "Work on several clusters side by side. Every connection tab is an independent "
                "workspace with its own local & remote panes, transfer queue, SSH terminal, "
                "SLURM job monitor, and auto-reconnect watchdog."
            ),
            action=(
                "Click the + button (or press Ctrl+Shift+T) whenever you want another tab "
                "(close with Ctrl+W). Connecting to a second cluster from Site Manager opens a new tab automatically."
            ),
            after_desc=(
                "Handy! Each tab keeps its own folders, transfer history, and active shell without mixing servers."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, mw.btn_new_tab),
            interact_widgets_fn=lambda mw: [mw.btn_new_tab, mw.session_tabs.tabBar()],
            placement="below",
        ),
        TourStep(
            id="dual_pane",
            title="Dual-Pane Browser & Drag-and-Drop",
            desc=(
                "Your computer is on the left and the remote cluster is on the right. Drag & drop "
                "files between panes (or straight from your desktop file manager), or copy/paste "
                "across panes with Ctrl+C / Ctrl+V. The pinned '..' row stays at the top while scrolling."
            ),
            action=(
                "Click inside the left file pane (or double-click a folder) to browse — "
                "right-click any item for full file actions."
            ),
            after_desc=(
                "Tip: Folders auto-refresh on both sides as files arrive or change "
                "(toggle anytime in View → Auto-refresh folders)."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, mw.session.left_stack),
            interact_widgets_fn=lambda mw: [mw.session.left_pane.table, mw.session.left_pane.table.viewport()],
            placement="right",
        ),
        TourStep(
            id="server_to_server",
            title="Server-to-Server Copy (Left-Side Plug)",
            desc=(
                "Need to move data between two clusters or a lab PC? Mount a second remote "
                "computer right on the left side instead of this computer. When possible, NodeHop "
                "copies directly server-to-server using SSH agent forwarding — otherwise it relays in memory."
            ),
            action=(
                "Click the Plug icon on the left pane header to inspect the server picker menu "
                "(press Esc to dismiss)."
            ),
            after_desc=(
                "Awesome! While another computer is mounted on the left, the SSH Terminal and "
                "SLURM Jobs tabs automatically let you switch between both servers."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, _left_other_btn(mw)),
            interact_widgets_fn=lambda mw: [w for w in [_left_other_btn(mw)] if w is not None],
            placement="below",
        ),
        TourStep(
            id="breadcrumbs_bookmarks",
            title="Clickable Breadcrumbs & Per-Server Bookmarks",
            desc=(
                "Click any folder segment in the path bar to jump up, drop files directly onto "
                "a parent segment, or press Ctrl+Shift+L to type a path. Save favorite directories "
                "with Bookmarks (Ctrl+B) — remote bookmarks are kept separately per server."
            ),
            action=(
                "Click the Bookmark icon (or press Ctrl+B) to open the bookmarks menu, "
                "or click a segment in the path bar."
            ),
            after_desc=(
                "Pro tip: Ctrl+B works from anywhere in the window (except inside the SSH terminal) "
                "and opens bookmarks for whichever pane you used last."
            ),
            target_fn=lambda mw: _union_rect_in_window(
                mw, [_active_left_pane(mw).path_bar, _active_left_pane(mw).btn_bookmark]
            ),
            interact_widgets_fn=lambda mw: [
                _active_left_pane(mw).btn_bookmark,
                _active_left_pane(mw).path_bar,
            ],
            placement="below",
        ),
        TourStep(
            id="quick_filter",
            title="Search in All Subfolders (Ctrl+F)",
            desc=(
                "Navigating a cluster directory packed with hundreds of simulation outputs? "
                "Type part of a name: the open folder is narrowed at once, then everything in its subfolders is found too."
            ),
            action=(
                "Click the Search icon (or press Ctrl+F inside a pane) to open the search bar — "
                "or press the quick button below."
            ),
            after_desc=(
                "Nice! Select a folder first to search only in that one (and its subfolders). Press Esc "
                "to clear and close the search bar."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, _active_left_pane(mw).btn_filter_toggle),
            interact_widgets_fn=lambda mw: [_active_left_pane(mw).btn_filter_toggle],
            interact_check_fn=lambda mw: _active_left_pane(mw).filter_container.isVisible(),
            placement="below",
            quick_label="⚡ Open Search Bar",
            quick_run=_toggle_filter,
        ),
        TourStep(
            id="edit_quicklook",
            title="In-Place Editor (F4), Quick Look (Space) & Live Logs",
            desc=(
                "Inspect and edit files on the cluster without manual downloading:\n"
                "• F4 / Ctrl+E: In-place editor with syntax highlighting (Python, Bash/SLURM, C/C++, Fortran, JSON, YAML, Markdown) & Ctrl+S direct save.\n"
                "• Space: Instant Quick Look for images (zoom/fit), CSV/TSV tables (sort & search) and text files of any size (whole, head or tail).\n"
                "• Right-click: Stream remote logs live (tail -f) or compress/extract .tar.gz & .zip in place."
            ),
            action=(
                "Click inside the Remote pane to focus it — once connected to a server, "
                "select any file and press F4 or Space."
            ),
            after_desc=(
                "Tip: Press F2 to rename, Ctrl+Shift+N for a new folder, Ctrl+Alt+N for a new file, "
                "and Ctrl+H to toggle hidden dotfiles."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, mw.session.remote_pane),
            interact_widgets_fn=lambda mw: [
                mw.session.remote_pane,
                mw.session.remote_pane.table,
                mw.session.remote_pane.table.viewport(),
                mw.session.remote_pane.empty_widget,
            ],
            placement="left",
        ),
        TourStep(
            id="folder_sync",
            title="Terminal & File Manager Sync (Ctrl+G / Ctrl+L)",
            desc=(
                "Jump straight to where you are already working without typing deep paths:\n"
                "• Remote (Ctrl+G): Jump to your open SSH terminal's current folder on the cluster "
                "(cycles if multiple terminals are open), or launch a desktop SSH terminal right here.\n"
                "• Local (Ctrl+L): Jump to the folder open in your desktop file manager."
            ),
            action=(
                "Click the highlighted Compass / Open-Folder icons (or press Ctrl+L / Ctrl+G) "
                "to try instant folder synchronization."
            ),
            after_desc=(
                "A huge time saver when jumping between deep /scratch simulation folders and your shell!"
            ),
            target_fn=_sync_target,
            interact_widgets_fn=_sync_interact_widgets,
            placement="below",
        ),
        TourStep(
            id="transfers",
            title="Resumable Transfers & Activity Log",
            desc=(
                "Uploads, downloads, and server-side operations (compress, extract, delete, copy) "
                "run in the background with live progress, speed, and ETA. Large files (≥ 100 MB) "
                "transfer exclusively for peak speed; small files batch up to 10 in parallel, "
                "and interrupted transfers automatically resume from their offset."
            ),
            action=(
                "Click the Transfers or Activity log tab below — or use the quick button to inspect the Activity log."
            ),
            after_desc=(
                "Tip: On the Transfers tab, right-click any row to retry or cancel it, and use the "
                "corner buttons to clear finished transfers in one click."
            ),
            target_fn=lambda mw: _tab_rects_in_window(mw, mw.session.transfer_widget.tabs, [0, 1]),
            interact_widgets_fn=lambda mw: [mw.session.transfer_widget.tabs.tabBar()],
            interact_check_fn=lambda mw: mw.session.transfer_widget.tabs.currentIndex() == 1,
            placement="above",
            quick_label="⚡ View Activity Log",
            quick_run=lambda mw: _switch_bottom_tab(mw, 1),
        ),
        TourStep(
            id="ssh_terminal",
            title="Built-In Interactive SSH & Local Terminal",
            desc=(
                "Run commands right inside NodeHop. The embedded terminal supports your remote cluster, "
                "a mounted left-side computer, and a local shell on this machine — all switchable in one tab, "
                "with customizable color schemes (View → Terminal colors)."
            ),
            action=(
                "Click the highlighted SSH Terminal tab below — or press the quick button to open it."
            ),
            after_desc=(
                "Great! While the terminal has focus, shortcuts like Ctrl+W, Ctrl+L, and Ctrl+B "
                "pass straight to your shell."
            ),
            target_fn=lambda mw: _tab_rects_in_window(mw, mw.session.transfer_widget.tabs, [2]),
            interact_check_fn=lambda mw: mw.session.transfer_widget.tabs.currentIndex() == 2,
            placement="above",
            quick_label="⚡ Open SSH Terminal",
            quick_run=lambda mw: _switch_bottom_tab(mw, 2),
        ),
        TourStep(
            id="slurm_hpc",
            title="Live SLURM Jobs, Notifications & HPC Console (Ctrl+T)",
            desc=(
                "Monitor active squeue jobs live, view scontrol details, right-click any job to jump "
                "straight to its working directory or open a terminal there, and get in-window toast "
                "notifications when jobs start or finish (including away reports, saved in the header Bell history). "
                "Use the top-right CPU icon (Ctrl+T) for quick sinfo, nvidia-smi, and df -h snapshots."
            ),
            action=(
                "Click the highlighted SLURM Jobs tab below (or press the quick button) to preview the monitor."
            ),
            after_desc=(
                "Tip: Once connected, click the remote disk quota indicator in the bottom-right status bar "
                "anytime to inspect full cluster storage usage."
            ),
            target_fn=lambda mw: _tab_rects_in_window(mw, mw.session.transfer_widget.tabs, [3]),
            interact_check_fn=lambda mw: mw.session.transfer_widget.tabs.currentIndex() == 3,
            placement="above",
            quick_label="⚡ Open SLURM Jobs",
            quick_run=lambda mw: _switch_bottom_tab(mw, 3),
        ),
        TourStep(
            id="colors",
            title="Custom Accent Colors & Terminal Palettes",
            desc=(
                "Personalize NodeHop's colors anytime! Open View → Accent color to choose from "
                "10 accent colors (Red, Orange, Amber, Green, Teal, Blue, Indigo, Violet, Pink, Graphite) "
                "or keep 'Different every day' so the interface and launcher icon refresh each weekday. "
                "You can also style the SSH terminal separately via View → Terminal colors."
            ),
            action=(
                "Click View → Accent color in the menu bar — or press the button below to preview "
                "different accent colors live!"
            ),
            after_desc=(
                "Nice! Accent colors update the logo, folder icons, buttons, and highlights live. "
                "Pick any favorite or restore 'Different every day' anytime under View → Accent color."
            ),
            target_fn=_view_menu_target,
            interact_widgets_fn=lambda mw: [w for w in [mw.menuBar(), getattr(mw, "brand_box", None)] if w is not None],
            placement="below",
            quick_label="🎨 Try Next Accent Color",
            quick_run=_cycle_accent,
            keep_quick_when_done=True,
        ),
        TourStep(
            id="themes_finish",
            title="Light / Dark Theme & Essential Shortcuts (F1)",
            desc=(
                "Switch between crisp Light and Dark modes anytime with one click (or from the View menu).\n"
                "Shortcuts: Ctrl+S (Sites) · Ctrl+B (Bookmarks) · Ctrl+F (Search) · F4 (Edit) · "
                "Space (Quick Look) · Ctrl+G / Ctrl+L (Sync) · Ctrl+T (HPC) · F5 (Refresh) · F1 (Tour)."
            ),
            action=(
                "Click the Theme icon in the header (or the quick button below) to toggle Light / Dark mode!"
            ),
            after_desc=(
                "You're all set! Replay this interactive tour anytime from Help → Interactive Tutorial (F1)."
            ),
            target_fn=lambda mw: _widget_rect_in_window(mw, mw.btn_theme),
            interact_widgets_fn=lambda mw: [mw.btn_theme],
            placement="below",
            quick_label="⚡ Toggle Light / Dark",
            quick_run=lambda mw: mw._toggle_theme(),
            keep_quick_when_done=True,
            is_final=True,
        ),
    ]


class SpotlightRing(QWidget):
    """Click-through pulsing rounded spotlight ring drawn around the active target."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._phase = 0.0
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def set_target_rect(self, rect: QRect):
        """Position the ring around ``rect`` (in parent coordinates) with padding for glow."""
        parent_rect = self.parentWidget().rect() if self.parentWidget() else rect
        safe_inner = parent_rect.adjusted(2, 2, -2, -2)
        # Keep symmetric vertical/horizontal padding when the target sits near a window edge
        # (e.g. QMenuBar items at y=2) so the ring stays centered on the target instead of shifting.
        pad_x = min(
            RING_TARGET_PAD,
            max(0, rect.left() - safe_inner.left()),
            max(0, safe_inner.right() - rect.right()),
        )
        pad_y = min(
            RING_TARGET_PAD,
            max(0, rect.top() - safe_inner.top()),
            max(0, safe_inner.bottom() - rect.bottom()),
        )
        ring_in_parent = rect.adjusted(-pad_x, -pad_y, pad_x, pad_y).intersected(safe_inner)
        outer = ring_in_parent.adjusted(
            -RING_GLOW_PAD, -RING_GLOW_PAD, RING_GLOW_PAD, RING_GLOW_PAD
        ).intersected(parent_rect)
        if outer.width() < 12 or outer.height() < 12 or ring_in_parent.width() < 6 or ring_in_parent.height() < 6:
            self.hide()
            return
        self.setGeometry(outer)
        self._inner_offset = ring_in_parent.translated(-outer.topLeft())
        if not self.isVisible():
            self._t0 = time.monotonic()
            self.show()
        if not self._timer.isActive():
            self._timer.start()
        self.raise_()
        self.update()

    def stop(self):
        self._timer.stop()
        self.hide()

    def _tick(self):
        elapsed = time.monotonic() - self._t0
        # 1.8 s smooth pulse matching Latix's onboarding ring
        self._phase = 0.5 + 0.5 * math.sin((elapsed / 1.8) * 2.0 * math.pi)
        self.update()

    def paintEvent(self, _event):
        inner = getattr(self, "_inner_offset", None)
        if inner is None or inner.width() < 6 or inner.height() < 6:
            return
        pal = theme.current()
        accent = QColor(pal["accent"])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Outer pulsing glow halos
        glow_expand = 2.0 + 4.5 * self._phase
        outer_glow = QColor(accent)
        outer_glow.setAlpha(int(36 + 34 * self._phase))
        pen_outer = QPen(outer_glow, 4.5 + 2.0 * self._phase)
        pen_outer.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen_outer)
        p.setBrush(Qt.BrushStyle.NoBrush)
        r_glow = QRectF(inner).adjusted(-glow_expand * 0.45, -glow_expand * 0.45,
                                        glow_expand * 0.45, glow_expand * 0.45)
        r_glow = r_glow.intersected(QRectF(self.rect()).adjusted(2.5, 2.5, -2.5, -2.5))
        p.drawRoundedRect(r_glow, 12.0, 12.0)

        # Inner crisp accent ring
        mid_glow = QColor(accent)
        mid_glow.setAlpha(int(95 + 65 * self._phase))
        p.setPen(QPen(mid_glow, 3.5))
        p.drawRoundedRect(QRectF(inner), 10.0, 10.0)

        p.setPen(QPen(accent, 2.2))
        p.drawRoundedRect(QRectF(inner), 10.0, 10.0)
        p.end()


def _card_height(card: QWidget, width: int) -> int:
    if card.layout() is not None:
        card.layout().activate()
    h = card.heightForWidth(width) if card.hasHeightForWidth() else -1
    return max(h, card.sizeHint().height(), card.minimumSizeHint().height())


def _attach_card_shadow(widget: QWidget):
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(30)
    shadow.setOffset(0, 6)
    shadow.setColor(QColor(0, 0, 0, 85))
    widget.setGraphicsEffect(shadow)


class WelcomeCard(QFrame):
    """First-run welcome prompt floating cleanly in the bottom-right corner."""
    start_clicked = pyqtSignal()
    skip_clicked = pyqtSignal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("tourWelcomeCard")
        self.setFixedWidth(WELCOME_WIDTH)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        _attach_card_shadow(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 15)
        lay.setSpacing(8)

        self.lbl_badge = QLabel("✦ NODEHOP")
        self.lbl_badge.setObjectName("tourBadge")
        lay.addWidget(self.lbl_badge)

        self.lbl_title = QLabel("Welcome to NodeHop!")
        self.lbl_title.setObjectName("tourTitle")
        self.lbl_title.setWordWrap(True)
        lay.addWidget(self.lbl_title)

        self.lbl_desc = QLabel(
            "Would you like to take a quick 2-minute interactive hands-on tour of "
            "NodeHop's features, shortcuts, and HPC conveniences?"
        )
        self.lbl_desc.setObjectName("tourDesc")
        self.lbl_desc.setWordWrap(True)
        lay.addWidget(self.lbl_desc)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()

        self.btn_skip = QPushButton("Not Now")
        self.btn_skip.setObjectName("tourGhostBtn")
        self.btn_skip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_skip.clicked.connect(self.skip_clicked.emit)
        btn_row.addWidget(self.btn_skip)

        self.btn_start = QPushButton("▶  Start Interactive Tour")
        self.btn_start.setObjectName("tourPrimaryBtn")
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.clicked.connect(self.start_clicked.emit)
        btn_row.addWidget(self.btn_start)
        lay.addLayout(btn_row)

        self.lbl_hint = QLabel("Replay anytime from Help → Interactive Tutorial or by pressing F1.")
        self.lbl_hint.setObjectName("tourHint")
        self.lbl_hint.setWordWrap(True)
        lay.addWidget(self.lbl_hint)

        self.apply_theme(theme.current())

    def apply_theme(self, pal: dict):
        self.setStyleSheet(f"""
            QFrame#tourWelcomeCard {{
                background-color: {pal['surface']};
                border: 1px solid {pal['border_strong']};
                border-radius: 14px;
            }}
            QLabel#tourBadge {{
                color: {pal['accent']};
                font-size: 11px;
                font-weight: 800;
                letter-spacing: 0.8px;
                background: transparent;
            }}
            QLabel#tourTitle {{
                color: {pal['text']};
                font-size: 15px;
                font-weight: 700;
                background: transparent;
            }}
            QLabel#tourDesc {{
                color: {pal['text_muted']};
                font-size: 12px;
                line-height: 1.45;
                background: transparent;
            }}
            QLabel#tourHint {{
                color: {pal['text_faint']};
                font-size: 11px;
                background: transparent;
            }}
            QPushButton#tourGhostBtn {{
                background: transparent;
                color: {pal['text_muted']};
                border: 1px solid {pal['border_strong']};
                border-radius: 8px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#tourGhostBtn:hover {{
                background-color: {pal['surface_hover']};
                color: {pal['text']};
            }}
            QPushButton#tourPrimaryBtn {{
                background-color: {pal['accent']};
                color: {pal['accent_text']};
                border: 1px solid {pal['accent']};
                border-radius: 8px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#tourPrimaryBtn:hover {{
                background-color: {pal['accent_hover']};
                border-color: {pal['accent_hover']};
            }}
        """)


class _StepProgressBar(QWidget):
    """Slim rounded progress track rendered in the active accent color."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fraction = 0.0
        self.setFixedHeight(4)

    def set_fraction(self, fraction: float):
        self._fraction = max(0.0, min(1.0, fraction))
        self.update()

    def paintEvent(self, _event):
        pal = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QPainterPath()
        track.addRoundedRect(QRectF(self.rect()), 2.0, 2.0)
        p.fillPath(track, QColor(pal["surface_hover"]))
        if self._fraction > 0:
            w = max(4.0, self.width() * self._fraction)
            fill = QPainterPath()
            fill.addRoundedRect(QRectF(0.0, 0.0, w, float(self.height())), 2.0, 2.0)
            p.fillPath(fill, QColor(pal["accent"]))
        p.end()


class TourCard(QFrame):
    """Floating step card displaying title, description, live action callout, and navigation."""
    prev_clicked = pyqtSignal()
    next_clicked = pyqtSignal()
    skip_clicked = pyqtSignal()
    quick_clicked = pyqtSignal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("tourStepCard")
        self.setFixedWidth(CARD_WIDTH)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        _attach_card_shadow(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        # Header: step pill + close button
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        self.lbl_pill = QLabel("Step 1 / 12")
        self.lbl_pill.setObjectName("tourPill")
        head.addWidget(self.lbl_pill)
        head.addStretch()

        self.btn_close = QToolButton()
        self.btn_close.setObjectName("tourCloseBtn")
        self.btn_close.setToolTip("Close tour (Esc)")
        self.btn_close.setIconSize(QSize(14, 14))
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.skip_clicked.emit)
        head.addWidget(self.btn_close)
        lay.addLayout(head)

        # Progress bar
        self.progress = _StepProgressBar(self)
        lay.addWidget(self.progress)

        # Title & description
        self.lbl_title = QLabel("")
        self.lbl_title.setObjectName("tourTitle")
        self.lbl_title.setWordWrap(True)
        lay.addWidget(self.lbl_title)

        self.lbl_desc = QLabel("")
        self.lbl_desc.setObjectName("tourDesc")
        self.lbl_desc.setWordWrap(True)
        lay.addWidget(self.lbl_desc)

        # Action callout box
        self.action_frame = QFrame()
        self.action_frame.setObjectName("tourActionBox")
        self.action_frame.setProperty("done", False)
        al = QVBoxLayout(self.action_frame)
        al.setContentsMargins(10, 8, 10, 8)
        al.setSpacing(7)

        self.lbl_action = QLabel("")
        self.lbl_action.setObjectName("tourActionText")
        self.lbl_action.setWordWrap(True)
        al.addWidget(self.lbl_action)

        quick_row = QHBoxLayout()
        quick_row.setContentsMargins(0, 0, 0, 0)
        self.btn_quick = QPushButton("")
        self.btn_quick.setObjectName("tourQuickBtn")
        self.btn_quick.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick.clicked.connect(self.quick_clicked.emit)
        self.btn_quick.hide()
        quick_row.addWidget(self.btn_quick)
        quick_row.addStretch()
        al.addLayout(quick_row)
        lay.addWidget(self.action_frame)

        # Footer: Skip | Back + Next
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 2, 0, 0)
        foot.setSpacing(6)

        self.btn_skip = QPushButton("Skip")
        self.btn_skip.setObjectName("tourGhostBtn")
        self.btn_skip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_skip.clicked.connect(self.skip_clicked.emit)
        foot.addWidget(self.btn_skip)
        foot.addStretch()

        self.btn_prev = QPushButton("← Back")
        self.btn_prev.setObjectName("tourGhostBtn")
        self.btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prev.clicked.connect(self.prev_clicked.emit)
        foot.addWidget(self.btn_prev)

        self.btn_next = QPushButton("Next →")
        self.btn_next.setObjectName("tourPrimaryBtn")
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.clicked.connect(self.next_clicked.emit)
        foot.addWidget(self.btn_next)
        lay.addLayout(foot)

        self._done_state = False
        self.apply_theme(theme.current())

    def set_step(self, step: TourStep, index: int, total: int, done: bool):
        self._done_state = done
        self.lbl_pill.setText(f"Step {index + 1} / {total}")
        self.progress.set_fraction((index + 1) / max(1, total))
        self.lbl_title.setText(step.title)
        self.lbl_desc.setText(step.desc)

        if done:
            self.lbl_action.setText(f"✓  {step.after_desc}")
        else:
            self.lbl_action.setText(f"👉  {step.action}")

        show_quick = bool(step.quick_label and step.quick_run is not None and (not done or step.keep_quick_when_done))
        if show_quick:
            self.btn_quick.setText(step.quick_label)
            self.btn_quick.show()
        else:
            self.btn_quick.hide()

        self.action_frame.setProperty("done", done)
        self.btn_prev.setEnabled(index > 0)
        if step.is_final:
            self.btn_next.setText("✓  Finish")
        else:
            self.btn_next.setText("Next Step →" if done else "Next →")

        self.apply_theme(theme.current())
        self.adjustSize()

    def apply_theme(self, pal: dict):
        done = getattr(self, "_done_state", False)
        action_bg = pal["success_soft"] if done else pal["accent_soft"]
        action_border = pal["success"] if done else pal["accent"]
        action_fg = pal["success"] if done else pal["text"]
        action_weight = "600" if done else "400"

        self.btn_close.setIcon(icons.icon("x", pal["text_muted"], 14))
        self.setStyleSheet(f"""
            QFrame#tourStepCard {{
                background-color: {pal['surface']};
                border: 1px solid {pal['border_strong']};
                border-radius: 14px;
            }}
            QLabel#tourPill {{
                background-color: {pal['accent_soft']};
                color: {pal['accent']};
                border-radius: 9px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: 700;
            }}
            QToolButton#tourCloseBtn {{
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 4px;
            }}
            QToolButton#tourCloseBtn:hover {{
                background-color: {pal['surface_hover']};
            }}
            QLabel#tourTitle {{
                color: {pal['text']};
                font-size: 14px;
                font-weight: 700;
                background: transparent;
            }}
            QLabel#tourDesc {{
                color: {pal['text_muted']};
                font-size: 12px;
                background: transparent;
            }}
            QFrame#tourActionBox {{
                background-color: {action_bg};
                border: 1px solid {action_border};
                border-radius: 9px;
            }}
            QLabel#tourActionText {{
                color: {action_fg};
                font-size: 12px;
                font-weight: {action_weight};
                background: transparent;
            }}
            QPushButton#tourQuickBtn {{
                background-color: {pal['surface']};
                color: {pal['accent']};
                border: 1px solid {pal['accent']};
                border-radius: 7px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: 700;
            }}
            QPushButton#tourQuickBtn:hover {{
                background-color: {pal['accent']};
                color: {pal['accent_text']};
            }}
            QPushButton#tourGhostBtn {{
                background: transparent;
                color: {pal['text_muted']};
                border: 1px solid {pal['border_strong']};
                border-radius: 8px;
                padding: 5px 11px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#tourGhostBtn:hover:enabled {{
                background-color: {pal['surface_hover']};
                color: {pal['text']};
            }}
            QPushButton#tourGhostBtn:disabled {{
                color: {pal['text_faint']};
                border-color: {pal['border']};
            }}
            QPushButton#tourPrimaryBtn {{
                background-color: {pal['accent']};
                color: {pal['accent_text']};
                border: 1px solid {pal['accent']};
                border-radius: 8px;
                padding: 5px 13px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#tourPrimaryBtn:hover {{
                background-color: {pal['accent_hover']};
                border-color: {pal['accent_hover']};
            }}
        """)
        self.progress.update()


class OnboardingTour(QObject):
    """
    Coordinates the first-run welcome card and the 12-step interactive hands-on tour
    inside ``MainWindow``.
    """
    finished = pyqtSignal()

    def __init__(self, main_window, on_mark_seen: Optional[Callable[[], None]] = None):
        super().__init__(main_window)
        self.mw = main_window
        self._on_mark_seen = on_mark_seen
        self._steps: List[TourStep] = []
        self._active = False
        self._step_index = 0
        self._completed: set[str] = set()

        self._welcome: Optional[WelcomeCard] = None
        self._ring: Optional[SpotlightRing] = None
        self._card: Optional[TourCard] = None

        self._last_target_rect: Optional[QRect] = None
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(180)
        self._sync_timer.timeout.connect(self._poll_state)

        self._app_filter_installed = False
        self.mw.installEventFilter(self)
        theme.manager.changed.connect(self._on_theme_changed)

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def step_index(self) -> int:
        return self._step_index

    @property
    def steps(self) -> List[TourStep]:
        return list(self._steps)

    # ------------------------------------------------------------------ welcome prompt
    def prompt_first_run(self):
        if self._active or self._welcome is not None:
            return
        card = WelcomeCard(self.mw)
        card.skip_clicked.connect(lambda: self._dismiss_welcome(mark_seen=True))
        card.start_clicked.connect(lambda: self.start(0))
        self._welcome = card
        self._position_welcome()
        card.show()
        card.raise_()

    def _dismiss_welcome(self, mark_seen: bool):
        if self._welcome is not None:
            w = self._welcome
            self._welcome = None
            w.hide()
            w.deleteLater()
        if mark_seen:
            self._notify_seen()

    def _position_welcome(self):
        if self._welcome is None:
            return
        safe = self._safe_bounds()
        w = self._welcome.width()
        h = _card_height(self._welcome, w)
        x = max(safe.left(), safe.right() - w + 1)
        y = max(safe.top(), safe.bottom() - h + 1)
        self._welcome.setGeometry(x, y, w, h)
        self._welcome.raise_()

    # ------------------------------------------------------------------ tour lifecycle
    def start(self, step_index: int = 0):
        self._dismiss_welcome(mark_seen=False)
        self._steps = _build_steps()
        self._completed = set()
        self._active = True
        self._step_index = max(0, min(step_index, len(self._steps) - 1))
        self._last_target_rect = None
        self._ensure_overlays()
        self._install_app_filter()
        self._sync_timer.start()
        self._render_step()

    def stop(self, mark_seen: bool = True):
        was_active = self._active
        self._active = False
        self._sync_timer.stop()
        self._remove_app_filter()
        self._dismiss_welcome(mark_seen=False)
        if self._ring is not None:
            self._ring.stop()
            self._ring.deleteLater()
            self._ring = None
        if self._card is not None:
            self._card.hide()
            self._card.deleteLater()
            self._card = None
        if mark_seen and (was_active or self._on_mark_seen is not None):
            self._notify_seen()

    def next(self):
        if not self._active:
            return
        if self._step_index >= len(self._steps) - 1:
            self.stop(mark_seen=True)
            toasts = getattr(self.mw, "toasts", None)
            if toasts is not None:
                toasts.show(
                    "Interactive tutorial completed",
                    "Replay anytime from Help → Interactive Tutorial (F1).",
                    level="success",
                    timeout_ms=5500,
                    record=False,
                )
            self.finished.emit()
            return
        self._step_index += 1
        self._last_target_rect = None
        self._render_step()

    def prev(self):
        if not self._active or self._step_index <= 0:
            return
        self._step_index -= 1
        self._last_target_rect = None
        self._render_step()

    def _notify_seen(self):
        if self._on_mark_seen is not None:
            try:
                self._on_mark_seen()
            except Exception:
                pass

    # ------------------------------------------------------------------ overlays
    def _ensure_overlays(self):
        if self._ring is None:
            self._ring = SpotlightRing(self.mw)
        if self._card is None:
            self._card = TourCard(self.mw)
            self._card.prev_clicked.connect(self.prev)
            self._card.next_clicked.connect(self.next)
            self._card.skip_clicked.connect(lambda: self.stop(mark_seen=True))
            self._card.quick_clicked.connect(self._run_quick_action)

    def _install_app_filter(self):
        if not self._app_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._app_filter_installed = True

    def _remove_app_filter(self):
        if self._app_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._app_filter_installed = False

    def _on_theme_changed(self, pal: dict):
        if self._welcome is not None:
            self._welcome.apply_theme(pal)
        if self._card is not None:
            self._card.apply_theme(pal)
            if self._active:
                self._position_current()
        if self._ring is not None and self._ring.isVisible():
            self._ring.update()

    # ------------------------------------------------------------------ rendering & interaction
    def _current_step(self) -> Optional[TourStep]:
        if not self._active or not (0 <= self._step_index < len(self._steps)):
            return None
        return self._steps[self._step_index]

    def _render_step(self):
        step = self._current_step()
        if step is None or self._card is None:
            return
        done = step.id in self._completed
        self._card.set_step(step, self._step_index, len(self._steps), done)
        self._card.show()
        self._position_current()
        QTimer.singleShot(0, self._position_current)

    def _run_quick_action(self):
        step = self._current_step()
        if step is None or step.quick_run is None:
            return
        try:
            step.quick_run(self.mw)
        except Exception:
            pass
        self._mark_current_interacted()

    def _mark_current_interacted(self):
        step = self._current_step()
        if step is None or step.id in self._completed:
            return
        self._completed.add(step.id)
        self._render_step()

    def _poll_state(self):
        if not self._active:
            return
        step = self._current_step()
        if step is None:
            return
        # Check live state-based completion (e.g. filter bar opened, tab switched)
        if step.id not in self._completed and step.interact_check_fn is not None:
            try:
                if step.interact_check_fn(self.mw):
                    self._mark_current_interacted()
                    return
            except Exception:
                pass
        # Keep ring & card synced if splitters or tabs moved
        res = self._resolve_target(step)
        rect = res[1] if res is not None else None
        if rect != self._last_target_rect:
            self._position_current()

    def _resolve_target(self, step: TourStep) -> Optional[Tuple[QWidget, QRect]]:
        try:
            return step.target_fn(self.mw)
        except Exception:
            return None

    def _safe_bounds(self) -> QRect:
        r = self.mw.rect()
        top = EDGE_MARGIN
        mb = self.mw.menuBar() if hasattr(self.mw, "menuBar") else None
        if mb is not None and mb.isVisible():
            top = max(top, mb.height() + 8)
        bottom = r.height() - EDGE_MARGIN
        sb = self.mw.statusBar() if hasattr(self.mw, "statusBar") else None
        if sb is not None and sb.isVisible():
            bottom = min(bottom, r.height() - sb.height() - EDGE_MARGIN)
        left = EDGE_MARGIN
        right = max(left + 200, r.width() - EDGE_MARGIN)
        bottom = max(top + 140, bottom)
        return QRect(left, top, right - left, bottom - top)

    def _position_current(self):
        if not self._active or self._ring is None or self._card is None:
            return
        step = self._current_step()
        if step is None:
            return
        safe = self._safe_bounds()
        cw = self._card.width()
        ch = max(180, _card_height(self._card, cw))

        res = self._resolve_target(step)
        if res is not None:
            _widget, target_rect = res
            self._last_target_rect = QRect(target_rect)
            self._ring.set_target_rect(target_rect)
            card_pos = self._choose_card_position(target_rect, cw, ch, safe, step.placement)
        else:
            self._last_target_rect = None
            self._ring.stop()
            card_pos = QPoint(
                safe.left() + max(0, (safe.width() - cw) // 2),
                safe.bottom() - ch,
            )

        self._card.setGeometry(card_pos.x(), card_pos.y(), cw, ch)
        if self._ring.isVisible():
            self._ring.raise_()
        self._card.raise_()

    def _choose_card_position(self, target: QRect, cw: int, ch: int, safe: QRect, preferred: str) -> QPoint:
        gap = 18
        padded_target = target.adjusted(-RING_TARGET_PAD - 2, -RING_TARGET_PAD - 2,
                                        RING_TARGET_PAD + 2, RING_TARGET_PAD + 2)

        def clamp_x(x: int) -> int:
            return max(safe.left(), min(safe.right() - cw + 1, x))

        def clamp_y(y: int) -> int:
            return max(safe.top(), min(safe.bottom() - ch + 1, y))

        center_x = target.center().x() - cw // 2
        center_y = target.center().y() - ch // 2

        candidates = {
            "below": QPoint(clamp_x(center_x), target.bottom() + gap),
            "above": QPoint(clamp_x(center_x), target.top() - gap - ch),
            "right": QPoint(target.right() + gap, clamp_y(center_y)),
            "left": QPoint(target.left() - gap - cw, clamp_y(center_y)),
        }
        order = [preferred] + [side for side in ("below", "above", "right", "left") if side != preferred]

        for side in order:
            pt = candidates[side]
            rect = QRect(pt.x(), pt.y(), cw, ch)
            if safe.contains(rect) and not rect.intersects(padded_target):
                return pt

        # Fallback: pick whichever corner inside safe bounds has the least overlap with the target
        corners = [
            QPoint(safe.left(), safe.bottom() - ch + 1),
            QPoint(safe.right() - cw + 1, safe.bottom() - ch + 1),
            QPoint(safe.right() - cw + 1, safe.top()),
            QPoint(safe.left(), safe.top()),
        ]
        best = corners[0]
        best_area = 10**12
        for pt in corners:
            inter = QRect(pt.x(), pt.y(), cw, ch).intersected(padded_target)
            area = max(0, inter.width()) * max(0, inter.height())
            if area < best_area:
                best_area = area
                best = pt
        return best

    # ------------------------------------------------------------------ event filter
    @staticmethod
    def _is_descendant(widget: Optional[QWidget], ancestor: Optional[QWidget]) -> bool:
        if widget is None or ancestor is None:
            return False
        w = widget
        while w is not None:
            if w is ancestor:
                return True
            w = w.parentWidget()
        return False

    @staticmethod
    def _is_text_input(widget: Optional[QWidget]) -> bool:
        return isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit))

    def eventFilter(self, obj, event):
        etype = event.type()

        # Window resize keeps welcome card or tour overlays cleanly positioned
        if obj is self.mw and etype == QEvent.Type.Resize:
            if self._welcome is not None:
                self._position_welcome()
            if self._active:
                self._position_current()
                QTimer.singleShot(0, self._position_current)
            return False

        if not self._active:
            return False

        # Keyboard navigation (Esc / Left / Right)
        if etype == QEvent.Type.KeyPress and isinstance(obj, QWidget) and obj.window() is self.mw:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                # Let an open filter input handle Esc first
                if isinstance(obj, QLineEdit) and obj.objectName() == "filterEdit":
                    return False
                self.stop(mark_seen=True)
                return True
            if not self._is_text_input(QApplication.focusWidget()):
                if key == Qt.Key.Key_Right:
                    self.next()
                    return True
                if key == Qt.Key.Key_Left:
                    self.prev()
                    return True

        # Detect live hands-on clicks on the highlighted control
        if etype == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget):
            if self._card is not None and self._is_descendant(obj, self._card):
                return False
            step = self._current_step()
            if step is not None and step.id not in self._completed and step.interact_widgets_fn is not None:
                try:
                    targets = step.interact_widgets_fn(self.mw) or []
                except Exception:
                    targets = []
                if any(self._is_descendant(obj, t) for t in targets):
                    QTimer.singleShot(140, self._mark_current_interacted)

        return False
