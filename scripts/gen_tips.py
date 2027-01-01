# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""gen_tips.py — Generate tips.html from data/tips.json."""
import json
from collections import Counter, defaultdict
from pathlib import Path

from metrics.localtime import local_dt
from metrics.pages import tip_returns
from transform import cityless, venue_city

# Foursquare API returns country names in local language; CTRY_NORM maps the
# raw forms to canonical English used everywhere else (flag dict, timezone
# map, city_merge, country_fixes).
#
# Single source of truth: config/country_aliases.json — edit that file when
# a new raw country name appears.  CTRY_NORM stays here as the module-level
# import surface because build.py and gen_guide.py do `from gen_tips import
# CTRY_NORM`.
def _load_country_aliases() -> dict:
    cfg = Path(__file__).resolve().parent.parent / "config" / "country_aliases.json"
    if not cfg.exists():
        return {}
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if not k.startswith("_")}
    except Exception:
        return {}


CTRY_NORM = _load_country_aliases()


def place_from_checkins(tips: list[dict], rows: list[dict] | None) -> None:
    """A tip arrives with the place spelled in the venue's own language or blank
    (Napoli, Беларусь, Nederland). Where the venue has a check-in, take the city and
    country the rest of the site shows for it; the page counted 62 countries, 45 real."""
    last: dict[str, tuple[int, str, str, bool]] = {}
    for r in rows or []:
        vid = (r.get("venue_id") or "").strip()
        ts = int(r.get("date") or 0)
        if vid and ts >= last.get(vid, (0,))[0]:
            last[vid] = (ts, venue_city(r), (r.get("country") or "").strip(), cityless(r))
    for t in tips:
        _, city, country, none = last.get((t.get("venue_id") or "").strip(), (0, "", "", False))
        if country:
            t["country"] = country
            t["city"] = "" if none or cityless(t) else city or t.get("city") or ""


def build_page(csv_path, config_dir, out_path, tmpl_path, tips_path=None, pix_url="", country_count=0, rows=None):
    TEMPLATE = Path(tmpl_path).read_text(encoding="utf-8")

    tips_file = Path(tips_path) if tips_path else Path(csv_path).parent / "tips.json"

    if not tips_file.exists():
        html = (TEMPLATE
                .replace("TIPS_DATA_PLACEHOLDER", "[]")
                .replace("TIPS_BACK_PLACEHOLDER", "{}")
                .replace("TABS_DATA_PLACEHOLDER", "{}")
                .replace("{{TIPS_TOTAL}}", "0")
                .replace("{{COUNTRIES}}", str(country_count)))
        Path(out_path).write_text(html, encoding="utf-8")
        print(f"tips.html -> {out_path}  (no tips data — run fetch_tips.py first)")
        return

    # Load city_merge for city name normalization (same as checkins pipeline)
    city_merge: dict = {}
    config_path = Path(config_dir) if config_dir else Path(csv_path).parent.parent / "config"
    city_merge_path = config_path / "city_merge.yaml"
    if city_merge_path.exists():
        try:
            import yaml
            city_merge = yaml.safe_load(city_merge_path.read_text(encoding="utf-8")) or {}
        except Exception:
            pass

    tips = json.loads(tips_file.read_text(encoding="utf-8"))
    tips.sort(key=lambda t: -t.get("ts", 0))
    place_from_checkins(tips, rows)
    back = tip_returns(tips, rows or [])

    for t in tips:
        ts = t.get("ts", 0)
        if ts:
            dt = local_dt(ts, t.get("lat"), t.get("lng"), CTRY_NORM.get(t.get("country") or "", t.get("country")))
            t["date"] = dt.strftime("%d %b %Y")
            t["time"] = dt.strftime("%H:%M")
        else:
            t["date"] = ""
            t["time"] = ""

        # Normalized English country and city for tab filtering + flag display
        raw_country = t.get("country") or ""
        raw_city = t.get("city") or ""
        t["nc"] = CTRY_NORM.get(raw_country, raw_country)
        t["nci"] = city_merge.get(raw_city, raw_city)

        # Resolve photo URL
        if t.get("photo") and pix_url:
            t["photo_url"] = pix_url.rstrip("/") + "/" + t["photo"]
        else:
            t["photo_url"] = ""

    # Build TABS_DATA: {country: {total, cities: [[city, count], ...]}}
    country_counts: Counter = Counter()
    city_counts: dict[str, Counter] = defaultdict(Counter)
    for t in tips:
        nc = t["nc"]
        nci = t["nci"]
        if nc:
            country_counts[nc] += 1
            if nci:
                city_counts[nc][nci] += 1

    tabs: dict = {}
    for country, total in sorted(country_counts.items(), key=lambda x: -x[1]):
        cities = sorted(city_counts[country].items(), key=lambda x: -x[1])
        tabs[country] = {"total": total, "cities": cities}

    tabs_json = json.dumps(tabs, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    tips_json = json.dumps(tips, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = (TEMPLATE
            .replace("TIPS_DATA_PLACEHOLDER", tips_json)
            .replace("TIPS_BACK_PLACEHOLDER", json.dumps(back))
            .replace("TABS_DATA_PLACEHOLDER", tabs_json)
            .replace("{{TIPS_TOTAL}}", f"{len(tips):,}")
            .replace("{{COUNTRIES}}", str(len(country_counts) or country_count)))
    Path(out_path).write_text(html, encoding="utf-8")
    size = Path(out_path).stat().st_size // 1024
    print(f"tips.html -> {out_path}  ({size}KB, {len(tips):,} tips)")
