# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""A venue name shown on a page opens that venue's own page."""
from __future__ import annotations

import re
from pathlib import Path

import gen_photos
from conftest import make_row
from gen_year_pages import _link_venues
from metrics.year_facts import compute_year_facts

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def test_month_story_links_places_but_not_cities_or_trips():
    rows = [
        {"venue": "Bar «A & B»", "venue_id": "v1", "city": "Minsk", "country": "Belarus"},
        {"venue": "Minsk", "venue_id": "v2", "city": "Minsk", "country": "Belarus"},
        {"venue": "Weekend", "venue_id": "v3", "city": "Minsk", "country": "Belarus"},
    ]
    story = ("<strong>Minsk</strong> … <strong>Bar «A &amp; B»</strong> … <strong>Weekend</strong> … "
             "<strong>Unknown</strong>")
    out = _link_venues(story, rows, {"Weekend"})
    assert re.findall(r'href="([^"]+)"', out) == ["/venue.html#v1"]
    assert ">Bar «A &amp; B»</a>" in out


def test_compare_links_the_most_visited_place_of_a_name():
    rows = [make_row(1600000000 + i * 3600, venue="Cafe", venue_id=v)
            for i, v in enumerate(["a", "b", "b"])]
    assert compute_year_facts(rows, "Minsk")["years"]["2020"]["venue_ids"] == {"Cafe": "b"}


def test_photo_pack_keeps_the_venue_id():
    p = {"src": "https://x/1.jpg", "venue": "Cafe", "venue_id": "v1", "city": "", "country": "", "ts": 1}
    pack = gen_photos.pack_photos([p], "https://x")
    assert pack["I"][pack["r"][0][5]] == "v1"


def test_main_page_cards_link_the_name():
    src = (TEMPLATES / "index.html.tmpl").read_text(encoding="utf-8")
    assert "_venueLink(t.venue_id,t.venue)" in src          # tips
    assert "_venueLink(v.last_ts?v.id:'',v.name)" in src    # liked places
