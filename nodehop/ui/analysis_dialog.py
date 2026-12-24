"""
Analysis of a calculation: the values inside its output files (energy, forces, temperature …),
listed and plotted. Works on this computer and on a server; the reading is in output_values.py.
"""
import html
import os
import posixpath
import time
from typing import List, Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QScrollArea, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget
)

from nodehop import output_values as ov
from nodehop.ui import theme
from nodehop.ui.async_utils import run_async
from nodehop.ui.value_chart import ValueChart

LIVE_SECONDS = 30  # how often "Live" looks whether the file has changed
KEY = Qt.ItemDataRole.UserRole


class AnalysisDialog(QDialog):
    def __init__(self, path: str, is_dir: bool, sftp_conn=None, parent=None):
        """``sftp_conn``: the server the path is on; None: this computer."""
        super().__init__(parent, Qt.WindowType.Window)
        self.conn = sftp_conn
        self.is_remote = sftp_conn is not None
        self.src = ov.RemoteSource(sftp_conn) if self.is_remote else ov.LocalSource()
        self.path, self.is_dir = path, is_dir
        self.folder = path if is_dir else self.src.split(path)[0]
        self.files = {}
        self.result: Optional[dict] = None
        self._gen = 0
        self._busy = False
        self._started = 0.0
        self.setWindowTitle(self._title(""))
        self.resize(1040, 680)
        self._init_ui()
        self._live = QTimer(self)
        self._live.setSingleShot(True)
        self._live.timeout.connect(self._live_tick)
        self._find_files()

    def _title(self, name: str) -> str:
        base = posixpath.basename if self.is_remote else os.path.basename
        folder = base(self.folder.rstrip("/\\")) or self.folder
        return f"{'[Remote]' if self.is_remote else '[Local]'} {folder}{' / ' + name if name else ''} - Analysis"

    # ----------------------------------------------------------- layout
    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 10)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        badge = QLabel("REMOTE" if self.is_remote else "LOCAL")
        badge.setObjectName("badge")
        top.addWidget(badge)
        self.lbl_path = QLabel(self.folder)
        self.lbl_path.setObjectName("mutedLabel")
        self.lbl_path.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_path.setMinimumWidth(60)
        top.addWidget(self.lbl_path, 1)
        self.chk_live = QCheckBox("Live")
        self.chk_live.setToolTip(f"Looks every {LIVE_SECONDS} s whether the file has changed, and reads it again then")
        self.chk_live.toggled.connect(self._on_live_toggled)
        top.addWidget(self.chk_live)
        self.btn_refresh = QPushButton("🔄 Refresh")
        self.btn_refresh.setToolTip("Read the file again (F5)")
        self.btn_refresh.clicked.connect(self.refresh)
        top.addWidget(self.btn_refresh)
        QShortcut(QKeySequence("F5"), self, activated=self.refresh)
        lay.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        side = QWidget()
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 0, 6, 0)
        v.setSpacing(6)
        self.cmb_file = QComboBox()
        self.cmb_file.setToolTip("Output files of this folder with values to plot, newest first")
        self.cmb_file.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_file.activated.connect(lambda _i: self.load(self.cmb_file.currentText()))
        v.addWidget(self.cmb_file)
        self.lbl_facts = QLabel()
        self.lbl_facts.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_facts.setWordWrap(True)
        self.lbl_facts.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.lbl_facts)
        self.lbl_hint = QLabel()
        self.lbl_hint.setObjectName("mutedLabel")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.lbl_hint)
        self.lst_values = QTreeWidget()
        self.lst_values.setColumnCount(2)
        self.lst_values.setHeaderLabels(["Value", "Last"])
        self.lst_values.setRootIsDecorated(False)
        self.lst_values.setStyleSheet("QTreeWidget::item { padding: 2px 4px; }")
        self.lst_values.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)  # click again: off
        self.lst_values.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        h = self.lst_values.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.lst_values.itemSelectionChanged.connect(self._draw)
        v.addWidget(self.lst_values, 1)
        side.setMinimumWidth(250)
        split.addWidget(side)

        self.chart = ValueChart()
        scroll = QScrollArea()  # many panels keep a readable height
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.chart)
        split.addWidget(scroll)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([330, 700])
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("mutedLabel")
        self.lbl_status.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_status.setMinimumWidth(60)
        bottom.addWidget(self.lbl_status, 1)
        self.btn_overview = QPushButton("Overview")
        self.btn_overview.setToolTip("Clears the choice and shows the most telling values")
        self.btn_overview.clicked.connect(lambda: self.lst_values.clearSelection())
        self.btn_csv = QPushButton("Save CSV…")
        self.btn_csv.setToolTip("Saves the plotted values as a table on this computer")
        self.btn_csv.clicked.connect(lambda: self.save_csv())
        self.btn_picture = QPushButton("Save picture…")
        self.btn_picture.setToolTip("Saves the plot as PNG or SVG, on white")
        self.btn_picture.clicked.connect(lambda: self.save_picture())
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        for b in (self.btn_overview, self.btn_csv, self.btn_picture, btn_close):
            bottom.addWidget(b)
        lay.addLayout(bottom)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        theme.manager.changed.connect(self._on_theme_changed)
        self._fill([])

    # ----------------------------------------------------------- reading
    def _run(self, work, done, text: str):
        """``work`` on a thread; only the answer to the latest request counts."""
        self._gen += 1
        gen = self._gen
        self.src.cancel.set()  # an older reading ends
        src = self.src = ov.RemoteSource(self.conn) if self.is_remote else ov.LocalSource()
        src._texts = dict(self._kept_texts())
        self._busy = True
        self._started = time.monotonic()
        self.btn_refresh.setEnabled(False)
        self.lbl_status.setText(text)

        def job():
            try:
                return work(src), "", ""
            except ov.NotReadable as e:
                return None, "Nothing to plot", str(e)
            except ov.Stopped:
                return None, "Stopped", ""

        def finish(res):
            if gen != self._gen:
                return
            self._busy = False
            self.btn_refresh.setEnabled(True)
            result, short, long = res
            if short:
                failed(long or short, short)
                return
            done(result)
            self._schedule_live()

        def failed(msg, short="Could not read the file"):
            if gen != self._gen:
                return
            self._busy = False
            self.btn_refresh.setEnabled(True)
            self.lbl_status.setText(short)
            if self.result is None or self.result["file"] != self.cmb_file.currentText():
                self.result = None
                self._fill([])
                self.chart.set_series([], msg)
            else:  # the last values stay: a lost connection does not empty the plot
                self.lbl_status.setText(f"{short}: {msg.splitlines()[0]}"[:200])
            self._schedule_live()
        run_async(job, on_result=finish, on_error=failed, owner=self, dedicated=True)

    def _kept_texts(self):
        return self.src._texts if self.result is not None else {}

    def _find_files(self, then_file: str = ""):
        path, is_dir = self.path, self.is_dir

        def work(src):
            folder, files, first = ov.find_files(src, path, is_dir)
            return folder, files, first, ov.read_values(src, folder, first, files[first])

        def done(res):
            self.folder, self.files, _first, values = res
            self.lbl_path.setText(self.folder)
            self.cmb_file.clear()
            self.cmb_file.addItems(list(self.files))
            self._take(values)
        self.chart.set_series([], "Looking for values…")
        self._run(work, done, "Reading…")

    def load(self, name: str):
        """Reads the values of one file of the folder; the same quantities stay chosen."""
        if not name or name not in self.files:
            return
        folder, kind = self.folder, self.files[name]
        self._run(lambda src: ov.read_values(src, folder, name, kind), self._take, f"Reading {name}…")

    def refresh(self):
        if self._busy:
            return
        if self.files:
            self.load(self.cmb_file.currentText())
        else:
            self._find_files()

    def _take(self, res: dict):
        keep = self.chosen()
        self.result = res
        self.cmb_file.setCurrentText(res["file"])
        self.setWindowTitle(self._title(res["file"]))
        self._took = time.monotonic() - self._started
        self._fill(keep)
        n = len(res["series"])
        self.lbl_status.setText(f"{n} value{'s' if n != 1 else ''} found · read at {time.strftime('%H:%M:%S')}")

    # ----------------------------------------------------------- live
    _took = 0.0

    def _on_live_toggled(self, on: bool):
        if on:
            self._live_tick()
        else:
            self._live.stop()

    def _schedule_live(self):
        if self.chk_live.isChecked():  # a slow reading is not repeated without a pause
            self._live.start(int(1000 * max(LIVE_SECONDS, 5 * self._took)))

    def _live_tick(self):
        if self._busy or not self.chk_live.isChecked():
            return
        if self.result is None:
            self.refresh()
            return
        src, res = self.src, self.result
        path = src.join(self.folder, res["file"])

        def done(st):
            if self._busy or res is not self.result:
                return
            if st is not None and tuple(st) != tuple(res["stat"]):
                self.refresh()
            else:
                self._schedule_live()
        run_async(src.stat, path, on_result=done, on_error=lambda _m: self._schedule_live(), owner=self)

    # ----------------------------------------------------------- list and plot
    def _fill(self, keep: List[str]):
        res = self.result or {}
        series = res.get("series", [])
        place = {}
        self.lst_values.blockSignals(True)
        self.lst_values.clear()
        for s in series:
            s["color"] = place[s["family"]] = place.get(s["family"], -1) + 1
            it = QTreeWidgetItem([s["label"], f"{ov.number(ov.last_value(s))} {s['unit']}".rstrip()])
            it.setData(0, KEY, s["key"])
            it.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            good = [v for v in s["y"] if v == v]
            it.setToolTip(0, s["label"])
            it.setToolTip(1, f"{len(good):,} points, from {ov.number(min(good))} to {ov.number(max(good))}")
            self.lst_values.addTopLevelItem(it)
            it.setSelected(s["key"] in keep)
        self.lst_values.blockSignals(False)
        self._show_facts()
        self._draw()

    def _show_facts(self):
        muted = theme.current()["text_muted"]
        rows = "".join(f"<tr><td style='padding-right:10px; color:{muted}'>{html.escape(k)}</td>"
                       f"<td><b>{html.escape(v)}</b></td></tr>" for k, v in (self.result or {}).get("facts", []))
        self.lbl_facts.setText(f"<table>{rows}</table>" if rows else "")
        self.lbl_facts.setVisible(bool(rows))

    def chosen(self) -> List[str]:
        items = (self.lst_values.topLevelItem(i) for i in range(self.lst_values.topLevelItemCount()))
        return [it.data(0, KEY) for it in items if it.isSelected()]

    def choose(self, keys: List[str]):
        self._fill(list(keys))

    def _draw(self):
        res = self.result or {}
        series = res.get("series", [])
        keys = self.chosen()
        notes = list(res.get("notes", []))
        shown = [s for s in series if s["key"] in keys]
        if series and not shown:
            shown = ov.overview(res)
            notes.append("Click the values you want to plot.")
        self.chart.set_series(shown, "\n".join(res.get("notes", [])) if not series else "")
        self.lbl_hint.setText("\n".join(notes) if series else "")
        self.lbl_hint.setVisible(bool(series and notes))
        self.btn_overview.setEnabled(bool(keys))
        self.btn_csv.setEnabled(bool(shown))
        self.btn_picture.setEnabled(bool(shown))

    def _on_theme_changed(self, _pal):
        try:
            self._show_facts()
        except RuntimeError:  # window already closing
            pass

    # ----------------------------------------------------------- files
    def _suggest(self, ext: str) -> str:
        base = os.path.basename(self.folder.replace("\\", "/").rstrip("/")) or "values"
        name = f"{base}_{self.result['file']}".replace(".", "_").replace(":", "_")
        return os.path.join(os.path.expanduser("~"), name + ext)

    def save_csv(self, path: str = ""):
        series = self.chart.series
        if not series:
            return
        if not path:
            path, _f = QFileDialog.getSaveFileName(self, "Save values", self._suggest(".csv"), "CSV (*.csv)")
            if not path:
                return
            path = path if os.path.splitext(path)[1] else path + ".csv"
        try:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(ov.to_csv(series))
        except OSError as e:
            self.lbl_status.setText(f"Could not save: {e.strerror or e}")
            return
        self.lbl_status.setText(f"Saved: {path}")

    def save_picture(self, path: str = ""):
        if not self.chart.series:
            return
        if not path:
            path, chosen = QFileDialog.getSaveFileName(self, "Save picture", self._suggest(".png"),
                                                       "PNG picture (*.png);;SVG drawing (*.svg)")
            if not path:
                return
            if os.path.splitext(path)[1].lower() not in (".png", ".svg"):
                path += ".svg" if "svg" in chosen else ".png"
        ok = self.chart.save_picture(path, self.windowTitle())
        self.lbl_status.setText(f"Saved: {path}" if ok else "The picture could not be saved there.")

    def done(self, result):
        self._stop()
        super().done(result)

    def closeEvent(self, event):
        self._stop()
        super().closeEvent(event)

    def _stop(self):
        self._gen += 1
        self._live.stop()
        self.src.cancel.set()


def open_analysis(path: str, is_dir: bool, sftp_conn=None, parent=None) -> AnalysisDialog:
    dlg = AnalysisDialog(path, is_dir, sftp_conn=sftp_conn, parent=parent)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dlg.show()
    return dlg
