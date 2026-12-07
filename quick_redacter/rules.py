"""Redaction rules and rule templates.

A template (a JSON file of rules) never contains document content, only the
rule definitions (labels to look for, box geometry, page scopes), so it is safe
to keep and share between machines.

Coordinates are PDF points (1/72 inch) in the *unrotated* page space, origin at
the top-left, which is the space PyMuPDF uses for text extraction and
redaction annotations.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Literal, Union

ScopeMode = Literal["all", "pages", "odd", "even", "containing"]
Target = Literal["match", "next_words", "right_box", "below_box", "offset_box"]

TARGET_LABELS: dict[str, str] = {
    "match": "The matched text itself",
    "next_words": "Words after the label (same line)",
    "right_box": "Box to the right of the label",
    "below_box": "Box below the label",
    "offset_box": "Box at a custom offset from the label",
}

SCOPE_LABELS: dict[str, str] = {
    "all": "All pages",
    "pages": "Specific pages",
    "odd": "Odd pages",
    "even": "Even pages",
    "containing": "Pages containing text",
}

DATE_REGEX = (
    r"\b(?:\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4})\b"
)


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class PageScope:
    mode: ScopeMode = "all"
    # For mode "pages": 1-based list/ranges such as "1-3, 7, 10-".
    # For mode "containing": text that must appear on the page (case-insensitive).
    value: str = ""

    def describe(self) -> str:
        if self.mode == "pages":
            return f"pages {self.value}"
        if self.mode == "containing":
            return f"pages containing “{self.value}”"
        return SCOPE_LABELS[self.mode].lower()


@dataclass
class AreaRule:
    """A fixed rectangle redacted on every page in scope."""

    rect: tuple[float, float, float, float]
    name: str = "Area"
    scope: PageScope = field(default_factory=PageScope)
    enabled: bool = True
    id: str = field(default_factory=_new_id)
    kind: str = "area"

    def describe(self) -> str:
        x0, y0, x1, y1 = self.rect
        return f"Box {x1 - x0:.0f}×{y1 - y0:.0f} pt at ({x0:.0f}, {y0:.0f}) on {self.scope.describe()}"


@dataclass
class SearchRule:
    """Find a label/text on each page and redact something relative to it."""

    pattern: str
    name: str = "Search"
    regex: bool = False
    case_sensitive: bool = False
    target: Target = "match"
    # next_words options
    max_words: int = 4
    first_gap: float = 150.0  # max distance (pt) from the label to the first value word
    max_gap: float = 6.0  # max distance (pt) between value words (~2 spaces)
    stop_at_label: bool = True  # stop at a word that ends with ':' (the next label)
    stop_regex: str = ""  # stop at a word matching this regex (e.g. ^Age)
    value_regex: str = ""  # only redact the part of the value matching this regex
    extra_lines: int = 0  # value may continue on up to N following lines (addresses)
    # The value continues on the lines below until this field (regex), e.g. "Scene Grid".
    until_regex: str = ""
    # box options (right_box / below_box / offset_box)
    dx: float = 0.0
    dy: float = 0.0
    width: float = 150.0
    height: float = 0.0  # 0 = height of the matched label
    padding: float = 1.0
    # spreading: also redact every other occurrence of what was found
    spread: bool = False
    spread_parts: bool = False  # also each word of the value on its own (names)
    spread_ignore_lowercase: bool = False  # skip all-lowercase occurrences of parts
    # Where single words of a value are spread: "document" or "report" (only the
    # report the value was found in; needs report boundaries). Full values and
    # full-name variants are always spread across the whole document.
    parts_scope: str = "report"
    scope: PageScope = field(default_factory=PageScope)
    enabled: bool = True
    id: str = field(default_factory=_new_id)
    kind: str = "search"

    def describe(self) -> str:
        how = "regex" if self.regex else "text"
        extra = " + spread" if self.spread else ""
        return f"{how} “{self.pattern}” → {TARGET_LABELS[self.target].lower()}{extra}"

    def compiled(self) -> re.Pattern[str]:
        flags = 0 if self.case_sensitive else re.IGNORECASE
        if self.regex:
            return re.compile(self.pattern, flags)
        # Literal text, but tolerant of variable whitespace between words.
        parts = [re.escape(p) for p in self.pattern.split()]
        return re.compile(r"\s+".join(parts), flags)


@dataclass
class ImageRule:
    """Redact images and hand-drawn (vector) marks near a text label, e.g. signatures."""

    pattern: str = r"signature"
    name: str = "Signatures (images & drawings near text)"
    # "near_label": near a label matching ``pattern``.
    # "sections": inside form sections whose header matches ``sections``.
    mode: str = "near_label"
    sections: str = ""
    regex: bool = True
    case_sensitive: bool = False
    distance: float = 72.0  # how far from the label to look (pt)
    # Keep (don't redact) signatures whose nearest label also matches this, e.g.
    # "Crew Signature". Kept ones are still listed (unticked) for review.
    keep_near: str = ""
    include_images: bool = True
    include_drawings: bool = True
    padding: float = 1.0
    scope: PageScope = field(default_factory=PageScope)
    enabled: bool = True
    id: str = field(default_factory=_new_id)
    kind: str = "image"

    def describe(self) -> str:
        what = " & ".join(w for w, on in (("images", self.include_images),
                                          ("drawings", self.include_drawings)) if on) or "nothing"
        if self.mode == "sections":
            return f"{what} in sections “{self.sections}” on {self.scope.describe()}"
        keep = f", keeping those labelled “{self.keep_near}”" if self.keep_near else ""
        return f"{what} within {self.distance:.0f} pt of “{self.pattern}”{keep} on {self.scope.describe()}"

    def compiled(self) -> re.Pattern[str]:
        return SearchRule(pattern=self.pattern, regex=self.regex,
                          case_sensitive=self.case_sensitive).compiled()


SIGNATURE_SECTIONS_REGEX = r"SIGNATURE|HIPAA|REFUSAL|CONSENT|AUTHORI[SZ]|RELEASE|VALUABLES|BELONGINGS"

CREW_REGEX = r"\b(?:crew|medic|paramedic|emt|aemt|provider|attendant|driver|partner|technician)\b"

UUID_REGEX = r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"


@dataclass
class Segmentation:
    """How to tell where each report (e.g. each PCR) starts in a combined PDF.

    Every page is searched (only in its bottom ``bottom_fraction``, i.e. the
    footer) for ``pattern``; pages sharing the same match belong to the same
    report. Pages without a match belong to the report of the page before.
    """

    pattern: str = UUID_REGEX
    bottom_fraction: float = 0.2
    enabled: bool = True


Rule = Union[AreaRule, SearchRule, ImageRule]


def parse_page_spec(spec: str, page_count: int) -> set[int]:
    """Parse '1-3, 7, 10-' (1-based, inclusive) into a set of 0-based indexes."""
    pages: set[int] = set()
    for chunk in spec.replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            a, _, b = chunk.partition("-")
            start = int(a) if a.strip() else 1
            end = int(b) if b.strip() else page_count
        else:
            start = end = int(chunk)
        for n in range(max(1, start), min(page_count, end) + 1):
            pages.add(n - 1)
    return pages


# ---------------------------------------------------------------- templates


def rule_to_dict(rule: Rule) -> dict:
    return asdict(rule)


def rule_from_dict(d: dict) -> Rule:
    d = dict(d)
    scope = PageScope(**d.pop("scope", {}))
    kind = d.pop("kind", "search")
    if kind == "area":
        d["rect"] = tuple(d["rect"])
        return AreaRule(scope=scope, **d)
    if kind == "image":
        return ImageRule(scope=scope, **d)
    return SearchRule(scope=scope, **d)


def save_template(path: str, rules: list[Rule], segmentation: Segmentation | None = None) -> None:
    data = {"format": "quick-redacter-template", "version": 2,
            "rules": [rule_to_dict(r) for r in rules],
            "segmentation": asdict(segmentation) if segmentation else None}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def load_template_full(path: str) -> tuple[list[Rule], Segmentation | None]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("format") != "quick-redacter-template":
        raise ValueError("Not a Quick Redacter rule template.")
    seg = data.get("segmentation")
    return [rule_from_dict(r) for r in data["rules"]], (Segmentation(**seg) if seg else None)


def load_template(path: str) -> list[Rule]:
    return load_template_full(path)[0]


# ------------------------------------------------------------------ presets


def preset_patient_name() -> SearchRule:
    return SearchRule(
        name="Patient name (label → value, redact everywhere)",
        pattern=r"\b(?:patient|pt\.?)\s*name\s*:?|\b(?:last|first)\s*name\s*:?|\bmiddle(?:\s*name)?\s*:",
        regex=True,
        target="next_words",
        max_words=4,
        stop_regex=r"^(?:DOB|D\.O\.B\.?|Age|Sex|Gender|MRN|Date|Weight|Race)\b",
        spread=True,
        spread_parts=True,
    )


def preset_dob() -> SearchRule:
    return SearchRule(
        name="Date of birth (date only, keeps age)",
        pattern=r"\b(?:DOB|D\.O\.B\.?|Date\s+of\s+Birth|Birth\s*date)\s*:?",
        regex=True,
        target="next_words",
        max_words=4,
        value_regex=DATE_REGEX,
        stop_regex=r"^Age\b",
        spread=True,
    )


def preset_ssn() -> SearchRule:
    return SearchRule(name="Social Security numbers", pattern=r"\b\d{3}-\d{2}-\d{4}\b", regex=True)


def preset_phone() -> SearchRule:
    return SearchRule(
        name="Phone numbers",
        pattern=r"(?:\(\d{3}\)\s*|\b\d{3}[-.\s])\d{3}[-.\s]\d{4}\b",
        regex=True,
    )


def preset_email() -> SearchRule:
    return SearchRule(name="Email addresses", pattern=r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", regex=True)


def preset_signatures() -> ImageRule:
    return ImageRule()


# A label that is not the end of a longer label: "Name :" but not "Printed
# Name :", "Facility Name:" or "Disp.Cen.Name:" (those are still caught by spreading).
_BARE = r"(?<![\w.\-/&])(?<![\w.\-/&] )"

# RescueNet prints a value a few points after its label; a blank field must not
# reach across the page into another column's text.
_REACH = 30.0


def zoll_rescuenet_rules() -> list[Rule]:
    """Rules for ZOLL RescueNet ePCR exports (labels use a space before the colon)."""
    return [
        SearchRule(
            name="Patient name (Name :)",
            pattern=_BARE + r"Name\s*:", regex=True, target="next_words",
            max_words=6, spread=True, spread_parts=True, parts_scope="report", first_gap=_REACH,
            stop_regex=r"^(?:Reason|DOB|Age|Sex|Gender|Weight|Race|MRN|SSN|Phone)\b",
        ),
        SearchRule(
            name="Date of birth (DOB :), keeps age",
            pattern=r"\bDOB\s*:", regex=True, target="next_words",
            max_words=4, value_regex=DATE_REGEX, spread=True, first_gap=_REACH,
        ),
        SearchRule(
            name="SSN (SSN :)",
            pattern=r"\bSSN\s*:", regex=True, target="next_words", max_words=3, spread=True, first_gap=_REACH,
        ),
        SearchRule(
            name="Phone (Phone :)",
            pattern=r"\bPhone\s*:", regex=True, target="next_words", max_words=5, spread=True, first_gap=_REACH,
        ),
        SearchRule(
            name="Dispatch address (Location: … until Scene Grid Locn:)",
            pattern=r"\bLocation\s*:", regex=True, target="next_words",
            max_words=40, max_gap=12.0, extra_lines=6, until_regex=r"Scene\s*Grid", spread=True, first_gap=_REACH,
        ),
        SearchRule(
            name="Signer address (Address1: / Address2:)",
            pattern=r"\bAddress\s*\d?\s*:", regex=True, target="next_words",
            max_words=20, max_gap=12.0, spread=True, first_gap=_REACH,
        ),
        ImageRule(name="Signatures in SIGNATURES / HIPAA / refusal sections (crew section kept)",
                  mode="sections", sections=SIGNATURE_SECTIONS_REGEX),
        preset_ssn(),
        preset_phone(),
    ]


def zoll_rescuenet_segmentation() -> Segmentation:
    return Segmentation(pattern=UUID_REGEX, bottom_fraction=0.2)


PRESETS = {
    "Signatures (images & drawings near “Signature”)": preset_signatures,
    "Patient name (label → value, redact everywhere)": preset_patient_name,
    "Date of birth (date only, keeps age)": preset_dob,
    "Social Security numbers": preset_ssn,
    "Phone numbers": preset_phone,
    "Email addresses": preset_email,
}
