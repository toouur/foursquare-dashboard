# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""metrics/patterns.py — race of the years, week by the hour, cities by year — and the
sections of stats.html: every card of a tab has its place."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from conftest import make_row

from metrics import patterns as pn

UTC = timezone.utc
TMPL = Path(__file__).resolve().parents[1] / "templates" / "stats.html.tmpl"


def days(year, n, per=1, start=(1, 1)):
    d = date(year, *start)
    return {(d + timedelta(days=i)).isoformat(): per for i in range(n)}


def row(t, city="Minsk", lat="53.9", lng="27.56", country="Belarus", **kw):
    return make_row(int(datetime(*t, tzinfo=UTC).timestamp()), city=city, country=country, lat=lat, lng=lng, **kw)


def test_the_same_date_is_the_same_slot_in_every_year():
    assert pn.slot(date(2023, 3, 1)) == pn.slot(date(2024, 3, 1)) == 60
    assert pn.slot(date(2023, 12, 31)) == 365


def test_race_names_the_last_day_of_the_lead():
    hm = {"2023": days(2023, 100), "2024": days(2024, 366, 2), "2025": {**days(2025, 40, 3), **days(2025, 200, 1, (2, 10))}}
    r = pn.race(hm)                               # 120 by 9 Feb, then one a day against two, 29 Feb counts for 2024
    assert (r["cur"], r["rec"]) == (2025, 2024)
    assert r["lead"].startswith("2025 was ahead of the record year 2024 until 18 March, now it is ")
    assert "biggest lead was 40 on 9 February" in r["sub"]


def test_race_ahead_behind_and_a_new_record():
    old = {"2023": days(2023, 100), "2024": days(2024, 366, 2)}
    assert pn.race({**old, "2025": days(2025, 100, 3)})["lead"] == "2025 is 98 ahead of the record year 2024 and has led all along"
    assert pn.race({**old, "2025": days(2025, 100)})["lead"] == "2025 is 102 behind the record year 2024"
    assert pn.race({**old, "2025": days(2025, 300, 3)})["lead"].startswith("2025 is the new record year: 900 check-ins, 2024 ended with 732")


def test_race_on_new_years_day_talks_about_the_year_that_ended():
    hm = {"2024": days(2024, 366, 2), "2025": days(2025, 365), "2026": days(2026, 1, 9)}
    assert pn.race(hm)["lead"] == "2026 has just begun. 2025 finished 367 behind the record year 2024."
    hm["2025"] = days(2025, 365, 3)
    assert pn.race(hm)["lead"] == "2026 has just begun. 2025 set the record: 1,095 check-ins."
    assert pn.race({"2025": days(2025, 9), "2026": days(2026, 9)}) == {}


def test_week_hours_split_by_the_home_of_that_day_and_skip_reconstructed():
    homes = {"Minsk": (53.9, 27.56), "Chișinău": (47.02, 28.83)}
    rows = [row((2024, 5, 4, 11)), row((2024, 5, 4, 11, 5)),                              # Saturday 14:00 in Minsk
            row((2010, 5, 5, 9)), row((2024, 5, 5, 9), lat="0", lng="0"),
            row((2024, 5, 4, 11), checkin_id="rf1")]
    w = pn.week_hours(rows, lambda ts: homes["Chișinău" if ts < 1346457600 else "Minsk"])
    assert w["home"][5][14] == 2 and sum(map(sum, w["home"])) == 2
    assert sum(map(sum, w["away"])) == 1                                                  # Minsk, while home was Chișinău
    assert w["lead"].startswith("Away the busiest hour is Wednesday ") and w["lead"].endswith("at home it is Saturday 14:00")


def test_city_years_shares_and_headline():
    def year(y, **n):
        return [row((y, 6, 1 + i % 28, 9), city=c) for c, k in n.items() for i in range(k)]
    rows = year(2020, Brest=120, Minsk=30) + year(2021, Minsk=150) + year(2022, Minsk=150) + year(2023, Minsk=90, Brest=110)
    c = pn.city_years(rows)
    assert c["top"] == ["Minsk", "Brest"] and c["years"][-1] == [2023, 200, 90, 110]
    assert c["lead"] == "Brest is the top city of 2023, for the first time since 2020"
    # a year that has just begun does not get a top city
    assert pn.city_years(rows + year(2024, Gomel=3))["lead"].startswith("Brest is the top city of 2023")
    assert pn.city_years(rows + year(2024, Brest=100))["lead"].endswith("for the 2nd year in a row")
    assert pn.city_years(year(2023, Minsk=200) + year(2024, Brest=200)) == {}


def test_hidden_cards_are_left_out():
    rows = [row((2024, 5, 4, 11)), row((2024, 5, 5, 11), lat="50.4", lng="30.5", city="Kyiv", country="Ukraine")]
    assert set(pn.compute_patterns(rows, {}, "Minsk")) == {"week_hours"}
    assert pn.compute_patterns(rows, {}, "Minsk", hidden=["week_hours"]) == {}


def test_every_card_has_a_section_in_each_of_its_tabs():
    t = TMPL.read_text(encoding="utf-8")
    cards = {i: set(tabs.split()) for tabs, i in re.findall(r'<div data-tab="([^"]+)" class="card[^"]*" id="(\w+)"', t)}
    assert len(cards) == t.count('<div data-tab="') and len(cards) > 60
    block = t[t.index("const SEC={"):]
    block = block[:block.index("]]};")]
    for tab, body in re.findall(r"(?m)^    (\w+):(\[.*?)(?=^    \w+:|\Z)", block, re.S):
        listed = [i for ids in re.findall(r"'([^']*Card[^']*)'", body) for i in ids.split()]
        assert len(listed) == len(set(listed)), tab
        assert set(listed) == {i for i, tabs in cards.items() if tab in tabs}, tab
