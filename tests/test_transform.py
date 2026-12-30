# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for transform.py: normalization priority order, haversine,
category grouping, config loading.

Priority order under test (documented in CLAUDE.md):
  0. companion_fixes.json (per-checkin_id, independent field set — runs first
     because the venue_fixes branch can short-circuit the loop)
  0. venue_fixes.json  (per-venue_id, HIGHEST for city/country)
  1. country_fixes.json (per-ts)
  2. city_fixes.json    (per-ts)
  3. city_merge.yaml    (raw -> canonical, non-blank rows)
  4. blank_city_resolver (inference, blank rows only)
"""
import json

import pytest

from conftest import make_row
from transform import (
    _haversine,
    _parse_detail,
    apply_transforms,
    build_categorize_fn,
    load_mappings,
)


def mappings(**kw):
    base = {
        "country_fixes": {},
        "city_fixes": {},
        "venue_fixes": {},
        "companion_fixes": {},
        "city_merge": {},
    }
    base.update(kw)
    return base


class TestApplyTransformsPriority:
    def test_venue_fix_beats_everything(self):
        row = make_row(100, city="Terespol", country="Belarus", venue_id="a" * 24)
        m = mappings(
            venue_fixes={"a" * 24: {"city": "Terespol", "country": "Poland"}},
            country_fixes={"100": "Belarus"},   # would set Belarus — must lose
            city_fixes={"100": "Brest"},        # would set Brest — must lose
            city_merge={"Terespol": "Somewhere Else"},  # must not apply either
        )
        apply_transforms([row], m)
        assert row["country"] == "Poland"
        assert row["city"] == "Terespol"
        assert row["city_inferred"] == "0"

    def test_venue_fix_country_only_does_not_short_circuit_city(self):
        # A venue fix with only `country` still lets city_merge run.
        row = make_row(100, city="Kazan’", country="Belarus", venue_id="b" * 24)
        m = mappings(
            venue_fixes={"b" * 24: {"country": "Russia"}},
            city_merge={"Kazan'": "Kazan"},
        )
        apply_transforms([row], m)
        assert row["country"] == "Russia"
        assert row["city"] == "Kazan"

    def test_venue_fix_point_only_moves_the_pin_and_keeps_the_city(self):
        row = make_row(100, city="Kazan’", country="Russia", venue_id="b" * 24)
        other = make_row(101, city="Minsk", country="Belarus", venue_id="c" * 24)
        before = other["lat"], other["lng"]
        m = mappings(venue_fixes={"b" * 24: {"lat": 55.79, "lng": 49.12}}, city_merge={"Kazan'": "Kazan"})
        apply_transforms([row, other], m)
        assert (row["lat"], row["lng"], row["city"]) == ("55.79", "49.12", "Kazan")
        assert (other["lat"], other["lng"]) == before

    def test_country_fix_by_ts(self):
        row = make_row(200, city="Brest", country="Poland")
        m = mappings(country_fixes={"200": "Belarus"})
        apply_transforms([row], m)
        assert row["country"] == "Belarus"

    def test_city_fix_by_ts_beats_city_merge(self):
        row = make_row(300, city="RawCity", country="Belarus")
        m = mappings(
            city_fixes={"300": "FixedCity"},
            city_merge={"RawCity": "MergedCity"},
        )
        apply_transforms([row], m)
        assert row["city"] == "FixedCity"
        assert row["city_inferred"] == "0"

    def test_city_merge_plain(self):
        row = make_row(400, city="Minsk City", country="Belarus")
        m = mappings(city_merge={"Minsk City": "Minsk"})
        apply_transforms([row], m)
        assert row["city"] == "Minsk"

    def test_turkiye_normalised_to_turkey(self):
        row = make_row(500, city="Istanbul", country="Türkiye")
        apply_transforms([row], mappings())
        assert row["country"] == "Turkey"

    def test_unmapped_city_left_alone(self):
        row = make_row(600, city="Novelty", country="Belarus")
        apply_transforms([row], mappings())
        assert row["city"] == "Novelty"
        assert row["city_inferred"] == "0"


class TestCompanionFixes:
    """config/companion_fixes.json — recovers a `with` tag added on Swarm AFTER
    we snapshotted the check-in. No fetch path re-reads `with` for an existing
    row, and the archive full re-fetch overwrites the row from the API, so the
    correction has to live in config and be re-applied on every build."""

    CID = "6a78cbfb0ed66f3afd084001"

    def test_sets_with_name_and_id(self):
        row = make_row(700, city="Chișinău", country="Moldova", checkin_id=self.CID,
                       with_name="", with_id="")
        m = mappings(companion_fixes={
            self.CID: {"with_name": "Ghennadi Rips", "with_id": "1416805649"}})
        apply_transforms([row], m)
        assert row["with_name"] == "Ghennadi Rips"
        assert row["with_id"] == "1416805649"

    def test_applies_even_when_venue_fix_short_circuits(self):
        # The venue_fixes branch `continue`s once it sets a city; the companion
        # override runs before it, so both must land on the same row.
        row = make_row(701, city="Raw", country="Moldova", venue_id="c" * 24,
                       checkin_id=self.CID, with_name="")
        m = mappings(
            venue_fixes={"c" * 24: {"city": "Chișinău", "country": "Moldova"}},
            companion_fixes={self.CID: {"with_name": "Ghennadi Rips"}},
        )
        apply_transforms([row], m)
        assert row["city"] == "Chișinău"
        assert row["with_name"] == "Ghennadi Rips"

    def test_overrides_overlaps_sentinel(self):
        row = make_row(702, checkin_id=self.CID, overlaps_name="", overlaps_id="-")
        m = mappings(companion_fixes={
            self.CID: {"overlaps_name": "Ghennadi Rips", "overlaps_id": "1416805649"}})
        apply_transforms([row], m)
        assert row["overlaps_name"] == "Ghennadi Rips"
        assert row["overlaps_id"] == "1416805649"

    def test_remove_ids_drops_a_mistaken_tag(self):
        row = make_row(704, checkin_id=self.CID, with_name="Дмитрий Брыксенков,Joanna", with_id="494921984,77",
                       overlaps_name="Дмитрий Брыксенков", overlaps_id="494921984")
        apply_transforms([row], mappings(companion_fixes={self.CID: {"remove_ids": "494921984"}}))
        assert (row["with_name"], row["with_id"]) == ("Joanna", "77")   # one left: no separator
        assert (row["overlaps_name"], row["overlaps_id"]) == ("", "-")       # "checked, nobody" sentinel

    def test_remove_ids_only_tag_leaves_row_alone_when_misaligned(self):
        row = make_row(705, checkin_id=self.CID, with_name="Дмитрий", with_id="494921984")
        apply_transforms([row], mappings(companion_fixes={self.CID: {"remove_ids": "494921984"}}))
        assert (row["with_name"], row["with_id"]) == ("", "")
        bad = make_row(706, checkin_id=self.CID, with_name="A,B", with_id="494921984")   # counts differ
        apply_transforms([bad], mappings(companion_fixes={self.CID: {"remove_ids": "494921984"}}))
        assert (bad["with_name"], bad["with_id"]) == ("A,B", "494921984")

    def test_shout_override_can_hide_the_text(self):
        row = make_row(707, checkin_id=self.CID, shout="with Дмитрий")
        apply_transforms([row], mappings(companion_fixes={self.CID: {"shout": ""}}))
        assert row["shout"] == ""
        kept = make_row(708, checkin_id=self.CID, shout="with Дмитрий")
        apply_transforms([kept], mappings(companion_fixes={self.CID: {"remove_ids": "1"}}))
        assert kept["shout"] == "with Дмитрий"                               # no shout key: untouched

    def test_other_rows_untouched(self):
        row = make_row(703, checkin_id="d" * 24, with_name="")
        m = mappings(companion_fixes={self.CID: {"with_name": "Ghennadi Rips"}})
        apply_transforms([row], m)
        assert row["with_name"] == ""

    def test_empty_values_do_not_blank_existing(self):
        row = make_row(704, checkin_id=self.CID, with_name="Real Person", with_id="1")
        m = mappings(companion_fixes={self.CID: {"with_name": "", "overlaps_name": "X"}})
        apply_transforms([row], m)
        assert row["with_name"] == "Real Person"
        assert row["overlaps_name"] == "X"

    def test_shipped_config_is_valid(self):
        """The real config/companion_fixes.json must load and apply cleanly."""
        from pathlib import Path
        cfg = Path(__file__).resolve().parent.parent / "config" / "companion_fixes.json"
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        entries = {k: v for k, v in raw.items() if not k.startswith("_")}
        assert entries, "companion_fixes.json has no entries"
        for k, v in entries.items():
            assert len(k) == 24 and all(c in "0123456789abcdef" for c in k)
            assert any(v.get(f) for f in
                       ("with_name", "with_id", "overlaps_name", "overlaps_id", "remove_ids")) or "shout" in v


class TestApostropheNormalisation:
    def test_rsqm_apostrophe_matches_ascii_merge_key(self):
        # Foursquare U+2019 vs city_merge U+0027 (e.g. Kazan', Smarhon')
        row = make_row(700, city="Smarhon’", country="Belarus")
        m = mappings(city_merge={"Smarhon'": "Smarhon"})
        apply_transforms([row], m)
        assert row["city"] == "Smarhon"

    def test_lsqm_ayn_matches_ascii_merge_key(self):
        # U+2018 used as Arabic ʿayn in transliterations
        row = make_row(701, city="Al Ma‘ādī", country="Egypt")
        m = mappings(city_merge={"Al Ma'ādī": "Maadi"})
        apply_transforms([row], m)
        assert row["city"] == "Maadi"

    def test_exact_raw_key_still_matches(self):
        # A merge key that itself contains U+2019 must keep working
        row = make_row(702, city="X’Y", country="")
        m = mappings(city_merge={"X’Y": "XY"})
        apply_transforms([row], m)
        assert row["city"] == "XY"


class TestBlankCityInference:
    def test_blank_city_filled_and_flagged(self):
        row = make_row(800, city="", country="Belarus")
        m = mappings()
        apply_transforms([row], m, blank_city_resolver=lambda r, live=None: "Lepel")
        assert row["city"] == "Lepel"
        assert row["city_inferred"] == "1"

    def test_inferred_name_runs_through_city_merge(self):
        # Resolver may return raw Cyrillic that still needs canonicalising
        row = make_row(801, city="", country="Belarus")
        m = mappings(city_merge={"Мачулищи": "Machulishchy"})
        apply_transforms([row], m,
                         blank_city_resolver=lambda r, live=None: "Мачулищи")
        assert row["city"] == "Machulishchy"
        assert row["city_inferred"] == "1"

    def test_resolver_returning_none_leaves_blank(self):
        row = make_row(802, city="", country="Belarus")
        apply_transforms([row], mappings(), blank_city_resolver=lambda r, live=None: None)
        assert row["city"] == ""
        assert row["city_inferred"] == "0"

    def test_non_blank_row_never_hits_resolver(self):
        def boom(r):
            raise AssertionError("resolver called for non-blank city")
        row = make_row(803, city="Minsk", country="Belarus")
        apply_transforms([row], mappings(), blank_city_resolver=boom)
        assert row["city"] == "Minsk"


class TestHaversine:
    def test_zero_distance(self):
        assert _haversine(53.9, 27.56, 53.9, 27.56) == 0.0

    def test_one_degree_longitude_at_equator(self):
        # 1° of longitude at the equator ≈ 111.19 km
        assert _haversine(0, 0, 0, 1) == pytest.approx(111.19, abs=0.1)

    def test_symmetry(self):
        d1 = _haversine(53.9, 27.56, 52.23, 21.01)   # Minsk -> Warsaw
        d2 = _haversine(52.23, 21.01, 53.9, 27.56)
        assert d1 == pytest.approx(d2)

    def test_minsk_warsaw_plausible(self):
        d = _haversine(53.9, 27.5667, 52.2297, 21.0122)
        assert 450 < d < 500


class TestParseDetail:
    def test_round_trip(self):
        detail = "2024-01-01T00:00:00Z::Cafe X || 2024-01-02T10:30:00Z::Bar Y"
        assert _parse_detail(detail) == [
            ("2024-01-01T00:00:00Z", "Cafe X"),
            ("2024-01-02T10:30:00Z", "Bar Y"),
        ]

    def test_empty(self):
        assert _parse_detail("") == []

    def test_malformed_item_skipped(self):
        assert _parse_detail("no-separator-here") == []

    def test_venue_name_containing_double_colon_kept_whole(self):
        got = _parse_detail("2024-01-01T00:00:00Z::Cafe :: Contra")
        assert got == [("2024-01-01T00:00:00Z", "Cafe :: Contra")]


class TestBuildCategorizeFn:
    def test_exact_match_case_insensitive(self):
        cat = build_categorize_fn({"Food": ["Restaurant", "Cafe"]})
        assert cat("restaurant") == "Food"
        assert cat("CAFE") == "Food"

    def test_no_substring_matching(self):
        # the old substring fallback: "spa" ⊂ "Event Space", "sports bar" ⊃ "Port", "pub" ⊂ "Public …"
        cat = build_categorize_fn({"Sport": ["Spa"], "Food": ["Sports Bar", "Pub", "Restaurant"]})
        assert cat("Event Space") == "Other"
        assert cat("Port") == "Other"
        assert cat("Public Transportation") == "Other"
        assert cat("Italian Restaurant") == "Other"   # every raw name is listed explicitly

    def test_unknown_is_other_and_blank_is_none(self):
        cat = build_categorize_fn({"Food": ["Restaurant"]})
        assert cat("Airport") == "Other"
        assert cat("") is None and cat("  ") is None

    def test_every_category_in_the_data_config_is_unique(self):
        # a raw name listed in two groups would silently land in the later one
        import json
        from pathlib import Path
        groups = json.loads((Path(__file__).resolve().parents[1] / "config" / "categories.json")
                            .read_text(encoding="utf-8"))["category_groups"]
        seen: dict[str, str] = {}
        for g, names in groups.items():
            for n in names:
                assert n.lower() not in seen, f"{n!r} is in both {seen[n.lower()]!r} and {g!r}"
                seen[n.lower()] = g


    def test_explorer_sections_do_not_share_a_category(self):
        # a raw category in two explorer sections lists its venues twice — and the
        # first owner wins in stats, so the second section silently misses them
        import json
        from pathlib import Path
        cfg = json.loads((Path(__file__).resolve().parents[1] / "config" / "categories.json").read_text(encoding="utf-8"))
        seen: dict[str, str] = {}
        for sec, names in cfg["explorer_groups"].items():
            for n in names:
                assert n not in seen, f"{n!r} is in explorer sections {seen[n]!r} and {sec!r}"
                seen[n] = sec


    def test_every_grouped_category_has_an_explorer_section(self):
        # a category with a group but no explorer section drops its venues out of the explorer
        import json
        from pathlib import Path
        cfg = json.loads((Path(__file__).resolve().parents[1] / "config" / "categories.json").read_text(encoding="utf-8"))
        in_explorer = {n for names in cfg["explorer_groups"].values() for n in names}
        missing = [n for names in cfg["category_groups"].values() for n in names if n not in in_explorer]
        assert not missing, f"no explorer section for: {missing[:10]}"


class TestVenueCategoryFixes:
    def test_pin_changes_grouping_not_the_shown_category(self):
        from transform import group_category
        rows = [{"date": "1", "venue_id": "v1", "category": "Department Store", "city": "Minsk", "country": "Belarus"},
                {"date": "2", "venue_id": "v2", "category": "Department Store", "city": "Minsk", "country": "Belarus"}]
        apply_transforms(rows, {"venue_category_fixes": {"v1": "Supermarket"}})
        assert rows[0]["category"] == "Department Store"            # shown as in Swarm
        assert group_category(rows[0]) == "Supermarket"             # counted with the supermarkets
        assert group_category(rows[1]) == "Department Store"

    def test_pin_fills_the_shown_category_of_a_deleted_venue(self):
        # Foursquare deleted the venue: no category left, nothing to edit there
        rows = [{"date": "1", "venue_id": "gone", "category": "", "city": "Terekhovka", "country": "Belarus"}]
        apply_transforms(rows, {"venue_category_fixes": {"gone": "Border Crossing"}})
        assert rows[0]["category"] == "Border Crossing"

    def test_apartment_abroad_groups_as_lodging_home_countries_stay_home(self):
        from transform import group_category, home_countries, pin_rentals
        day = 86400
        apt = "Apartment or Condo"
        rows = [make_row(1, "Minsk", "Belarus", apt, venue_id="flat"),
                make_row(day, "Minsk", "Belarus", apt, venue_id="flat"),
                make_row(1, "Hrodna", "Belarus", apt, venue_id="friend"),         # home country
                make_row(3 * day, "Hrodna", "Belarus", apt, venue_id="friend"),
                make_row(1, "Lisbon", "Portugal", apt, venue_id="rent"),          # 3 nights, one visit
                make_row(2 * day, "Lisbon", "Portugal", apt, venue_id="rent"),
                make_row(3 * day, "Lisbon", "Portugal", apt, venue_id="rent"),
                make_row(1, "Saint Petersburg", "Russia", apt, venue_id="pal"),   # back a year later
                make_row(2 * day, "Saint Petersburg", "Russia", apt, venue_id="pal"),
                make_row(400 * day, "Saint Petersburg", "Russia", apt, venue_id="pal"),
                make_row(5, "Moscow", "Russia", apt, venue_id="tower"),           # one afternoon
                make_row(9, "Moscow", "Russia", apt, venue_id="tower"),
                make_row(1, "Riga", "Latvia", apt, venue_id="pinned"),
                make_row(2 * day, "Riga", "Latvia", apt, venue_id="pinned"),
                make_row(1, "Lisbon", "Portugal", "Café", venue_id="cafe"),
                make_row(7, "Minsk", "Russia", "Road", venue_id="gateway")]   # stray gateway row
        for r in rows[12:14]:
            r["category_as"] = apt                                         # pinned: a friend's flat
        ctry = home_countries(rows, {"Minsk", "Chișinău"})
        assert ctry == {"Belarus"}
        assert pin_rentals(rows, ctry) == 3
        rented = {r["venue_id"] for r in rows if group_category(r) == "Vacation Rental"}
        assert rented == {"rent"}
        assert rows[4]["category"] == apt                                  # shown as in Swarm


class TestLoadMappings:
    def test_missing_config_dir_yields_empty_maps(self, tmp_path):
        m = load_mappings(tmp_path / "does-not-exist")
        assert m["country_fixes"] == {}
        assert m["city_fixes"] == {}
        assert m["venue_fixes"] == {}
        assert m["city_merge"] == {}
        assert m["category_groups"] == {}

    def test_loads_json_and_yaml(self, tmp_path):
        (tmp_path / "country_fixes.json").write_text(
            json.dumps({"123": "Belarus"}), encoding="utf-8")
        (tmp_path / "city_merge.yaml").write_text(
            "Minsk City: Minsk\n", encoding="utf-8")
        (tmp_path / "categories.json").write_text(
            json.dumps({"category_groups": {"Food": ["Cafe"]}}), encoding="utf-8")
        m = load_mappings(tmp_path)
        assert m["country_fixes"] == {"123": "Belarus"}
        assert m["city_merge"] == {"Minsk City": "Minsk"}
        assert m["category_groups"] == {"Food": ["Cafe"]}

    def test_real_repo_config_loads(self):
        # Smoke: the actual config/ dir parses and has the expected shape.
        from pathlib import Path
        cfg = Path(__file__).resolve().parents[1] / "config"
        m = load_mappings(cfg)
        assert isinstance(m["city_merge"], dict) and m["city_merge"]
        assert isinstance(m["venue_fixes"], dict)
        assert isinstance(m["category_groups"], dict) and m["category_groups"]


def test_companion_aliases_merge_accounts():
    import transform
    aliases = {"2": {"id": "1", "name": "Max"}}
    row = {"with_name": "Ximon, Ann", "with_id": "2, 3", "overlaps_name": "Max, Ximon",
           "overlaps_id": "1, 2", "created_by_name": "Ximon", "created_by_id": "2"}
    assert transform.merge_companion_aliases(row, aliases)
    assert (row["with_name"], row["with_id"]) == ("Max, Ann", "1, 3")
    assert (row["overlaps_name"], row["overlaps_id"]) == ("Max", "1")
    assert (row["created_by_name"], row["created_by_id"]) == ("Max", "1")
    untouched = {"with_name": "Ann", "with_id": "3"}
    assert not transform.merge_companion_aliases(untouched, aliases)


def test_every_known_category_has_its_own_icon():
    """A category added to a group without an icon shows a bare pin (or nothing) next to the venue."""
    import json
    from pathlib import Path
    cfg = Path(__file__).resolve().parents[1] / "config"
    groups = json.loads((cfg / "categories.json").read_text(encoding="utf-8"))["category_groups"]
    icons = json.loads((cfg / "category_icons.json").read_text(encoding="utf-8"))
    missing = [c for k, cats in groups.items() if not k.startswith("_") for c in cats if c not in icons]
    assert missing == []
