# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""metrics.pages: what single pages say about themselves."""
from datetime import date, datetime, timezone

import gen_flights
from metrics import pages
from metrics.pulse import pulse


def _ts(y, m=1, d=1, h=12):
    return int(datetime(y, m, d, h, tzinfo=timezone.utc).timestamp())


def _r(y, m=1, d=1, h=12, vid="v1", **kw):
    return {"date": str(_ts(y, m, d, h)), "venue_id": vid, "venue": kw.pop("venue", vid.upper()),
            "city": kw.pop("city", "Riga"), "country": kw.pop("country", "Latvia"),
            "lat": kw.pop("lat", "56.95"), "lng": kw.pop("lng", "24.1"), "checkin_id": kw.pop("cid", f"{vid}{y}{m}{d}{h}"),
            "category": kw.pop("category", "Café"), **kw}


# ── liked in ─────────────────────────────────────────────────────────────────

def test_like_year_comes_from_the_order_not_from_the_first_visit():
    # newest like first; the place first seen in 2013 was liked between 2020 and 2024
    firsts = [(_ts(2024), 2024), (_ts(2013), 2013), (_ts(2020), 2020), (_ts(2014), 2014), (0, 0)]
    assert pages.like_years(firsts) == [2024, 2020, 2020, 2014, 2014]


def test_like_years_only_go_down_the_list():
    firsts = [(_ts(y), y) for y in (2026, 2012, 2025, 2019, 2023, 2018, 2015, 2017, 2014)]
    years = pages.like_years(firsts)
    assert years == sorted(years, reverse=True)
    assert pages.like_years([]) == [] and pages.like_years([(0, 0)]) == [0]


# ── opening story ────────────────────────────────────────────────────────────

def test_home_that_was_left_is_not_since():
    rows = [_r(2012 + k, 3, 1 + k) for k in range(15)]
    lines = pages.opening(rows, today=date(2026, 12, 30), n_days=15, home_spans=[(2012, 2026)])
    assert lines[0] == "Home from 2012 to 2026: 15 check-ins on 15 days."
    assert lines[-1] == "The last visit was on 15 March 2026."


def test_home_again_and_record_year():
    rows = [_r(2010, 5, d) for d in range(1, 4)] + [_r(2026, 8, d) for d in range(1, 10)]
    lines = pages.opening(rows, today=date(2026, 12, 30), n_days=12, home_spans=[(0, 2012), (2026, 2026)],
                          home_now=True, regions=(24, 37))
    assert lines[0] == "Home until 2012, and home again since 2026."
    assert lines[1] == "This year alone holds 9 of all 12 check-ins, three times the previous record."
    assert "The longest silence ran from May 2010 to August 2026." in lines
    assert "13 of the 37 regions are still waiting." in lines


def test_one_stay_and_long_ago():
    rows = [_r(2019, 12, d, vid=f"v{d}") for d in range(2, 5)]
    assert pages.opening(rows, today=date(2026, 12, 30), n_days=3) == [
        "One stay, 2–4 December 2019.", "3 check-ins at 3 places.", "Not seen for seven years now."]


def test_single_first_check_in_then_silence():
    rows = [_r(2015, 6)] + [_r(2020, 12, 1 + d // 24, d % 24, vid=f"v{d}") for d in range(30)]
    lines = pages.opening(rows, today=date(2021, 1, 5), n_days=3)
    assert lines[0] == "First seen in 2015, for a single check-in, then nothing for six years."
    assert lines[1] == "More than half came in 2020: 30 of 31 check-ins."


def test_transit_only_place():
    assert pages.opening([_r(2022, 5, 3)], today=date(2022, 6, 1), n_days=0)[0] == "Only passed through."


# ── venues now ───────────────────────────────────────────────────────────────

def test_venues_now_compares_two_years():
    rows = ([_r(2023, 1, 1)] + [_r(2025, 3, d, vid="old", city="Minsk") for d in range(1, 9)]
            + [_r(2026, 3, d, vid="new") for d in range(1, 6)] + [_r(2026, 6, 1, vid="old", city="Minsk")])
    now = pages.venues_now(rows, homes=[(_ts(2012), "Riga"), (_ts(2026, 1), "Minsk"), (0, "Riga")])
    assert now["days"] == 365 and now["move"] == ["Riga", "Minsk"]
    assert [(r[6], r[4], r[5], r[7]) for r in now["rows"]] == [("new", 5, 0, 1), ("old", 1, 8, 0)]


def test_venues_now_short_history_uses_90_days():
    assert pages.venues_now([_r(2026, 1, 1), _r(2026, 12, 1)])["days"] == 90
    assert pages.venues_now([]) == {}
    # a trip is not a move, and neither is a move long ago
    assert pages.venues_now([_r(2020), _r(2026)], homes=[(_ts(2012), "Riga"), (0, "Minsk")])["move"] == []


# ── photo sheet ──────────────────────────────────────────────────────────────

def test_month_sheet_prefers_sights_and_never_homes():
    rows = [_r(2026, 1, 5, cid="home", category="Home (private)"), _r(2026, 1, 6, cid="cafe"),
            _r(2026, 1, 7, cid="park", category="Park"), _r(2026, 2, 1, cid="flat", category="Apartment or Condo"),
            _r(2026, 3, 1, cid="mine", vid="home1", category="Park"), _r(2026, 4, 1, cid="lot", category="Parking")]
    photos = {"home": ["h1", "h2", "h3"], "cafe": ["c1", "c2"], "park": ["p1"], "flat": ["f1"], "mine": ["m1"],
              "lot": ["l1"]}
    s = pages.month_sheet(rows, photos, private_ids={"home1"})
    assert s["cells"]["2026-01"] == ["p1", "V1", "Riga", 6]
    assert s["cells"]["2026-02"][0] == "" and s["cells"]["2026-03"][0] == ""
    assert s["cells"]["2026-04"][0] == "l1"
    assert pages.month_sheet(rows, photos, {"2026-01": "c2"})["cells"]["2026-01"][0] == "c2"
    assert pages.month_sheet(rows, photos, {"2026-01": "gone"})["cells"]["2026-01"][0] == "p1"


def test_month_sheet_starts_with_the_first_steady_year():
    rows = ([_r(2016, 1, 1, cid="lone")] + [_r(2024, m, 1, cid=f"a{m}") for m in range(1, 8)]
            + [_r(2025, 1, 2, cid="b1")])
    photos = {r["checkin_id"]: ["f" + r["checkin_id"]] for r in rows}
    assert pages.month_sheet(rows, photos)["years"] == [2025, 2024]


# ── tips, lists, cities ──────────────────────────────────────────────────────

def test_tip_returns_counts_from_the_next_day():
    rows = [_r(2024, 1, 1), _r(2024, 1, 1, 20), _r(2024, 5, 1), _r(2025, 5, 1)]
    tips = [{"ts": _ts(2024), "venue_id": "v1", "text": "good"}, {"ts": _ts(2025, 6), "venue_id": "v1", "text": "ok"},
            {"ts": _ts(2024), "venue_id": "v9", "text": "x", "closed": True}]
    assert pages.tip_returns(tips, rows) == {"back": 1, "closed": 1, "top": [0]}
    assert [t["since"] for t in tips] == [2, 0, 0]


def test_lists_left_skips_closed_places():
    def lst(been, closed, open_):
        return {"name": "L", "venues": [{"n": "b", "visited": True}] * been + [{"n": "c", "cl": True}] * closed
                + [{"n": "o"}] * open_}
    got = pages.lists_left([lst(8, 2, 0), lst(8, 1, 1), lst(3, 0, 7), lst(2, 0, 1)])
    assert [(x["i"], x["left"], x["names"]) for x in got] == [(1, 1, ["o"])]


def test_saved_nearby_is_about_the_last_city():
    v = {"id": "s1", "n": "Bar", "nci": "Riga", "lat": "56.951", "lng": "24.1"}
    got = pages.saved_nearby([{"venues": [v, {**v, "id": "s2", "visited": True}, {**v, "id": "s3", "cl": True},
                                          {**v, "id": "s4", "nci": "Minsk", "lat": "53.9", "lng": "27.5"}]}], [_r(2026)])
    assert got["city"] == "Riga" and got["n"] == 1 and got["top"][0][0] == "Bar"


def test_near_misses():
    rows = [_r(2024, city="Kolkata", lat="22.57", lng="88.35"), _r(2025, lat="10", lng="10", accidental="1")]
    cities = [["Haora", 22.59, 88.33, 1.1, "AS"], ["Far", 23.5, 88.3, 1, "AS"], ["Merged", 22.58, 88.34, 1, "AS"],
              ["Slip", 10.0, 10.0, 1, "AF"]]
    assert pages.near_misses(cities, rows, {"Merged"}) == [["Haora", 3, "Kolkata", 2024]]


# ── pulse in the first week, flights ─────────────────────────────────────────

def _utc(r):
    return datetime.fromtimestamp(int(r["date"]), tz=timezone.utc)


def test_pulse_shows_the_whole_month_before_in_the_first_days():
    rows = [_r(2025, 12, d) for d in (1, 30)] + [_r(2026, 12, d) for d in (3, 20, 31)] + [_r(2027, 1, 1)]
    m = pulse(rows, _utc)["month"]
    assert (m["label"], m["whole"], m["this"]["year"], m["this"]["checkins"], m["prev"]["checkins"]) == (
        "December", True, 2026, 3, 2)
    m = pulse(rows + [_r(2027, 1, 7)], _utc)["month"]
    assert (m["label"], m["whole"], m["this"]["checkins"]) == ("January 1–7", False, 2)


def test_airports_by_year_and_seats():
    def fl(d, a, b, seat="", kind=""):
        return {"date": d, "from_iata": a, "to_iata": b, "from_city": a.title(), "to_city": b.title(),
                "seat": seat, "seat_type": kind}
    fs = [fl("2020-01-01", "MSQ", "WAW", "12A", "1"), fl("2020-02-01", "LED", "MSQ", "3F", "1"),
          fl("2022-03-01", "RIX", "WAW", "4C", "3"), fl("2022-04-01", "WAW", "RIX"), fl("2022-05-01", "RIX", "LED")]
    h = gen_flights.airport_years(fs)
    assert h["years"] == list(range(2015, 2023)) and h["rows"][0][:2] == ["RIX", "Rix"]
    assert h["text"] == "Busiest airport: Msq until 2020, Rix since 2022. The last flight from or to Msq was on 1 February 2020."
    s = gen_flights.seat_stats(fs)
    assert s["letters"] == {"A": 1, "F": 1, "C": 1} and s["kinds"] == {"window": 2, "aisle": 1, "not noted": 2}
    assert "Where you sit" in gen_flights._seat_html(s) and "’22" in gen_flights._hub_html(h)
