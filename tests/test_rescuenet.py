import pymupdf
import pytest

from quick_redacter.engine import (RedactionSession, _name_variants, active_hits, find_hits,
                                   verify_output, write_redacted)
from quick_redacter.rules import (load_template_full, save_template, zoll_rescuenet_rules,
                                  zoll_rescuenet_segmentation)

from .sample_rescuenet import PCRS, build


@pytest.fixture()
def redacted(tmp_path):
    src = tmp_path / "rn.pdf"
    build(str(src))
    s = RedactionSession(str(src))
    s.set_segmentation(zoll_rescuenet_segmentation())
    found = find_hits(s, zoll_rescuenet_rules())
    hits = active_hits(found)
    out = tmp_path / "rn-out.pdf"
    write_redacted(s, hits, str(out))
    return s, hits, out


def page_texts(path):
    with pymupdf.open(path) as d:
        return [p.get_text() for p in d]


def test_reports_split_by_footer_uuid(tmp_path):
    src = tmp_path / "rn.pdf"
    build(str(src))
    s = RedactionSession(str(src))
    s.set_segmentation(zoll_rescuenet_segmentation())
    assert s.report_count == 3
    assert s.report_of == [0, 0, 1, 1, 1, 2, 2]


def test_all_identifiers_removed_rest_kept(redacted):
    _s, hits, out = redacted
    texts = page_texts(out)
    everything = "\n".join(texts)
    low = everything.lower()
    for p in PCRS:
        assert p["last"].lower() not in low
        assert p["dob"] not in everything
        assert p["ssn"] not in everything
        assert p["phone"] not in everything
        for line in p["loc"]:
            assert line not in everything
        assert f"{p['age']} Yrs" in everything  # age kept
        assert p["uuid"] in everything  # report ID kept
    assert "john" not in low and "jane" not in low
    for keep in ("Location Type : Residence", "Chief Complaint : Fall from standing",
                 "Crew Member : P. Smith", "Receiving Facility : Memorial Hospital", "Name :",
                 "DOB :", "SSN :", "Phone :", "Location:"):
        assert keep in everything, keep
    assert verify_output(str(out), hits).ok


def test_name_parts_only_spread_within_their_report(redacted):
    _s, _hits, out = redacted
    texts = page_texts(out)
    # "he will be fine" survives in the reports of John Doe and Jane Roe …
    assert "will be fine" in texts[1] and "will be fine" in texts[3]
    # … but not in the report of the patient named Will.
    assert "will" not in texts[6].lower()


def test_header_name_in_other_format_and_initial_removed(redacted):
    _s, _hits, out = redacted
    with pymupdf.open(out) as d:
        for page in d:
            header = page.get_textbox(pymupdf.Rect(300, 15, 580, 36)).strip()
            assert header == "", header


def _curves(page, x_min, x_max):
    return [path for path in page.get_drawings()
            if any(it[0] == "c" for it in path["items"]) and x_min <= path["rect"].x0 < x_max]


def test_patient_signatures_removed_crew_signatures_kept(redacted):
    s, hits, out = redacted
    with pymupdf.open(out) as d:
        p = d[1]  # last page of the first PCR: image patient signature + drawn crew signature
        for img in p.get_images(full=True):
            pix = pymupdf.Pixmap(d, img[0])
            assert all(pix.pixel(x, y) != (20, 20, 160)
                       for x in range(0, pix.width, 5) for y in range(0, pix.height, 5))
        assert len(_curves(p, 380, 600)) == 1  # crew signature (right) kept
        for pno in (4, 6):  # PCRs with drawn patient signatures (left)
            assert _curves(d[pno], 0, 300) == []
            assert len(_curves(d[pno], 380, 600)) == 1
    # kept crew signatures are still found, flagged for review
    sess = RedactionSession(str(s.path))
    found = find_hits(sess, zoll_rescuenet_rules())
    kept = [h for h in found if h.default_off]
    assert len(kept) == 3 and all("kept: crew" in h.text for h in kept)


def test_signatures_form_lines_kept(redacted):
    s, hits, out = redacted
    with pymupdf.open(out) as d:
        p = d[1]
        # the section border and the signature lines are still there
        assert any(it[0] == "re" for path in p.get_drawings() for it in path["items"])
        assert sum(1 for path in p.get_drawings() for it in path["items"] if it[0] == "l") >= 2


def test_name_variants():
    v = _name_variants("DOE, JOHN A")
    assert {"DOE, JOHN A", "JOHN A DOE", "JOHN A. DOE", "JOHN DOE", "DOE, JOHN"} <= v
    assert "John Doe".upper() in {x.upper() for x in _name_variants("John Doe")}


def test_template_keeps_segmentation(tmp_path):
    path = tmp_path / "zoll.json"
    save_template(str(path), zoll_rescuenet_rules(), zoll_rescuenet_segmentation())
    rules, seg = load_template_full(str(path))
    assert rules == zoll_rescuenet_rules.__wrapped__() if hasattr(zoll_rescuenet_rules, "__wrapped__") \
        else [type(r) for r in rules] == [type(r) for r in zoll_rescuenet_rules()]
    assert seg == zoll_rescuenet_segmentation()
