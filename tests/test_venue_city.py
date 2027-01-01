"""A whole country is one place in every list of places: one row, no city, however
you entered it. The check-ins keep their point of entry (transform.venue_city)."""
from __future__ import annotations

import json
from pathlib import Path

from conftest import make_row
from d1_normalize import normalize_place
from gen_tips import place_from_checkins
from metrics.pages import venues_now
from metrics.venues import compute_venues
from near_city import near_cities
import closed_marks
import transform
from transform import venue_city

BY = "53110ea0e4b03443dd8489d7"


def _rows():
    return [make_row(1_700_000_000 + i * 86400, venue="Belarus (Беларусь)", venue_id=BY, city=c,
                     country="Belarus", category="Country", checkin_id=f"c{i}")
            for i, c in enumerate(["Minsk", "Brest", "Yezyaryshcha"])]


def test_only_a_country_has_no_city():
    assert venue_city({"category": "Country", "city": "Brest"}) == ""
    assert venue_city({"category": "Border Crossing", "city": " Brest "}) == "Brest"
    assert venue_city({"category": "City", "city": None}) == ""


def test_a_country_is_one_place_without_a_city():
    rows = _rows()
    rec = compute_venues(rows)
    assert list(rec) == [BY]
    assert (rec[BY]["n"], rec[BY]["city"], rec[BY]["country"]) == (3, "", "Belarus")
    assert [r[:5] for r in venues_now(rows)["rows"]] == [["Belarus (Беларусь)", "", "Belarus", "Country", 3]]
    assert [r["city"] for r in rows] == ["Minsk", "Brest", "Yezyaryshcha"]      # the check-ins keep theirs


def test_tips_and_search_follow():
    tips = [{"venue_id": BY, "category": "Country", "city": "Minsk", "country": "Беларусь"}]
    place_from_checkins(tips, _rows())
    assert (tips[0]["city"], tips[0]["country"]) == ("", "Belarus")
    seen = {BY: {"city": "", "country": "Belarus", "category": "Country"}}
    assert normalize_place(BY, "Минск", "Беларусь", seen) == ("", "Belarus")


def test_new_spellings_from_foursquare_do_not_split_a_country_or_a_city():
    """The 2027-01-01 re-fetch brought "Czechia" and two Cyrillic city names beside the old ones."""
    m = transform.load_mappings("config")
    rows = [make_row(ts=1, country="Czechia", city="Brno"), make_row(ts=2, country="Latvia", city="Рига"),
            make_row(ts=3, country="Russia", city="город Санкт-Петербург")]
    transform.apply_transforms(rows, m)
    assert [(r["country"], r["city"]) for r in rows] == [
        ("Czech Republic", "Brno"), ("Latvia", "Riga"), ("Russia", "Saint Petersburg")]


def test_a_road_used_from_several_towns_has_no_city_and_its_check_ins_keep_theirs():
    m = transform.load_mappings("config")
    rows = [make_row(ts=1, venue_id="road", venue="M6", category="Road", country="Belarus", city="Lida"),
            make_row(ts=2, venue_id="road", venue="M6", category="Road", country="Belarus", city="Pershai"),
            make_row(ts=3, venue_id="street", venue="Main street", category="Road", country="Belarus", city="Lida"),
            make_row(ts=4, venue_id="post", venue="Post", category="Border Crossing", country="Belarus", city="Muravyovka"),
            make_row(ts=5, venue_id="post", venue="Post", category="Border Crossing", country="Lithuania", city="Medininkai")]
    transform.apply_transforms(rows, m)
    assert [venue_city(r) for r in rows] == ["", "", "Lida", "Muravyovka", "Medininkai"]
    assert [r["city"] for r in rows[:2]] == ["Lida", "Pershai"]
    tips = [{"venue_id": "road", "category": "Road", "city": "Lida", "country": "Belarus"}]
    place_from_checkins(tips, rows)
    assert tips[0]["city"] == ""
    seen = {"road": {"city": "", "country": "Belarus", "category": "Road", "many_cities": "1"}}
    assert normalize_place("road", "Лида", "Беларусь", seen) == ("", "Belarus")


def test_reference_city_is_a_label_of_cityless_places_only(tmp_path):
    (tmp_path / "capitals.json").write_text('{"Belarus": "Minsk"}', encoding="utf-8")
    (tmp_path / "near_city.json").write_text('{"_comment": "x", "lake": "Irkutsk", "cafe": "Nowhere"}', encoding="utf-8")
    rows = [make_row(ts=1, venue_id=BY, category="Country", country="Belarus", city="Yezyaryshcha"),
            make_row(ts=2, venue_id="lake", category="Lake", country="Russia", city="Khuzhir", many_cities="1"),
            make_row(ts=3, venue_id="bus", category="Bus Line", country="Greece", city="Piraeus", many_cities="1"),
            make_row(ts=4, venue_id="bus", category="Bus Line", country="Greece", city="Athens", many_cities="1"),
            make_row(ts=5, venue_id="cafe", category="Café", country="Greece", city="Athens"),
            make_row(ts=6, venue_id="land", category="Country", country="Nowhere", city="X")]
    assert near_cities(rows, tmp_path) == {BY: "Minsk", "lake": "Irkutsk", "bus": "Athens"}
    assert near_cities(rows, tmp_path / "none") == {"bus": "Athens", "lake": "Khuzhir"}
    (tmp_path / "p.html").write_text("<head></head><script>placeCity(id,c)</script>", encoding="utf-8")
    closed_marks.apply(tmp_path, set(), near={BY: "Minsk"})
    page = (tmp_path / "p.html").read_text(encoding="utf-8")
    assert "window.placeCity=function" in page and ".near-city{" in page
    assert f'window.NEAR={{"{BY}":"Minsk"}}' in next(tmp_path.glob("closed-*.js")).read_text(encoding="utf-8")


def test_reference_cities_are_known_places():
    cfg = Path(__file__).resolve().parent.parent / "config"
    near = json.loads((cfg / "near_city.json").read_text(encoding="utf-8"))
    counts = json.loads((cfg / "city_count_baseline.json").read_text(encoding="utf-8"))["counts"]
    unknown = {v for k, v in near.items() if not k.startswith("_")} - set(counts) - {"Palembang"}
    assert unknown == set()          # spelled as the site spells them
