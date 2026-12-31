"""One closed set and one CLOSED badge on every page (scripts/closed_marks.py)."""
from __future__ import annotations

import json
from pathlib import Path

import closed_marks
import fetch_checkins
import import_venue_scores
import pytest
from conftest import make_row
from metrics.year_facts import compute_year_facts

ROOT = Path(__file__).parent.parent


def test_load_closed_joins_both_sources(tmp_path):
    vc, tips = tmp_path / "venue_closed.json", tmp_path / "tips.json"
    vc.write_text(json.dumps({"a": True, "b": False}), encoding="utf-8")
    tips.write_text(json.dumps([{"venue_id": "c", "closed": True}, {"venue_id": "d"}, {"closed": True}]),
                    encoding="utf-8")
    assert closed_marks.load_closed(vc, tips) == {"a", "c"}
    tips.write_text("broken", encoding="utf-8")
    assert closed_marks.load_closed(vc, tips) == {"a"}
    assert closed_marks.load_closed(None, tmp_path / "none.json") == set()


def test_apply_resolves_markers_and_injects_once(tmp_path):
    head = "<html><head></head><body>"
    (tmp_path / "list.html").write_text(
        head + "Gone" + closed_marks.marker("a") + " Open" + closed_marks.marker("b"), encoding="utf-8")
    (tmp_path / "open.html").write_text(head + closed_marks.marker("b"), encoding="utf-8")
    (tmp_path / "js.html").write_text(head + "<script>closedTag(v)</script>", encoding="utf-8")
    (tmp_path / "plain.html").write_text(head, encoding="utf-8")
    (tmp_path / "closed-old.js").write_text("", encoding="utf-8")
    assert closed_marks.apply(tmp_path, {"a"}) == 3
    listed = (tmp_path / "list.html").read_text(encoding="utf-8")
    assert "Gone" + closed_marks.BADGE + " Open" in listed and "<!--closed" not in listed
    assert listed.count("data-closed") == 1 and "<script" not in listed
    assert "closed" not in (tmp_path / "open.html").read_text(encoding="utf-8")
    ids = list(tmp_path.glob("closed-*.js"))
    assert len(ids) == 1 and ids[0].name != "closed-old.js"
    assert f'src="/{ids[0].name}"' in (tmp_path / "js.html").read_text(encoding="utf-8")
    assert (tmp_path / "plain.html").read_text(encoding="utf-8") == head
    assert closed_marks.apply(tmp_path, {"a"}) == 0          # a second pass changes nothing
    assert closed_marks.marker("") == ""


def test_every_place_list_asks_for_the_mark():
    for f, n in (("templates/index.html.tmpl", 4), ("templates/venues.html.tmpl", 2), ("templates/companions.html.tmpl", 1),
                 ("templates/search.html.tmpl", 1), ("templates/stats.html.tmpl", 2), ("scripts/gen_venue_page.py", 2)):
        assert (ROOT / f).read_text(encoding="utf-8").count("closedTag(") >= n, f


def test_compare_marks_a_name_only_when_all_its_places_closed():
    def row(i, vid, name):
        return make_row(1577836800 + i * 86400, venue_id=vid, venue=name, category="Café", checkin_id=f"c{i}")
    rows = [row(0, "x1", "Chain"), row(1, "x2", "Chain"), row(2, "y", "Gone")]
    f = compute_year_facts(rows, "Minsk", closed={"x1", "y"})["years"]["2020"]
    assert f["closed_venues"] == ["Gone"]


def test_rating_is_a_column_in_lists_and_follows_the_name_elsewhere(tmp_path):
    vid = "5de800ebaa62bd0008612e35"
    f = tmp_path / "venue_scores.json"
    f.write_text(json.dumps({vid: [7.8, 20813]}), encoding="utf-8")
    scores = closed_marks.load_scores(f)
    assert scores == {vid: 7.8} and closed_marks.load_scores(tmp_path / "no.json") == {}
    out = tmp_path / "out"
    out.mkdir()
    head = "<html><head></head><body>"
    (out / "chip.html").write_text(head + "Craft" + closed_marks.score_tag(vid) + closed_marks.marker(vid), encoding="utf-8")
    (out / "list.html").write_text(
        head + closed_marks.score_cell(vid) + "|" + closed_marks.score_cell("0" * 24) + "|" + closed_marks.score_cell(""),
        encoding="utf-8")
    (out / "js.html").write_text(head + f"<script>scoreCell('{vid}')</script>", encoding="utf-8")
    closed_marks.apply(out, {vid}, {**scores, "f" * 24: 9.0}, {vid})
    title = 'title="Foursquare rating, out of 10">★ 7.8</span>'
    assert f'Craft<span class="score-tag" {title}' + closed_marks.BADGE in (out / "chip.html").read_text(encoding="utf-8")
    # a list keeps its column when a place has no rating
    listed = (out / "list.html").read_text(encoding="utf-8")
    assert f'<span class="sc" {title}|<span class="sc"></span>|<span class="sc"></span>' in listed and "data-closed" in listed
    assert f'window.SCORES={{"{vid}":7.8}};' in (out / "js.html").read_text(encoding="utf-8")
    assert json.loads((out / "scores.json").read_text(encoding="utf-8")) == {vid: 7.8}


def test_import_merges_a_partial_file():
    a, b, c, d = (x * 24 for x in "abcd")
    old = {a: [8.0, 100], b: [7.0, 100], c: [6.0, 100], d: [5.0, 900]}
    got = {"at": 200 * 86_400_000, "ratings": {a: 8.26, b: 0, d: 9.0}}
    # a updated, b lost its rating, c not asked, d answered later than this file
    assert import_venue_scores.merge(old, got) == {a: [8.3, 200], c: [6.0, 100], d: [5.0, 900]}
    with pytest.raises(ValueError):
        import_venue_scores.merge({}, {"at": 0, "ratings": {a: 11}})


def test_places_without_a_rating_are_remembered(tmp_path, monkeypatch):
    a, b, c, d = "a" * 24, "b" * 24, "c" * 24, "d" * 24
    out, src = tmp_path / "venue_scores.json", tmp_path / "got.json"
    out.write_text(json.dumps({d: [7.0, 10]}), encoding="utf-8")
    for day, ratings in ((100, {a: 0, b: 0, c: 8.0}), (90, {a: 0}), (200, {b: 6.5})):
        src.write_text(json.dumps({"at": day * 86_400_000, "ratings": ratings}), encoding="utf-8")
        monkeypatch.setattr("sys.argv", ["x", "--file", str(src), "--out", str(out)])
        import_venue_scores.main()
    # b got a rating later, an older file does not turn the day of a back
    assert json.loads((tmp_path / "venue_scores_none.json").read_text(encoding="utf-8")) == {a: 100}
    assert json.loads(out.read_text(encoding="utf-8")) == {b: [6.5, 200], c: [8.0, 100], d: [7.0, 10]}


def test_a_place_closed_by_hand_stays_closed(tmp_path, monkeypatch):
    f = tmp_path / "venue_closed.json"
    f.write_text(json.dumps({"hand": "manual", "back": True, "both": "manual"}), encoding="utf-8")
    monkeypatch.setattr(fetch_checkins, "CLOSED_SEEN", {"hand": False, "back": False, "both": True, "new": True})
    assert fetch_checkins.save_closed(f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"hand": "manual", "both": True, "new": True}
    assert closed_marks.load_closed(f, None) == {"hand", "both", "new"}


def test_a_deleted_place_has_its_own_mark(tmp_path):
    f = tmp_path / "venue_closed.json"
    f.write_text(json.dumps({"c": True, "d": "deleted"}), encoding="utf-8")
    assert closed_marks.load_closed(f, None) == {"c"} and closed_marks.load_deleted(f) == {"d"}
    page = tmp_path / "p.html"
    page.write_text("<head></head>" + closed_marks.marker("d") + "<script>deletedTag(x)</script>", encoding="utf-8")
    closed_marks.apply(tmp_path, {"c"}, deleted={"d"})
    txt = page.read_text(encoding="utf-8")
    assert closed_marks.DELETED_BADGE in txt and "window.deletedTag=" in txt
    js = next(tmp_path.glob("closed-*.js")).read_text(encoding="utf-8")
    assert 'DELETED=new Set(["d"])' in js
