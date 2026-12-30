"""The same figure must read the same on every page (audit of 2026-12-24)."""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gen_country_pages as gcp  # noqa: E402
import gen_photos  # noqa: E402
import gen_ratings  # noqa: E402
import gen_shouts  # noqa: E402
import gen_tips  # noqa: E402
import gen_venues  # noqa: E402
from metrics.localtime import row_local, wall_ts  # noqa: E402
from metrics.shouts import shout_records  # noqa: E402
from metrics.year_facts import compute_year_facts  # noqa: E402

TMPL = ROOT / "templates"


def _ts(*a: int) -> int:
    return int(datetime(*a, tzinfo=timezone.utc).timestamp())  # type: ignore[misc]


def _row(ts: int, **kw) -> dict:
    return {"date": str(ts), "venue": "Bar", "venue_id": "v1", "city": "Minsk", "country": "Belarus",
            "category": "Bar", "lat": "53.9", "lng": "27.56", "checkin_id": f"c{ts}", "shout": "", **kw}


NYE = _ts(2025, 12, 31, 22, 30)      # 01:30 on 1 January in Minsk


def test_new_year_night_belongs_to_the_local_year(tmp_path):
    r = _row(NYE)
    assert row_local(r).year == 2026
    assert datetime.fromtimestamp(wall_ts(r), tz=timezone.utc).strftime("%Y-%m-%d %H:%M") == "2026-01-01 01:30"
    rows = [_row(_ts(2025, 6, 1, 12)), r]
    assert {y: f["checkins"] for y, f in compute_year_facts(rows, "Minsk")["years"].items()} == {"2025": 1, "2026": 1}
    (tmp_path / "country_flags.json").write_text(json.dumps({"Belarus": "BY"}), encoding="utf-8")
    gcp.build_page(config_dir=str(tmp_path), out_path=str(tmp_path), rows=rows, home_city="Minsk",
                   stats_data={"countries_by_days": [["Belarus", 7]]})
    html = (tmp_path / "country-by.html").read_text(encoding="utf-8")
    assert re.findall(r'yr-n">(\d+)</span>.*?yr-lbl" title="(\d+)"', html) == [("1", "2025"), ("1", "2026")]
    # the days tile is the index's own "by days" figure
    assert '<div class="kpi-num">7</div><div class="kpi-lbl">days</div>' in html


def test_auto_with_text_is_not_a_shout():
    rows = [_row(1, shout="with Vika", with_name="Vika K"), _row(2, shout="Vika", with_name="Vika K"),
            _row(3, shout="best soup in town — with Vika", with_name="Vika K"), _row(4, shout="[geo_pinned]"),
            _row(5, shout="!!!")]
    assert [s["text"] for s in shout_records(rows)] == ["best soup in town"]
    assert compute_year_facts(rows, "Minsk")["years"]["1970"]["shouts"] == 1


def test_year_a_country_was_new_follows_the_override():
    rows = [_row(_ts(2015, 9, 13), country="Turkey", city="Istanbul"), _row(_ts(2020, 8, 1), country="Turkey", city="Istanbul")]
    plain = compute_year_facts(rows, "Minsk")["years"]
    assert (plain["2015"]["new_countries"], plain["2020"]["new_countries"]) == (["Turkey"], [])
    pinned = compute_year_facts(rows, "Minsk", new_country_by_year=[["2020", ["Turkey"]]])["years"]
    assert (pinned["2015"]["new_countries"], pinned["2020"]["new_countries"]) == ([], ["Turkey"])


def test_tip_takes_the_place_of_its_check_ins(tmp_path):
    tips = [{"id": "1", "ts": 5, "text": "a", "venue": "Da Pasqualino", "venue_id": "n", "city": "Napoli", "country": "Italia"},
            {"id": "2", "ts": 4, "text": "b", "venue": "Mumbai", "venue_id": "m", "city": "", "country": "India"},
            {"id": "3", "ts": 3, "text": "c", "venue": "Closed", "venue_id": "x", "city": "Amsterdam", "country": "Nederland"}]
    p = tmp_path / "tips.json"
    p.write_text(json.dumps(tips), encoding="utf-8")
    rows = [_row(1, venue_id="n", city="Naples", country="Italy"), _row(2, venue_id="m", city="Mumbai", country="India")]
    gen_tips.build_page("", str(ROOT / "config"), str(tmp_path / "tips.html"), str(TMPL / "tips.html.tmpl"),
                        tips_path=str(p), rows=rows, country_count=64)
    html = (tmp_path / "tips.html").read_text(encoding="utf-8")
    m = re.search(r"\b(?:const|var|let) ALL\s*=\s*", html)
    assert m
    got = json.JSONDecoder().raw_decode(html[m.end():])[0]
    assert [(t["nci"], t["nc"]) for t in got] == [("Naples", "Italy"), ("Mumbai", "India"), ("Amsterdam", "Netherlands")]
    assert "across 3 countries" in html and "64 countries" not in html


def test_every_photo_counts_for_its_country(tmp_path):
    rows = [_row(i, checkin_id=f"b{i}") for i in range(1, 7)] + [
        _row(20, checkin_id="s", city="Zvolen", country="Slovakia"), _row(21, checkin_id="n", city="")]
    photos = {r["checkin_id"]: [f"{r['checkin_id']}.jpg"] for r in rows}
    gen_photos.build_page(photos, "", "https://x/pix", str(tmp_path / "photos.html"), rows=rows)
    html = (tmp_path / "photos.html").read_text(encoding="utf-8")
    m = re.search(r"const COUNTRIES = (\[.*?\]);\n", html)
    assert m
    ctr = json.loads(m.group(1))
    assert {c["country"]: c["count"] for c in ctr} == {"Belarus": 7, "Slovakia": 1}
    assert "across 2 countries" in html


def test_page_descriptions_count_their_own_countries(tmp_path):
    shouts = [{"ts": NYE, "text": "hi", "country": "Belarus", "lat": "53.9", "lng": "27.56"},
              {"ts": 9, "text": "", "country": "Poland", "comments": [{"text": "x"}]}]
    gen_shouts.build_page(csv_path="", config_dir="", out_path=str(tmp_path / "s.html"),
                          tmpl_path=str(TMPL / "shouts.html.tmpl"), shouts=shouts, country_count=64)
    html = (tmp_path / "s.html").read_text(encoding="utf-8")
    assert 'content="1 personal shouts' in html and "across 1 countries" in html and '"01 Jan 2026"' in html
    gen_ratings.build_page("", "", str(tmp_path / "r.html"), str(TMPL / "ratings.html.tmpl"),
                           [{"nc": "Italy"}], [{"nc": "Italy"}], [{"nc": ""}], country_count=64)
    assert "across 1 countries" in (tmp_path / "r.html").read_text(encoding="utf-8")


def test_place_without_an_id_is_listed_once_per_spot(tmp_path):
    rows = [_row(1), _row(2, venue_id="", venue="Church", lat="47.0001", lng="28.8"),
            _row(3, venue_id="", venue="Church", lat="47.0002", lng="28.8"), _row(4, venue_id="", lat="", lng="")]
    gen_venues.build_page(csv_path="", config_dir="", out_path=str(tmp_path / "v.html"),
                          tmpl_path=str(TMPL / "venues.html.tmpl"), rows=rows)
    data = json.loads((tmp_path / "venues_data.json").read_text(encoding="utf-8"))
    assert sorted((v[0], v[4], v[6]) for v in data) == [("Bar", 1, "v1"), ("Church", 2, "")]


def test_no_hardcoded_city_count():
    for name in ("index", "world_cities"):
        head = (TMPL / f"{name}.html.tmpl").read_text(encoding="utf-8")[:4000]
        assert not re.search(r"\b\d{3} (?:visited )?cities", head)
        assert "{{CITIES}}" in head


def test_map_filter_follows_the_pinned_group():
    """The home map filters by the group the lists use: a pinned place carries its pin after Foursquare's category."""
    from metrics.stats import process
    rows = [_row(1), _row(2, venue_id="v2", venue="Rynek", category="Historic and Protected Site", category_as="Market")]
    stats, _ = process(rows, {}, home_city="Minsk")
    assert {p[2]: p[5:] for p in stats["unique_places"]} == {
        "Bar": ["Bar", "Minsk"], "Rynek": ["Historic and Protected Site", "Minsk", "Market"]}
    assert ".has(p[7]||p[5])" in (TMPL / "index.html.tmpl").read_text(encoding="utf-8")
