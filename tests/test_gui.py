import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from quick_redacter.engine import verify_output, write_redacted  # noqa: E402
from quick_redacter.gui.main_window import MainWindow  # noqa: E402
from quick_redacter.rules import SearchRule  # noqa: E402

from .sample_pdf import build  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_open_rules_preview_exclude_save(app, tmp_path, monkeypatch):
    monkeypatch.setattr("quick_redacter.gui.main_window.default_template_path",
                        lambda: tmp_path / "none.json")
    src = tmp_path / "in.pdf"
    build(str(src))
    w = MainWindow()
    w.show()
    w.open_path(str(src))
    w.add_starter_rules()
    w._add_rule(SearchRule(name="Header", pattern="Patient:", target="next_words",
                           spread=True, spread_parts=True))
    assert w.hits and w.session.page_count == 6

    # Result preview renders for every page.
    w.a_result.setChecked(True)
    w._toggle_result()
    for i in range(w.session.page_count):
        w.goto(i)

    # Excluding a hit through the page canvas keeps it out of the output.
    lowercase_will = [h for h in w.hits if h.text == "will"]
    for h in lowercase_will:
        w._toggle_hit(h.key)
    enabled = [h for h in w.hits if h.key not in w.excluded]
    kept = [h for h in w.hits if h.key in w.excluded]
    out = tmp_path / "out.pdf"
    write_redacted(w.session, enabled, str(out))
    report = verify_output(str(out), enabled, kept)
    assert report.ok, report.as_text()
    w.close()


def test_rescuenet_flow_and_dialogs(app, tmp_path, monkeypatch):
    from quick_redacter.gui.dialogs import ImageRuleDialog, SearchRuleDialog, SegmentationDialog
    from quick_redacter.rules import ImageRule

    from .sample_rescuenet import build as build_rn

    monkeypatch.setattr("quick_redacter.gui.main_window.default_template_path",
                        lambda: tmp_path / "none.json")
    src = tmp_path / "rn.pdf"
    build_rn(str(src))
    w = MainWindow()
    w.show()
    w.open_path(str(src))
    w.add_rescuenet_rules()
    assert w.session.report_count == 3
    assert "3 report" in w.seg_label.text()
    assert "PCR 3" in w.thumbs.item(6).text()
    assert any(h.source == "image" for h in w.hits)
    crew = [h for h in w.hits if h.default_off]
    assert crew and all(h.key in w.excluded for h in crew)  # kept unless ticked
    w._toggle_hit(crew[0].key)  # the user can still choose to redact one
    assert crew[0].key not in w.excluded
    w.recompute()
    assert crew[0].key not in w.excluded  # and that choice survives a recompute
    # dialogs build and round-trip their rules
    sr = next(r for r in w.rules if isinstance(r, SearchRule) and r.extra_lines)
    assert SearchRuleDialog(sr, w._rule_tester, w).rule().extra_lines == sr.extra_lines
    ir = next(r for r in w.rules if isinstance(r, ImageRule))
    d = ImageRuleDialog(ir, w._rule_tester, w)
    d._test()
    assert "box(es)" in d.result.text()
    sd = SegmentationDialog(w.segmentation, None, w)
    assert sd.segmentation() == w.segmentation
    out = tmp_path / "out.pdf"
    enabled = [h for h in w.hits if h.key not in w.excluded]
    write_redacted(w.session, enabled, str(out))
    assert verify_output(str(out), enabled, [h for h in w.hits if h.key in w.excluded]).ok
    w.close()
