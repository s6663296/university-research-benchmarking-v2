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
