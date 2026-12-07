import pymupdf
import pytest

from quick_redacter.engine import (RedactionSession, _looks_handwritten, _name_variants,
                                   active_hits, find_hits, verify_output, write_redacted)
from quick_redacter.rules import (load_template_full, save_template, zoll_rescuenet_rules,
                                  zoll_rescuenet_segmentation)

from .sample_rescuenet import PCRS, build

PAGES_OF = [0, 0, 0, 1, 1, 2, 2, 2]


@pytest.fixture()
def session(tmp_path):
    src = tmp_path / "rn.pdf"
    build(str(src))
    s = RedactionSession(str(src))
    s.set_segmentation(zoll_rescuenet_segmentation())
    return s


@pytest.fixture()
def redacted(session, tmp_path):
    found = find_hits(session, zoll_rescuenet_rules())
    hits = active_hits(found)
    out = tmp_path / "rn-out.pdf"
    write_redacted(session, hits, str(out))
    return session, found, hits, out


def page_texts(path):
    with pymupdf.open(path) as d:
        return [p.get_text() for p in d]


def _curves(page, clip):
    return [p for p in page.get_drawings()
            if any(it[0] == "c" for it in p["items"]) and pymupdf.Rect(p["rect"]).intersects(clip)
            and _looks_handwritten(p)]


def test_reports_split_by_footer_uuid(session):
    assert session.report_count == 3
    assert session.report_of == PAGES_OF


def test_sections_continue_across_pages(session):
    assert session.section_at(2, 160) == "SIGNATURES"  # page 3 has no bar above its signature
    assert session.section_at(2, 500) == "CREW INFORMATION"
    assert session.section_at(3, 300) == "DISPATCH"
    assert session.section_at(3, 60) == ""  # a new PCR starts outside any section


def test_all_identifiers_removed_rest_kept(redacted):
    _s, found, hits, out = redacted
    everything = "\n".join(page_texts(out))
    low = everything.lower()
    for p in PCRS:
        assert p["last"].lower() not in low
        for v in (p["dob"], p["ssn"], p["phone"]):
            if v != "<None>":
                assert v not in everything
        for _x, line in p["loc"]:
            if line != "WORCESTER":  # also part of the destination address, which stays
                assert line not in everything, line
        assert f"{p['age']} Yrs" in everything
        assert p["uuid"] in everything
    assert "john" not in low and "jane" not in low
    assert "77 River Rd" not in everything  # signer Address1/Address2
    for keep in ("Reason for Transport : Fall", "Primary Impression : Fall", "Scene Grid Locn:",
                 "Location Type : Residence", "Destination : Memorial Hospital", "Pat Smith EMT-P",
                 "Lee Hillman EMT (Driver)", "Type of Person Signing", "no HIPAA signatures entered",
                 "Name :", "DOB :", "SSN :", "Phone :", "Location:", "Address1:"):
        assert keep in everything, keep
    kept = [h for h in found if h.default_off]
    assert verify_output(str(out), hits, kept).ok


def test_name_stops_before_next_label(redacted):
    _s, found, _hits, _out = redacted
    names = sorted(h.text for h in found if h.rule_name.startswith("Patient name") and h.source == "search")
    assert names == ["DOE, JOHN A", "GRIFFIN, WILL", "ROE, JANE M"]  # no "Reason"/"Primary"/"Divert"


def test_location_runs_until_scene_grid(redacted):
    _s, found, _hits, _out = redacted
    loc = [h.text for h in found if h.rule_name.startswith("Dispatch") and h.source == "search"]
    assert "123 Main St Apt 4B, Rear Entrance WORCESTER MA 01605" in loc
    assert "77 River Rd Lot 12 Capital City MA 01701" in loc


def test_name_parts_only_spread_within_their_report(redacted):
    _s, _f, _h, out = redacted
    texts = page_texts(out)
    assert "will be fine" in texts[1] and "will be fine" in texts[4]
    assert "will" not in texts[6].lower()  # the report of the patient named Will


def test_header_name_removed_logo_kept(redacted):
    _s, _f, _h, out = redacted
    with pymupdf.open(out) as d:
        for page in d:
            assert page.get_textbox(pymupdf.Rect(400, 18, 590, 40)).strip() == ""
            pix = page.get_pixmap(clip=pymupdf.Rect(24, 46, 104, 126), dpi=72)
            assert pix.pixel(40, 40) == (0, 0, 0)  # Star of Life centre still drawn
            assert pix.pixel(5, 5) == (255, 255, 255)  # and not blacked out


def test_signature_sections_redacted_crew_kept(redacted):
    _s, found, _h, out = redacted
    with pymupdf.open(out) as d:
        # crew member signing in the patient's place (SIGNATURES continued on page 3)
        assert _curves(d[2], pymupdf.Rect(30, 140, 200, 230)) == []
        # crew section signatures stay
        assert len(_curves(d[2], pymupdf.Rect(30, 240, 580, 330))) == 2
        # HIPAA + patient signature images blanked
        for img in d[4].get_images(full=True):
            pix = pymupdf.Pixmap(d, img[0])
            colours = {pix.pixel(x, y) for x in range(0, pix.width, 5) for y in range(0, pix.height, 5)}
            assert (20, 20, 160) not in colours and (30, 30, 140) not in colours
        # patient's drawn signature on the last page of PCR 3
        assert _curves(d[7], pymupdf.Rect(30, 140, 200, 230)) == []
        # section bars (rounded rectangles) are intact on every page
        for page in d:
            assert any(it[0] == "c" for p in page.get_drawings() for it in p["items"]
                       if p.get("fill") is not None)
    kept = [h for h in found if h.default_off]
    assert kept and all("kept: in CREW INFORMATION" in h.text for h in kept)


def test_bars_are_not_handwriting():
    d = pymupdf.open()
    p = d.new_page()
    p.draw_rect(pymupdf.Rect(36, 100, 576, 114), radius=0.3, fill=(0.9, 0.9, 0.9))
    sh = p.new_shape()  # a signature that shares a path with its underline
    sh.draw_bezier((50, 200), (60, 180), (70, 220), (80, 200))
    sh.draw_bezier((80, 200), (90, 180), (100, 220), (110, 200))
    sh.draw_line((40, 210), (200, 210))
    sh.finish(width=1, closePath=False)
    sh.commit()
    paths = p.get_drawings()
    assert [_looks_handwritten(x) for x in paths] == [False, True]


def test_name_variants():
    v = _name_variants("DOE, JOHN A")
    assert {"DOE, JOHN A", "JOHN A DOE", "JOHN A. DOE", "JOHN DOE", "DOE, JOHN"} <= v


def test_template_keeps_segmentation(tmp_path):
    path = tmp_path / "zoll.json"
    save_template(str(path), zoll_rescuenet_rules(), zoll_rescuenet_segmentation())
    rules, seg = load_template_full(str(path))
    assert [type(r) for r in rules] == [type(r) for r in zoll_rescuenet_rules()]
    assert [r.name for r in rules] == [r.name for r in zoll_rescuenet_rules()]
    assert seg == zoll_rescuenet_segmentation()


def test_real_layout_fields_untouched(redacted):
    """Things a real RescueNet page made the app redact by mistake."""
    _s, found, _h, out = redacted
    texts = page_texts(out)
    for pno in (0, 3, 5):  # first page of each PCR
        t = texts[pno]
        for keep in ("Dest Zone No:", "P3 - Worcester", "MEMORIAL MEDICAL CENTER", "55 LAKE AVE N",
                     "WORCESTER", "MA 01655-0002", "Disp.Cen.Name:", "Divert Reason:<NONE>",
                     "Trauma Divert", "Criteria:", "Response Zone:", "<None>", "None Noted",
                     "Smith NRP, Pat", "Emergent (Yellow)"):
            assert keep in t, (pno, keep)
    # "Disp.Cen.Name:" is not the patient's Name label
    assert not any("Disp" in h.text or "Divert" in h.text for h in found)
    # a lone city line of the dispatch address is never spread on its own
    assert not any(h.source == "spread" and h.text.upper() == "WORCESTER" for h in found)


def test_filler_values_never_spread(redacted):
    _s, found, _h, out = redacted
    assert not any(h.source == "spread" and "none" in h.text.lower() for h in found)
    assert "<None>" in page_texts(out)[0]
