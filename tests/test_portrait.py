# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""metrics/portrait.py — full sets, date map, paths, seasons, taste, reign, round number."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import make_row

from metrics import portrait as pt

UTC = timezone.utc


def ts(*a) -> int:
    return int(datetime(*a, tzinfo=UTC).timestamp())


def row(t, venue="V", vid=None, city="Minsk", country="Belarus", category="Café", **kw):
    return make_row(t, city=city, country=country, venue=venue, venue_id=vid or venue,
                    category=category, lat="53.9", lng="27.56", **kw)


def sets(rows):
    out = pt.full_sets(pt.points(rows))
    return out, {s["kind"]: s for s in out["sets"]}


def test_full_sets_use_local_time_and_name_what_is_missing():
    out, by = sets([row(ts(2024, 5, 1, 21, 30)), row(ts(2024, 5, 2, 21, 30), city="Šiauliai")])
    assert out["mins"][30] == 2                      # 21:30 UTC is 00:30 in Minsk
    assert by["minutes"]["n"] == 1 and by["minutes"]["missing"] == []      # 1,439: too many to list
    assert by["letters"]["n"] == 2 and "S" not in by["letters"]["missing"]  # Š counts as S
    assert len(by["letters"]["missing"]) == 24


def test_full_sets_last_is_the_one_filled_last_not_the_last_checkin():
    day = [row(ts(2024, 1, 1) + 60 * m) for m in range(1440) if m != 15]
    late = [row(ts(2024, 3, 1, 0, 15)), row(ts(2024, 4, 1, 12, 0))]
    out, by = sets(day + late)
    m = by["minutes"]
    assert (m["n"], m["last"], m["last_date"]) == (1440, "03:15", "2024-03-01")
    assert out["last_min"] == 195


def test_reconstructed_rows_have_no_time_of_day():
    rows = [row(ts(2010, 1, 1, 9), checkin_id="rf1"), row(ts(2024, 1, 1, 9))]
    assert len(pt.points(rows)) == 1


def test_date_map_lists_each_country_with_its_years():
    rows = [row(ts(2020, 12, 26, 9)), row(ts(2021, 12, 26, 9)), row(ts(2021, 12, 26, 10)),
            row(ts(2022, 12, 26, 9), country="Italy", city="Rome"), row(ts(2022, 12, 27, 9))]
    d = pt.date_map(pt.points(rows))
    assert d["names"] == ["Belarus", "Italy"]
    assert d["days"][0] == [12, 26, [[0, [2020, 2021]], [1, [2022]]]]
    assert d["avg"] == 1.5


def test_paths_need_real_places_and_three_hours():
    rows, t = [], ts(2024, 1, 1, 9)
    for i in range(4):
        d = t + i * 86400
        rows += [row(d, "A"), row(d + 600, "B"), row(d + 5 * 3600, "C"),
                 row(d + 5 * 3600 + 60, "Street", category="Road")]
    got = pt.paths(pt.points(rows), {"Road"})
    assert [(p["a"][0], p["b"][0], p["n"]) for p in got] == [("A", "B", 4)]


def test_seasons_compare_with_the_average_month_and_skip_rare_kinds():
    rows = []
    for m in range(1, 13):
        rows += [row(ts(2024, m, 1, 8) + 60 * i) for i in range(50)]
        rows += [row(ts(2024, m, 2, 8) + 60 * i, category="Beach") for i in range(60 if m == 8 else 5)]
    rows += [row(ts(2024, 3, 3, 9), category="Mosque")]
    s = pt.seasons(pt.points(rows))
    assert [x["kind"] for x in s] == ["Beach"]
    assert s[0]["peak"] == 8 and s[0]["years"] == 1 and max(s[0]["rel"]) == s[0]["rel"][7] > 2


def test_taste_lists_favourites_the_crowd_rates_low():
    rows = [row(ts(2024, 1, 1) + i, "Fav") for i in range(12)]
    likes = [{"id": f"l{i}", "name": "x"} for i in range(30)] + [{"id": "Fav", "name": "Fav"}, {"id": "none"}]
    oks = [{"id": f"o{i}", "name": "y"} for i in range(30)]
    scores = {**{f"l{i}": 9.4 for i in range(30)}, "Fav": 4.6, **{f"o{i}": 7.0 for i in range(30)}}
    t = pt.taste(rows, {"venueLikes": likes, "venueOkays": oks}, scores)
    assert (t["liked"]["n"], t["liked"]["all"]) == (31, 32)
    assert t["liked"]["bins"][1] == 1 and t["liked"]["bins"][10] == 30
    assert t["liked"]["list"] == [["Fav", "Fav", "Minsk", 4.6, 12]]
    assert pt.taste(rows, {"venueLikes": likes}, scores) == {}       # nothing to compare with


def test_reign_is_monthly_for_a_short_history_and_leaves_home_out():
    rows = [row(ts(2025, 2, d, 9), "Home") for d in range(1, 9)]
    rows += [row(ts(2025, 2, d, 10), "Shop") for d in (1, 2, 3)] + [row(ts(2025, 2, 4, 11), "Bar")]
    rows += [row(ts(2025, 4, 2, 9), "Bar")]
    r = pt.reign(pt.points(rows), {"Home"})
    assert r["unit"] == "month"
    assert r["cells"] == [[2025, 2, "Shop", 3, "Bar", 1], [2025, 3, "", 0, "", 0]]   # April: one visit is no reign yet
    more = pt.reign(pt.points([*rows, *(row(ts(2025, 4, d, 9), "Bar") for d in (3, 4))]), {"Home"})
    assert more["cells"][-1] == [2025, 4, "Bar", 3, "", 0]
    long = pt.reign(pt.points([row(ts(2015, 5, 1, 9), "X"), *rows]), {"Home"})
    assert long["unit"] == "quarter" and long["cells"][0][:3] == [2015, 2, "X"] and len(long["cells"]) == 40


def test_round_number_goes_at_the_pace_of_the_last_year():
    last = datetime(2026, 12, 29, 12, tzinfo=UTC)
    rows = [row(int((last - timedelta(days=i % 365)).timestamp())) for i in range(730)]
    r = pt.round_number(rows)
    assert (r["total"], r["pace"]) == (730, 730)
    assert r["due"][0] == [750, "2027-01-08"]
    assert [n for n, _ in r["due"]] == [750, 800, 1000]
    assert pt.round_number(rows[:40]) == {}


def test_round_number_ladder():
    assert pt._ladder(73175)[:2] == [75000, 80000]
    assert pt._ladder(9158)[:3] == [10000, 15000, 20000]


def test_hidden_cards_are_left_out():
    cfg = Path(__file__).resolve().parent.parent / "config"
    out = pt.compute_portrait([row(ts(2024, 1, 1, 9))], cfg, hidden=["date_map"])
    assert "full_sets" in out and "reign" in out and "date_map" not in out and "taste" not in out
