import hashlib
import socket

import pymupdf
import pytest

from quick_redacter import offline
from quick_redacter.engine import (OutputOptions, RedactionSession, find_hits,
                                   redacted_page_preview, verify_output, write_redacted)
from quick_redacter.rules import (AreaRule, PageScope, SearchRule, load_template,
                                  parse_page_spec, preset_dob, preset_patient_name,
                                  save_template)

from .sample_pdf import PATIENTS, build


@pytest.fixture()
def sample(tmp_path):
    path = tmp_path / "pcrs.pdf"
    build(str(path))
    return path


def header_rule():
    return SearchRule(name="Header name", pattern="Patient:", target="next_words",
                      spread=True, spread_parts=True)


def all_text(path):
    with pymupdf.open(path) as d:
        return "\n".join(p.get_text() for p in d)


def test_names_and_dob_removed_age_kept(sample, tmp_path):
    before = hashlib.sha256(sample.read_bytes()).hexdigest()
    s = RedactionSession(str(sample))
    hits = find_hits(s, [header_rule(), preset_patient_name(), preset_dob()])
    out = tmp_path / "out.pdf"
    write_redacted(s, hits, str(out))
    text = all_text(out).lower()
    for last, first, _mid, dob, age, _sex in PATIENTS:
        assert last.lower() not in text
        assert first.lower() not in text
        assert dob not in text
        assert f"age: {age} years" in text  # age must survive
    assert "chief complaint: fall from standing" in text
    assert "dob:" in text and "last name:" in text  # labels survive
    report = verify_output(str(out), hits)
    assert report.ok, report.as_text()
    # The original is never modified.
    assert hashlib.sha256(sample.read_bytes()).hexdigest() == before


def test_metadata_bookmarks_formfields_scrubbed(sample, tmp_path):
    s = RedactionSession(str(sample))
    out = tmp_path / "out.pdf"
    write_redacted(s, find_hits(s, [header_rule()]), str(out))
    with pymupdf.open(out) as d:
        assert not d.metadata["author"] and not d.metadata["title"]
        assert d.get_toc() == []
        assert not d.get_xml_metadata()
        assert sum(1 for p in d for _ in p.widgets()) == 0
    raw = out.read_bytes()
    assert b"P. Smith" not in raw and b"DOE" not in raw


def test_area_rule_blanks_image_pixels_on_every_page_in_scope(sample, tmp_path):
    s = RedactionSession(str(sample))
    rule = AreaRule(rect=(30, 695, 230, 765), name="Signature",
                    scope=PageScope("containing", "PATIENT CARE REPORT"))
    hits = find_hits(s, [rule])
    assert sorted({h.page for h in hits}) == [0, 2, 4]
    out = tmp_path / "out.pdf"
    write_redacted(s, hits, str(out))
    with pymupdf.open(out) as d:
        for pno in (0, 2, 4):
            imgs = d[pno].get_images(full=True)
            for img in imgs:
                pix = pymupdf.Pixmap(d, img[0])
                # Every original (blue) pixel must be gone from the image data.
                assert all(pix.pixel(x, y) != (20, 20, 160)
                           for x in range(0, pix.width, 7) for y in range(0, pix.height, 7))


def test_flatten_leaves_no_text(sample, tmp_path):
    s = RedactionSession(str(sample))
    out = tmp_path / "flat.pdf"
    write_redacted(s, find_hits(s, [header_rule()]), str(out), OutputOptions(flatten=True, flatten_dpi=72))
    assert all_text(out).strip() == ""


def test_refuses_to_overwrite_original(sample):
    s = RedactionSession(str(sample))
    with pytest.raises(ValueError):
        write_redacted(s, [], str(sample))


def test_preview_matches_output(sample):
    s = RedactionSession(str(sample))
    hits = find_hits(s, [header_rule()])
    prev = redacted_page_preview(s, 1, hits)
    assert "DOE" not in prev[0].get_text() and "John" not in prev[0].get_text()
    assert "NARRATIVE" in prev[0].get_text()


def test_value_regex_only_takes_date():
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((50, 50), "Date of Birth: Jan 2, 1960 Age: 64", fontsize=10)
    p.insert_text((50, 80), "DOB:03-04-1971 Age 53", fontsize=10)
    data = doc.tobytes()
    import tempfile, os
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "a.pdf")
        open(src, "wb").write(data)
        s = RedactionSession(src)
        hits = find_hits(s, [preset_dob()])
        assert sorted(h.text for h in hits if h.source == "search") == ["03-04-1971", "Jan 2, 1960"]
        out = os.path.join(d, "b.pdf")
        write_redacted(s, hits, out)
        t = all_text(out)
        assert "1960" not in t and "1971" not in t and "64" in t and "53" in t


def test_rotated_page(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 100), "Patient Name: John Doe   Unit 7", fontsize=11)
    p.set_rotation(90)
    src = tmp_path / "rot.pdf"
    doc.save(src)
    s = RedactionSession(str(src))
    hits = find_hits(s, [preset_patient_name()])
    out = tmp_path / "rot-out.pdf"
    write_redacted(s, hits, str(out))
    t = all_text(out)
    assert "John" not in t and "Doe" not in t and "Unit 7" in t


def test_page_spec():
    assert parse_page_spec("1-3, 5, 9-", 10) == {0, 1, 2, 4, 8, 9}
    assert parse_page_spec("-2", 10) == {0, 1}


def test_template_roundtrip(tmp_path):
    rules = [preset_patient_name(), AreaRule(rect=(1, 2, 3, 4), scope=PageScope("pages", "1-2"))]
    path = tmp_path / "t.json"
    save_template(str(path), rules)
    assert load_template(str(path)) == rules


def test_offline_guard():
    offline.enforce_offline()
    with pytest.raises(offline.NetworkBlockedError):
        socket.create_connection(("example.com", 80))
    with pytest.raises(offline.NetworkBlockedError):
        socket.getaddrinfo("example.com", 80)


def test_redaction_does_not_shift_remaining_text():
    """PyMuPDF 2.x shifts glyphs after a removed word (pinned <2 for that reason)."""
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((50, 50), "Pt John's daughter said he will be fine", fontsize=10, fontname="tiro")
    d = pymupdf.open("pdf", d.tobytes())
    p = d[0]
    clip = pymupdf.Rect(185, 38, 300, 55)
    before = p.get_pixmap(clip=clip, dpi=144).samples
    for w in ("John", "will"):
        p.add_redact_annot(p.search_for(w)[0])
    p.apply_redactions()
    assert p.get_pixmap(clip=clip, dpi=144).samples == before
