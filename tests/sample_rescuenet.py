"""Synthetic PDF in the style of a ZOLL RescueNet ePCR export (fake patients).

* every page: patient's full name top-right; footer with the PCR's UUID and a
  document-wide "Page X of Y" (so page numbers cannot separate the reports)
* labels with a space before the colon: "Name :", "DOB :", "SSN :", "Phone :";
  "Location:" holds the dispatch address, sometimes on two lines
* a signatures section with the patient's printed name and signature (an image
  or vector strokes), plus a crew signature

Run directly to write a file:  python tests/sample_rescuenet.py out.pdf
"""

from __future__ import annotations

import sys

import pymupdf

PCRS = [
    dict(uuid="3f2a9c4e-1b7d-4e8a-9c1f-2d3e4f5a6b7c", last="DOE", first="JOHN", mid="A",
         dob="01/02/1960", age="64", ssn="123-45-6789", phone="(555) 123-4567",
         loc=["123 Main St", "Apt 4B, Springfield, IL 62701"], pages=2, sig="image", one_line=False),
    dict(uuid="a1b2c3d4-e5f6-4a5b-8c7d-9e0f1a2b3c4d", last="ROE", first="JANE", mid="M",
         dob="11/23/1987", age="37", ssn="987-65-4321", phone="555-987-6543",
         loc=["400 Oak Avenue, Shelbyville, IL 62565"], pages=3, sig="drawn", one_line=True),
    dict(uuid="0c9d8e7f-6a5b-4c3d-2e1f-0a9b8c7d6e5f", last="GRIFFIN", first="WILL", mid="",
         dob="07/04/1999", age="25", ssn="111-22-3333", phone="(555) 222-3333",
         loc=["77 River Rd", "Capital City, IL 62701"], pages=2, sig="drawn", one_line=False),
]

FONT = "helv"


def _txt(page, x, y, s, size=9, font=FONT):
    page.insert_text((x, y), s, fontsize=size, fontname=font)


def _right(page, x_right, y, s, size=9):
    w = pymupdf.get_text_length(s, fontname=FONT, fontsize=size)
    _txt(page, x_right - w, y, s, size)


def _signature_strokes(page, x, y):
    sh = page.new_shape()
    pts = [(0, 10), (15, -8), (30, 12), (45, -6), (60, 10), (80, -4), (100, 8)]
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        sh.draw_bezier((x + ax, y + ay), (x + ax + 5, y + ay - 12), (x + bx - 5, y + by + 12), (x + bx, y + by))
    sh.finish(color=(0, 0, 0.5), width=1.2, closePath=False)
    sh.commit()


def build(path: str | None = None) -> bytes:
    doc = pymupdf.open()
    total = sum(p["pages"] for p in PCRS)
    n = 0
    for pcr in PCRS:
        full = f"{pcr['first'].title()} {pcr['mid'] + '. ' if pcr['mid'] else ''}{pcr['last'].title()}"
        for k in range(pcr["pages"]):
            n += 1
            page = doc.new_page(width=612, height=792)
            # header
            _txt(page, 36, 30, "Sample County EMS - Patient Care Report", 10, "hebo")
            _right(page, 576, 30, full.upper(), 10)
            page.draw_line((36, 38), (576, 38))
            # footer
            page.draw_line((36, 760), (576, 760))
            _txt(page, 36, 775, f"PCR ID: {pcr['uuid']}", 8)
            _right(page, 576, 775, f"Page {n} of {total}", 8)

            if k == 0:
                _txt(page, 36, 60, "PATIENT INFORMATION", 11, "hebo")
                if pcr["one_line"]:
                    _txt(page, 36, 80, f"Name : {pcr['last']}, {pcr['first']} {pcr['mid']} DOB : {pcr['dob']} "
                                       f"Age : {pcr['age']} Yrs Sex : Female")
                else:
                    _txt(page, 36, 80, "Name :")
                    _txt(page, 80, 80, f"{pcr['last']}, {pcr['first']} {pcr['mid']}".strip())
                    _txt(page, 300, 80, "DOB :")
                    _txt(page, 335, 80, pcr["dob"])
                    _txt(page, 430, 80, "Age :")
                    _txt(page, 462, 80, f"{pcr['age']} Yrs")
                _txt(page, 36, 96, "SSN :")
                _txt(page, 80, 96, pcr["ssn"])
                _txt(page, 300, 96, "Phone :")
                _txt(page, 345, 96, pcr["phone"])
                _txt(page, 36, 120, "DISPATCH", 11, "hebo")
                _txt(page, 36, 138, "Location:")
                for i, ln in enumerate(pcr["loc"]):
                    _txt(page, 90, 138 + 12 * i, ln)
                y = 138 + 12 * len(pcr["loc"]) + 6
                _txt(page, 36, y, "Location Type : Residence")
                _txt(page, 36, y + 14, "Chief Complaint : Fall from standing")
                _txt(page, 36, y + 28, "Unit : Medic 12    Crew Member : P. Smith, EMT-P")
            elif k < pcr["pages"] - 1 or pcr["pages"] == 2:
                pass
            if k == 1:
                _txt(page, 36, 60, "NARRATIVE", 11, "hebo")
                page.insert_textbox(
                    pymupdf.Rect(36, 66, 576, 200),
                    f"Pt {pcr['first'].title()} found seated in kitchen, A&Ox4. {pcr['first'].title()}'s "
                    f"spouse states pt slipped. Mr./Ms. {pcr['last'].title()} denies LOC. Pt states he "
                    f"will be fine but agrees to transport. Callback {pcr['phone']}. "
                    f"Pt {pcr['first'].title()} {pcr['last'].title()} transported without incident.",
                    fontsize=9, fontname=FONT)
            if k == pcr["pages"] - 1:
                _txt(page, 36, 520, "SIGNATURES", 11, "hebo")
                page.draw_rect(pymupdf.Rect(36, 528, 576, 700), color=(0.6, 0.6, 0.6), width=0.5)
                if pcr["sig"] == "image":
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 150, 40), False)
                    pix.set_rect(pix.irect, (20, 20, 160))
                    page.insert_image(pymupdf.Rect(46, 545, 196, 585), pixmap=pix)
                else:
                    _signature_strokes(page, 50, 565)
                page.draw_line((46, 590), (226, 590), width=0.5)
                _txt(page, 46, 602, "Patient Signature", 8)
                _txt(page, 46, 616, f"Printed Name : {full}", 8)
                _signature_strokes(page, 400, 565)
                page.draw_line((390, 590), (570, 590), width=0.5)
                _txt(page, 390, 602, "Crew Signature", 8)
                _txt(page, 46, 690, "Receiving Facility : Memorial Hospital", 8)
    doc.set_metadata({"author": "RescueNet", "title": "PCR export DOE JOHN"})
    data = doc.tobytes()
    if path:
        with open(path, "wb") as fh:
            fh.write(data)
    return data


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "sample-rescuenet.pdf"
    build(out)
    print("wrote", out)
