import json
import os
from pathlib import Path

import pytest

from tests.deck_signature import baseline_cases, deck_signature

BASELINE = Path(__file__).parent / "fixtures" / "deck_baseline"
CASES = ["dept_default", "dept_full", "dept_legacy_ai", "college"]


async def test_default_layout_matches_baseline(session, done_run):
    decks = baseline_cases(session, done_run.id)
    for case in CASES:
        path = BASELINE / f"{case}.json"
        if os.environ.get("UPDATE_DECK_BASELINE") == "1":
            path.write_text(json.dumps(deck_signature(decks[case])), "utf-8")
        assert deck_signature(decks[case]) == json.loads(path.read_text("utf-8")), case


from app.reports.deck_layout import (MIN_SIZE, Box, Layout, clean_layout, reset_box, set_box, set_font)  # noqa: E402
from app.reports.pptx_report import BOTTOM, HALF_W, LEFT_X, SLIDE_H, TABLE_Y  # noqa: E402


def test_default_box_equals_constants():
    assert Layout({}).box("indicator", "left_table") == Box(LEFT_X, TABLE_Y, HALF_W, BOTTOM - TABLE_Y)
    assert Layout({}).layer("common", "title", "fwci") == "default"


def test_page_overrides_type_overrides_default():
    raw = set_box({}, "indicator", "left_table", "fwci", "type", Box(1, 2, 300000, 400000))
    raw = set_box(raw, "indicator", "left_table", "fwci", "page", Box(5, 6, 300000, 400000))
    layout = Layout(raw)
    assert layout.box("indicator", "left_table", "fwci").x == 5
    assert layout.box("indicator", "left_table", "top1").x == 1
    assert layout.layer("indicator", "left_table", "fwci") == "page"
    assert layout.layer("indicator", "left_table", "top1") == "type"


def test_type_scope_drops_page_override():
    raw = set_box({}, "indicator", "left_table", "fwci", "page", Box(5, 6, 300000, 400000))
    raw = set_box(raw, "indicator", "left_table", "fwci", "type", Box(9, 9, 300000, 400000))
    assert Layout(raw).box("indicator", "left_table", "fwci").x == 9
    assert "pages" not in raw


def test_reset_peels_one_layer():
    raw = set_box(set_box({}, "indicator", "left_table", "fwci", "type", Box(1, 1, 300000, 400000)),
                  "indicator", "left_table", "fwci", "page", Box(5, 5, 300000, 400000))
    raw = reset_box(raw, "indicator", "left_table", "fwci")
    assert Layout(raw).layer("indicator", "left_table", "fwci") == "type"
    assert reset_box(raw, "indicator", "left_table", "fwci") == {}


def test_clean_clamps_and_drops_unknown():
    raw = {"types": {"indicator": {"left_table": {"x": -50, "y": 9e9, "w": 0, "h": 10}, "bogus": {}},
                     "nope": {}}, "fonts": {"title": 999, "table": 12.4, "x": 100}}
    c = clean_layout(raw)
    b = c["types"]["indicator"]["left_table"]
    assert b["x"] == 0 and b["w"] == MIN_SIZE and b["h"] == MIN_SIZE and b["y"] + b["h"] <= SLIDE_H
    assert c["fonts"] == {"title": 200, "table": 50}
    assert "nope" not in c["types"] and "bogus" not in c["types"]["indicator"]
    assert clean_layout({"pages": {"fwci": {"indicator/nope": {}, "left_table": {}}}, "junk": 1}) == {}


def test_scale():
    assert Layout({"fonts": {"body": 120}}).scale("body") == 1.2 and Layout({}).scale("table") == 1.0
    assert set_font({}, "body", 100) == {}           # 100% 等於沒改
    assert set_font({}, "body", 130) == {"fonts": {"body": 130}}


from app.ai.service import SummaryDraft  # noqa: E402
from app.db.settings_store import set_setting  # noqa: E402
from app.reports.pptx_report import ReportBuilder  # noqa: E402
from tests.deck_signature import TWO_COL  # noqa: E402


async def test_title_box_moves_on_every_content_page(session, done_run):
    set_setting(session, "deck_layout",
                {"types": {"common": {"title": {"x": 1000000, "y": 600000, "w": 9000000, "h": 600000}}}})
    prs = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    for slide in list(prs.slides)[1:]:
        t = slide.shapes.title
        assert (t.left, t.top, t.width) == (1000000, 600000, 9000000)
        rule = next(s for s in slide.shapes if s.top == 600000 + 600000 + 30000)
        assert rule.width == 9000000


async def test_page_refs_cover_every_slide(session, done_run):
    b = ReportBuilder(session, done_run.id, "資訊管理學系", TWO_COL)
    b.compose()
    assert len(b.page_refs) == len(b.prs.slides) and b.page_refs[0] is None
    assert [r.key for r in b.page_refs[1:3]] == ["toc", "summary"] and b.page_refs[-1].key == "ai_compare"
    assert b.page_refs[-2].key == "ai_summary" and b.page_refs[-1].type == "ai_columns"


async def test_title_scale_and_too_small_issue(session, done_run):
    set_setting(session, "deck_layout", {"fonts": {"title": 50}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    sizes = {r.font.size.pt for p in b.prs.slides[2].shapes.title.text_frame.paragraphs for r in p.runs}
    assert sizes == {13.0}
    assert b.issues[2]["common/kicker"] == "字太小"      # 12 × 0.5 = 6pt < 8
    assert "common/title" not in b.issues.get(2, {})


async def test_ai_column_box_drives_pagination(session, done_run):
    long = "\n".join("・" + "字" * 40 for _ in range(30))
    set_setting(session, "deck_layout", {"types": {"ai_columns": {
        "left_col": {"x": 380000, "y": 1500000, "w": 3000000, "h": 2500000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系", SummaryDraft(long, None, has_baseline=True, challenges="・挑戰"))
    b.compose()
    refs = [r for r in b.page_refs[1:] if r.key == "ai_summary"]
    assert len(refs) > 1 and [r.part for r in refs] == list(range(len(refs)))
    body = next(s for s in b.prs.slides[-1].shapes if s.name == "ai_columns/left_col" and s.has_text_frame
                and "字字" in s.text_frame.text)
    assert body.left == 380000 and body.width == 3000000


from tests.test_pptx_report import tables_on  # noqa: E402


def _named(slide, name):
    return next(s for s in slide.shapes if s.name == name)


async def test_indicator_type_override_hits_all_indicator_pages(session, done_run):
    set_setting(session, "deck_layout",
                {"types": {"indicator": {"notes": {"x": 6000000, "y": 5000000, "w": 5000000, "h": 1000000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    pages = [(slide, ref) for slide, ref in zip(b.prs.slides, b.page_refs) if ref and ref.type == "indicator"]
    assert len(pages) == 6
    for slide, ref in pages:
        note = _named(slide, "indicator/notes")
        assert (note.left, note.top) == (6000000, 5000000)


async def test_page_override_only_hits_that_page(session, done_run):
    set_setting(session, "deck_layout", {"pages": {"fwci": {"indicator/left_table": {
        "x": 380000, "y": 1830000, "w": 8000000, "h": 3000000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    widths = {ref.key: _named(slide, "indicator/left_table").width
              for slide, ref in zip(b.prs.slides, b.page_refs) if ref and ref.type == "indicator"}
    assert widths["fwci"] == 8000000 and widths["top1"] == HALF_W


async def test_pair_uses_each_box_width_and_shared_size(session, done_run):
    set_setting(session, "deck_layout", {"types": {"indicator": {"left_table": {
        "x": 380000, "y": 1830000, "w": 3000000, "h": 3640000}}}})
    prs = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    left, right = [s for s in prs.slides[4].shapes if s.has_table]
    assert left.width == 3000000 and right.width == HALF_W

    def font(t):
        return {r.font.size.pt for c in t.table.rows[1].cells for p in c.text_frame.paragraphs for r in p.runs}
    assert font(left) == font(right)


def _title_pt(prs, i):
    return prs.slides[i].shapes.title.text_frame.paragraphs[0].runs[0].font.size


def _table_pt(prs, i):
    return max(r.font.size.pt for c in tables_on(prs.slides[i])[0].rows[1].cells
               for p in c.text_frame.paragraphs for r in p.runs)


async def test_table_scale_changes_table_font_only(session, done_run):
    base = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    set_setting(session, "deck_layout", {"fonts": {"table": 60}})
    small = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    assert _table_pt(small, 4) < _table_pt(base, 4) and _title_pt(small, 4) == _title_pt(base, 4)


async def test_summary_continuation_shares_page_override(session, done_run):
    set_setting(session, "deck_layout", {"pages": {"summary": {"summary/table": {
        "x": 380000, "y": 1460000, "w": 11432000, "h": 900000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    pages = [(slide, ref) for slide, ref in zip(b.prs.slides, b.page_refs) if ref and ref.key == "summary"]
    assert [ref.part for _, ref in pages] == list(range(len(pages))) and len(pages) > 1
    assert all(_named(slide, "summary/table").top == 1460000 for slide, _ in pages)


async def test_tiny_table_box_flags_issue(session, done_run):
    set_setting(session, "deck_layout", {"types": {"indicator": {"left_table": {
        "x": 380000, "y": 1830000, "w": 600000, "h": 300000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    assert b.issues[4]["indicator/left_table"] == "放不下"


async def test_trend_chart_box_and_font(session, done_run):
    set_setting(session, "report_trends", True)
    set_setting(session, "deck_layout", {"fonts": {"table": 150},
                                         "types": {"trend": {"right_chart": {"x": 6500000, "y": 2000000, "w": 5000000, "h": 3000000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    slide, ref = next((s, r) for s, r in zip(b.prs.slides, b.page_refs) if r and r.type == "trend")
    chart = _named(slide, "trend/right_chart")
    assert (chart.left, chart.width) == (6500000, 5000000) and chart.chart.font.size.pt == 16.5
    assert ref.key.startswith("trend:")


async def test_toc_shrinks_into_small_box(session, done_run):
    set_setting(session, "deck_layout", {"types": {"toc": {"body": {"x": 580000, "y": 1300000, "w": 6000000, "h": 2000000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    toc = _named(b.prs.slides[1], "toc/body")
    assert toc.top == 1300000 and max(r.font.size.pt for p in toc.text_frame.paragraphs for r in p.runs) < 20


async def test_minimal_boxes_never_produce_negative_shapes(session, done_run):
    from app.reports.deck_layout import ROLES
    tiny = {"x": 380000, "y": 1500000, "w": MIN_SIZE, "h": MIN_SIZE}
    set_setting(session, "report_trends", True)
    set_setting(session, "deck_layout", {"types": {t: {r: tiny for r in roles} for t, roles in ROLES.items()}})
    prs = ReportBuilder(session, done_run.id, "資訊管理學系", TWO_COL).compose()
    for i, slide in enumerate(prs.slides):
        for s in slide.shapes:
            assert s.width > 0 and s.height > 0, (i, s.name, s.width, s.height)


from app.reports.deck_layout import set_hidden  # noqa: E402


def test_hidden_layers():
    raw = set_hidden({}, "indicator", "notes", "fwci", "type", True)
    layout = Layout(raw)
    assert layout.hidden("indicator", "notes", "top1") and layout.hidden("indicator", "notes", "fwci")
    raw = set_hidden(raw, "indicator", "notes", "fwci", "page", False)      # 只有這頁留著
    assert not Layout(raw).hidden("indicator", "notes", "fwci") and Layout(raw).hidden("indicator", "notes", "top1")
    raw = set_hidden(raw, "indicator", "notes", "fwci", "type", False)
    assert raw == {}


def test_hide_keeps_moved_position():
    raw = set_box({}, "indicator", "notes", None, "type", Box(6000000, 5000000, 5000000, 1000000))
    raw = set_hidden(raw, "indicator", "notes", "fwci", "type", True)
    raw = set_hidden(raw, "indicator", "notes", "fwci", "type", False)
    assert Layout(raw).box("indicator", "notes", "fwci") == Box(6000000, 5000000, 5000000, 1000000)


async def test_hidden_shapes_are_removed_from_deck(session, done_run):
    raw = set_hidden({}, "indicator", "notes", None, "type", True)
    raw = set_hidden(raw, "common", "title", "fwci", "page", True)
    set_setting(session, "deck_layout", raw)
    b = ReportBuilder(session, done_run.id, "資訊管理學系")
    b.compose()
    for slide, ref in zip(b.prs.slides, b.page_refs):
        names = {s.name for s in slide.shapes}
        if ref and ref.type == "indicator":
            assert "indicator/notes" not in names and "indicator/formula" in names
            assert ("common/title" in names) == (ref.key != "fwci")
    assert all("indicator/notes" not in roles for roles in b.issues.values())


async def test_compare_page_shows_baseline_period(session, done_run):
    from dataclasses import replace
    b = ReportBuilder(session, done_run.id, "資訊管理學系", replace(TWO_COL, baseline_period="2020-2024"))
    prs = b.compose()
    slide, ref = prs.slides[-1], b.page_refs[-1]
    assert ref.key == "ai_compare" and ref.type == "ai_compare"
    sub = _named(slide, "common/subtitle")
    assert sub.text_frame.text == "前期：2020-2024"
    heads = [s for s in slide.shapes if s.name in ("ai_compare/left_col", "ai_compare/right_col")]
    assert heads and all(s.top >= sub.top + sub.height for s in heads)
    # 第一頁（現況／優勢）不受影響
    assert b.page_refs[-2].type == "ai_columns"
    assert not any(s.name == "common/subtitle" for s in prs.slides[-2].shapes)
