# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""metrics/flown.py — the diary's flights, no more and no fewer, on the check-ins."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from conftest import make_row

from metrics.flown import arrivals, flew, mark_flown
from metrics.stats import process

H = 3600
T0 = int(datetime(2024, 5, 1, 9, tzinfo=timezone.utc).timestamp())
MSQ = ("Minsk International Airport (MSQ)", "53.88", "28.03", "Minsk", "Belarus")
RIX = ("Riga International Airport (RIX)", "56.92", "23.97", "Riga", "Latvia")
SPB = ("Moskovsky Station", "59.93", "30.36", "Saint Petersburg", "Russia")


def at(t, place, category="International Airport"):
    venue, lat, lng, city, country = place
    return make_row(t, venue=venue, venue_id=venue, category=category, lat=lat, lng=lng, city=city, country=country)


def flight(date="2024-05-01", a="MSQ", b="RIX"):
    return {"date": date, "dep_time": "10:00:00", "arr_time": "11:00:00", "from_iata": a, "to_iata": b,
            "dur_min": 65, "airline": "airBaltic", "aircraft_code": "BCS3"}


@pytest.fixture
def rows():
    return [at(T0, MSQ),
            at(T0 + 3 * H, RIX),                                  # the diary's flight
            at(T0 + 5 * H, SPB, "Train Station"),                 # 480 km in 2 h, not in the diary
            at(T0 + 40 * H, SPB, "Café"),
            at(T0 + 42 * H, MSQ, "Plane")]


def test_only_the_diary_makes_a_flight(rows):
    assert mark_flown(rows, [flight()]) == 1
    assert arrivals(rows) == [T0 + 3 * H]
    assert flew(arrivals(rows), T0, T0 + 3 * H) and not flew(arrivals(rows), T0 + 3 * H, T0 + 50 * H)


def test_a_flight_elsewhere_is_not_pinned_to_the_wrong_stretch(rows):
    assert mark_flown(rows, [flight(a="RIX", b="MSQ")]) == 0      # the other way round
    assert mark_flown(rows, [flight("2024-06-20")]) == 0          # another month


def test_plane_check_in_counts_where_the_diary_ends(rows):
    rows.append(at(T0 + 44 * H, RIX))
    assert mark_flown([dict(r) for r in rows], []) == 1           # no diary at all
    assert mark_flown([dict(r) for r in rows], [flight()]) == 2   # the diary is a day behind
    assert mark_flown(rows, [flight(), flight("2024-06-20")]) == 1


def test_stats_show_the_diary_count_and_km(rows):
    fl = [flight()]
    mark_flown(rows, fl)
    data, _ = process(rows, {}, home_city="Minsk", flights=fl)
    modes = dict(data["transport_modes"])["2024"]
    assert data["transport_kpis"]["flights"] == 1 and 390 < modes["flight"] < 450
    assert modes["rail_likely"] > 400                             # fast, but no flight
