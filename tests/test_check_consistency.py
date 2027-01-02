"""check_consistency.py: a counter that differs is found, reported once, and cleared."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_consistency as cc  # noqa: E402

from conftest import make_row  # noqa: E402

TS = 1_700_000_000


def _site(tmp_path, minsk=2):
    index = {"countries": [["Belarus", 2], ["Poland", 1]], "cities": [["Minsk", minsk], ["Warsaw", 1]],
             "countries_by_days": [["Belarus", 1]], "cities_by_days": [["Minsk", 1]],
             "year_summaries": [{"year": 2023, "total": 3, "trip_count": 0, "farthest_km": 0}]}
    (tmp_path / "index.html").write_text(f"<script>const S = {json.dumps(index)};</script>", encoding="utf-8")
    rows = [make_row(TS, "Minsk", "Belarus", venue_id="a", checkin_id="1"),
            make_row(TS + 9, "Minsk", "Belarus", venue_id="b", checkin_id="2"),
            make_row(TS + 99, "Warsaw", "Poland", venue_id="c", checkin_id="3")]
    return rows


def test_matching_pages_have_no_problems(tmp_path):
    assert cc.run(tmp_path, _site(tmp_path)) == []
    doc = json.loads((tmp_path / cc.OUT_NAME).read_text(encoding="utf-8"))
    assert doc["problems"] == [] and doc["checks"] >= 5


def test_a_wrong_counter_is_named_with_both_numbers(tmp_path):
    found = cc.run(tmp_path, _site(tmp_path, minsk=5))
    assert found == [{"check": "index cities", "detail": "Minsk: 5 / 2"}]


def test_a_page_that_changed_shape_is_a_finding_not_a_crash(tmp_path):
    rows = _site(tmp_path)
    (tmp_path / "trips.html").write_text("<script>const TRIPS = [1</script>", encoding="utf-8")
    assert [p["check"] for p in cc.run(tmp_path, rows)] == ["trips"]


def test_venue_seen_in_many_towns_is_placed_by_its_latest_check_in(tmp_path):
    _site(tmp_path)
    rows = [make_row(TS + 50, "Brest", "Belarus", venue_id="a"), make_row(TS, "Minsk", "Belarus", venue_id="a")]
    (tmp_path / "tips.html").write_text(
        'const ALL = [{"venue_id": "a", "nci": "Brest", "nc": "Belarus"}];', encoding="utf-8")
    assert "tips places" not in [p["check"] for p in cc.run(tmp_path, rows)]


def test_unfilled_placeholder_is_found_but_not_in_the_page_about_templates(tmp_path):
    rows = _site(tmp_path)
    (tmp_path / "solution.html").write_text("the {{CTRY_CODE_JSON}} mark", encoding="utf-8")
    assert cc.run(tmp_path, rows) == []
    (tmp_path / "feed.html").write_text("{{CTRY_CODE_JSON}}", encoding="utf-8")
    assert [p["check"] for p in cc.run(tmp_path, rows)] == ["placeholders"]


def _notify(tmp_path, now, live, others=None):
    f = tmp_path / cc.OUT_NAME
    f.write_text(json.dumps({"checks": 9, "problems": now}), encoding="utf-8")
    sent: list[str] = []
    docs = {"live": live, "her": others}
    cc.notify(f, "live", ["Her=her"] if others is not None else [], fetch=docs.get, send=sent.append)
    return sent, json.loads(f.read_text(encoding="utf-8"))


P1 = {"check": "trips", "detail": "trips page 5 / index by year 6"}


def test_new_problem_is_sent_once(tmp_path):
    sent, _ = _notify(tmp_path, [P1], {"problems": []})
    assert len(sent) == 1 and "5 / index by year 6" in sent[0]
    sent, _ = _notify(tmp_path, [P1], {"problems": [P1]})
    assert sent == []


def test_fixed_problem_is_reported(tmp_path):
    sent, _ = _notify(tmp_path, [], {"problems": [P1]})
    assert len(sent) == 1 and "снова сходится" in sent[0]


def test_first_run_without_a_live_file(tmp_path):
    assert _notify(tmp_path, [], None)[0] == []


def test_other_site_is_remembered_in_the_deployed_file(tmp_path):
    sent, doc = _notify(tmp_path, [], {"problems": []}, {"problems": [P1]})
    assert len(sent) == 1 and doc["others"] == {"Her": ["trips"]}
    sent, _ = _notify(tmp_path, [], {"problems": [], "others": {"Her": ["trips"]}}, {"problems": [P1]})
    assert sent == []


def test_other_site_unreachable_keeps_what_is_known(tmp_path):
    f = tmp_path / cc.OUT_NAME
    f.write_text('{"checks": 1, "problems": []}', encoding="utf-8")
    prev = {"problems": [], "others": {"Her": ["trips"]}}
    assert cc.notify(f, "live", ["Her=down"], fetch={"live": prev}.get) == []
    assert json.loads(f.read_text(encoding="utf-8"))["others"] == {"Her": ["trips"]}


@pytest.mark.parametrize("a,b,want", [({"x": 1}, {"x": 1}, ""), ({"x": 1}, {"x": 2}, "x: 1 / 2"),
                                      ({"x": 1, "y": 1}, {}, "x: 1 / None (+1 more)")])
def test_first_diff(a, b, want):
    assert cc.first_diff(a, b) == want


def test_every_check_has_a_russian_name():
    assert {n for n, _, _ in cc.CHECKS} | {"gone from swarm"} == set(cc.RU)


def test_gone_check_ins_wait_for_a_person(tmp_path):
    """Counted: still on the site and the venue not marked deleted. Never named: the file is public."""
    assert cc.gone_undecided(tmp_path, []) == ""
    missing = [{"checkin_id": c, "venue_id": v, "venue": "Secret"} for c, v in
               (("open", "v1"), ("marked", "v2"), ("already out", "v3"))]
    (tmp_path / "checkins_anomalies.json").write_text(json.dumps({"missing": missing}), encoding="utf-8")
    (tmp_path / "venue_closed.json").write_text('{"v1": true, "v2": "deleted"}', encoding="utf-8")
    got = cc.gone_undecided(tmp_path, [{"checkin_id": "open"}, {"checkin_id": "marked"}])
    assert got.startswith("1 check-in(s)") and "Secret" not in got
