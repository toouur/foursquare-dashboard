"""Kilometres: country points stand where you entered, accidental check-ins and
impossible jumps are left out, everything else about the check-in is untouched."""
import re
from pathlib import Path

import pytest

pytest.importorskip("yaml")

from metrics.distance import km_rows
from transform import apply_transforms

ROOT = Path(__file__).resolve().parent.parent
T0 = 1_600_000_000


def row(minute, lat, lng, city="Minsk", country="Belarus", cat="Park", cid="", shout="", vid="v"):
    return {"date": str(T0 + minute * 60), "lat": str(lat), "lng": str(lng), "city": city, "country": country,
            "category": cat, "checkin_id": cid or f"c{minute}", "shout": shout, "venue": "V", "venue_id": vid,
            "source_app": ""}


def run(rows, **mappings):
    return apply_transforms(rows, mappings, blank_city_resolver=lambda r: None)


def test_a_country_check_in_moves_to_the_border_post():
    out = run([row(0, 54.55, 25.69, "Medininkai", "Lithuania", "Border Crossing"),
               row(20, 54.54, 25.70, "Muravyovka", cat="Border Crossing"),
               row(30, 53.70, 27.95, "", cat="Country"),
               row(90, 53.90, 27.56)])
    assert (out[2]["city"], out[2]["lat"], out[2]["lng"]) == ("Muravyovka", "54.54", "25.7")


def test_a_country_check_in_before_any_post_takes_the_one_you_left():
    out = run([row(0, 56.05, 28.70, "Dolostsy", "Russia", "Border Crossing"), row(10, 53.7, 27.9, "", cat="Country")],
              border_sides={"Dolostsy|Russia": {"Belarus": "Yukhavichy"}})
    assert (out[1]["city"], out[1]["lat"]) == ("Yukhavichy", "56.05")


def test_a_region_moves_to_where_you_were_and_a_pinned_or_lonely_one_stays():
    out = run([row(0, 38.12, 13.36, "Palermo", "Italy"), row(5, 37.5, 14.08, "Palermo", "Italy", "State"),
               row(6, 37.5, 14.08, "Palermo", "Italy", "State", shout="[geo_pinned] x"),
               row(9000, 37.5, 14.08, "Palermo", "Italy", "State")])
    assert [r["lat"] for r in out] == ["38.12", "38.12", "37.5", "37.5"]
    assert [bool(r.get("no_point")) for r in out] == [False, False, False, True]
    assert len(km_rows(out)) == 3


def test_a_region_takes_the_city_you_were_in_unless_fixed_by_hand():
    rows = [row(0, 45.51, 25.37, "Bran", "Romania"), row(10, 46.0, 25.0, "Poiana Brașov", "Romania", "State"),
            row(40, 45.59, 25.46, "Râșnov", "Romania")]
    assert run([dict(r) for r in rows])[1]["city"] == "Bran"
    assert run(rows, city_fixes={rows[1]["date"]: "Zărnești"})[1]["city"] == "Zărnești"


def test_an_accidental_check_in_keeps_everything_but_the_kilometres():
    rows = run([row(0, 53.9, 27.56), row(1500, 40.75, 29.83, "Derince", "Turkey", cid="oops"), row(3000, 53.9, 27.56)],
               accidental={"oops": "by mistake"})
    assert rows[1]["accidental"] == "1" and rows[1]["city"] == "Derince"
    assert [r["checkin_id"] for r in km_rows(rows)] == ["c0", "c3000"]


def test_impossible_jumps_are_skipped_and_flights_are_not():
    sea = [row(0, 59.93, 30.30), row(5, 59.8, 25.9), row(10, 59.94, 30.31)]
    assert len(km_rows(sea)) == 2
    flight = [row(0, 53.88, 28.03), row(180, 41.27, 28.74), row(600, 53.88, 28.03)]
    assert len(km_rows(flight)) == 3


def test_every_page_reads_the_accidental_mark():
    for f in ("templates/feed.html.tmpl", "templates/trips.html.tmpl", "scripts/gen_venue_page.py"):
        assert "✳ accidental check-in" in (ROOT / f).read_text(encoding="utf-8"), f
    build = (ROOT / "scripts/build.py").read_text(encoding="utf-8")
    assert "{{ACCIDENTAL_JSON}}" in build and re.search(r"_TRIP_CK_FIELDS = \([^)]*'accidental'\)", build)


def test_the_feed_counts_a_day_by_the_same_rule():
    """kmSkip in feed.html mirrors km_rows: same limits, same accidental list."""
    from metrics import distance as d
    src = (ROOT / "templates/feed.html.tmpl").read_text(encoding="utf-8")
    body = src[src.index("function kmSkip("):src.index("function buildDays(")]
    assert "ACCIDENTAL.has(p[10])" in body
    for want in (f"d1<={d.JUMP_KM:g}||d2<={d.JUMP_KM:g}", f"h<{d.JUMP_HOURS:g}", f">{d.DETOUR_KM:g}&&", f">{d.JUMP_KMH:g};"):
        assert want in body, want


def test_one_leg_no_plane_could_do_is_a_jump_but_a_stop_on_the_way_is_not():
    # a shop pinned 129 km away: 85 minutes "there", 3 minutes "back" (2026-08-11)
    shop = [row(0, 53.9205, 27.5361), row(85, 54.4407, 29.3066), row(88, 53.8918, 27.5514)]
    assert len(km_rows(shop)) == 2
    # a border and a petrol station 200 km on, both logged in the same minute
    road = [row(0, 58.45, 29.70), row(0, 56.71, 28.66), row(118, 56.05, 29.90)]
    assert len(km_rows(road)) == 3
