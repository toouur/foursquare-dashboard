"""A whole country is one place in every list of places: one row, no city, however
you entered it. The check-ins keep their point of entry (transform.venue_city)."""
from __future__ import annotations

from conftest import make_row
from d1_normalize import normalize_place
from gen_tips import place_from_checkins
from metrics.pages import venues_now
from metrics.venues import compute_venues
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
