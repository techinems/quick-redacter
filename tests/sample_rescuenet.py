"""Synthetic PDF modelled on a ZOLL RescueNet PCR export (fake patients).

Every page: grey header bar ("FINAL", "Patient Care Report", the patient's full
name top-right), the same Star of Life logo top-left, a Date of Service / Run
Number / Incident Number box, and a footer with the PCR's UUID plus a
document-wide "Page X of Y".

Content is split into sections under centred grey bars (PATIENT INFORMATION,
DISPATCH, NARRATIVE, 12 LEAD ECG, HIPAA, SIGNATURES, CREW INFORMATION). The
SIGNATURES section can continue onto the next page, where a crew member may
sign in the patient's place ("Ambulance Crew Member Statement").

Run directly to write a file:  python tests/sample_rescuenet.py out.pdf
"""

from __future__ import annotations

import sys

import pymupdf

W, H = 612, 792
FONT, BOLD, ITAL = "helv", "hebo", "heit"

PCRS = [
    dict(uuid="3f2a9c4e-1b7d-4e8a-9c1f-2d3e4f5a6b7c", last="DOE", first="JOHN", mid="A",
         dob="01/02/1960", age="64", ssn="123-45-6789", phone="(555) 123-4567",
         loc=[(90, "123 Main St"), (90, "Apt 4B, Rear Entrance"), (90, "WORCESTER"), (90, "MA 01605")],
         after_name="Reason for Transport : Fall", run="49960", inc="714844",
         signer="crew", hipaa=None, sig_on_next_page=True, address=None),
    dict(uuid="a1b2c3d4-e5f6-4a5b-8c7d-9e0f1a2b3c4d", last="ROE", first="JANE", mid="M",
         dob="11/23/1987", age="37", ssn="987-65-4321", phone="555-987-6543",
         loc=[(90, "400 Oak Avenue, Shelbyville, MA 01560")],
         after_name="Primary Impression : Syncope", run="50097", inc="714965",
         signer="patient-image", hipaa="image", sig_on_next_page=False, address=None),
    dict(uuid="0c9d8e7f-6a5b-4c3d-2e1f-0a9b8c7d6e5f", last="GRIFFIN", first="WILL", mid="",
         dob="07/04/1999", age="25", ssn="<None>", phone="(555) 222-3333",
         loc=[(90, "77 River Rd"), (90, "Lot 12"), (90, "Capital City"), (90, "MA 01701")],
         after_name="Reason for Transport : Fall", run="50101", inc="715002",
         signer="patient-drawn", hipaa=None, sig_on_next_page=True,
         address=("77 River Rd", "Capital City, MA 01701")),
]


def _t(page, x, y, s, size=9, font=FONT):
    page.insert_text((x, y), s, fontsize=size, fontname=font)


def _tr(page, x_right, y, s, size=9, font=FONT):
    _t(page, x_right - pymupdf.get_text_length(s, fontname=font, fontsize=size), y, s, size, font)


def _tc(page, y, s, size=10, font=BOLD):
    _t(page, (W - pymupdf.get_text_length(s, fontname=font, fontsize=size)) / 2, y, s, size, font)


def _bar(page, y, title):
    """Centred section header in a rounded grey bar (rounded corners are curves)."""
    page.draw_rect(pymupdf.Rect(36, y, 576, y + 14), color=(0.5, 0.5, 0.5), fill=(0.9, 0.9, 0.9),
                   width=0.8, radius=0.3)
    _tc(page, y + 10.5, title, 10)
    return y + 24


def _strokes(page, x, y, scale=1.0, color=(0, 0, 0)):
    sh = page.new_shape()
    pts = [(0, 10), (15, -8), (30, 12), (45, -6), (60, 10), (80, -4), (100, 8)]
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        sh.draw_bezier((x + ax * scale, y + ay), (x + (ax + 5) * scale, y + ay - 12),
                       (x + (bx - 5) * scale, y + by + 12), (x + bx * scale, y + by))
    sh.finish(color=color, width=1.2, closePath=False)
    sh.commit()


def _ecg(page, x, y):
    sh = page.new_shape()
    pts = []
    for i in range(40):
        bx = x + i * 12
        pts += [(bx, y), (bx + 3, y), (bx + 4, y - 14), (bx + 5, y + 6), (bx + 6, y)]
    sh.draw_polyline(pts)
    sh.finish(color=(0.8, 0, 0), width=0.8, closePath=False)
    sh.commit()


def _lab(page, x_right, y, label, value=None):
    """RescueNet field: bold label right-aligned at x_right, value just after it."""
    _tr(page, x_right, y, label, 8, BOLD)
    if value is not None:
        lines = value if isinstance(value, list) else [value]
        for i, v in enumerate(lines):
            _t(page, x_right + 5, y + 11 * i, v, 9)


def _transport_block(page, y):
    """Copied from a real RescueNet page: three columns of right-aligned labels,
    labels wrapping onto two lines, blank fields, a multi-line destination."""
    _lab(page, 110, y, "Doc'd By:", "Smith NRP, Pat")
    _lab(page, 300, y, "Response Zone:", "<None>")
    _lab(page, 470, y, "Dest Zone No:", "P3 - Worcester")
    _lab(page, 110, y + 22, "Barriers to Care:", ["None Noted", "None"])
    _lab(page, 300, y + 22, "Initial Pt. Acuity:", "Emergent (Yellow)")
    _lab(page, 470, y + 22, "Destination:", ["MEMORIAL MEDICAL CENTER", "Dept: Emergency Room",
                                             "55 LAKE AVE N", "WORCESTER", "MA 01655-0002"])
    _lab(page, 470, y + 80, "Disp.Cen.Name:")
    _t(page, 512, y + 80, "Divert Reason:<NONE>", 8, BOLD)
    _tr(page, 470, y + 96, "Trauma Divert", 8, BOLD)
    _lab(page, 470, y + 106, "Criteria:")
    _lab(page, 110, y + 96, "Patients", "1")
    _lab(page, 110, y + 106, "Transported:")


def _logo_pixmap():
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 80), False)
    pix.set_rect(pix.irect, (255, 255, 255))
    pix.set_rect(pymupdf.IRect(34, 5, 46, 75), (0, 0, 0))
    pix.set_rect(pymupdf.IRect(5, 34, 75, 46), (0, 0, 0))
    return pix


def _page(doc, pcr, full_upper, n, total, logo):
    page = doc.new_page(width=W, height=H)
    page.draw_rect(pymupdf.Rect(20, 14, 592, 42), color=(0.5, 0.5, 0.5), fill=(0.9, 0.9, 0.9),
                   width=1, radius=0.2)
    _t(page, 34, 34, "FINAL", 16, BOLD)
    _tc(page, 34, "Patient Care Report", 15)
    _tr(page, 584, 33, full_upper, 11, BOLD)
    page.insert_image(pymupdf.Rect(24, 46, 104, 126), pixmap=logo)
    _tc(page, 62, "Sample County EMS", 11)
    page.draw_rect(pymupdf.Rect(452, 48, 592, 104), color=(0.5, 0.5, 0.5), fill=(0.9, 0.9, 0.9), radius=0.1)
    _t(page, 458, 62, "Date of Service:", 8, BOLD)
    _t(page, 534, 62, "11/23/2026", 8, BOLD)
    _t(page, 470, 80, "Run Number:", 8, BOLD)
    _t(page, 534, 80, pcr["run"], 8, BOLD)
    _t(page, 456, 98, "Incident Number:", 8, BOLD)
    _t(page, 534, 98, pcr["inc"], 8, BOLD)
    _t(page, 190, 118, "NPI: 3958", 9, BOLD)
    _t(page, 300, 118, "NPI: 1831151455", 9, BOLD)
    page.draw_line((36, 762), (576, 762))
    _t(page, 36, 775, f"PCR ID: {pcr['uuid']}", 8)
    _tr(page, 576, 775, f"Page {n} of {total}", 8)
    return page


def build(path: str | None = None) -> bytes:
    doc = pymupdf.open()
    logo = _logo_pixmap()
    total = sum(3 if p["sig_on_next_page"] else 2 for p in PCRS)
    n = 0
    for pcr in PCRS:
        first_t = pcr["first"].title()
        full = f"{first_t} {pcr['mid'] + '. ' if pcr['mid'] else ''}{pcr['last'].title()}"

        # ---- page A: demographics + dispatch
        n += 1
        page = _page(doc, pcr, full.upper(), n, total, logo)
        y = _bar(page, 140, "PATIENT INFORMATION")
        name_val = f"{pcr['last']}, {pcr['first']} {pcr['mid']}".strip()
        _t(page, 36, y, f"Name : {name_val} {pcr['after_name']}")
        _t(page, 36, y + 14, f"DOB : {pcr['dob']}   Age : {pcr['age']} Yrs")
        _t(page, 36, y + 28, f"SSN : {pcr['ssn']}")
        _t(page, 300, y + 28, f"Phone : {pcr['phone']}")
        _t(page, 36, y + 42, "Primary Impression : Fall" if "Primary" not in pcr["after_name"]
           else "Reason for Transport : Syncope")
        y = _bar(page, y + 56, "DISPATCH")
        _t(page, 36, y, "Location:")
        for i, (x, text) in enumerate(pcr["loc"]):
            _t(page, x, y + 12 * i, text)
        y += 12 * len(pcr["loc"]) + 10
        _t(page, 36, y, "Scene Grid Locn:")
        _t(page, 36, y + 14, "Location Type : Residence")
        _t(page, 300, y + 14, "Destination : Memorial Hospital")
        _transport_block(page, y + 44)

        # ---- page B: narrative, ECG, HIPAA, signatures (start)
        n += 1
        page = _page(doc, pcr, full.upper(), n, total, logo)
        y = _bar(page, 140, "NARRATIVE")
        page.insert_textbox(
            pymupdf.Rect(36, y - 9, 576, y + 60),
            f"Pt {first_t} found seated in kitchen, A&Ox4. {first_t}'s spouse states pt slipped. "
            f"Mr./Ms. {pcr['last'].title()} denies LOC. Pt states he will be fine but agrees to "
            f"transport. Callback {pcr['phone']}. Pt {first_t} {pcr['last'].title()} transported "
            "without incident.", fontsize=9, fontname=FONT)
        y = _bar(page, y + 64, "12 LEAD ECG")
        _ecg(page, 40, y + 10)
        y = _bar(page, y + 34, "HIPAA")
        if pcr["hipaa"] == "image":
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 30), False)
            pix.set_rect(pix.irect, (30, 30, 140))
            page.insert_image(pymupdf.Rect(46, y - 4, 166, y + 26), pixmap=pix)
            _t(page, 46, y + 36, "HIPAA Acknowledgement - Patient", 8)
            y += 48
        else:
            _t(page, 36, y, "no HIPAA signatures entered", 9, ITAL)
            y += 14
        y = _bar(page, y, "SIGNATURES")
        _tc(page, y, "Type of Person Signing", 9)
        addr = pcr["address"] or ("", "")
        _t(page, 46, y + 18, f"Address1: {addr[0]}".rstrip())
        _t(page, 46, y + 32, f"Address2: {addr[1]}".rstrip())
        if pcr["sig_on_next_page"]:
            n += 1
            page = _page(doc, pcr, full.upper(), n, total, logo)
            y = 150  # SIGNATURES continues at the top of this page (no new bar)
        else:
            y += 50
        # the signature in the patient's spot
        page.draw_line((40, y + 50), (170, y + 50), width=0.6)
        _t(page, 30, y + 52, "x", 12, BOLD)
        if pcr["signer"] == "patient-image":
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 130, 40), False)
            pix.set_rect(pix.irect, (20, 20, 160))
            page.insert_image(pymupdf.Rect(42, y + 8, 172, y + 48), pixmap=pix)
            _t(page, 230, y + 40, f"{full}", 9)
            _t(page, 200, y + 62, "Type of Person Signing", 9, BOLD)
            _t(page, 320, y + 62, "Patient", 9)
        else:
            _strokes(page, 50, y + 28, 1.1)
            if pcr["signer"] == "crew":
                page.insert_textbox(
                    pymupdf.Rect(220, y, 576, y + 70),
                    "Ambulance Crew Member Statement: I, Smith EMT-P, Pat, attest that my signature "
                    f"below indicates that, at the time of service, {first_t} {pcr['last'].title()} was "
                    "physically or mentally incapable of signing.", fontsize=8.5, fontname=FONT)
                _t(page, 220, y + 80, "Pat Smith EMT-P", 9)
                _t(page, 200, y + 94, "Type of Person Signing", 9, BOLD)
                _t(page, 320, y + 94, "EMS Primary Care Provider (for this event)", 9)
            else:
                _t(page, 230, y + 40, f"{full}", 9)
                _t(page, 200, y + 62, "Type of Person Signing", 9, BOLD)
                _t(page, 320, y + 62, "Patient", 9)
        y = _bar(page, y + 110, "CREW INFORMATION")
        _t(page, 46, y + 4, "Pat Smith EMT-P (Primary)", 9)
        _strokes(page, 60, y + 30, 0.9, (0, 0, 0.5))
        page.draw_line((50, y + 44), (200, y + 44), width=0.5)
        _t(page, 320, y + 4, "Lee Hillman EMT (Driver)", 9)
        _strokes(page, 330, y + 30, 0.9, (0, 0, 0.5))
        page.draw_line((320, y + 44), (470, y + 44), width=0.5)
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
