"""fetch_tips.py: tips on closed venues carry the closed mark."""
import json

import fetch_tips as ft


def test_mark_closed_only_adds_marks(tmp_path):
    f = tmp_path / "venue_closed.json"
    f.write_text(json.dumps({"a": True, "b": False}), encoding="utf-8")
    tips = [{"id": "1", "venue_id": "a", "closed": False}, {"id": "2", "venue_id": "b", "closed": True},
            {"id": "3", "venue_id": "c", "closed": False}, {"id": "4", "venue_id": ""}]
    assert ft.mark_closed(tips, f) == 1
    assert [bool(t.get("closed")) for t in tips] == [True, True, False, False]
    assert ft.mark_closed(tips, f) == 0


def test_mark_closed_without_the_file(tmp_path):
    assert ft.mark_closed([{"id": "1", "venue_id": "a"}], tmp_path / "venue_closed.json") == 0
