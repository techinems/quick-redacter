"""Main application window."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pymupdf
from PySide6.QtCore import QRectF, QSize, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDockWidget, QFileDialog,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
                               QToolBar, QToolButton, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from ..engine import (Hit, OutputOptions, PasswordRequired, RedactionSession, find_hits,
                      redacted_page_preview, verify_output, write_redacted)
from ..rules import (PRESETS, AreaRule, ImageRule, PageScope, Rule, SearchRule, Segmentation,
                     load_template_full, preset_dob, preset_patient_name, save_template,
                     zoll_rescuenet_rules, zoll_rescuenet_segmentation)
from .dialogs import (AreaRuleDialog, ImageRuleDialog, ReportDialog, SaveOptionsDialog,
                      SearchRuleDialog, SegmentationDialog)
from .page_view import Overlay, PageView


def _to_qpixmap(pix: pymupdf.Pixmap, dpr: float) -> QPixmap:
    img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
    qp = QPixmap.fromImage(img)
    qp.setDevicePixelRatio(dpr)
    return qp


def _support_dir() -> Path:
    p = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation))
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_template_path() -> Path:
    return _support_dir() / "default-template.json"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1400, 900)
        self.setAcceptDrops(True)

        self.session: RedactionSession | None = None
        self.rules: list[Rule] = []
        self.segmentation: Segmentation | None = None
        self.hits: list[Hit] = []
        self.excluded: set[str] = set()
        self._seen_keys: set[str] = set()
        self.find_results: list[tuple[int, pymupdf.Rect, str]] = []
        self.page_index = 0
        self.zoom = 1.25
        self.fit_width = True
        self.show_result = False
        self._focus: tuple[int, tuple] | None = None
        self._thumb_queue: list[int] = []

        self.view = PageView()
        self.view.areaDrawn.connect(self._area_drawn)
        self.view.overlayClicked.connect(self._toggle_hit)
        self.setCentralWidget(self.view)

        self._build_actions()
        self._build_thumbs()
        self._build_side_panel()
        self._build_status()

        self._thumb_timer = QTimer(self, interval=0)
        self._thumb_timer.timeout.connect(self._render_some_thumbs)

        if default_template_path().exists():
            try:
                self.rules, self.segmentation = load_template_full(str(default_template_path()))
            except Exception:
                self.rules, self.segmentation = [], None
        else:
            # First run: start with the ZOLL RescueNet rule set.
            self.rules, self.segmentation = zoll_rescuenet_rules(), zoll_rescuenet_segmentation()
        self._refresh_rules_list()
        self._update_enabled()

    # ================================================================ UI setup
    def _build_actions(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(tb)

        def act(text, slot, shortcut=None, checkable=False, tip=None):
            a = QAction(text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.setCheckable(checkable)
            a.triggered.connect(slot)
            if tip:
                a.setToolTip(tip)
            return a

        self.a_open = act("Open PDF…", self.open_dialog, QKeySequence.Open)
        self.a_save = act("Save Redacted…", self.save_redacted, QKeySequence.Save,
                          tip="Apply redactions, scrub hidden data and verify")
        self.a_prev = act("◀", lambda: self.goto(self.page_index - 1), Qt.Key_PageUp)
        self.a_next = act("▶", lambda: self.goto(self.page_index + 1), Qt.Key_PageDown)
        self.a_zoom_out = act("−", lambda: self.set_zoom(self.zoom / 1.2), QKeySequence.ZoomOut)
        self.a_zoom_in = act("+", lambda: self.set_zoom(self.zoom * 1.2), QKeySequence.ZoomIn)
        self.a_fit = act("Fit Width", self._fit, "Ctrl+0")
        self.a_draw = act("Draw Box", self._toggle_draw, "B", checkable=True,
                          tip="Drag on the page to add a fixed-area redaction (B)")
        self.a_result = act("Show Result", self._toggle_result, "R", checkable=True,
                            tip="Preview this page exactly as it will be saved (R)")

        self.page_spin = QSpinBox()
        self.page_spin.setMinimum(1)
        self.page_spin.valueChanged.connect(lambda v: self.goto(v - 1))
        self.page_total = QLabel(" / 0 ")

        tb.addAction(self.a_open)
        tb.addAction(self.a_save)
        tb.addSeparator()
        tb.addAction(self.a_prev)
        tb.addWidget(self.page_spin)
        tb.addWidget(self.page_total)
        tb.addAction(self.a_next)
        tb.addSeparator()
        tb.addAction(self.a_zoom_out)
        tb.addAction(self.a_fit)
        tb.addAction(self.a_zoom_in)
        tb.addSeparator()
        tb.addAction(self.a_draw)
        tb.addAction(self.a_result)

        for a in (self.a_prev, self.a_next):
            a.setShortcuts([a.shortcut(), QKeySequence(Qt.Key_Left if a is self.a_prev else Qt.Key_Right)])

        m = self.menuBar()
        fm = m.addMenu("File")
        fm.addAction(self.a_open)
        fm.addAction(self.a_save)
        fm.addSeparator()
        fm.addAction(act("Close PDF", self.close_document, QKeySequence.Close))
        rm = m.addMenu("Rules")
        rm.addAction(act("Add Search Rule…", self.add_search_rule, "Ctrl+Shift+F"))
        rm.addAction(act("Add ZOLL RescueNet Rules (name, DOB, SSN, phone, location, signatures)",
                         self.add_rescuenet_rules))
        rm.addAction(act("Add EMS Starter Rules (patient name + DOB)", self.add_starter_rules))
        rm.addAction(act("Add Signature Rule…", self.add_image_rule))
        rm.addAction(act("Report Boundaries…", self.edit_segmentation))
        pm = rm.addMenu("Add Preset")
        for name, factory in PRESETS.items():
            pm.addAction(act(name, lambda _=False, f=factory: self._add_rule(f())))
        rm.addSeparator()
        rm.addAction(act("Load Template…", self.load_template_dialog))
        rm.addAction(act("Save Template…", self.save_template_dialog))
        rm.addAction(act("Save Rules as Default Template", self.save_default_template))
        rm.addAction(act("Clear All Rules", self.clear_rules))
        vm = m.addMenu("View")
        for a in (self.a_prev, self.a_next, self.a_zoom_in, self.a_zoom_out, self.a_fit, self.a_draw, self.a_result):
            vm.addAction(a)
        hm = m.addMenu("Help")
        hm.addAction(act("About Quick Redacter", self._about))

    def _build_thumbs(self):
        self.thumbs = QListWidget()
        self.thumbs.setIconSize(QSize(110, 140))
        self.thumbs.setSpacing(4)
        self.thumbs.currentRowChanged.connect(lambda r: r >= 0 and self.goto(r))
        dock = QDockWidget("Pages", self)
        dock.setObjectName("pages")
        dock.setFeatures(QDockWidget.DockWidgetMovable)
        dock.setWidget(self.thumbs)
        dock.setMinimumWidth(170)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)

    def _build_side_panel(self):
        tabs = QTabWidget()

        # --- Rules tab
        rw = QWidget()
        rl = QVBoxLayout(rw)
        self.rule_list = QListWidget()
        self.rule_list.itemChanged.connect(self._rule_item_changed)
        self.rule_list.itemDoubleClicked.connect(lambda _: self.edit_rule())
        rl.addWidget(self.rule_list, 1)
        row = QHBoxLayout()
        add = QToolButton()
        add.setText("Add ▾")
        add.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(add)
        menu.addAction("Search rule…", self.add_search_rule)
        menu.addAction("Area box (draw on page)", lambda: self.a_draw.setChecked(True) or self._toggle_draw())
        menu.addAction("Signatures / images near text…", self.add_image_rule)
        menu.addSeparator()
        menu.addAction("ZOLL RescueNet rule set", self.add_rescuenet_rules)
        menu.addAction("EMS starter rules (patient name + DOB)", self.add_starter_rules)
        for name, factory in PRESETS.items():
            menu.addAction(name, lambda f=factory: self._add_rule(f()))
        add.setMenu(menu)
        row.addWidget(add)
        for text, slot in (("Edit…", self.edit_rule), ("Duplicate", self.duplicate_rule), ("Delete", self.delete_rule)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        rl.addLayout(row)
        seg_row = QHBoxLayout()
        self.seg_label = QLabel()
        self.seg_label.setWordWrap(True)
        seg_btn = QPushButton("Report Boundaries…")
        seg_btn.clicked.connect(self.edit_segmentation)
        seg_row.addWidget(self.seg_label, 1)
        seg_row.addWidget(seg_btn)
        rl.addLayout(seg_row)
        tip = QLabel("Tip: tick/untick a rule to switch it on or off. Save your rules as a template "
                     "(Rules menu) to reuse them for the same report layout.")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: gray")
        rl.addWidget(tip)
        tabs.addTab(rw, "Rules")

        # --- Review tab
        vw = QWidget()
        vl = QVBoxLayout(vw)
        fr = QHBoxLayout()
        self.review_filter = QComboBox()
        self.review_filter.currentIndexChanged.connect(self._refresh_review)
        self.review_page_only = QCheckBox("This page only")
        self.review_page_only.toggled.connect(self._refresh_review)
        fr.addWidget(self.review_filter, 1)
        fr.addWidget(self.review_page_only)
        vl.addLayout(fr)
        self.review = QTableWidget(0, 4)
        self.review.setHorizontalHeaderLabels(["Redact", "Page", "Rule", "Text"])
        self.review.verticalHeader().setVisible(False)
        self.review.setSelectionBehavior(QTableWidget.SelectRows)
        self.review.setEditTriggers(QTableWidget.NoEditTriggers)
        hh = self.review.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.review.itemChanged.connect(self._review_item_changed)
        self.review.currentCellChanged.connect(self._review_jump)
        vl.addWidget(self.review, 1)
        br = QHBoxLayout()
        for text, val in (("Include shown", True), ("Exclude shown", False)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, v=val: self._set_shown(v))
            br.addWidget(b)
        vl.addLayout(br)
        self.review_summary = QLabel()
        vl.addWidget(self.review_summary)
        tabs.addTab(vw, "Review")

        # --- Find tab
        fw = QWidget()
        fl = QVBoxLayout(fw)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Find text in the PDF…")
        self.find_edit.returnPressed.connect(self.run_find)
        self.find_regex = QCheckBox("Regex")
        self.find_case = QCheckBox("Match case")
        r1 = QHBoxLayout()
        r1.addWidget(self.find_edit, 1)
        r1.addWidget(self.find_regex)
        r1.addWidget(self.find_case)
        fl.addLayout(r1)
        r2 = QHBoxLayout()
        b = QPushButton("Find")
        b.clicked.connect(self.run_find)
        r2.addWidget(b)
        b = QPushButton("Redact all matches")
        b.clicked.connect(lambda: self._find_to_rule("match"))
        r2.addWidget(b)
        b = QPushButton("Redact value after…")
        b.setToolTip("Treat the text as a label and redact the words after it")
        b.clicked.connect(lambda: self._find_to_rule("next_words"))
        r2.addWidget(b)
        fl.addLayout(r2)
        self.find_list = QListWidget()
        self.find_list.currentRowChanged.connect(self._find_jump)
        fl.addWidget(self.find_list, 1)
        tabs.addTab(fw, "Find")

        self.side_tabs = tabs
        dock = QDockWidget("Redactions", self)
        dock.setObjectName("redactions")
        dock.setFeatures(QDockWidget.DockWidgetMovable)
        dock.setWidget(tabs)
        dock.setMinimumWidth(400)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)

    def _build_status(self):
        sb = self.statusBar()
        badge = QLabel("  🔒 Offline: this app never uses the network  ")
        badge.setStyleSheet("color: #1e8449")
        sb.addPermanentWidget(badge)
        self.status_counts = QLabel()
        sb.addWidget(self.status_counts)

    def _update_enabled(self):
        has = self.session is not None
        for a in (self.a_save, self.a_prev, self.a_next, self.a_zoom_in, self.a_zoom_out, self.a_fit,
                  self.a_draw, self.a_result):
            a.setEnabled(has)
        self.page_spin.setEnabled(has)

    # ================================================================ files
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        urls = [u.toLocalFile() for u in ev.mimeData().urls() if u.toLocalFile().lower().endswith(".pdf")]
        if urls:
            self.open_path(urls[0])

    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open PDF", "", "PDF files (*.pdf)")
        if path:
            self.open_path(path)

    def open_path(self, path: str):
        password = None
        while True:
            try:
                QApplication.setOverrideCursor(Qt.WaitCursor)
                session = RedactionSession(path, password)
                break
            except PasswordRequired:
                QApplication.restoreOverrideCursor()
                password, ok = QInputDialog.getText(self, "Password", "This PDF is encrypted. Password:",
                                                    QLineEdit.Password)
                if not ok:
                    return
            except Exception as e:
                QApplication.restoreOverrideCursor()
                QMessageBox.critical(self, APP_NAME, f"Could not open PDF:\n{e}")
                return
            finally:
                if QApplication.overrideCursor():
                    QApplication.restoreOverrideCursor()
        self.close_document()
        self.session = session
        session.set_segmentation(self.segmentation)
        self.setWindowTitle(f"{APP_NAME} — {os.path.basename(path)}")
        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(session.page_count)
        self.page_spin.setValue(1)
        self.page_spin.blockSignals(False)
        self.page_total.setText(f" / {session.page_count} ")
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        for i in range(session.page_count):
            it = QListWidgetItem(f"{i + 1}")
            it.setTextAlignment(Qt.AlignHCenter)
            self.thumbs.addItem(it)
        self.thumbs.blockSignals(False)
        self._thumb_queue = list(range(session.page_count))
        self._thumb_timer.start()
        self._update_enabled()
        self.page_index = 0
        self.fit_width = True
        if not session.has_text_layer():
            QMessageBox.warning(self, APP_NAME,
                                "This PDF does not appear to contain a text layer (it may be scanned). "
                                "Search rules will not find anything; use area boxes and consider "
                                "flattening on save.")
        self.recompute()

    def close_document(self):
        if self.session:
            self.session.close()
        self.session = None
        self.hits = []
        self.excluded.clear()
        self._seen_keys.clear()
        self.find_results = []
        self.find_list.clear()
        self.thumbs.clear()
        self._thumb_timer.stop()
        self.view.clear()
        self.setWindowTitle(APP_NAME)
        self._refresh_review()
        self._update_enabled()

    def closeEvent(self, ev):
        self.close_document()
        super().closeEvent(ev)

    # ================================================================ rendering
    def _dpr(self) -> float:
        return self.view.devicePixelRatioF() or 1.0

    def _fit(self):
        self.fit_width = True
        self.render_page()

    def set_zoom(self, z: float):
        self.fit_width = False
        self.zoom = max(0.2, min(8.0, z))
        self.render_page()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.fit_width and self.session:
            QTimer.singleShot(0, self.render_page)

    def goto(self, index: int, focus: tuple | None = None):
        if not self.session:
            return
        index = max(0, min(self.session.page_count - 1, index))
        changed = index != self.page_index
        self.page_index = index
        self._focus = (index, focus) if focus else None
        for w, val in ((self.page_spin, index + 1),):
            w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(False)
        self.thumbs.blockSignals(True)
        self.thumbs.setCurrentRow(index)
        self.thumbs.blockSignals(False)
        self.render_page(keep_scroll=not changed)
        if self.review_page_only.isChecked() and changed:
            self._refresh_review()

    def _display_rect(self, page: pymupdf.Page, rect) -> QRectF:
        r = pymupdf.Rect(rect) * page.rotation_matrix * self.zoom
        return QRectF(r.x0, r.y0, r.width, r.height)

    def render_page(self, keep_scroll: bool = True):
        if not self.session:
            return
        page = self.session.page(self.page_index)
        if self.fit_width:
            avail = max(200, self.view.viewport().width() - 40)
            self.zoom = avail / page.rect.width
        dpr = self._dpr()
        page_hits = [h for h in self.hits if h.page == self.page_index]
        if self.show_result:
            enabled = [h for h in page_hits if h.key not in self.excluded]
            tmp = redacted_page_preview(self.session, self.page_index, enabled)
            pix = tmp[0].get_pixmap(matrix=pymupdf.Matrix(self.zoom * dpr, self.zoom * dpr), annots=False)
            tmp.close()
        else:
            pix = page.get_pixmap(matrix=pymupdf.Matrix(self.zoom * dpr, self.zoom * dpr), annots=False)
        qp = _to_qpixmap(pix, dpr)

        overlays: list[Overlay] = []
        for h in page_hits:
            off = h.key in self.excluded
            if self.show_result and not off:
                continue
            tip = f"{h.rule_name}\n“{h.text}”\nClick to {'include' if off else 'exclude'}"
            overlays.append(Overlay(self._display_rect(page, h.rect), h.key, "off" if off else "on", tip))
        if not self.show_result:
            for pno, r, _t in self.find_results:
                if pno == self.page_index:
                    overlays.append(Overlay(self._display_rect(page, r), None, "find"))
        focus = None
        if self._focus and self._focus[0] == self.page_index:
            focus = self._display_rect(page, self._focus[1])
            self._focus = None
        self.view.show_page(qp, overlays, focus, keep_scroll)
        n_on = sum(1 for h in page_hits if h.key not in self.excluded)
        self.status_counts.setText(f"Page {self.page_index + 1}: {n_on} redaction(s)"
                                   + ("   [showing saved result]" if self.show_result else ""))

    def _render_some_thumbs(self):
        if not self.session or not self._thumb_queue:
            self._thumb_timer.stop()
            return
        dpr = self._dpr()
        for _ in range(4):
            if not self._thumb_queue:
                break
            i = self._thumb_queue.pop(0)
            page = self.session.page(i)
            z = 110 / max(page.rect.width, page.rect.height) * 1.3
            pix = page.get_pixmap(matrix=pymupdf.Matrix(z * dpr, z * dpr), annots=False)
            item = self.thumbs.item(i)
            if item:
                item.setIcon(QIcon(_to_qpixmap(pix, dpr)))

    def _update_thumb_labels(self):
        counts: dict[int, int] = {}
        for h in self.hits:
            if h.key not in self.excluded:
                counts[h.page] = counts.get(h.page, 0) + 1
        for i in range(self.thumbs.count()):
            n = counts.get(i, 0)
            it = self.thumbs.item(i)
            rep_txt = (f"  ·  PCR {self.session.report_of[i] + 1}"
                       if self.session and self.session.segmentation and self.session.report_keys else "")
            it.setText(f"{i + 1}{rep_txt}" + (f"  ·  {n} ■" if n else ""))
            it.setForeground(QColor(200, 40, 40) if n else QColor(128, 128, 128))

    # ================================================================ rules
    def _rule_tester(self, rule: SearchRule | ImageRule):
        if not self.session:
            return 0, 0, [], 0
        hs = find_hits(self.session, [rule])
        samples: list[str] = []
        for h in hs:
            if h.source == "search" and h.text and h.text not in samples:
                samples.append(h.text)
        return len(hs), len({h.page for h in hs}), samples, sum(1 for h in hs if h.default_off)

    def _refresh_rules_list(self):
        self.rule_list.blockSignals(True)
        self.rule_list.clear()
        for r in self.rules:
            it = QListWidgetItem(f"{r.name}\n    {r.describe()}")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if r.enabled else Qt.Unchecked)
            it.setData(Qt.UserRole, r.id)
            self.rule_list.addItem(it)
        self.rule_list.blockSignals(False)
        self._update_seg_label()

    def _update_seg_label(self):
        seg = self.segmentation
        if not seg or not seg.enabled:
            text = "Report boundaries: off (whole PDF treated as one report)"
        elif self.session:
            text = f"Report boundaries: {self.session.report_count} report(s) detected"
        else:
            text = "Report boundaries: on"
        self.seg_label.setText(text)

    def edit_segmentation(self):
        def tester(seg: Segmentation) -> str:
            if not self.session:
                return "Open a PDF to see how many reports are detected."
            old = self.session.segmentation
            self.session.set_segmentation(seg)
            n, keys, of = self.session.report_count, len(self.session.report_keys), list(self.session.report_of)
            self.session.set_segmentation(old)
            if not seg.enabled:
                return "Off: the whole PDF is treated as one report."
            if keys == 0:
                return "<span style='color:#c0392b'>No report IDs found on any page.</span>"
            sizes = [of.count(i) for i in range(n)]
            return (f"<b>{n}</b> report(s) detected; pages per report: "
                    + ", ".join(map(str, sizes[:30])) + (" …" if len(sizes) > 30 else ""))

        dlg = SegmentationDialog(self.segmentation, tester, self)
        if dlg.exec():
            self.set_segmentation(dlg.segmentation())

    def set_segmentation(self, seg: Segmentation | None):
        self.segmentation = seg
        if self.session:
            self.session.set_segmentation(seg)
        self._update_seg_label()
        self.recompute()

    def _rule_item_changed(self, item: QListWidgetItem):
        rid = item.data(Qt.UserRole)
        for r in self.rules:
            if r.id == rid:
                r.enabled = item.checkState() == Qt.Checked
        self.recompute()

    def _current_rule(self) -> Rule | None:
        it = self.rule_list.currentItem()
        if not it:
            return None
        rid = it.data(Qt.UserRole)
        return next((r for r in self.rules if r.id == rid), None)

    def _add_rule(self, rule: Rule, edit: bool = False):
        if edit and isinstance(rule, SearchRule):
            dlg = SearchRuleDialog(rule, self._rule_tester, self)
            if not dlg.exec():
                return
            rule = dlg.rule()
        self.rules.append(rule)
        self._refresh_rules_list()
        self.rule_list.setCurrentRow(len(self.rules) - 1)
        self.recompute()

    def add_search_rule(self):
        self._add_rule(SearchRule(pattern="", name=""), edit=True)

    def add_image_rule(self):
        dlg = ImageRuleDialog(ImageRule(), self._rule_tester, self)
        if dlg.exec():
            self._add_rule(dlg.rule())

    def add_rescuenet_rules(self):
        self.segmentation = zoll_rescuenet_segmentation()
        if self.session:
            self.session.set_segmentation(self.segmentation)
        self.rules.extend(zoll_rescuenet_rules())
        self._refresh_rules_list()
        self.recompute()
        self.side_tabs.setCurrentIndex(1)

    def add_starter_rules(self):
        self._add_rule(preset_patient_name())
        self._add_rule(preset_dob())
        self.side_tabs.setCurrentIndex(1)

    def edit_rule(self):
        r = self._current_rule()
        if r is None:
            return
        if isinstance(r, SearchRule):
            dlg = SearchRuleDialog(r, self._rule_tester, self)
        elif isinstance(r, ImageRule):
            dlg = ImageRuleDialog(r, self._rule_tester, self)
        else:
            page_label = f"page {self.page_index + 1}"
            dlg = AreaRuleDialog(r, page_label, self)
        if dlg.exec():
            new = dlg.rule()
            self.rules[self.rules.index(r)] = new
            self._refresh_rules_list()
            self.recompute()

    def duplicate_rule(self):
        import copy
        import uuid
        r = self._current_rule()
        if r is None:
            return
        d = copy.deepcopy(r)
        d.id = uuid.uuid4().hex[:10]
        d.name = r.name + " (copy)"
        self._add_rule(d)

    def delete_rule(self):
        r = self._current_rule()
        if r is None:
            return
        self.rules.remove(r)
        self._refresh_rules_list()
        self.recompute()

    def clear_rules(self):
        if self.rules and QMessageBox.question(self, APP_NAME, "Remove all rules?") == QMessageBox.Yes:
            self.rules = []
            self._refresh_rules_list()
            self.recompute()

    def load_template_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load rule template", str(_support_dir()),
                                              "Rule templates (*.json)")
        if not path:
            return
        try:
            rules, seg = load_template_full(path)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, f"Could not load template:\n{e}")
            return
        if self.rules:
            choice = QMessageBox.question(self, APP_NAME, "Replace the current rules? (No = add to them)",
                                          QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if choice == QMessageBox.Cancel:
                return
            if choice == QMessageBox.Yes:
                self.rules = []
        self.rules.extend(rules)
        if seg is not None:
            self.segmentation = seg
            if self.session:
                self.session.set_segmentation(seg)
        self._refresh_rules_list()
        self.recompute()

    def save_template_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save rule template", str(_support_dir() / "template.json"),
                                              "Rule templates (*.json)")
        if path:
            save_template(path, self.rules, self.segmentation)

    def save_default_template(self):
        save_template(str(default_template_path()), self.rules, self.segmentation)
        QMessageBox.information(self, APP_NAME, "These rules will be loaded automatically next time.\n"
                                "(Templates contain only rules, never document content.)")

    # ---------------------------------------------------------------- areas
    def _toggle_draw(self):
        on = self.a_draw.isChecked()
        if on and self.show_result:
            self.a_result.setChecked(False)
            self._toggle_result()
        self.view.set_draw_mode(on)

    def _area_drawn(self, scene_rect: QRectF):
        if not self.session:
            return
        page = self.session.page(self.page_index)
        r = pymupdf.Rect(scene_rect.left(), scene_rect.top(), scene_rect.right(), scene_rect.bottom())
        r = (r * (1.0 / self.zoom)) * page.derotation_matrix
        r.normalize()
        rule = AreaRule(rect=(round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)),
                        name=f"Area drawn on page {self.page_index + 1}", scope=PageScope("all"))
        dlg = AreaRuleDialog(rule, f"page {self.page_index + 1}", self)
        if dlg.exec():
            self._add_rule(dlg.rule())
        self.a_draw.setChecked(False)
        self.view.set_draw_mode(False)

    def _toggle_result(self):
        self.show_result = self.a_result.isChecked()
        if self.show_result and self.a_draw.isChecked():
            self.a_draw.setChecked(False)
            self.view.set_draw_mode(False)
        self.render_page()

    # ================================================================ hits
    def recompute(self):
        if not self.session:
            self._refresh_review()
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.hits = find_hits(self.session, self.rules)
        finally:
            QApplication.restoreOverrideCursor()
        self._update_seg_label()
        valid = {h.key for h in self.hits}
        self.excluded &= valid
        # Hits a rule keeps by default (crew signatures) start unticked the
        # first time they appear; after that the user's choice sticks.
        self.excluded |= {h.key for h in self.hits if h.default_off and h.key not in self._seen_keys}
        self._seen_keys = valid
        self._refresh_review_filter()
        self._refresh_review()
        self._update_thumb_labels()
        self.render_page()

    def _toggle_hit(self, key: str):
        if key in self.excluded:
            self.excluded.discard(key)
        else:
            self.excluded.add(key)
        self._after_exclusion_change()

    def _after_exclusion_change(self):
        self._refresh_review()
        self._update_thumb_labels()
        self.render_page()

    def _refresh_review_filter(self):
        cur = self.review_filter.currentData()
        self.review_filter.blockSignals(True)
        self.review_filter.clear()
        self.review_filter.addItem("All rules", None)
        seen = []
        for h in self.hits:
            if h.rule_id not in seen:
                seen.append(h.rule_id)
                self.review_filter.addItem(h.rule_name, h.rule_id)
        idx = self.review_filter.findData(cur)
        self.review_filter.setCurrentIndex(max(0, idx))
        self.review_filter.blockSignals(False)

    def _shown_hits(self) -> list[Hit]:
        rid = self.review_filter.currentData()
        out = self.hits
        if rid:
            out = [h for h in out if h.rule_id == rid]
        if self.review_page_only.isChecked():
            out = [h for h in out if h.page == self.page_index]
        return out

    def _refresh_review(self):
        shown = self._shown_hits() if self.session else []
        self._shown = shown
        self.review.blockSignals(True)
        self.review.setRowCount(len(shown))
        for row, h in enumerate(shown):
            c = QTableWidgetItem()
            c.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            c.setCheckState(Qt.Unchecked if h.key in self.excluded else Qt.Checked)
            c.setData(Qt.UserRole, h.key)
            self.review.setItem(row, 0, c)
            p = QTableWidgetItem()
            p.setData(Qt.DisplayRole, h.page + 1)
            self.review.setItem(row, 1, p)
            self.review.setItem(row, 2, QTableWidgetItem(h.rule_name))
            self.review.setItem(row, 3, QTableWidgetItem(h.text or "(no text — area)"))
        self.review.blockSignals(False)
        n_on = sum(1 for h in self.hits if h.key not in self.excluded)
        pages = len({h.page for h in self.hits if h.key not in self.excluded})
        self.review_summary.setText(f"{n_on} redaction(s) on {pages} page(s); {len(self.excluded)} excluded. "
                                    "Untick a row (or click a box on the page) to keep that text.")

    def _review_item_changed(self, item: QTableWidgetItem):
        if item.column() != 0:
            return
        key = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.excluded.discard(key)
        else:
            self.excluded.add(key)
        self._update_thumb_labels()
        self.render_page()
        n_on = sum(1 for h in self.hits if h.key not in self.excluded)
        self.review_summary.setText(f"{n_on} redaction(s); {len(self.excluded)} excluded.")

    def _review_jump(self, row, _col, _prow, _pcol):
        if 0 <= row < len(getattr(self, "_shown", [])):
            h = self._shown[row]
            self.goto(h.page, focus=h.rect)

    def _set_shown(self, include: bool):
        for h in self._shown_hits():
            if include:
                self.excluded.discard(h.key)
            else:
                self.excluded.add(h.key)
        self._after_exclusion_change()

    # ================================================================ find
    def _find_pattern(self) -> re.Pattern[str] | None:
        text = self.find_edit.text().strip()
        if not text:
            return None
        rule = SearchRule(pattern=text, regex=self.find_regex.isChecked(),
                          case_sensitive=self.find_case.isChecked())
        try:
            return rule.compiled()
        except re.error as e:
            QMessageBox.warning(self, APP_NAME, f"Invalid regular expression: {e}")
            return None

    def run_find(self):
        if not self.session:
            return
        pat = self._find_pattern()
        self.find_results = self.session.find_text(pat) if pat else []
        self.find_list.blockSignals(True)
        self.find_list.clear()
        for pno, _r, t in self.find_results:
            self.find_list.addItem(f"Page {pno + 1}:  {t}")
        self.find_list.blockSignals(False)
        if not self.find_results and pat:
            self.find_list.addItem("No matches.")
        self.render_page()

    def _find_jump(self, row: int):
        if 0 <= row < len(self.find_results):
            pno, r, _ = self.find_results[row]
            self.goto(pno, focus=tuple(r))

    def _find_to_rule(self, target: str):
        text = self.find_edit.text().strip()
        if not text:
            return
        rule = SearchRule(pattern=text, name=f"“{text}”", regex=self.find_regex.isChecked(),
                          case_sensitive=self.find_case.isChecked(), target=target)
        self._add_rule(rule, edit=True)

    # ================================================================ save
    def save_redacted(self):
        if not self.session:
            return
        enabled = [h for h in self.hits if h.key not in self.excluded]
        excluded = [h for h in self.hits if h.key in self.excluded]
        if not enabled:
            if QMessageBox.question(self, APP_NAME, "No redactions are defined. Save a scrubbed copy "
                                    "(metadata etc. removed) anyway?") != QMessageBox.Yes:
                return
        opts_dlg = SaveOptionsDialog(len(enabled), len({h.page for h in enabled}), len(excluded), self)
        if not opts_dlg.exec():
            return
        src = Path(self.session.path)
        default = str(src.with_name(src.stem + "-redacted.pdf"))
        path, _ = QFileDialog.getSaveFileName(self, "Save redacted PDF", default, "PDF files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        opts = OutputOptions(flatten=opts_dlg.flatten.isChecked(), flatten_dpi=opts_dlg.dpi.value())
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            write_redacted(self.session, enabled, path, opts)
            report = verify_output(path, enabled, excluded)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, APP_NAME, f"Saving failed:\n{e}")
            return
        QApplication.restoreOverrideCursor()
        ReportDialog(report.as_text(), report.ok, self).exec()

    def _about(self):
        QMessageBox.about(self, APP_NAME,
                          f"<b>{APP_NAME}</b> {__version__}<br>Offline bulk PDF redaction.<br><br>"
                          f"PyMuPDF {pymupdf.VersionBind} · Qt (PySide6)<br>"
                          "Licensed under the GNU AGPL v3.<br>No data ever leaves this computer.")
