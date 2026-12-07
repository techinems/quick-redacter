"""Generate a synthetic multi-report EMS PDF (fake patients) for tests and demos.

Run directly to write ``sample-pcrs.pdf``:  python tests/sample_pdf.py out.pdf
"""

from __future__ import annotations

import sys

import pymupdf

PATIENTS = [
    # last, first, middle, dob, age, sex
    ("DOE", "JOHN", "A", "01/02/1960", "64", "Male"),
    ("ROE", "JANE", "M", "11/23/1987", "37", "Female"),
    ("GRIFFIN", "WILL", "", "07/04/1999", "25", "Male"),
]

NARRATIVE = (
    "Dispatched to residence for a fall. On arrival pt {first} was found sitting on the "
    "kitchen floor, alert and oriented x4. {first}'s daughter stated the pt slipped on a wet "
    "floor. Mr./Ms. {last_t} denies LOC, neck or back pain. Pt states he will be fine but "
    "agrees to transport. Vitals stable. {first} {last_t} transported without incident."
)


def _header(page: pymupdf.Page, last: str, first: str, n: int, total: int, inc: str) -> None:
    page.insert_text((36, 30), f"Patient: {last}, {first}", fontsize=9, fontname="helv")
    page.insert_text((250, 30), f"Incident #: {inc}", fontsize=9, fontname="helv")
    page.insert_text((500, 30), f"Page {n} of {total}", fontsize=9, fontname="helv")
    page.draw_line((36, 36), (576, 36))


def build(path: str | None = None, *, with_form_field: bool = True) -> bytes:
    doc = pymupdf.open()
    for idx, (last, first, mid, dob, age, sex) in enumerate(PATIENTS):
        inc = f"2026-{1000 + idx:05d}"
        last_t = last.title()
        # Page 1: demographics
        p = doc.new_page(width=612, height=792)
        _header(p, last, first, 1, 2, inc)
        p.insert_text((36, 70), "PATIENT CARE REPORT", fontsize=14, fontname="hebo")
        p.insert_text((36, 100), f"Last Name: {last}", fontsize=10)
        p.insert_text((220, 100), f"First Name: {first}", fontsize=10)
        p.insert_text((400, 100), f"Middle: {mid}", fontsize=10)
        p.insert_text((36, 118), f"DOB: {dob}   Age: {age} Years   Sex: {sex}", fontsize=10)
        p.insert_text((36, 136), "Chief Complaint: Fall from standing", fontsize=10)
        p.insert_text((36, 154), "Unit: Medic 12   Crew: P. Smith, EMT-P", fontsize=10)
        # a "signature" image near the bottom
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 40), False)
        pix.set_rect(pix.irect, (20, 20, 160))
        p.insert_image(pymupdf.Rect(36, 700, 216, 760), pixmap=pix)
        p.insert_text((36, 775), "Patient signature", fontsize=8)
        if with_form_field and idx == 0:
            w = pymupdf.Widget()
            w.field_name = "pt_name_field"
            w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            w.rect = pymupdf.Rect(36, 170, 300, 186)
            w.field_value = f"{first_name_case(first)} {last_t}"
            p.add_widget(w)
        # Page 2: narrative
        p = doc.new_page(width=612, height=792)
        _header(p, last, first, 2, 2, inc)
        p.insert_text((36, 70), "NARRATIVE", fontsize=12, fontname="hebo")
        text = NARRATIVE.format(first=first_name_case(first), last_t=last_t)
        p.insert_textbox(pymupdf.Rect(36, 80, 576, 300), text, fontsize=10)
    doc.set_metadata({"author": "P. Smith", "title": "PCR batch - DOE, JOHN; ROE, JANE",
                      "subject": "Patient care reports"})
    doc.set_toc([[1, "DOE, JOHN", 1], [1, "ROE, JANE", 3], [1, "GRIFFIN, WILL", 5]])
    data = doc.tobytes()
    if path:
        with open(path, "wb") as fh:
            fh.write(data)
    return data


def first_name_case(s: str) -> str:
    return s.title()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "sample-pcrs.pdf"
    build(out)
    print("wrote", out)
