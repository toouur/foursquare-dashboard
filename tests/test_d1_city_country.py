# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""sync_to_d1.city_country_updates — D1 city/country drift is judged against D1 itself."""
from __future__ import annotations

import sqlite3

from sync_to_d1 import area_point_updates, city_country_updates, pinned_point_updates


def row(cid, city, country, inferred=0):
    r = [""] * 23
    r[0], r[5], r[7], r[22] = cid, city, country, inferred
    return r


def lit(v):
    return "NULL" if v is None or v == "" else "'" + str(v).replace("'", "''") + "'"


def test_only_rows_that_differ_from_d1_are_updated():
    rows = [row("a", "Brest", "Belarus"), row("b", "Ungheni", "Romania"), row("c", "Minsk", "Belarus"),
            row("new", "Vilnius", "Lithuania")]
    d1 = {"a": ("Terespol", "Poland", 0),      # left over from a reverted rule: back to the raw value
          "b": ("Ungheni", "Romania", 0),       # in sync
          "c": ("Minsk", "Belarus", 1)}         # city_inferred drifted
    out = city_country_updates(rows, d1, lit)
    assert out == ["UPDATE checkins SET city='Brest',country='Belarus',city_inferred=0 WHERE id='a'",
                   "UPDATE checkins SET city='Minsk',country='Belarus',city_inferred=0 WHERE id='c'"]


def test_empty_and_null_are_equal():
    assert city_country_updates([row("a", "", "Belarus")], {"a": (None, "Belarus", "0")}, lit) == []


def test_a_pinned_point_updates_checkins_and_venues_and_skips_rows_already_there():
    fixes = {"_comment": "text", "v1": {"city": "Minsk"}, "v2": {"lat": 53.5, "lng": 27.25}}
    out = pinned_point_updates(fixes, lit)
    assert len(out) == 2
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE checkins (id TEXT, venue_id TEXT, lat REAL, lng REAL)")
    db.execute("CREATE TABLE venues (id TEXT, lat REAL, lng REAL)")
    db.executemany("INSERT INTO checkins VALUES (?,?,?,?)",
                   [("a", "v2", 53.4, 27.2), ("b", "v2", None, None), ("c", "v1", 1.0, 2.0)])
    db.execute("INSERT INTO venues VALUES ('v2', 53.4, 27.2)")
    assert sum(db.execute(q).rowcount for q in out) == 3
    assert sum(db.execute(q).rowcount for q in out) == 0      # the second run writes nothing
    assert db.execute("SELECT id, lat, lng FROM checkins ORDER BY id").fetchall() == [
        ("a", 53.5, 27.25), ("b", 53.5, 27.25), ("c", 1.0, 2.0)]


def test_country_points_move_in_d1_and_other_rows_are_left_alone():
    def r(cid, lat, lng, cat):
        return [cid, 1, "v", "n", "", "", "", "", "", lat, lng, "", cat]
    rows = [r("a", 54.5, 25.7, "Country"), r("b", 54.5, 25.7, "Country"), r("c", 1.0, 1.0, "Park"), r("new", 1, 1, "State")]
    d1 = {"a": (53.7, 27.9), "b": (54.5, 25.7), "c": (2.0, 2.0)}
    assert area_point_updates(rows, d1, lit) == ["UPDATE checkins SET lat=54.5,lng=25.7 WHERE id='a'"]
