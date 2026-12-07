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

from .rules import AreaRule, PageScope, Rule, SearchRule, parse_page_spec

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
    source: str  # "area" | "search" | "spread"
    spread_terms: tuple[str, ...] = ()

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


def _next_words_value(session: RedactionSession, page: int, line: Line, m: re.Match[str],
                      anchor: pymupdf.Rect, rule: SearchRule,
                      pattern: re.Pattern[str]) -> list[tuple[pymupdf.Rect, str]]:
    chars = _chars_right_of(session, page, anchor, line, m.end())
    words = _group_words(chars)
    stop_re = re.compile(rule.stop_regex, re.IGNORECASE) if rule.stop_regex else None
    texts = ["".join(c for c, _ in w) for w in words]

    chosen: list[list[tuple[str, pymupdf.Rect]]] = []
    prev_x1 = anchor.x1
    for k, w in enumerate(words):
        wr = _word_rect(w)
        gap = wr.x0 - prev_x1
        if gap > (rule.first_gap if not chosen else rule.max_gap):
            break
        rest = " ".join(texts[k:])
        if chosen or k > 0:
            # Another label starts here: stop before it.
            if pattern.match(rest):
                break
        if stop_re and stop_re.match(rest):
            break
        if rule.stop_at_label and texts[k].endswith(":"):
            break
        chosen.append(w)
        prev_x1 = wr.x1
        if len(chosen) >= rule.max_words:
            break
    if not chosen:
        return []

    # Flatten chosen words into a single string with per-char boxes.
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

    spans: list[tuple[int, int]]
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


def _box_for(rule: SearchRule, anchor: pymupdf.Rect) -> pymupdf.Rect:
    h = rule.height if rule.height > 0 else anchor.height
    if rule.target == "right_box":
        x0, y0 = anchor.x1 + rule.dx, anchor.y0 + rule.dy
    elif rule.target == "below_box":
        x0, y0 = anchor.x0 + rule.dx, anchor.y1 + rule.dy
    else:  # offset_box
        x0, y0 = anchor.x0 + rule.dx, anchor.y0 + rule.dy
    return pymupdf.Rect(x0, y0, x0 + rule.width, y0 + h)


def _spread_terms(value: str, parts: bool) -> list[str]:
    terms = []
    full = _norm_ws(value).strip(" ,;:")
    if len(full) >= 2:
        terms.append(full)
    if parts:
        for tok in re.split(r"[\s,;:/()\[\]\"]+|-(?=\w)", value):
            tok = tok.strip(".'’`-")
            if len(tok) < 2 or tok.lower() in _SPREAD_STOPWORDS or tok.isdigit():
                continue
            if not any(ch.isalpha() for ch in tok):
                continue
            terms.append(tok)
    return terms


def _term_regex(terms: Iterable[str]) -> re.Pattern[str] | None:
    uniq = sorted({t.lower() for t in terms if t}, key=len, reverse=True)
    if not uniq:
        return None
    alts = [r"\s+".join(re.escape(p) for p in t.split()) for t in uniq]
    # Alphanumeric word boundaries: "John" matches in "John's" and "Pt:John"
    # but not inside "Johnson".
    return re.compile(r"(?<![^\W_])(?:" + "|".join(alts) + r")(?![^\W_])", re.IGNORECASE)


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

        try:
            pattern = rule.compiled()
        except re.error:
            continue
        if not rule.pattern.strip():
            continue
        values: list[str] = []
        for p in session.scope_pages(rule.scope):
            for line in session.lines(p):
                for m in pattern.finditer(line.text):
                    if m.end() <= m.start():
                        continue
                    anchor = line.span_rect(m.start(), m.end())
                    if anchor is None:
                        continue
                    found: list[tuple[pymupdf.Rect, str]]
                    if rule.target == "match":
                        found = [(anchor, m.group(0))]
                    elif rule.target == "next_words":
                        found = _next_words_value(session, p, line, m, anchor, rule, pattern)
                    else:
                        box = _box_for(rule, anchor)
                        found = [(box, _norm_ws(session.page(p).get_textbox(box)))]
                    for r, text in found:
                        r = _pad(r, rule.padding)
                        hits.append(Hit(p, tuple(r), rule.id, rule.name, text, "search"))
                        if text:
                            values.append(text)

        if rule.spread and values:
            terms: list[str] = []
            for v in values:
                terms.extend(_spread_terms(v, rule.spread_parts))
            rx = _term_regex(terms)
            if rx is None:
                continue
            terms_t = tuple(sorted({t.lower() for t in terms}))
            for p in range(session.page_count):
                for line in session.lines(p):
                    for m in rx.finditer(line.text):
                        if rule.spread_ignore_lowercase and m.group(0).islower():
                            continue
                        r = line.span_rect(m.start(), m.end())
                        if r is None:
                            continue
                        r = _pad(r, rule.padding)
                        hits.append(Hit(p, tuple(r), rule.id + "#spread", rule.name + " (elsewhere)",
                                        m.group(0), "spread", terms_t))
    if progress:
        progress(total, total)
    return _dedupe(hits)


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
        terms: set[str] = set()
        for h in hits:
            if h.source in ("search", "spread") and h.text:
                terms.add(_norm_ws(h.text))
            terms.update(h.spread_terms)
        rx = _term_regex(t for t in terms if len(t) >= 2)
        remaining: dict[str, set[int]] = {}
        if rx is not None:
            for i, page in enumerate(doc):
                for line in _extract_lines(page):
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

        # 3. Document-level hiding places.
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
