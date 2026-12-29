# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""flights.match_to_checkins — which flight an airport check-in shows."""
from __future__ import annotations

from datetime import datetime, timezone

from conftest import make_row

from flights import match_to_checkins

IATA = {"HAN": (21.22, 105.81, "Hanoi"), "XMN": (24.54, 118.13, "Xiamen"), "PKX": (39.51, 116.41, "Beijing")}
PLACE = {"XMN": ("24.54", "118.13", "China"), "PKX": ("39.51", "116.41", "China"), "bus": ("39.90", "116.40", "China")}


def flight(date, a, b, dep, arr):
    return {"date": date, "flight": a + b, "dep_time": dep, "arr_time": arr, "from_iata": a, "to_iata": b,
            "from_name": a, "to_name": b, "airline": "", "airline_iata": "", "aircraft": "", "aircraft_code": "",
            "reg": "", "seat": "", "dur_min": 160}


FLIGHTS = [flight("2023-12-22", "HAN", "XMN", "12:00:00", "15:00:00"),
           flight("2023-12-22", "XMN", "PKX", "21:00:00", "00:05:00")]


def shown(day, hour, minute, where, category="Airport Terminal"):
    """The flight on a check-in at this local (UTC+8) time."""
    lat, lng, country = PLACE[where]
    ts = int(datetime(2023, 12, day, hour, minute, tzinfo=timezone.utc).timestamp()) - 8 * 3600
    row = make_row(ts, checkin_id="c", category=category, lat=lat, lng=lng, country=country)
    return match_to_checkins(FLIGHTS, [row], IATA).get("c", {}).get("flight")


def test_transfer_shows_the_flight_that_landed_then_the_one_that_boards():
    assert shown(22, 15, 20, "XMN") == "HANXMN"
    assert shown(22, 20, 30, "XMN", "Airport Gate") == "XMNPKX"


def test_landing_after_midnight_shows_the_flight_that_landed():
    assert shown(23, 0, 27, "PKX") == "XMNPKX"


def test_no_flight_at_another_place_or_another_day():
    assert shown(22, 21, 0, "bus", "Travel Lounge") is None
    assert shown(24, 12, 0, "PKX") is None
