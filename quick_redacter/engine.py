"""Redaction engine: find what to redact, apply it, scrub, and verify.

Pipeline
--------
1. ``RedactionSession`` opens the source PDF *in memory* (the original file is
   never written to) and "bakes" annotations and form fields into ordinary
   page content, so that form-field values (often how ePCR exports carry
   patient names) are searchable and removable like any other text.
2. ``find_hits`` turns rules into concrete rectangles ("hits") per page.
3. ``write_redacted`` applies true redactions with PyMuPDF (text glyphs under a
   box are deleted from the content stream, image pixels under a box are
   blanked, vector art fully under a box is removed), scrubs everything else
   that can carry PHI (metadata, XMP, bookmarks, attachments, embedded files,
   JavaScript, links, hidden text, thumbnails, leftover form data), optionally
   flattens each page to an image, and saves with garbage collection so no
   orphaned copies of the old content survive.
4. ``verify_output`` re-opens the written file and checks that nothing is left
   inside any box, that the redacted values appear nowhere else, and that the
   document carries no metadata, annotations, attachments or bookmarks.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable, Iterable

import pymupdf

from .rules import (AreaRule, ImageRule, PageScope, Rule, SearchRule, Segmentation,
                    parse_page_spec)

# Ligatures are expanded so that names such as "Griffin" are matched normally.
_TEXT_FLAGS = (pymupdf.TEXTFLAGS_RAWDICT | pymupdf.TEXT_PRESERVE_WHITESPACE) & ~(
    pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_PRESERVE_IMAGES
)

# Name parts never spread on their own (titles, suffixes, connectors).
_SPREAD_STOPWORDS = {
    "jr", "sr", "ii", "iii", "iv", "mr", "mrs", "ms", "miss", "dr", "md", "do",
    "rn", "the", "and", "of", "de", "la", "le", "van", "von", "na", "n/a",
    "unknown", "none", "patient", "pt", "name",
}


class PasswordRequired(Exception):
    pass


# ------------------------------------------------------------------ models


@dataclass
class Line:
    text: str
    boxes: list[pymupdf.Rect]  # one per character of ``text``
    bbox: pymupdf.Rect

    def span_rect(self, start: int, end: int) -> pymupdf.Rect | None:
        r = pymupdf.Rect()
        for i in range(start, end):
            if not self.text[i].isspace():
                r |= self.boxes[i]
        return None if r.is_empty else r


@dataclass
class Hit:
    page: int
    rect: tuple[float, float, float, float]  # unrotated page coordinates
    rule_id: str
    rule_name: str
    text: str
    source: str  # "area" | "search" | "spread" | "image"
    spread_terms: tuple[str, ...] = ()  # spread across the whole document
    local_terms: tuple[str, ...] = ()  # spread only within ``report_pages``
    report_pages: tuple[int, ...] = ()
    # Found but kept by default (e.g. crew signatures); listed for review so the
    # user can still choose to redact it.
    default_off: bool = False
    # False for the 2nd+ line of a multi-line value: its text is shown for
    # review but only the whole value is spread and verified.
    is_value: bool = True

    @property
    def key(self) -> str:
        x0, y0, x1, y1 = self.rect
        return f"{self.rule_id}|{self.page}|{x0:.0f},{y0:.0f},{x1:.0f},{y1:.0f}"

    @property
    def prect(self) -> pymupdf.Rect:
        return pymupdf.Rect(self.rect)


@dataclass
class CheckResult:
    name: str
    ok: bool
    details: list[str] = field(default_factory=list)


@dataclass
class VerificationReport:
    output_path: str
    checks: list[CheckResult]
    pages: int
    redactions: int

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def as_text(self) -> str:
        lines = [f"Output: {os.path.basename(self.output_path)}",
                 f"Pages: {self.pages}   Redaction boxes applied: {self.redactions}",
                 "Overall: " + ("PASSED" if self.ok else "NEEDS REVIEW"), ""]
        for c in self.checks:
            lines.append(("✔ " if c.ok else "✘ ") + c.name)
            lines.extend("    " + d for d in c.details[:50])
            if len(c.details) > 50:
                lines.append(f"    … and {len(c.details) - 50} more")
        return "\n".join(lines)


# ----------------------------------------------------------------- session


class RedactionSession:
    """An in-memory working copy of a source PDF."""

    def __init__(self, path: str, password: str | None = None):
        self.path = path
        doc = pymupdf.open(path)
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                doc.close()
                raise PasswordRequired(path)
        if not doc.is_pdf:
            doc.close()
            raise ValueError("Only PDF files are supported.")
        # Re-open from bytes so the working copy is fully detached from the file
        # (and decrypted), then bake annotations/form fields into page content.
        data = doc.tobytes()
        doc.close()
        self.doc = pymupdf.open("pdf", data)
        if self.doc.is_form_pdf or any(True for p in self.doc for _ in p.annots()):
            try:
                self.doc.bake(annots=True, widgets=True)
            except Exception:  # pragma: no cover - very unusual documents
                pass
        self._lines: dict[int, list[Line]] = {}
        self._text: dict[int, str] = {}
        self.segmentation: Segmentation | None = None
        self.report_of: list[int] = [0] * self.doc.page_count
        self.report_keys: list[str] = []
        self._labels: set[tuple[str, ...]] | None = None
        self._sections: list[list[tuple[float, str]]] | None = None
        self._section_top: list[str] = []
        self._drawings: dict[int, list[dict]] = {}

    # -- field labels learned from the document itself
    def known_labels(self) -> set[tuple[str, ...]]:
        """Multi-word labels such as ("reason", "for", "transport").

        Every word run that ends in a label ("Word:" or "Word :") yields its
        suffixes; a suffix seen in two or more reports (or pages, without
        report boundaries) is a label of the form, while a suffix that also
        swallows the end of a value ("A Reason for Transport") is not repeated.
        """
        if self._labels is None:
            by_reports = self.segmentation is not None and self.report_count > 1
            seen: dict[tuple[str, ...], set[int]] = {}
            for p in range(self.page_count):
                key = self.report_of[p] if by_reports else p
                for ln in self.lines(p):
                    words = _group_words(list(zip(ln.text, ln.boxes)))
                    texts = ["".join(c for c, _ in w) for w in words]
                    for k in range(len(texts)):
                        if not _is_label_at(texts, k) or texts[k].startswith(":"):
                            continue
                        for start in range(k, max(-1, k - 5), -1):
                            if start < k and _word_rect(words[start + 1]).x0 - _word_rect(words[start]).x1 > 6:
                                break
                            phrase = _label_phrase(texts[start:k + 1])
                            seen.setdefault(phrase, set()).add(key)
            self._labels = {ph for ph, keys in seen.items() if len(keys) >= 2}
        return self._labels

    # -- form sections (RescueNet grey bars: "SIGNATURES", "CREW INFORMATION")
    def _compute_sections(self) -> None:
        cands: list[tuple[int, float, str]] = []
        for p in range(self.page_count):
            page = self.doc[p]
            box = pymupdf.Rect(page.cropbox)
            width = box.width or 1.0
            centre = box.width / 2
            for ln in self.lines(p):
                t = _norm_ws(ln.text)
                if _is_section_header(t) and abs((ln.bbox.x0 + ln.bbox.x1) / 2 - centre) <= 0.12 * width:
                    cands.append((p, ln.bbox.y0, t))
        # Page furniture (same caps text at the same height on most pages) is not a section.
        from collections import Counter
        counts = Counter((t, round(y / 4)) for _p, y, t in cands)
        furniture = {k for k, v in counts.items()
                     if self.page_count >= 3 and v >= max(3, 0.5 * self.page_count)}
        self._sections = [[] for _ in range(self.page_count)]
        for p, y, t in cands:
            if (t, round(y / 4)) not in furniture:
                self._sections[p].append((y, t))
        for lst in self._sections:
            lst.sort()
        self._section_top = []
        current = ""
        for p in range(self.page_count):
            if p and self.report_of[p] != self.report_of[p - 1]:
                current = ""  # a new report starts outside any section
            self._section_top.append(current)
            if self._sections[p]:
                current = self._sections[p][-1][1]

    def section_at(self, page: int, y: float) -> str:
        """Name of the section that contains height ``y`` on ``page`` ('' if none).
        Sections continue across page breaks within a report."""
        if self._sections is None:
            self._compute_sections()
        current = self._section_top[page]
        for hy, name in self._sections[page]:
            if hy <= y:
                current = name
            else:
                break
        return current

    def drawings(self, page: int) -> list[dict]:
        if page not in self._drawings:
            self._drawings[page] = self.doc[page].get_drawings()
        return self._drawings[page]

    # -- reports (e.g. one PCR each) inside the combined PDF
    def set_segmentation(self, seg: Segmentation | None) -> None:
        self._labels = None
        self._sections = None
        self.segmentation = seg if seg and seg.enabled and seg.pattern.strip() else None
        self.report_of = [0] * self.page_count
        self.report_keys = []
        if self.segmentation is None:
            return
        rx = re.compile(self.segmentation.pattern, re.IGNORECASE)
        frac = min(1.0, max(0.01, self.segmentation.bottom_fraction))
        ids: dict[str, int] = {}
        current = -1
        for p in range(self.page_count):
            page = self.doc[p]
            height = pymupdf.Rect(page.cropbox).height
            cutoff = page.cropbox.y0 + height * (1.0 - frac)
            key = None
            for ln in self.lines(p):
                if ln.bbox.y1 < cutoff:
                    continue
                m = rx.search(ln.text)
                if m:
                    key = m.group(0).lower()
                    break
            if key is not None:
                if key not in ids:
                    ids[key] = len(ids)
                    self.report_keys.append(key)
                current = ids[key]
            self.report_of[p] = max(current, 0)
        if not self.report_keys:
            self.report_keys = []

    @property
    def report_count(self) -> int:
        return max(1, len(self.report_keys))

    def report_pages(self, page: int) -> list[int]:
        rid = self.report_of[page]
        return [p for p in range(self.page_count) if self.report_of[p] == rid]

    # -- basic info
    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def page(self, index: int) -> pymupdf.Page:
        return self.doc[index]

    def has_text_layer(self) -> bool:
        return any(self.page_text(i).strip() for i in range(min(self.page_count, 5)))

    # -- text model
    def lines(self, index: int) -> list[Line]:
        if index not in self._lines:
            self._lines[index] = _extract_lines(self.doc[index])
        return self._lines[index]

    def page_text(self, index: int) -> str:
        if index not in self._text:
            self._text[index] = "\n".join(ln.text for ln in self.lines(index))
        return self._text[index]

    def scope_pages(self, scope: PageScope) -> list[int]:
        n = self.page_count
        if scope.mode == "all":
            return list(range(n))
        if scope.mode == "odd":
            return list(range(0, n, 2))
        if scope.mode == "even":
            return list(range(1, n, 2))
        if scope.mode == "pages":
            return sorted(parse_page_spec(scope.value, n))
        if scope.mode == "containing":
            needle = " ".join(scope.value.split()).lower()
            if not needle:
                return []
            return [i for i in range(n)
                    if needle in " ".join(self.page_text(i).split()).lower()]
        raise ValueError(scope.mode)

    def find_text(self, pattern: re.Pattern[str]) -> list[tuple[int, pymupdf.Rect, str]]:
        out = []
        for i in range(self.page_count):
            for ln in self.lines(i):
                for m in pattern.finditer(ln.text):
                    if m.end() > m.start():
                        r = ln.span_rect(m.start(), m.end())
                        if r is not None:
                            out.append((i, r, m.group(0)))
        return out

    def close(self) -> None:
        self.doc.close()


def _extract_lines(page: pymupdf.Page) -> list[Line]:
    raw = page.get_text("rawdict", flags=_TEXT_FLAGS)
    lines: list[Line] = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            chars: list[str] = []
            boxes: list[pymupdf.Rect] = []
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    chars.append(ch["c"])
                    boxes.append(pymupdf.Rect(ch["bbox"]))
            if not chars:
                continue
            bbox = pymupdf.Rect()
            for b in boxes:
                bbox |= b
            lines.append(Line("".join(chars), boxes, bbox))
    return lines


# ------------------------------------------------------------- hit finding


def _pad(r: pymupdf.Rect, p: float) -> pymupdf.Rect:
    return pymupdf.Rect(r.x0 - p, r.y0 - p, r.x1 + p, r.y1 + p)


def _norm_ws(s: str) -> str:
    return " ".join(s.split())


def _v_overlap(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    inter = min(a.y1, b.y1) - max(a.y0, b.y0)
    h = min(a.height, b.height) or 1.0
    return inter / h


def _chars_right_of(session: RedactionSession, page: int, anchor: pymupdf.Rect,
                    own_line: Line, own_end: int) -> list[tuple[str, pymupdf.Rect]]:
    """Characters on the same visual line as ``anchor``, to its right, sorted by x."""
    chars: list[tuple[str, pymupdf.Rect]] = []
    for ln in session.lines(page):
        if _v_overlap(ln.bbox, anchor) < 0.5:
            continue
        for idx, (c, box) in enumerate(zip(ln.text, ln.boxes)):
            if ln is own_line:
                if idx < own_end:
                    continue
            elif (box.x0 + box.x1) / 2 < anchor.x1 or _v_overlap(box, anchor) < 0.5:
                continue
            chars.append((c, box))
    chars.sort(key=lambda t: t[1].x0)
    return chars


def _group_words(chars: list[tuple[str, pymupdf.Rect]]) -> list[list[tuple[str, pymupdf.Rect]]]:
    words: list[list[tuple[str, pymupdf.Rect]]] = []
    cur: list[tuple[str, pymupdf.Rect]] = []
    prev: pymupdf.Rect | None = None
    for c, box in chars:
        if c.isspace():
            if cur:
                words.append(cur)
                cur = []
            prev = box
            continue
        if cur and prev is not None and box.x0 - prev.x1 > max(1.5, 0.25 * box.height):
            words.append(cur)
            cur = []
        cur.append((c, box))
        prev = box
    if cur:
        words.append(cur)
    return words


def _word_rect(word: list[tuple[str, pymupdf.Rect]]) -> pymupdf.Rect:
    r = pymupdf.Rect()
    for _, b in word:
        r |= b
    return r


def _label_phrase(texts: list[str]) -> tuple[str, ...]:
    return tuple(t.lower().rstrip(":") for t in texts)


def _is_section_header(t: str) -> bool:
    letters = sum(1 for c in t if c.isalpha())
    return (4 <= letters and len(t) <= 50 and ":" not in t and t == t.upper()
            and re.fullmatch(r"[A-Z0-9][A-Z0-9 &/(),.'#-]*", t) is not None)


def _is_label_at(texts: list[str], k: int) -> bool:
    """Word ``k`` ends a label: "Phone:" or "Phone" followed by ":" ("Phone :")."""
    return texts[k].endswith(":") or (k + 1 < len(texts) and texts[k + 1].startswith(":"))


def _select_words(words: list[list[tuple[str, pymupdf.Rect]]], start_x: float, first_gap: float,
                  rule: SearchRule, pattern: re.Pattern[str], stop_re: re.Pattern[str] | None,
                  limit: int, labels: set[tuple[str, ...]] = frozenset()
                  ) -> list[list[tuple[str, pymupdf.Rect]]]:
    texts = ["".join(c for c, _ in w) for w in words]
    chosen: list[list[tuple[str, pymupdf.Rect]]] = []
    prev_x1 = start_x
    for k, w in enumerate(words):
        wr = _word_rect(w)
        gap = wr.x0 - prev_x1
        if gap > (first_gap if not chosen else rule.max_gap):
            break
        rest = " ".join(texts[k:])
        if k > 0 and pattern.match(rest):  # the same label again
            break
        if stop_re and stop_re.match(rest):
            break
        # Stop at the next label. (Deliberately no guessing about multi-word
        # labels: cutting a value short would leave PHI behind, while taking
        # one extra word of a label only over-redacts.)
        if rule.stop_at_label and (texts[k].startswith(":") or _is_label_at(texts, k)):
            break
        # A known multi-word label of this form starts here ("Reason for Transport:").
        if rule.stop_at_label and labels and any(
                _is_label_at(texts, j) and _label_phrase(texts[k:j + 1]) in labels
                for j in range(k, min(k + 5, len(texts)))):
            break
        chosen.append(w)
        prev_x1 = wr.x1
        if len(chosen) >= limit:
            break
    return chosen


def _line_chars_in_band(session: RedactionSession, page: int, y0: float, y1: float,
                        xmin: float) -> tuple[list[tuple[str, pymupdf.Rect]], float]:
    """Characters whose vertical centre is in [y0, y1] and that start at or right of xmin."""
    chars = []
    bottom = y0
    for ln in session.lines(page):
        if ln.bbox.y1 < y0 or ln.bbox.y0 > y1:
            continue
        for c, b in zip(ln.text, ln.boxes):
            cy = (b.y0 + b.y1) / 2
            if y0 <= cy <= y1 and b.x0 >= xmin:
                chars.append((c, b))
                bottom = max(bottom, b.y1)
    chars.sort(key=lambda t: t[1].x0)
    return chars, bottom


def _words_to_hits(chosen: list[list[tuple[str, pymupdf.Rect]]], rule: SearchRule
                   ) -> list[tuple[pymupdf.Rect, str]]:
    s_chars: list[str] = []
    s_boxes: list[pymupdf.Rect | None] = []
    for i, w in enumerate(chosen):
        if i:
            s_chars.append(" ")
            s_boxes.append(None)
        for c, b in w:
            s_chars.append(c)
            s_boxes.append(b)
    value = "".join(s_chars)
    if rule.value_regex:
        flags = 0 if rule.case_sensitive else re.IGNORECASE
        spans = [(vm.start(), vm.end()) for vm in re.finditer(rule.value_regex, value, flags)
                 if vm.end() > vm.start()]
    else:
        spans = [(0, len(value))]
    out = []
    for a, b in spans:
        r = pymupdf.Rect()
        for bx in s_boxes[a:b]:
            if bx is not None:
                r |= bx
        if not r.is_empty:
            out.append((r, value[a:b].strip()))
    return out


def _next_words_value(session: RedactionSession, page: int, line: Line, m: re.Match[str],
                      anchor: pymupdf.Rect, rule: SearchRule,
                      pattern: re.Pattern[str]) -> list[tuple[pymupdf.Rect, str]]:
    stop_re = re.compile(rule.stop_regex, re.IGNORECASE) if rule.stop_regex else None
    labels = session.known_labels() if rule.stop_at_label else set()
    words = _group_words(_chars_right_of(session, page, anchor, line, m.end()))
    chosen = _select_words(words, anchor.x1, rule.first_gap, rule, pattern, stop_re, rule.max_words, labels)
    out = _words_to_hits(chosen, rule) if chosen else []
    line_h = max(anchor.height, 1.0)

    if rule.until_regex:
        until = _until_value(session, page, anchor, chosen, rule)
        if until is not None:
            out.extend(until)
            return _join_multiline(out, rule)
    if not chosen:
        return []

    # Continuation lines: text directly below the value, starting in the same
    # column (multi-line addresses). Stops at a blank line, at text that starts
    # elsewhere, or at the next label.
    col_x = _word_rect(chosen[0]).x0
    prev_bottom = max(_word_rect(w).y1 for w in chosen)
    remaining = rule.max_words - len(chosen)
    for _ in range(max(0, rule.extra_lines)):
        if remaining <= 0:
            break
        chars, _bottom = _line_chars_in_band(session, page, prev_bottom - 0.2 * line_h,
                                             prev_bottom + 0.9 * line_h, col_x - 2)
        words = _group_words(chars)
        if not words or abs(_word_rect(words[0]).x0 - col_x) > 4:
            break
        if rule.stop_at_label and any(":" in "".join(c for c, _ in w) for w in words):
            break  # that line is another field ("Location Type : …")
        more = _select_words(words, _word_rect(words[0]).x0, 0.5, rule, pattern, stop_re, remaining, labels)
        if not more:
            break
        out.extend(_words_to_hits(more, rule))
        remaining -= len(more)
        prev_bottom = max(_word_rect(w).y1 for w in more)
    return _join_multiline(out, rule)


def _join_multiline(out: list[tuple[pymupdf.Rect, str]], rule: SearchRule
                    ) -> list[tuple[pymupdf.Rect, str, bool]]:
    """(rect, text, is_value). A multi-line value is one value (the joined text,
    carried by its first line); the other lines are parts of it and are never
    spread on their own, so e.g. a lone city line is not redacted everywhere."""
    if len(out) > 1 and not rule.value_regex:
        joined = " ".join(t for _, t in out)
        return [(r, joined if i == 0 else t, i == 0) for i, (r, t) in enumerate(out)]
    return [(r, t, True) for r, t in out]


def _until_value(session: RedactionSession, page: int, anchor: pymupdf.Rect,
                 chosen: list[list[tuple[str, pymupdf.Rect]]], rule: SearchRule
                 ) -> list[tuple[pymupdf.Rect, str]] | None:
    """Everything below the first value line, in the label's column, down to the
    field named by ``until_regex`` (e.g. "Scene Grid Locn:"). None if that field
    is not found close below, so the caller falls back to ``extra_lines``."""
    until_rx = re.compile(rule.until_regex, re.IGNORECASE)
    line_h = max(anchor.height, 1.0)
    limit_y = anchor.y1 + max(12, rule.extra_lines + 2) * 2.5 * line_h
    stop_y = None
    for ln in session.lines(page):
        if (anchor.y1 - 1 <= ln.bbox.y0 <= limit_y and until_rx.search(ln.text)
                and ln.bbox.x0 < anchor.x1 + 250 and ln.bbox.x1 > anchor.x0 - 60):
            m = until_rx.search(ln.text)
            r = ln.span_rect(m.start(), m.end())
            if r is not None and (stop_y is None or r.y0 < stop_y):
                stop_y = r.y0
    if stop_y is None:
        return None
    col_x = _word_rect(chosen[0]).x0 if chosen else anchor.x1
    top = max([_word_rect(w).y1 for w in chosen] + [anchor.y1]) - 0.2 * line_h
    # Only the value column: right-aligned labels further down (left of the
    # values) are never part of the value.
    xmin = col_x - 4 if chosen else anchor.x0 - 2
    chars, _ = _line_chars_in_band(session, page, top, stop_y - 0.5, anchor.x0 - 2)
    # Group into visual lines by vertical centre.
    rows: list[list[tuple[str, pymupdf.Rect]]] = []
    for c, b in sorted(chars, key=lambda t: ((t[1].y0 + t[1].y1) / 2, t[1].x0)):
        cy = (b.y0 + b.y1) / 2
        if rows and abs(cy - (rows[-1][0][1].y0 + rows[-1][0][1].y1) / 2) <= 0.5 * line_h:
            rows[-1].append((c, b))
        else:
            rows.append([(c, b)])
    out: list[tuple[pymupdf.Rect, str]] = []
    gap = max(rule.max_gap, 12.0)
    for row in rows:
        # Words wholly in the label column are labels; a word reaching into the
        # value column is taken whole (never half a word).
        words = [w for w in _group_words(sorted(row, key=lambda t: t[1].x0)) if _word_rect(w).x1 > xmin]
        if not words or _word_rect(words[0]).x0 > col_x + 30:
            continue  # nothing in this column on that line (text belongs to another column)
        run = [words[0]]
        for w in words[1:]:
            if _word_rect(w).x0 - _word_rect(run[-1]).x1 > gap:
                break  # next column
            run.append(w)
        out.extend(_words_to_hits(run, rule))
    return out


def _box_for(rule: SearchRule, anchor: pymupdf.Rect) -> pymupdf.Rect:
    h = rule.height if rule.height > 0 else anchor.height
    if rule.target == "right_box":
        x0, y0 = anchor.x1 + rule.dx, anchor.y0 + rule.dy
    elif rule.target == "below_box":
        x0, y0 = anchor.x0 + rule.dx, anchor.y1 + rule.dy
    else:  # offset_box
        x0, y0 = anchor.x0 + rule.dx, anchor.y0 + rule.dy
    return pymupdf.Rect(x0, y0, x0 + rule.width, y0 + h)


_FILLER = {
    "none", "n/a", "na", "unknown", "unk", "not recorded", "not applicable", "not known",
    "not available", "not obtained", "refused", "none noted", "null", "nil", "blank", "-", "--",
    "no", "yes", "other", "other (not listed)",
}


def _is_filler(value: str) -> bool:
    """Placeholder values ("<None>", "N/A", "Unknown"…) that must never be spread:
    redacting them everywhere would black out every blank field."""
    v = _norm_ws(value).strip(" <>()[]{}.,;:*").lower()
    return len(v) < 2 or v in _FILLER


def _name_parts(value: str) -> list[str]:
    parts = []
    for tok in re.split(r"[\s,;:/()\[\]\"]+|-(?=\w)", value):
        tok = tok.strip(".'’`-")
        if len(tok) < 2 or tok.lower() in _SPREAD_STOPWORDS or tok.isdigit():
            continue
        if not any(ch.isalpha() for ch in tok):
            continue
        parts.append(tok)
    return parts


def _name_variants(value: str) -> set[str]:
    """Other ways the same full name is written: "DOE, JOHN A" ↔ "John A. Doe"."""
    v = _norm_ws(value).strip(" ,;")
    if "," in v:
        last, _, rest = v.partition(",")
        last_parts, rest_parts = last.split(), rest.split()
    else:
        words = v.split()
        if len(words) < 2:
            return set()
        last_parts, rest_parts = [words[-1]], words[:-1]
    if not last_parts or not rest_parts:
        return set()
    clean = lambda w: w.strip(".,")  # noqa: E731
    last = " ".join(clean(w) for w in last_parts)
    first = clean(rest_parts[0])
    middles = [clean(w) for w in rest_parts[1:] if clean(w)]
    mid_options = {""}
    if middles:
        mid_options |= {" ".join(middles), " ".join(m[0] for m in middles),
                        " ".join(m[0] + "." for m in middles)}
    out = set()
    for mid in mid_options:
        out.add(_norm_ws(f"{last}, {first} {mid}"))
        out.add(_norm_ws(f"{first} {mid} {last}"))
    return {o for o in out if len(o) >= 3}


def _term_alt(term: str) -> str:
    toks = re.findall(r"[^\s,]+|,", term)
    out = ""
    for i, t in enumerate(toks):
        if t == ",":
            out += r"\s*,\s*"
        else:
            if i and toks[i - 1] != ",":
                out += r"\s+"
            out += re.escape(t)
    return out


def _term_regex(terms: Iterable[str]) -> re.Pattern[str] | None:
    uniq = sorted({t.lower() for t in terms if t and t.strip()}, key=len, reverse=True)
    if not uniq:
        return None
    # Alphanumeric word boundaries: "John" matches in "John's" and "Pt:John"
    # but not inside "Johnson".
    return re.compile(r"(?<![^\W_])(?:" + "|".join(_term_alt(t) for t in uniq) + r")(?![^\W_])",
                      re.IGNORECASE)


def _rect_distance(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    dx = max(0.0, a.x0 - b.x1, b.x0 - a.x1)
    dy = max(0.0, a.y0 - b.y1, b.y0 - a.y1)
    return (dx * dx + dy * dy) ** 0.5


def _signature_labels(session: RedactionSession, p: int, pattern: re.Pattern[str]
                      ) -> list[tuple[pymupdf.Rect, str]]:
    """Each label match with its surrounding words (up to the neighbouring match)."""
    out = []
    for line in session.lines(p):
        ms = [m for m in pattern.finditer(line.text) if m.end() > m.start()]
        for i, m in enumerate(ms):
            r = line.span_rect(m.start(), m.end())
            if r is None:
                continue
            lo = max(ms[i - 1].end() if i else 0, m.start() - 30)
            hi = min(ms[i + 1].start() if i + 1 < len(ms) else len(line.text), m.end() + 30)
            out.append((r, line.text[lo:hi]))
    return out


def _cluster_rects(items: list[tuple[pymupdf.Rect, dict]], gap: float) -> list[list[tuple[pymupdf.Rect, dict]]]:
    """Group strokes that lie within ``gap`` of each other (one group per signature)."""
    groups: list[list[tuple[pymupdf.Rect, dict]]] = []
    for it in items:
        merged = [g for g in groups if any(_rect_distance(it[0], o[0]) <= gap for o in g)]
        new = [it]
        for g in merged:
            new.extend(g)
            groups.remove(g)
        groups.append(new)
    return groups


def _letterhead_keys(session: RedactionSession) -> tuple[set, set]:
    """Images / drawings that repeat at the same spot on several pages (logos,
    letterhead such as the Star of Life). They are never signatures."""
    if getattr(session, "_letterhead", None) is not None:
        return session._letterhead
    n = session.page_count
    need = 3 if n >= 3 else max(2, n)
    img_pages: dict[tuple, set[int]] = {}
    drw_pages: dict[tuple, set[int]] = {}
    for p in range(n):
        for info in session.page(p).get_image_info(hashes=True):
            key = (info.get("digest"), tuple(round(v / 2) for v in info["bbox"]))
            img_pages.setdefault(key, set()).add(p)
        for grp in _stroke_groups(session, p):
            key = tuple(round(v / 2) for v in grp[0])
            drw_pages.setdefault(key, set()).add(p)
    session._letterhead = ({k for k, v in img_pages.items() if n >= 2 and len(v) >= need},
                           {k for k, v in drw_pages.items() if n >= 2 and len(v) >= need})
    return session._letterhead


def _stroke_groups(session: RedactionSession, p: int) -> list[tuple[pymupdf.Rect, pymupdf.Rect, float]]:
    """Clusters of hand-drawn strokes on a page: (tight bounds, full extent, stroke padding)."""
    strokes = [(pymupdf.Rect(path["rect"]), path) for path in session.drawings(p)
               if _looks_handwritten(path)]
    out = []
    for group in _cluster_rects(strokes, 15.0):
        tight, extent, pad = pymupdf.Rect(), pymupdf.Rect(), 0.0
        for r, path in group:
            tight |= r
            extent |= _path_extent(path)
            # MuPDF only deletes a stroked path whose worst-case outline
            # (miter limit 10 x line width) is fully inside the box.
            pad = max(pad, 10.0 * (path.get("width") or 1.0))
        out.append((tight, extent, pad))
    return out


def _image_hits(session: RedactionSession, rule: ImageRule) -> list[Hit]:
    """Signatures: images and hand-drawn strokes.

    mode "sections": everything inside form sections whose header matches
    ``rule.sections`` (e.g. SIGNATURES, HIPAA, REFUSAL) is redacted, wherever it
    sits and whoever signed; sections continue across page breaks. Items
    elsewhere (crew section, ECG strips…) are listed but kept.

    mode "near_label": items within ``distance`` of a label matching
    ``rule.pattern``; each belongs to its nearest label and is kept if that
    label matches ``keep_near``.

    Logos/letterhead repeated on several pages are always ignored.
    """
    try:
        pattern = rule.compiled()
        keep_rx = re.compile(rule.keep_near, re.IGNORECASE) if rule.keep_near.strip() else None
        sec_rx = re.compile(rule.sections, re.IGNORECASE) if rule.sections.strip() else None
    except re.error:
        return []
    img_lh, drw_lh = _letterhead_keys(session)
    hits: list[Hit] = []
    for p in session.scope_pages(rule.scope):
        page = session.page(p)
        page_area = abs(pymupdf.Rect(page.cropbox).get_area()) or 1.0

        items: list[tuple[pymupdf.Rect, pymupdf.Rect, str]] = []  # (where, box to redact, kind)
        if rule.include_images:
            for info in page.get_image_info(hashes=True):
                r = pymupdf.Rect(info["bbox"])
                if r.is_empty or r.get_area() > 0.5 * page_area:  # full-page backgrounds
                    continue
                if (info.get("digest"), tuple(round(v / 2) for v in info["bbox"])) in img_lh:
                    continue
                items.append((r, _pad(r, rule.padding), "image"))
        if rule.include_drawings:
            for tight, extent, pad in _stroke_groups(session, p):
                if tuple(round(v / 2) for v in tight) in drw_lh:
                    continue
                items.append((tight, _pad(extent, max(rule.padding, pad) + 1), "drawn signature"))

        if rule.mode == "sections":
            for where, box, kind in items:
                sec = session.section_at(p, (where.y0 + where.y1) / 2)
                inside = bool(sec and sec_rx and sec_rx.search(sec))
                text = f"[{kind}]" if inside else f"[{kind}, kept: in {sec or 'no section'}]"
                hits.append(Hit(p, tuple(box), rule.id, rule.name, text, "image", default_off=not inside))
            continue

        labels = _signature_labels(session, p, pattern)
        if not labels:
            continue
        for where, box, kind in items:
            dist, ctx = min((_rect_distance(where, lr), c) for lr, c in labels)
            if dist > rule.distance:
                continue
            m = keep_rx.search(ctx) if keep_rx else None
            text = f"[{kind}, kept: {m.group(0).lower()}]" if m else f"[{kind}]"
            hits.append(Hit(p, tuple(box), rule.id, rule.name, text, "image", default_off=bool(m)))
    return hits


def active_hits(hits: Iterable[Hit]) -> list[Hit]:
    """Hits that are redacted unless the user unticks them."""
    return [h for h in hits if not h.default_off]


def _path_extent(path: dict) -> pymupdf.Rect:
    """Bounds of a path *including Bezier control points*: MuPDF only deletes a
    drawing when this whole extent is covered, so the box must contain it."""
    r = pymupdf.Rect(path["rect"])
    w = (path.get("width") or 1.0) / 2 + 0.5
    for it in path.get("items", []):
        for v in it[1:]:
            if isinstance(v, pymupdf.Point):
                r |= pymupdf.Rect(v.x - w, v.y - w, v.x + w, v.y + w)
            elif isinstance(v, (pymupdf.Rect, pymupdf.Quad)):
                r |= pymupdf.Rect(v.rect if isinstance(v, pymupdf.Quad) else v)
    return r


def _looks_handwritten(path: dict) -> bool:
    """Signature-like ink: curves or slanted strokes, not boxes, bars or rules.

    Rectangles, and paths made mostly of long horizontal/vertical edges (table
    borders, rounded section bars), are excluded. A signature that happens to
    share a path with its underline still counts.
    """
    items = path.get("items", [])
    if not items or any(it[0] in ("re", "qu") for it in items):
        return False
    axis_len = ink_len = 0.0
    curves = slanted = 0
    for it in items:
        pts = [v for v in it[1:] if isinstance(v, pymupdf.Point)]
        length = sum(abs(b - a) for a, b in zip(pts, pts[1:]))
        if it[0] == "c":
            curves += 1
            ink_len += length
        elif it[0] == "l":
            a, b = pts[0], pts[-1]
            if abs(a.x - b.x) < 0.5 or abs(a.y - b.y) < 0.5:
                if length >= 20:
                    axis_len += length
                else:
                    ink_len += length
            else:
                slanted += 1
                ink_len += length
    if axis_len > ink_len:
        return False
    return curves >= 1 or slanted >= 3


def _find_on_page(session: RedactionSession, p: int, pattern: re.Pattern[str]):
    for line in session.lines(p):
        for m in pattern.finditer(line.text):
            if m.end() > m.start():
                r = line.span_rect(m.start(), m.end())
                if r is not None:
                    yield p, r, m.group(0)


def find_hits(session: RedactionSession, rules: list[Rule],
              progress: Callable[[int, int], None] | None = None) -> list[Hit]:
    hits: list[Hit] = []
    total = max(1, len(rules))
    for n, rule in enumerate(rules):
        if progress:
            progress(n, total)
        if not rule.enabled:
            continue
        if isinstance(rule, AreaRule):
            for p in session.scope_pages(rule.scope):
                r = pymupdf.Rect(rule.rect)
                text = _norm_ws(session.page(p).get_textbox(r))
                hits.append(Hit(p, tuple(r), rule.id, rule.name, text, "area"))
            continue
        if isinstance(rule, ImageRule):
            hits.extend(_image_hits(session, rule))
            continue

        try:
            pattern = rule.compiled()
        except re.error:
            continue
        if not rule.pattern.strip():
            continue
        values: list[tuple[int, str]] = []
        for p in session.scope_pages(rule.scope):
            for line in session.lines(p):
                for m in pattern.finditer(line.text):
                    if m.end() <= m.start():
                        continue
                    anchor = line.span_rect(m.start(), m.end())
                    if anchor is None:
                        continue
                    found: list[tuple[pymupdf.Rect, str, bool]]
                    if rule.target == "match":
                        found = [(anchor, m.group(0), True)]
                    elif rule.target == "next_words":
                        found = _next_words_value(session, p, line, m, anchor, rule, pattern)
                    else:
                        box = _box_for(rule, anchor)
                        found = [(box, _norm_ws(session.page(p).get_textbox(box)), True)]
                    for r, text, is_value in found:
                        r = _pad(r, rule.padding)
                        hits.append(Hit(p, tuple(r), rule.id, rule.name, text, "search", is_value=is_value))
                        if text and is_value and not _is_filler(text):
                            values.append((p, text))

        if rule.spread and values:
            hits.extend(_spread_hits(session, rule, values))
    if progress:
        progress(total, total)
    return _dedupe(hits)


def _spread_hits(session: RedactionSession, rule: SearchRule,
                 values: list[tuple[int, str]]) -> list[Hit]:
    """Redact other occurrences of found values.

    Full values (and, for names, every way of writing the full name) are
    searched across the whole document. Single words of a value (first or last
    name alone) are searched only within the same report when
    ``parts_scope == "report"`` and report boundaries are set, which avoids
    redacting e.g. "will" everywhere because one patient is named Will.
    """
    doc_terms: set[str] = set()
    local: dict[int, set[str]] = {}  # report id -> terms
    for p, v in values:
        full = _norm_ws(v).strip(" ,;:")
        if len(full) >= 2:
            doc_terms.add(full)
        if rule.spread_parts:
            doc_terms |= _name_variants(v)
            parts = _name_parts(v)
            if rule.parts_scope == "report":
                local.setdefault(session.report_of[p], set()).update(parts)
            else:
                doc_terms.update(parts)

    out: list[Hit] = []
    doc_t = tuple(sorted(t.lower() for t in doc_terms))

    def scan(pages: Iterable[int], rx: re.Pattern[str], local_t: tuple[str, ...],
             rpages: tuple[int, ...]):
        for p in pages:
            for line in session.lines(p):
                for m in rx.finditer(line.text):
                    if rule.spread_ignore_lowercase and m.group(0).islower() and " " not in m.group(0):
                        continue
                    r = line.span_rect(m.start(), m.end())
                    if r is None:
                        continue
                    out.append(Hit(p, tuple(_pad(r, rule.padding)), rule.id + "#spread",
                                   rule.name + " (elsewhere)", m.group(0), "spread",
                                   doc_t, local_t, rpages))

    rx = _term_regex(doc_terms)
    if rx is not None:
        scan(range(session.page_count), rx, (), ())
    for rid, terms in local.items():
        rx = _term_regex(terms)
        if rx is None:
            continue
        pages = tuple(p for p in range(session.page_count) if session.report_of[p] == rid)
        scan(pages, rx, tuple(sorted(t.lower() for t in terms)), pages)
    return out


def _dedupe(hits: list[Hit]) -> list[Hit]:
    """Drop hits fully contained in another hit on the same page."""
    by_page: dict[int, list[Hit]] = {}
    for h in hits:
        by_page.setdefault(h.page, []).append(h)
    out: list[Hit] = []
    seen: set[str] = set()
    for page_hits in by_page.values():
        # Larger boxes first so contained ones can be dropped.
        page_hits.sort(key=lambda h: -h.prect.get_area())
        kept: list[Hit] = []
        for h in page_hits:
            if h.key in seen:
                continue
            r = h.prect
            # Anything fully covered by an already-kept box is redundant.
            if any(r in _pad(k.prect, 0.5) for k in kept):
                continue
            kept.append(h)
            seen.add(h.key)
        out.extend(kept)
    out.sort(key=lambda h: (h.page, h.rect[1], h.rect[0]))
    return out


# ------------------------------------------------------------ applying


@dataclass
class OutputOptions:
    flatten: bool = False  # rasterize every page after redaction
    flatten_dpi: int = 200
    remove_links: bool = True


def _apply_to_doc(doc: pymupdf.Document, hits: Iterable[Hit]) -> int:
    per_page: dict[int, list[Hit]] = {}
    for h in hits:
        per_page.setdefault(h.page, []).append(h)
    count = 0
    for pno, page_hits in per_page.items():
        page = doc[pno]
        for h in page_hits:
            page.add_redact_annot(h.prect, fill=(0, 0, 0), cross_out=False)
            count += 1
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
    return count


def redacted_page_preview(session: RedactionSession, index: int, hits: Iterable[Hit]) -> pymupdf.Document:
    """A one-page document showing exactly how ``index`` will look after redaction."""
    tmp = pymupdf.open()
    tmp.insert_pdf(session.doc, from_page=index, to_page=index, links=False, annots=False)
    _apply_to_doc(tmp, [Hit(0, h.rect, h.rule_id, h.rule_name, h.text, h.source)
                        for h in hits if h.page == index])
    return tmp


def _flatten(doc: pymupdf.Document, dpi: int) -> pymupdf.Document:
    flat = pymupdf.open()
    for page in doc:
        pix = page.get_pixmap(dpi=dpi, annots=False)
        np_ = flat.new_page(width=page.rect.width, height=page.rect.height)
        np_.insert_image(np_.rect, pixmap=pix)
    return flat


def write_redacted(session: RedactionSession, hits: list[Hit], out_path: str,
                   options: OutputOptions | None = None) -> int:
    """Write the redacted PDF to ``out_path``; returns number of boxes applied."""
    options = options or OutputOptions()
    if os.path.abspath(out_path) == os.path.abspath(session.path):
        raise ValueError("Refusing to overwrite the original PDF; choose a new file name.")
    doc = pymupdf.open("pdf", session.doc.tobytes())
    try:
        count = _apply_to_doc(doc, hits)
        doc.scrub(
            attached_files=True, clean_pages=True, embedded_files=True, hidden_text=True,
            javascript=True, metadata=True, redactions=True, redact_images=0,
            remove_links=options.remove_links, reset_fields=True, reset_responses=True,
            thumbnails=True, xml_metadata=True,
        )
        doc.set_toc([])
        doc.set_metadata({})
        doc.del_xml_metadata()
        if options.flatten:
            flat = _flatten(doc, options.flatten_dpi)
            doc.close()
            doc = flat
        tmp_path = out_path + ".partial"
        doc.save(tmp_path, garbage=4, deflate=True, clean=True, no_new_id=False)
        os.replace(tmp_path, out_path)
    finally:
        doc.close()
    return count


# ---------------------------------------------------------- verification


def verify_output(out_path: str, hits: list[Hit],
                  excluded: Iterable[Hit] = ()) -> VerificationReport:
    """Check the written file. ``excluded`` are hits the user chose to keep;
    occurrences overlapping them are not reported as leftovers."""
    kept_by_page: dict[int, list[pymupdf.Rect]] = {}
    for h in excluded:
        kept_by_page.setdefault(h.page, []).append(h.prect)
    doc = pymupdf.open(out_path)
    checks: list[CheckResult] = []
    try:
        # 1. Nothing left inside the boxes.
        # A glyph counts as "under" a box when its centre lies inside it.
        leftovers = []
        lines_cache: dict[int, list[Line]] = {}
        for h in hits:
            r = h.prect
            if h.page not in lines_cache:
                lines_cache[h.page] = _extract_lines(doc[h.page])
            under = "".join(
                c for ln in lines_cache[h.page] if ln.bbox.intersects(r)
                for c, b in zip(ln.text, ln.boxes)
                if not c.isspace() and r.contains(pymupdf.Point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2))
            )
            if under:
                leftovers.append(f"page {h.page + 1}: “{under}”")
        checks.append(CheckResult("No text remains under any redaction box", not leftovers, leftovers))

        # 2. Redacted values / spread terms do not appear anywhere in the output.
        # Terms checked on every page, plus terms checked only within a report.
        doc_terms: set[str] = set()
        local_terms: dict[tuple[int, ...], set[str]] = {}
        for h in hits:
            if h.source == "search" and h.text and h.is_value and not _is_filler(h.text):
                doc_terms.add(_norm_ws(h.text))
            doc_terms.update(h.spread_terms)
            if h.local_terms:
                local_terms.setdefault(h.report_pages, set()).update(h.local_terms)
        checks_to_run = [(range(doc.page_count), doc_terms)]
        checks_to_run += [(pages, terms) for pages, terms in local_terms.items()]
        remaining: dict[str, set[int]] = {}
        page_lines: dict[int, list[Line]] = {}
        for pages, terms in checks_to_run:
            rx = _term_regex(t for t in terms if len(t) >= 2)
            if rx is None:
                continue
            for i in pages:
                if i not in page_lines:
                    page_lines[i] = _extract_lines(doc[i])
                for line in page_lines[i]:
                    for m in rx.finditer(line.text):
                        r = line.span_rect(m.start(), m.end())
                        if r is not None and any(r.intersects(k) for k in kept_by_page.get(i, ())):
                            continue
                        remaining.setdefault(_norm_ws(m.group(0)), set()).add(i + 1)
        checks.append(CheckResult(
            "Redacted values do not appear anywhere else in the output",
            not remaining,
            [f"“{t}” still on page(s) {', '.join(map(str, sorted(p)))}" for t, p in sorted(remaining.items())],
        ))

        # 3. Hand-drawn (vector) signatures are gone from signature boxes.
        strokes = []
        for h in hits:
            if h.source == "image" and h.text == "[drawn signature]":
                for path in doc[h.page].get_drawings():
                    if _looks_handwritten(path) and pymupdf.Rect(path["rect"]).intersects(h.prect):
                        strokes.append(f"page {h.page + 1}: drawing at {tuple(round(v) for v in path['rect'])}")
        checks.append(CheckResult("No hand-drawn strokes remain under signature boxes", not strokes, strokes))

        # 4. Document-level hiding places.
        meta = {k: v for k, v in (doc.metadata or {}).items()
                if k not in ("format", "encryption") and v}
        xmp = doc.get_xml_metadata() or ""
        checks.append(CheckResult("No document metadata (author, title, XMP…)",
                                  not meta and not xmp.strip(),
                                  [f"{k}: {v}" for k, v in meta.items()] + (["XMP metadata present"] if xmp.strip() else [])))
        annots = sum(1 for p in doc for _ in p.annots())
        widgets = sum(1 for p in doc for _ in p.widgets())
        checks.append(CheckResult("No annotations or form fields", annots == 0 and widgets == 0,
                                  [f"{annots} annotation(s), {widgets} form field(s)"] if annots or widgets else []))
        checks.append(CheckResult("No embedded/attached files", doc.embfile_count() == 0,
                                  [f"{doc.embfile_count()} embedded file(s)"] if doc.embfile_count() else []))
        toc = doc.get_toc()
        checks.append(CheckResult("No bookmarks/outline", not toc, [f"{len(toc)} bookmark(s)"] if toc else []))
        return VerificationReport(out_path, checks, doc.page_count, len(hits))
    finally:
        doc.close()
