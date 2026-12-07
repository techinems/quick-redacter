"""Dialogs: rule editors, save options and the verification report."""

from __future__ import annotations

import copy
import re
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QSpinBox, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..rules import (CREW_REGEX, DATE_REGEX, SCOPE_LABELS, SIGNATURE_SECTIONS_REGEX, TARGET_LABELS,
                     UUID_REGEX, AreaRule, ImageRule,
                     PageScope, SearchRule, Segmentation)


def _dspin(value: float, lo: float = -2000, hi: float = 5000, step: float = 1.0) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(1)
    w.setSingleStep(step)
    w.setValue(value)
    w.setSuffix(" pt")
    return w


class ScopeEditor(QWidget):
    def __init__(self, scope: PageScope, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()
        for key, label in SCOPE_LABELS.items():
            self.mode.addItem(label, key)
        self.value = QLineEdit(scope.value)
        lay.addWidget(self.mode)
        lay.addWidget(self.value, 1)
        self.mode.currentIndexChanged.connect(self._sync)
        self.mode.setCurrentIndex(self.mode.findData(scope.mode))
        self._sync()

    def _sync(self):
        m = self.mode.currentData()
        self.value.setEnabled(m in ("pages", "containing"))
        self.value.setPlaceholderText({"pages": "e.g. 1-3, 7, 10-",
                                       "containing": "text that must be on the page"}.get(m, ""))

    def scope(self) -> PageScope:
        m = self.mode.currentData()
        return PageScope(m, self.value.text().strip() if m in ("pages", "containing") else "")


class AreaRuleDialog(QDialog):
    def __init__(self, rule: AreaRule, page_label: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Area redaction")
        self._rule = copy.deepcopy(rule)
        form = QFormLayout()
        self.name = QLineEdit(rule.name)
        form.addRow("Name", self.name)
        x0, y0, x1, y1 = rule.rect
        self.x0, self.y0, self.x1, self.y1 = (_dspin(v, 0) for v in (x0, y0, x1, y1))
        row = QHBoxLayout()
        for lbl, w in (("left", self.x0), ("top", self.y0), ("right", self.x1), ("bottom", self.y1)):
            row.addWidget(QLabel(lbl))
            row.addWidget(w)
        form.addRow("Box", row)
        self.scope = ScopeEditor(rule.scope)
        form.addRow("Apply to", self.scope)
        hint = QLabel("Coordinates are in points (1/72 inch) from the top-left of the unrotated "
                      f"page. Drawn on {page_label}.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(bb)

    def rule(self) -> AreaRule:
        r = self._rule
        r.name = self.name.text().strip() or "Area"
        xs = sorted((self.x0.value(), self.x1.value()))
        ys = sorted((self.y0.value(), self.y1.value()))
        r.rect = (xs[0], ys[0], xs[1], ys[1])
        r.scope = self.scope.scope()
        return r


class SearchRuleDialog(QDialog):
    """Edit a search rule with a live match count."""

    def __init__(self, rule: SearchRule, tester: Callable[[SearchRule], tuple[int, int, list[str]]] | None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Search redaction rule")
        self.setMinimumWidth(560)
        self._rule = copy.deepcopy(rule)
        self._tester = tester

        self.name = QLineEdit(rule.name)
        self.pattern = QLineEdit(rule.pattern)
        self.pattern.setPlaceholderText("Label or text to find, e.g. DOB:")
        self.regex = QCheckBox("Regular expression")
        self.regex.setChecked(rule.regex)
        self.case = QCheckBox("Match case")
        self.case.setChecked(rule.case_sensitive)
        self.target = QComboBox()
        for key, label in TARGET_LABELS.items():
            self.target.addItem(label, key)
        self.target.setCurrentIndex(self.target.findData(rule.target))

        # --- next-words options
        nw = QWidget()
        f = QFormLayout(nw)
        f.setContentsMargins(0, 0, 0, 0)
        self.max_words = QSpinBox()
        self.max_words.setRange(1, 50)
        self.max_words.setValue(rule.max_words)
        self.first_gap = _dspin(rule.first_gap, 0)
        self.max_gap = _dspin(rule.max_gap, 0)
        self.stop_at_label = QCheckBox("Stop at the next label (“Label:” or “Label :”)")
        self.stop_at_label.setChecked(rule.stop_at_label)
        self.stop_regex = QLineEdit(rule.stop_regex)
        self.stop_regex.setPlaceholderText(r"e.g. ^Age\b  (regex; value stops before this)")
        self.value_regex = QLineEdit(rule.value_regex)
        self.value_regex.setPlaceholderText("optional regex; only this part of the value is redacted")
        date_btn = QPushButton("Dates")
        date_btn.setToolTip("Only redact dates (e.g. keep the age next to a date of birth)")
        date_btn.clicked.connect(lambda: self.value_regex.setText(DATE_REGEX))
        vr = QHBoxLayout()
        vr.addWidget(self.value_regex, 1)
        vr.addWidget(date_btn)
        f.addRow("Max words", self.max_words)
        f.addRow("Max distance to value", self.first_gap)
        f.addRow("Max gap between words", self.max_gap)
        f.addRow("", self.stop_at_label)
        f.addRow("Stop before", self.stop_regex)
        f.addRow("Only redact", vr)
        self.extra_lines = QSpinBox()
        self.extra_lines.setRange(0, 20)
        self.extra_lines.setValue(rule.extra_lines)
        self.extra_lines.setToolTip("The value may continue on this many lines below, starting in the "
                                    "same column (e.g. a two-line address)")
        f.addRow("Continues on lines below (max)", self.extra_lines)
        self.until_regex = QLineEdit(rule.until_regex)
        self.until_regex.setPlaceholderText("regex, e.g. Scene\\s*Grid: take every line down to that field")
        f.addRow("…or continues until field", self.until_regex)

        # --- box options
        bx = QWidget()
        g = QFormLayout(bx)
        g.setContentsMargins(0, 0, 0, 0)
        self.dx = _dspin(rule.dx)
        self.dy = _dspin(rule.dy)
        self.width = _dspin(rule.width, 1)
        self.height = _dspin(rule.height, 0)
        g.addRow("Offset x", self.dx)
        g.addRow("Offset y", self.dy)
        g.addRow("Width", self.width)
        g.addRow("Height (0 = label height)", self.height)

        self.stack = QStackedWidget()
        self.stack.addWidget(QLabel("Redacts exactly the text that matched."))
        self.stack.addWidget(nw)
        self.stack.addWidget(bx)

        self.padding = _dspin(rule.padding, 0, 50, 0.5)

        self.spread = QCheckBox("Also redact every other occurrence of each value found (whole document)")
        self.spread.setChecked(rule.spread)
        self.spread_parts = QCheckBox("…and each word of it on its own (use for names: “DOE, JOHN” → Doe, John)")
        self.spread_parts.setChecked(rule.spread_parts)
        self.spread_lower = QCheckBox("Skip all-lowercase occurrences (fewer false hits like “will”, “may”)")
        self.spread_lower.setChecked(rule.spread_ignore_lowercase)
        self.parts_scope = QComboBox()
        self.parts_scope.addItem("only in the same report (needs Report Boundaries)", "report")
        self.parts_scope.addItem("anywhere in the document", "document")
        self.parts_scope.setCurrentIndex(max(0, self.parts_scope.findData(rule.parts_scope)))
        ps = QHBoxLayout()
        ps.addWidget(QLabel("      Single words are redacted"))
        ps.addWidget(self.parts_scope, 1)
        sp = QGroupBox("Spread")
        spl = QVBoxLayout(sp)
        for w in (self.spread, self.spread_parts):
            spl.addWidget(w)
        spl.addLayout(ps)
        spl.addWidget(self.spread_lower)
        note = QLabel("Full values, and every way of writing a full name (“DOE, JOHN A” ↔ “John A. Doe”), "
                      "are always redacted across the whole document.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        spl.addWidget(note)

        self.scope = ScopeEditor(rule.scope)

        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextSelectableByMouse)

        form = QFormLayout()
        form.addRow("Name", self.name)
        prow = QHBoxLayout()
        prow.addWidget(self.pattern, 1)
        prow.addWidget(self.regex)
        prow.addWidget(self.case)
        form.addRow("Find", prow)
        form.addRow("Redact", self.target)
        form.addRow("", self.stack)
        form.addRow("Padding", self.padding)
        form.addRow("Search pages", self.scope)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(sp)
        lay.addWidget(self.result)
        lay.addWidget(bb)

        self._timer = QTimer(self, singleShot=True, interval=250)
        self._timer.timeout.connect(self._test)
        for w in (self.pattern, self.stop_regex, self.value_regex, self.scope.value, self.until_regex):
            w.textChanged.connect(self._timer.start)
        for w in (self.regex, self.case, self.stop_at_label, self.spread, self.spread_parts, self.spread_lower):
            w.toggled.connect(self._timer.start)
        self.parts_scope.currentIndexChanged.connect(self._timer.start)
        for w in (self.max_words, self.first_gap, self.max_gap, self.dx, self.dy, self.width,
                  self.height, self.padding, self.extra_lines):
            w.valueChanged.connect(self._timer.start)
        self.target.currentIndexChanged.connect(self._sync_target)
        self.scope.mode.currentIndexChanged.connect(self._timer.start)
        self.spread.toggled.connect(self._sync_spread)
        self._sync_target()
        self._sync_spread()

    def _sync_target(self):
        t = self.target.currentData()
        self.stack.setCurrentIndex({"match": 0, "next_words": 1}.get(t, 2))
        self._timer.start()

    def _sync_spread(self):
        on = self.spread.isChecked()
        self.spread_parts.setEnabled(on)
        self.spread_lower.setEnabled(on)
        self.parts_scope.setEnabled(on)

    def _validate(self) -> str | None:
        if not self.pattern.text().strip():
            return "Enter text or a pattern to find."
        for label, text, is_re in (("Find", self.pattern.text(), self.regex.isChecked()),
                                   ("Stop before", self.stop_regex.text(), True),
                                   ("Only redact", self.value_regex.text(), True),
                                   ("Until field", self.until_regex.text(), True)):
            if is_re and text:
                try:
                    re.compile(text)
                except re.error as e:
                    return f"{label}: invalid regular expression ({e})."
        return None

    def _test(self):
        err = self._validate()
        if err:
            self.result.setText(f"<span style='color:#c0392b'>{err}</span>")
            return
        if not self._tester:
            return
        hits, pages, samples, _kept = self._tester(self.rule())
        s = ", ".join(f"“{x}”" for x in samples[:8])
        self.result.setText(f"<b>{hits}</b> redaction(s) on <b>{pages}</b> page(s)." +
                            (f"<br>Found: {s}{' …' if len(samples) > 8 else ''}" if s else ""))

    def _accept(self):
        err = self._validate()
        if err:
            self.result.setText(f"<span style='color:#c0392b'>{err}</span>")
            return
        self.accept()

    def rule(self) -> SearchRule:
        r = copy.deepcopy(self._rule)
        r.name = self.name.text().strip() or self.pattern.text().strip()
        r.pattern = self.pattern.text().strip()
        r.regex = self.regex.isChecked()
        r.case_sensitive = self.case.isChecked()
        r.target = self.target.currentData()
        r.max_words = self.max_words.value()
        r.first_gap = self.first_gap.value()
        r.max_gap = self.max_gap.value()
        r.stop_at_label = self.stop_at_label.isChecked()
        r.stop_regex = self.stop_regex.text().strip()
        r.value_regex = self.value_regex.text().strip()
        r.extra_lines = self.extra_lines.value()
        r.until_regex = self.until_regex.text().strip()
        r.parts_scope = self.parts_scope.currentData()
        r.dx, r.dy = self.dx.value(), self.dy.value()
        r.width, r.height = self.width.value(), self.height.value()
        r.padding = self.padding.value()
        r.spread = self.spread.isChecked()
        r.spread_parts = self.spread_parts.isChecked()
        r.spread_ignore_lowercase = self.spread_lower.isChecked()
        r.scope = self.scope.scope()
        return r


class ImageRuleDialog(QDialog):
    """Images and hand-drawn marks near a label (signatures)."""

    def __init__(self, rule: ImageRule, tester=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Signature / image redaction")
        self.setMinimumWidth(520)
        self._rule = copy.deepcopy(rule)
        self._tester = tester
        self.name = QLineEdit(rule.name)
        self.mode = QComboBox()
        self.mode.addItem("Inside form sections (e.g. SIGNATURES, HIPAA)", "sections")
        self.mode.addItem("Near a text label", "near_label")
        self.mode.setCurrentIndex(max(0, self.mode.findData(rule.mode)))
        self.sections = QLineEdit(rule.sections)
        self.sections.setPlaceholderText("regex of section headers, e.g. SIGNATURE|HIPAA|REFUSAL")
        sec_btn = QPushButton("Default")
        sec_btn.clicked.connect(lambda: self.sections.setText(SIGNATURE_SECTIONS_REGEX))
        self.pattern = QLineEdit(rule.pattern)
        self.regex = QCheckBox("Regular expression")
        self.regex.setChecked(rule.regex)
        self.distance = _dspin(rule.distance, 0, 1000)
        self.keep_near = QLineEdit(rule.keep_near)
        self.keep_near.setPlaceholderText("regex, e.g. crew|medic|emt (empty = redact all)")
        crew_btn = QPushButton("Crew")
        crew_btn.clicked.connect(lambda: self.keep_near.setText(CREW_REGEX))
        self.images = QCheckBox("Images (scanned/captured signatures, photos)")
        self.images.setChecked(rule.include_images)
        self.drawings = QCheckBox("Hand-drawn strokes (signatures captured as vector ink)")
        self.drawings.setChecked(rule.include_drawings)
        self.scope = ScopeEditor(rule.scope)
        self.result = QLabel()
        form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Redact signatures", self.mode)
        srow = QHBoxLayout()
        srow.addWidget(self.sections, 1)
        srow.addWidget(sec_btn)
        form.addRow("Sections", srow)
        prow = QHBoxLayout()
        prow.addWidget(self.pattern, 1)
        prow.addWidget(self.regex)
        form.addRow("Near text", prow)
        form.addRow("Within", self.distance)
        krow = QHBoxLayout()
        krow.addWidget(self.keep_near, 1)
        krow.addWidget(crew_btn)
        form.addRow("Keep if nearest label has", krow)
        form.addRow("", self.images)
        form.addRow("", self.drawings)
        form.addRow("Pages", self.scope)
        hint = QLabel("Sections: centred all-caps headers (grey bars) start a section, which continues "
                      "across page breaks until the next header; everything signature-like inside a "
                      "matching section is redacted, whoever signed. Near a label: each signature "
                      "belongs to its nearest label. Items not redacted are listed unticked in Review. "
                      "Logos repeated on several pages, boxes, bars and underlines are never touched.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(self.result)
        lay.addWidget(bb)
        self._timer = QTimer(self, singleShot=True, interval=250)
        self._timer.timeout.connect(self._test)
        self.pattern.textChanged.connect(self._timer.start)
        self.distance.valueChanged.connect(self._timer.start)
        self.keep_near.textChanged.connect(self._timer.start)
        self.sections.textChanged.connect(self._timer.start)
        self.mode.currentIndexChanged.connect(self._sync_mode)
        self._sync_mode()
        for w in (self.regex, self.images, self.drawings):
            w.toggled.connect(self._timer.start)
        self._timer.start()

    def _sync_mode(self):
        sec = self.mode.currentData() == "sections"
        self.sections.setEnabled(sec)
        for w in (self.pattern, self.regex, self.distance, self.keep_near):
            w.setEnabled(not sec)
        self._timer.start()

    def _test(self):
        if self._tester:
            try:
                re.compile(self.sections.text())
                re.compile(self.keep_near.text())
            except re.error as e:
                self.result.setText(f"<span style='color:#c0392b'>Keep: invalid regex ({e})</span>")
                return
            n, pages, _, kept = self._tester(self.rule())
            self.result.setText(f"<b>{n - kept}</b> signature/image box(es) to redact on <b>{pages}</b> "
                                f"page(s); <b>{kept}</b> kept.")

    def rule(self) -> ImageRule:
        r = copy.deepcopy(self._rule)
        r.name = self.name.text().strip() or "Signatures"
        r.pattern = self.pattern.text().strip()
        r.regex = self.regex.isChecked()
        r.distance = self.distance.value()
        r.keep_near = self.keep_near.text().strip()
        r.mode = self.mode.currentData()
        r.sections = self.sections.text().strip()
        r.include_images = self.images.isChecked()
        r.include_drawings = self.drawings.isChecked()
        r.scope = self.scope.scope()
        return r


class SegmentationDialog(QDialog):
    """Where each report (PCR) starts: a per-report ID such as a footer UUID."""

    def __init__(self, seg: Segmentation | None, tester=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Report boundaries")
        self.setMinimumWidth(560)
        seg = seg or Segmentation(enabled=False)
        self._tester = tester
        self.enabled = QCheckBox("This PDF contains several reports, each with its own ID on every page")
        self.enabled.setChecked(seg.enabled)
        self.pattern = QLineEdit(seg.pattern)
        uuid_btn = QPushButton("UUID")
        uuid_btn.clicked.connect(lambda: self.pattern.setText(UUID_REGEX))
        self.bottom = QSpinBox()
        self.bottom.setRange(1, 100)
        self.bottom.setSuffix(" %")
        self.bottom.setValue(round(seg.bottom_fraction * 100))
        self.result = QLabel()
        self.result.setWordWrap(True)
        form = QFormLayout()
        row = QHBoxLayout()
        row.addWidget(self.pattern, 1)
        row.addWidget(uuid_btn)
        form.addRow("Report ID (regex)", row)
        form.addRow("Look in the bottom", self.bottom)
        hint = QLabel("Pages with the same ID belong to the same report; a page without one belongs to "
                      "the report before it. Used so a name's single words (e.g. a first name “Will”) "
                      "are only redacted inside that patient's own report. Use 100 % to search the "
                      "whole page.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.enabled)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(self.result)
        lay.addWidget(bb)
        self._timer = QTimer(self, singleShot=True, interval=250)
        self._timer.timeout.connect(self._test)
        self.pattern.textChanged.connect(self._timer.start)
        self.bottom.valueChanged.connect(self._timer.start)
        self.enabled.toggled.connect(self._timer.start)
        self._timer.start()

    def segmentation(self) -> Segmentation:
        return Segmentation(pattern=self.pattern.text().strip(), bottom_fraction=self.bottom.value() / 100,
                            enabled=self.enabled.isChecked())

    def _test(self):
        try:
            re.compile(self.pattern.text())
        except re.error as e:
            self.result.setText(f"<span style='color:#c0392b'>Invalid regular expression: {e}</span>")
            return
        if self._tester:
            self.result.setText(self._tester(self.segmentation()))


class SaveOptionsDialog(QDialog):
    def __init__(self, n_hits: int, n_pages: int, n_excluded: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Save redacted PDF")
        lay = QVBoxLayout(self)
        msg = QLabel(f"<b>{n_hits}</b> redaction box(es) on <b>{n_pages}</b> page(s) will be applied."
                     + (f"<br>{n_excluded} match(es) you excluded will be kept." if n_excluded else ""))
        lay.addWidget(msg)
        lay.addWidget(QLabel("Always done: text and image pixels under every box are deleted; metadata, "
                             "bookmarks, form data, annotations, attachments, links, hidden text "
                             "and JavaScript are removed."))
        lay.itemAt(1).widget().setWordWrap(True)
        self.flatten = QCheckBox("Also flatten every page to an image (maximum safety, text is no "
                                 "longer selectable/searchable, larger file)")
        self.dpi = QSpinBox()
        self.dpi.setRange(72, 600)
        self.dpi.setValue(200)
        self.dpi.setSuffix(" dpi")
        row = QHBoxLayout()
        row.addWidget(self.flatten, 1)
        row.addWidget(self.dpi)
        lay.addLayout(row)
        self.dpi.setEnabled(False)
        self.flatten.toggled.connect(self.dpi.setEnabled)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel)
        bb.addButton("Choose file & save…", QDialogButtonBox.AcceptRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class ReportDialog(QDialog):
    def __init__(self, text: str, ok: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Verification report")
        self.resize(640, 420)
        lay = QVBoxLayout(self)
        head = QLabel("✔ Redacted PDF saved and verified." if ok else
                      "⚠ Saved, but verification found items to review.")
        head.setStyleSheet("font-size: 15px; font-weight: 600; color: %s" % ("#1e8449" if ok else "#b9770e"))
        lay.addWidget(head)
        box = QPlainTextEdit(text)
        box.setReadOnly(True)
        f = QFont("Menlo")
        f.setStyleHint(QFont.Monospace)
        box.setFont(f)
        lay.addWidget(box, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        bb.button(QDialogButtonBox.Close).clicked.connect(self.accept)
        lay.addWidget(bb)
