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
