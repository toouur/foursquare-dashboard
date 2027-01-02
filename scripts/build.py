# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
build.py  –  CLI entry point. Reads checkins.csv → index.html + trips.html
Run:  python scripts/build.py [--input data/checkins.csv] [--config-dir config]
             [--home-city Minsk] [--min-checkins 5] [--output-dir .]
"""
import argparse
import csv
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from closed_marks import apply as apply_closed_marks, load_closed, load_deleted, load_scores
from near_city import near_cities
from page_menu import apply as apply_page_menu
from transform import load_mappings, apply_transforms, build_blank_city_resolver, home_countries, pin_rentals, cityless, venue_city
from metrics import compute_coverage, compute_explore, compute_milestones, process
from gen_tips import place_from_checkins as _place_tips
from metrics.localtime import local_dt as _local_dt, row_local as _row_local
from metrics.flown import arrivals, flew, mark_flown

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger(__name__)

# ── Pass failures: recorded, summarised at the end, fatal when critical ──────
# A pass that ships a PAGE (or the stats explore payload, post-processing, SEO)
# is critical: if it throws, the build exits 1 after the summary so CI never
# deploys a site with a missing or half-filled page. Data enrichment passes
# (flights, milestones, routes, comments...) stay soft but are listed too.
# --allow-partial turns critical failures back into warnings (local preview).
_PASS_FAILURES: list[tuple[str, bool, str]] = []


def _pass_failed(name: str, exc: BaseException, critical: bool = False) -> None:
    """Record a failed build pass; critical ones also log the traceback."""
    if critical:
        log.error("%s failed: %s", name, exc, exc_info=exc)
    else:
        log.warning("%s failed: %s", name, exc)
    _PASS_FAILURES.append((name, critical, f"{type(exc).__name__}: {exc}"))


def report_pass_failures(allow_partial: bool = False) -> int:
    """Log (and add to the GitHub step summary) every failed pass.

    Returns the exit code: 1 when a critical pass failed and partial builds
    are not allowed, else 0."""
    if not _PASS_FAILURES:
        return 0
    crit = [f for f in _PASS_FAILURES if f[1]]
    lines = [f"- {'CRITICAL' if c else 'soft'}: {n} — {m}" for n, c, m in _PASS_FAILURES]
    nl = "\n"
    log.warning("%d build pass(es) failed (%d critical):%s%s",
                len(_PASS_FAILURES), len(crit), nl, nl.join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("### Build pass failures" + nl + nl + nl.join(lines) + nl)
        except OSError:
            pass
    if crit and not allow_partial:
        log.error("Critical build pass failed — refusing to finish (use --allow-partial for a local preview)")
        return 1
    return 0

# Directory that contains this script (scripts/) and the project root (one level up)
_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent


def load_settings(config_dir: Path) -> dict:
    path = config_dir / "settings.yaml"
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    return {}


def save_category_list(rows: list[dict], out_path: str) -> None:
    from collections import Counter
    cats = Counter(r.get("category", "") for r in rows if r.get("category", "").strip())
    lines = ["FULL CATEGORY LIST", "=" * 60,
             f"Total unique categories: {len(cats)}", ""]
    for cat, n in cats.most_common():
        lines.append(f"  {n:6,}  {cat}")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    log.info("Category list → %s  (%d categories)", out_path, len(cats))


def generate_feed_meta(rows: list[dict], output_dir: str, landed: list[int] | None = None):
    """Create feed_meta.json with ym_counts, total, first_ts, landed.
    ym_counts is check-ins per local month (the feed calendar shows them).  landed (timestamps of the
    check-ins you flew to, metrics.flown) feeds the feed's client-side
    transport-mode classifier.
    """
    if not rows:
        log.warning("No rows to generate feed_meta.json")
        return

    # Sort from newest to oldest (same as API order)
    rows_sorted = sorted(rows, key=lambda x: int(x.get("date", 0) or 0), reverse=True)
    total = len(rows_sorted)
    first_ts = int(rows_sorted[-1]["date"]) if total > 0 else 0

    ym_counts: dict[str, int] = {}
    for row in rows_sorted:
        if int(row.get("date", 0) or 0):
            ym = _row_local(row).strftime("%Y-%m")
            ym_counts[ym] = ym_counts.get(ym, 0) + 1

    meta = {
        "ym_counts": ym_counts,
        "total": total,
        "first_ts": first_ts,
        "landed": landed or [],
    }
    out_path = os.path.join(output_dir, "feed_meta.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    log.info("Generated %s (months: %d, total: %d)", out_path, len(ym_counts), total)


# Templates are loaded at import time from the templates/ directory.
# Edit templates/index.html and templates/trips.html directly;
# they are proper HTML files, visible to linters and formatters.
_TEMPLATES_DIR = _PROJECT_ROOT / "templates"
TEMPLATE       = (_TEMPLATES_DIR / "index.html.tmpl").read_text(encoding="utf-8")
TRIPS_TEMPLATE = (_TEMPLATES_DIR / "trips.html.tmpl").read_text(encoding="utf-8")

# The only keys trips.html reads off its `const S` (all accessed as S.<key>).
_TRIPS_STATS_KEYS = (
    'new_country_by_year', 'total_km', 'trip_countries_dist', 'trip_duration_hist',
    'trip_eras', 'trip_gateways', 'trip_kpis', 'trip_seasonality', 'trip_top_longest',
    'trips_count',
)
# Check-in fields shipped in the trip shards, positionally. `datetime` is dropped
# (the page never reads it); `refurbished` is stored as 1/0.
_TRIP_CK_FIELDS = ('ts', 'date', 'time', 'venue', 'venue_id', 'city', 'country',
                   'category', 'lat', 'lng', 'checkin_id', 'refurbished', 'photos', 'm', 'elev', 'accidental')
_TRIP_SHARD = 10

SITE_URL = "https://4sq.pages.dev/"
def _write_trip_checkin_shards(trips, out_dir):
    """Write trip_checkins_<id//10>.json; return (content version, trips without checkins)."""
    import glob
    import hashlib
    for stale in glob.glob(os.path.join(out_dir, 'trip_checkins_*.json')):
        os.remove(stale)
    shards: dict = {}
    inline = []
    for t in trips:
        rows = []
        for c in t.get('checkins') or []:
            row = [c.get(k) for k in _TRIP_CK_FIELDS]
            row[_TRIP_CK_FIELDS.index('refurbished')] = 1 if c.get('refurbished') else 0
            rows.append(row)
        shards.setdefault(t['id'] // _TRIP_SHARD, {})[str(t['id'])] = rows
        slim = {k: v for k, v in t.items() if k != 'checkins'}
        # card cover: a photo from the middle of the trip (fewer airports, more of the place)
        shots = [c['photos'][0] for c in t.get('checkins') or [] if c.get('photos')]
        if shots:
            slim['cover'] = shots[len(shots) // 2]
        inline.append(slim)
    h = hashlib.sha1()
    for n in sorted(shards):
        body = json.dumps({'f': _TRIP_CK_FIELDS, 't': shards[n]},
                          ensure_ascii=False, separators=(',', ':'))
        h.update(body.encode('utf-8'))
        with open(os.path.join(out_dir, f'trip_checkins_{n}.json'), 'w', encoding='utf-8') as f:
            f.write(body)
    return h.hexdigest()[:8], inline


def _beside_input(args, name: str) -> Path | None:
    """A data-repo file next to --input (checkins.csv), when the flag naming it was left out."""
    p = Path(args.input).resolve().parent / name if getattr(args, "input", None) else None
    return p if p and p.exists() else None


def build(data, trips, out_dir='.', extra_replacements=None, pix_dir_json='""'):
    import os
    # ── Externalize the heavy below-the-fold map payload ────────────────────
    # unique_places (~2.8 MB) + venues_heatmap (~1.4 MB) + explorer_groups +
    # country_centroids feed ONLY the Leaflet map card, which is lazy-built on
    # first view. Ship them in map_data.json (fetched on demand) instead of
    # inlining into every index/trips page's {{STATS}} const S={...}.
    _MAP_KEYS = ('unique_places', 'venues_heatmap', 'explorer_groups', 'country_centroids')
    map_payload = {k: data[k] for k in _MAP_KEYS if k in data}
    with open(os.path.join(out_dir, 'map_data.json'), 'w', encoding='utf-8') as f:
        json.dump(map_payload, f, ensure_ascii=False, separators=(',', ':'))
    # STATS without the map keys — do NOT mutate `data` (later generators read it).
    stats_slim = {k: v for k, v in data.items() if k not in _MAP_KEYS and k not in ('explore', 'daily_max_km')}
    # The index only shows the Temperature Hunter; the rest of explore stays on stats.html.
    _hunt = ((data.get('explore') or {}).get('weather') or {}).get('hunter')
    if _hunt:
        stats_slim['hunter'] = _hunt
    _peaks = (data.get('explore') or {}).get('peaks')
    if _peaks:
        stats_slim['peaks'] = _peaks
    stats_json = json.dumps(stats_slim, ensure_ascii=False).replace('</', '<\\/')

    # ── index.html ──────────────────────────────────────────────────────────
    html = TEMPLATE
    html = html.replace('{{DATE_MIN}}',  data['date_min'])
    html = html.replace('{{DATE_MAX}}',  data['date_max'])
    html = html.replace('{{TOTAL}}',     f"{data['total']:,}")
    html = html.replace('{{COUNTRIES}}', str(len(data['countries'])))
    html = html.replace('{{CITIES}}',    f"{len(data['cities']):,}")
    html = html.replace('{{PLACES}}',    f"{data['unique_places_count']:,}")
    html = html.replace('{{KM}}',        f"{data['total_km']:,}")
    html = html.replace('{{UPDATED}}',   datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))
    html = html.replace('{{TRIPS}}',      str(data['trips_count']))
    _rf_ci = data.get('refurb_checkins', 0)
    _rf_pl = data.get('refurb_places', 0)
    _rf_note = (
        f'<div class="kpi-note">↺ {_rf_ci:,} reconstructed check-ins'
        f' &middot; +{_rf_pl:,} unique places</div>'
    ) if _rf_ci else ''
    html = html.replace('{{RECONSTRUCTED_NOTE}}', _rf_note)
    html = html.replace('{{STATS}}',     stats_json)
    if extra_replacements:
        for key, val in extra_replacements.items():
            html = html.replace(key, val)
    idx_path = os.path.join(out_dir, 'index.html')
    with open(idx_path, 'w', encoding='utf-8') as f: f.write(html)
    print(f"Built ->{idx_path}  ({len(html)//1024:,} KB)")

    # ── trips.html ──────────────────────────────────────────────────────────
    # The per-trip check-in lists (~18 MB of a ~21 MB page) are opened one trip
    # at a time, so they ship as trip_checkins_<id//10>.json shards fetched on
    # demand; the page inlines only trip metadata and the stats it charts.
    tck_ver, trips_inline = _write_trip_checkin_shards(trips, out_dir)
    trips_stats_json = json.dumps({k: data[k] for k in _TRIPS_STATS_KEYS if k in data},
                                  ensure_ascii=False).replace('</', '<\\/')
    trips_html = TRIPS_TEMPLATE
    trips_html = trips_html.replace('{{TRIPS_JSON}}', json.dumps(trips_inline, ensure_ascii=False).replace('</', '<\\/'))
    trips_html = trips_html.replace('{{TRIP_CK_VER}}', tck_ver)
    trips_html = trips_html.replace('{{TOTAL_TRIPS}}', str(len(trips)))
    trips_html = trips_html.replace('{{COUNTRIES}}', str(len(data['countries'])))
    trips_html = trips_html.replace('{{UPDATED}}', datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))
    trips_html = trips_html.replace('{{PIX_DIR_JSON}}', pix_dir_json)
    trips_html = trips_html.replace('{{STATS}}', trips_stats_json)
    if extra_replacements:
        for key, val in extra_replacements.items():
            trips_html = trips_html.replace(key, val)
    trips_path = os.path.join(out_dir, 'trips.html')
    with open(trips_path, 'w', encoding='utf-8') as f: f.write(trips_html)
    print(f"Built ->{trips_path}  ({len(trips_html)//1024:,} KB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build Foursquare check-in dashboard")
    parser.add_argument("--input",       default=str(_PROJECT_ROOT / "data" / "checkins.csv"),
                        help="Input CSV file (default: data/checkins.csv)")
    parser.add_argument("--config-dir",  default=str(_PROJECT_ROOT / "config"),
                        help="Directory with config JSON/YAML files (default: config/)")
    parser.add_argument("--output-dir",  default=str(_PROJECT_ROOT),
                        help="Output directory for HTML files (default: project root)")
    parser.add_argument("--home-city",   default=None,
                        help="Override home city (default: from settings.yaml, fallback Minsk)")
    parser.add_argument("--min-checkins",type=int, default=None,
                        help="Override min check-ins for a trip")
    parser.add_argument("--cat-list",    action="store_true",
                        help="Also write category_list.txt")
    parser.add_argument("--photos",      default=None,
                        help="Path to photos.json (checkin_id → [filenames]); "
                             "also infers pix/ dir as sibling. When supplied, "
                             "trip-{id}.html pages are generated in output-dir.")
    parser.add_argument("--pix-url",     default=None,
                        help="Base URL for photos (e.g. https://pub-xxx.r2.dev). "
                             "Overrides local pix/ dir resolution.")
    parser.add_argument("--ratings",     default=None,
                        help="Path to venueRatings.json (Foursquare export). "
                             "Falls back to venueRatings.json sibling of --input.")
    parser.add_argument("--lists",       default=None,
                        help="Path to lists.json (Foursquare export). "
                             "Falls back to lists.json sibling of --input.")
    parser.add_argument("--trips-out",   default="trips_meta.json",
                        help="Write slim trips metadata JSON to this path "
                             "(used by sync_to_d1.py; excludes checkins/coords arrays). "
                             "Defaults to trips_meta.json in the current directory.")
    parser.add_argument("--trip-names-healed-out", default=None,
                        help="When orphaned trip_names keys were healed (a trip start "
                             "moved), also write the healed trip_names.json here — "
                             "WITHOUT this build's auto-added names, so CI can commit "
                             "just the heal. Emits TRIP_NAMES_HEALED=<n>.")
    parser.add_argument("--travel-atlas-out", default=None,
                        help="Opt-in: also write the standalone travel-atlas journal "
                             "(scripts/gen_travel_atlas.py) to this path, built from the "
                             "same rows/stats/trips as the site. Needs --photos.")
    parser.add_argument("--routes-cache", default=None,
                        help="Path to routes_cache.json (persistent OSRM/BRouter "
                             "route-geometry cache, lives in the private data repo). "
                             "When set, trip-map segments get real street/rail paths; "
                             "omitted → routes.json is empty and the map draws "
                             "straight lines.")
    parser.add_argument("--boundaries", default=None,
                        help="Path to boundaries.json (OSM outlines of the country/city "
                             "pages, filled by fetch_boundaries.py; data repo). Without "
                             "it the pages look the outline up live in the browser.")
    parser.add_argument("--geo-context", default=None,
                        help="Path to geo_context.json (elevation, weather, admin regions; "
                             "filled by fetch_geo_context.py; data repo). Without it the "
                             "stats page skips those three views.")
    parser.add_argument("--routes-max-fetch", type=int, default=250,
                        help="Max missing routes to fetch per build (default 250); "
                             "the cache warms up over successive CI builds.")
    parser.add_argument("--routes-all-max-fetch", type=int, default=0,
                        help="Max missing routes to fetch for legs OUTSIDE trips "
                             "(every real check-in → the next; feed day routes). "
                             "Default 0 = serve only what the cache already has; the "
                             "nightly warm-routes job drains the backlog politely.")
    parser.add_argument("--allow-partial", action="store_true",
                        help="Do not exit 1 when a critical pass (a page generator, explore, "
                             "post-process, SEO) throws; the failures are still summarised.")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        log.error("Input file not found: %s", args.input)
        sys.exit(1)

    config_dir = Path(args.config_dir)
    settings   = load_settings(config_dir)
    trip_cfg   = settings.get("trip_detection", {})

    home_city     = args.home_city     or trip_cfg.get("home_city",    "Minsk")
    min_checkins  = args.min_checkins  or trip_cfg.get("min_checkins", 5)
    fs_user_id    = settings.get("dashboard", {}).get("foursquare_user_id", "")

    # Era-aware home: each home_history entry names the home BEFORE its `until`
    # date (exclusive, UTC midnight). Parse to sorted [(until_ts, city)] so
    # detect_trips can bucket pre-move check-ins (e.g. 2008 Chișinău) as home,
    # not as a phantom trip. See config/settings.yaml trip_detection.home_history.
    # home_venue_ids: venue_ids flagged as a home across any era (from each
    # home_history entry's optional `venues:`). A check-in at one is treated as
    # the homecoming by detect_trips' arrival extension regardless of category.
    # home_eras carries the SAME entries with their per-era trip rules attached
    # (air_departure / arrival_transit / arrival_neighborhoods / venues), so
    # detect_trips can branch by date instead of applying one rule to twenty
    # years. An era that sets no flags keeps the original behaviour exactly —
    # which is how the Minsk years stay frozen while the Chișinău era gets the
    # airport rules. See config/settings.yaml trip_detection.home_history.
    home_history: list[tuple[int, str]] = []
    home_venue_ids: set[str] = set()
    home_eras: list[tuple[int, dict]] = []
    for _hh in trip_cfg.get("home_history", []) or []:
        _city = str(_hh.get("city", "")).strip()
        _until = str(_hh.get("until", "")).strip()
        _era_venues: set[str] = set()
        for _hv in _hh.get("venues", []) or []:
            _hv = str(_hv).strip()
            if _hv:
                home_venue_ids.add(_hv)
                _era_venues.add(_hv)
        if not _city or not _until:
            continue
        _until_ts = int(datetime.strptime(_until, "%Y-%m-%d")
                        .replace(tzinfo=timezone.utc).timestamp())
        home_history.append((_until_ts, _city))
        home_eras.append((_until_ts, {
            "city": _city,
            "venues": _era_venues,
            "air_departure": bool(_hh.get("air_departure")),
            "arrival_transit": bool(_hh.get("arrival_transit")),
            "arrival_neighborhoods": {
                str(_n).strip() for _n in (_hh.get("arrival_neighborhoods") or []) if str(_n).strip()
            },
            "departure_ride_categories": {
                str(_c).strip() for _c in (_hh.get("departure_ride_categories") or []) if str(_c).strip()
            },
            "arrival_stop_at_home": bool(_hh.get("arrival_stop_at_home")),
            "arrival_max_city_checkins": int(_hh.get("arrival_max_city_checkins") or 0),
            "hub_categories": {
                str(_c).strip() for _c in (_hh.get("hub_categories") or []) if str(_c).strip()
            },
        }))
    home_eras.sort(key=lambda e: e[0])
    home_history.sort(key=lambda p: p[0])

    log.info("Loading mappings from %s …", config_dir)
    mappings = load_mappings(config_dir)

    log.info("Reading %s …", args.input)
    with open(args.input, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    log.info("  %d rows loaded", len(rows))

    # Merge reconstructed pre-2012 travel history (backfill.csv), if present next
    # to the input CSV. These rows are stamped source_app="refurbished" and flow
    # through the same transforms + generators as real check-ins, so every KPI /
    # story / map / trip shifts automatically. They are badged as reconstructed
    # wherever an individual check-in card renders. See scripts/build_backfill.py.
    _backfill_csv = Path(args.input).resolve().parent / "backfill.csv"
    if _backfill_csv.exists():
        with open(_backfill_csv, encoding="utf-8") as fh:
            _bf_rows = list(csv.DictReader(fh))
        # `note` is the private research trail behind a reconstructed row (sources,
        # chat quotes, who confirmed what) — it must never reach a generated page.
        for _r in _bf_rows:
            _r.pop("note", None)
        rows.extend(_bf_rows)
        rows.sort(key=lambda r: int(r.get("date") or 0))
        log.info("  + %d reconstructed row(s) from %s (%d total)",
                 len(_bf_rows), _backfill_csv.name, len(rows))

    # Blank-city inference: if the review CSV exists next to the config dir,
    # resolve blank city fields using timestamp + coordinate matching.
    review_csv = config_dir / "city_merge_normalized_review.csv"
    blank_resolver = build_blank_city_resolver(review_csv)

    rows = apply_transforms(rows, mappings, blank_city_resolver=blank_resolver)
    _home_ctry = home_countries(rows, {home_city} | {c for _, c in home_history})
    log.info("Rentals: %d apartment check-ins abroad grouped as lodging (home countries: %s)",
             pin_rentals(rows, _home_ctry), ", ".join(sorted(_home_ctry)))

    # ── Generate static feed_meta.json (replaces expensive D1 query) ─────────
    # The FR24 diary (flights.csv next to checkins.csv) says which stretches were flown;
    # everything that shows a flight reads the marks (metrics.flown).
    _metrics_flights: list[dict] = []
    _flights_csv = Path(args.input).resolve().parent / "flights.csv"
    if _flights_csv.exists():
        try:
            from flights import load_flights as _lf_metrics
            _metrics_flights = _lf_metrics(_flights_csv)
        except Exception as _mfe:
            _pass_failed("flights.csv load for metrics", _mfe)
    log.info("Flown: %d stretches between check-ins, %d flights in the diary",
             mark_flown(rows, _metrics_flights), len(_metrics_flights))
    _landed = arrivals(rows)
    generate_feed_meta(rows, args.output_dir, _landed)

    trip_names_path = config_dir / "trip_names.json"
    trip_names: dict = {}
    if trip_names_path.exists():
        with open(trip_names_path, encoding="utf-8") as fh:
            trip_names = json.load(fh)
        log.info("Loaded %d trip name override(s) from %s", len(trip_names), trip_names_path)

    trip_exclude_path = config_dir / "trip_exclude.json"
    trip_exclude: set[int] = set()
    if trip_exclude_path.exists():
        with open(trip_exclude_path, encoding="utf-8") as fh:
            trip_exclude = set(json.load(fh))
        log.info("Loaded %d trip exclusion(s) from %s", len(trip_exclude), trip_exclude_path)

    trip_end_overrides_path = config_dir / "trip_end_overrides.json"
    trip_end_overrides: dict[int, int] = {}
    if trip_end_overrides_path.exists():
        with open(trip_end_overrides_path, encoding="utf-8") as fh:
            trip_end_overrides = {int(k): v for k, v in json.load(fh).items()}
        log.info("Loaded %d trip end override(s) from %s", len(trip_end_overrides), trip_end_overrides_path)

    trip_start_overrides_path = config_dir / "trip_start_overrides.json"
    trip_start_overrides: dict[int, int] = {}
    if trip_start_overrides_path.exists():
        with open(trip_start_overrides_path, encoding="utf-8") as fh:
            trip_start_overrides = {int(k): v for k, v in json.load(fh).items()}
        log.info("Loaded %d trip start override(s) from %s", len(trip_start_overrides), trip_start_overrides_path)

    trip_tags_path = config_dir / "trip_tags.json"
    trip_tags: dict[int, list[str]] = {}
    if trip_tags_path.exists():
        with open(trip_tags_path, encoding="utf-8") as fh:
            trip_tags = {int(k): v for k, v in json.load(fh).items()}
        log.info("Loaded %d trip tag(s) from %s", len(trip_tags), trip_tags_path)

    nc_yr_overrides: dict[str, int] = {
        str(k): int(v)
        for k, v in settings.get("new_country_year_overrides", {}).items()
    }

    log.info("Computing metrics (home=%s, min_checkins=%d) …", home_city, min_checkins)
    _name_report: dict = {}
    data, trips = process(rows, mappings, home_city=home_city, min_trip_checkins=min_checkins, trip_names=trip_names, trip_exclude=trip_exclude, trip_end_overrides=trip_end_overrides, trip_start_overrides=trip_start_overrides, trip_tags=trip_tags, new_country_year_overrides=nc_yr_overrides, flights=_metrics_flights, home_history=home_history, home_venue_ids=home_venue_ids, home_eras=home_eras, trip_name_report=_name_report)
    try:
        data["milestones"] = compute_milestones(rows, data.get("daily_max_km"))
    except Exception as _mse:
        _pass_failed("milestones", _mse)
    try:
        data["coverage"] = compute_coverage(rows, home_city, home_history)
    except Exception as _cve:
        _pass_failed("coverage", _cve)
    _scrobbles: list = []
    try:
        # Default: the data repo's file beside --input — every workflow that builds
        # (recheck-enrich, photos, ratings…) gets the weather/heights cards, not
        # only the ones that remember the flag.
        _geo_path = Path(args.geo_context) if args.geo_context else _beside_input(args, "geo_context.json")
        from fetch_geo_context import load_geo   # + region_shapes.json beside it
        _geo = load_geo(_geo_path) if _geo_path and _geo_path.exists() else {}
        try:
            from culture_sources import load_scrobbles
            _scrobbles = load_scrobbles(Path(args.input).resolve().parent / "lastfm")
        except Exception as _sce:
            log.info("no Last.fm layer for the soundtrack of places: %s", _sce)
        # Closed places: the check-in venues' own flag (fetch_checkins.py → venue_closed.json)
        # plus the tips on venues already known closed.
        _closed = load_closed(_beside_input(args, "venue_closed.json"),
                              Path(args.tips) if getattr(args, "tips", None) else _beside_input(args, "tips.json"))
        data["explore"] = compute_explore(rows, config_dir, _geo, trips, home_city, home_history,
                                          scrobbles=_scrobbles, closed=_closed)
        # The history player's points are their own lazily fetched file.
        _hist = data["explore"].pop("history", None)
        if _hist:
            Path(args.output_dir).mkdir(parents=True, exist_ok=True)
            (Path(args.output_dir) / "history-points.json").write_text(
                json.dumps(_hist, separators=(",", ":")), encoding="utf-8")
            data["explore"]["history_n"] = len(_hist["p"])
        # Companions page reads it (whitelisted in gen_companions.SOCIAL_KEYS), not stats.
        data["companion_reach"] = data["explore"].pop("companion_reach", [])
        # Height of every trip check-in: the trip modal draws its elevation profile.
        _elev = _geo.get("elevation") or {}
        _pins = {k for k in json.loads((Path(config_dir) / "summit_pins.json").read_text(encoding="utf-8"))
                 if not k.startswith("_")} if (Path(config_dir) / "summit_pins.json").exists() else set()
        for _t in trips if _elev else []:
            for _c in _t.get("checkins") or []:
                if _c.get("venue_id") in _pins:
                    continue                 # a summit seen from below is not where you stood
                try:
                    _m = _elev.get(f"{float(_c['lat']):.3f},{float(_c['lng']):.3f}")
                except (KeyError, TypeError, ValueError):
                    _m = None
                if _m is not None:
                    _c["elev"] = _m
        log.info("explore: %s", ", ".join(sorted(data["explore"])))
        from metrics.explore import region_map
        _rmap = region_map(data["explore"].get("regions"), _geo.get("region_shapes"))
        if _rmap:
            Path(args.output_dir).mkdir(parents=True, exist_ok=True)
            (Path(args.output_dir) / "regions-map.json").write_text(
                json.dumps(_rmap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            data["explore"]["regions"]["map"] = len(_rmap["features"])
    except Exception as _exe:
        _pass_failed("explore", _exe, critical=True)

    # ── trip_names.json self-heal (see metrics/trip_names.py) ─────────────────
    # detect_trips already rendered the healed names; here the heal is logged,
    # adopted for the auto-populate write below, and — for CI — written on its
    # own (no auto-added names) so only the heal itself gets committed.
    _heal = _name_report.get("heal")
    _healed_n = 0
    if _heal is not None:
        from metrics.trip_names import describe as _describe_heal
        for _line in _describe_heal(_heal):
            log.warning("trip_names: %s", _line)
        _healed_n = _heal.changed
        if _healed_n:
            trip_names = dict(_heal.names)
            if args.trip_names_healed_out:
                Path(args.trip_names_healed_out).write_text(json.dumps(
                    dict(sorted(trip_names.items(), key=lambda kv: int(kv[0]))),
                    ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"TRIP_NAMES_HEALED={_healed_n}")
    print(f"TRIP_NAMES_SUSPICIOUS={len(_heal.suspicious) if _heal else 0}")
    _gho = os.environ.get("GITHUB_OUTPUT")
    if _gho:
        with open(_gho, "a", encoding="utf-8") as _fh:
            _fh.write(f"TRIP_NAMES_HEALED={_healed_n}\n")
            _fh.write(f"TRIP_NAMES_SUSPICIOUS={len(_heal.suspicious) if _heal else 0}\n")

    # ── Flights: parse FR24 flight-diary CSV if present ─────────────────────
    # data/flights.csv lives next to checkins.csv in the private data repo.
    flights_path = Path(args.input).resolve().parent / "flights.csv"
    flight_matches: dict[str, dict] = {}
    if flights_path.exists():
        try:
            from flights import (
                load_flights, build_iata_coords, match_to_checkins, summarise as _flights_summary,
            )
            _fl = load_flights(flights_path)
            _iata = build_iata_coords(rows, _fl)
            flight_matches = match_to_checkins(_fl, rows, _iata)
            data["flight_history"] = _flights_summary(_fl, _iata)
            data["flight_matches"] = flight_matches    # checkin_id → flight info
            log.info("Flights: %d parsed | %d IATA airports resolved | %d check-ins matched",
                     len(_fl), len(_iata), len(flight_matches))
        except Exception as _fe:
            _pass_failed("flights.csv load", _fe)
    else:
        log.info("No flights.csv at %s — Flight History card will be hidden", flights_path)

    # Enrich the metrics.recent[] list with matched flight info so the index
    # recent strip can show "✈ PC842 MSQ→IST · A320" inline.
    if flight_matches:
        for r in data.get("recent", []):
            cid = r.get("checkin_id", "")
            if cid in flight_matches:
                r["flight"] = flight_matches[cid]

    # Build a recent-flights list for the index "Recent Flights" cards strip.
    # Re-parse flights here (cheap — ~127 rows) so build.py owns the recent
    # subset shape; the full history is already on the stats page.
    data["flights_recent"] = []
    if flights_path.exists():
        try:
            from flights import load_flights as _load_flights
            _all_fl = _load_flights(flights_path)
            data["flights_recent"] = list(reversed(_all_fl))[:15]   # newest first
        except Exception:
            pass

    # ── Auto-populate trip_names.json with new trips ──────────────────────────
    # Any trip whose _name_ts is not yet in trip_names.json gets added with its
    # auto-generated name + inferred transport icon.
    # The airport family below matters because Foursquare almost never emits the
    # bare "Airport" category — 28 of ~1000 airport check-ins carry it, Chișinău's
    # RMO none at all ("International Airport"). Without these every flight out
    # of Chișinău got the 🚗 fallback, and flight trips had to be fixed to ✈️ by
    # hand in trip_names.json. Only NEW trips are affected: an existing entry
    # that already has an icon is never rewritten (see _needs_update).
    _ICON_MAP = {
        "Airport":                "✈️",
        "International Airport":  "✈️",
        "Airport Terminal":       "✈️",
        "Airport Gate":           "✈️",
        "Airport Service":        "✈️",
        "Airport Lounge":         "✈️",
        "Airport Ticket Counter": "✈️",
        "Airport Tram Station":   "✈️",
        "Baggage Claim":          "✈️",
        "Plane":                  "✈️",
        "Light Rail Station":     "✈️",
        "Rail Station":       "🚂",
        "Train Station":      "🚂",
        "Bus Station":        "🚌",
        "Bus Terminal":       "🚌",
        "Ferry Terminal":     "⛴️",
        "Fuel Station":       "🚗",
        "Gas Station":        "🚗",
        "Parking":            "🚗",
    }
    _ICON_PRIORITY = {"✈️": 4, "🚂": 3, "⛴️": 2, "🚌": 1, "🚗": 0}

    def _infer_icon(trip: dict) -> str:
        checkins = trip.get("checkins", [])
        # A flight anywhere in the trip wins — the mode that took you furthest.
        # Only a real flight counts: an airport visit (seeing someone off) does
        # not, and it never earns ✈️ from the probe below either.
        if checkins and flew(_landed, int(checkins[0]["ts"]) - 1, int(checkins[-1]["ts"])):
            return "✈️"
        # Probe first 5 and last 5 check-ins — transport hubs appended by extension
        probe = checkins[:5] + checkins[-5:]
        best = ""
        for ci in probe:
            icon = _ICON_MAP.get(ci.get("category", ""), "")
            if icon == "✈️":
                continue
            if icon and _ICON_PRIORITY.get(icon, -1) > _ICON_PRIORITY.get(best, -1):
                best = icon
        return best

    _ALL_ICONS = {'✈️', '🚂', '🚌', '🚗', '⛺', '🛁', '⛴️'}

    def _base_name(name: str) -> str:
        """Strip any trailing transport icon we may have previously appended."""
        for icon in _ALL_ICONS:
            if name.endswith(" " + icon):
                return name[: -len(icon) - 1]
        return name

    def _name_with_icon(t: dict) -> str:
        # Bicycle trips: template already shows 🚲 badge — no name icon needed.
        if "bicycle" in t.get("tags", []):
            return _base_name(t["name"])
        icon = _infer_icon(t) or "🚗"
        return f"{_base_name(t['name'])} {icon}"

    def _needs_update(ts_key: str, t: dict) -> bool:
        if ts_key not in trip_names:
            return True
        existing = trip_names[ts_key]
        has_icon = any(icon in existing for icon in _ALL_ICONS)
        is_bicycle = "bicycle" in t.get("tags", [])
        # Bicycle trip with a transport icon → strip it
        # Non-bicycle trip missing an icon → add one
        return (is_bicycle and has_icon) or (not is_bicycle and not has_icon)

    new_name_entries = {
        str(t["_name_ts"]): _name_with_icon(t)
        for t in trips
        if _needs_update(str(t["_name_ts"]), t)
    }
    if new_name_entries or _healed_n:
        trip_names.update(new_name_entries)
        trip_names_sorted = dict(sorted(trip_names.items(), key=lambda kv: int(kv[0])))
        trip_names_path.write_text(
            json.dumps(trip_names_sorted, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log.info(
            "Auto-added %d new trip(s) to %s: %s",
            len(new_name_entries),
            trip_names_path,
            ", ".join(f"{k}={v!r}" for k, v in new_name_entries.items()),
        )
        # Patch the in-memory trips list so the HTML reflects the updated names.
        for t in trips:
            ts_key = str(t["_name_ts"])
            if ts_key in new_name_entries:
                t["name"] = new_name_entries[ts_key]

    # ── Write slim trips metadata JSON (for D1 sync) ─────────────────────────
    if args.trips_out:
        _slim_trips = []
        for t in trips:
            _slim_trips.append({
                "id":            t["id"],
                "name":          t["name"],
                "start_date":    t["start_date"],
                "end_date":      t["end_date"],
                "start_ts":      t["start_ts"],
                "start_year":    t["start_year"],
                "duration":      t["duration"],
                "checkin_count": t["checkin_count"],
                "unique_places": t["unique_places"],
                "countries":     t["countries"],
                "cities":        t["cities"],
                "tags":          t.get("tags", []),
                "top_cats":      t.get("top_cats", []),
            })
        Path(args.trips_out).write_text(
            json.dumps(_slim_trips, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log.info("Wrote slim trips metadata → %s  (%d trips)", args.trips_out, len(_slim_trips))

    # ── Likes on check-ins (checkin_likes.json, written by fetch_checkins.py next to
    #    the CSV): checkin_id → {"n": count, "by": [[user_id, name], …]} ──
    _checkin_likes: dict = {}
    _likes_path = Path(args.input).resolve().parent / "checkin_likes.json"
    if _likes_path.exists():
        try:
            _checkin_likes = json.loads(_likes_path.read_text(encoding="utf-8"))
            log.info("Check-in likes: %d liked check-ins", len(_checkin_likes))
        except (OSError, ValueError) as _lke:
            log.warning("checkin_likes.json unreadable: %s", _lke)

    # ── Patch trips with photos per check-in from photos.json (if provided) ──
    _photos_by_checkin: dict = {}
    _pix_dir_uri: str = ""
    if args.photos and Path(args.photos).exists():
        _photos_by_checkin = json.loads(Path(args.photos).read_text(encoding="utf-8"))
        if args.pix_url:
            _pix_dir_uri = args.pix_url.rstrip("/")
        else:
            _pix_dir = Path(args.photos).parent / "pix"
            _pix_dir_uri = _pix_dir.as_uri() if _pix_dir.is_dir() else Path(args.photos).parent.as_uri() + "/pix"
        for t in trips:
            for c in t.get("checkins", []):
                cid = c.get("checkin_id", "")
                c["photos"] = _photos_by_checkin.get(cid, [])
            t["photo_count"] = sum(len(c.get("photos", [])) for c in t.get("checkins", []))
        # Then & now (stats): one place photographed years apart.
        try:
            from metrics.explore import _skip_cats, _localise as _lc, _f as _ff
            from metrics.horizons import then_now as _then_now
            from metrics.trips import _parse_ts as _pt

            def _stamp(r):
                d = _pt(r)
                la, ln = _ff(r.get("lat")), _ff(r.get("lng"))
                return _lc(d, la, ln, r.get("country", "")) if d and la is not None and ln is not None else d
            _tn = _then_now(rows, _photos_by_checkin, _stamp, _skip_cats(Path(config_dir)))
            if _tn and isinstance(data.get("explore"), dict):
                for _x in _tn:
                    for _k in ("a", "b"):
                        _x[_k]["url"] = _pix_dir_uri + "/" + _x[_k]["src"]
                        _x[_k]["thumb"] = _pix_dir_uri + "/t/" + _x[_k]["src"]
                data["explore"]["then_now"] = _tn
        except Exception as _tne:
            _pass_failed("then_now", _tne)

    # ── Per-segment transport modes (trips map + feed) ───────────────────────
    # Attach checkin["m"] (arrival-mode char) to every trip check-in before
    # the TRIPS_JSON dump.  Rule cascade + a Naive Bayes layer re-trained on
    # this build's own rule-anchored segments (see scripts/transport_mode.py).
    try:
        import transport_mode as _tm
        _tm_bikes = ["bicycle" in t.get("tags", []) for t in trips]
        _tm_model = _tm.train_model(
            [t.get("checkins", []) for t in trips], _landed, _tm_bikes)
        from collections import Counter as _Counter
        _tm_counts = _Counter()
        for t, _bike in zip(trips, _tm_bikes):
            _modes = _tm.classify_segments(
                t.get("checkins", []), _landed, bike=_bike, model=_tm_model)
            for c, m in zip(t.get("checkins", []), _modes):
                if m:
                    c["m"] = m
                    _tm_counts[m] += 1
        log.info("Transport modes tagged: %s (NB layer: %s)",
                 dict(_tm_counts.most_common()),
                 "self-trained" if _tm_model else "fallback to bands")
    except Exception as _tme:
        _pass_failed("transport-mode classification", _tme)

    # ── GPS-like route geometry for trip-map segments + feed day legs ─────────
    # Fetch real street/rail paths (FOSSGIS OSRM + BRouter) for mode-tagged
    # segments, served from a persistent cache in the private data repo.
    # Everything lands in routes_m_<YYYY-MM>.json shards; routes_months.json is
    # ALWAYS written (empty when --routes-cache is unset) so the pages' fetch
    # never 404s. (A single routes.json, 2.5 MB, was dropped 2026-10-26.)
    _routes: dict = {}
    _all_routes: dict = {}
    if args.routes_cache:
        try:
            import route_paths as _rp
            _rc = _rp.RouteCache(args.routes_cache)
            _routes = _rp.attach_routes(trips, _rc, max_fetch=args.routes_max_fetch)
            # Every leg between two consecutive REAL check-ins (reconstructed rf* rows
            # have approximate places and times — they stay straight chords), for the
            # feed's day routes. Same cache, so a leg a trip already routed is free;
            # the backlog is spent newest-first, at most one request a second — the
            # OSRM/BRouter community servers ask for about that.
            _real = sorted(({"ts": int(r.get("date") or 0), "lat": r.get("lat"), "lng": r.get("lng"),
                             "category": r.get("category", "")}
                            for r in rows
                            if not str(r.get("checkin_id") or "").startswith("rf") and r.get("date")),
                           key=lambda c: c["ts"])
            try:
                _modes_all = _tm.classify_segments(_real, _landed, model=_tm_model)
            except Exception:
                _modes_all = [""] * len(_real)
            for _c, _m in zip(_real, _modes_all):
                if _m:
                    _c["m"] = _m
            _all_routes = _rp.attach_routes([{"checkins": _real}], _rc,
                                            max_fetch=args.routes_all_max_fetch,
                                            workers=2, sleep_s=0, min_interval_s=1.0)
            _rc.save()
            log.info("Route geometry: %d trip segments + %d check-in legs routed (cache %s: %d entries)",
                     len(_routes), len(_all_routes), args.routes_cache, len(_rc.data))
        except Exception as _rpe:
            _pass_failed("route-geometry attachment", _rpe)
    os.makedirs(args.output_dir, exist_ok=True)
    # Feed day routes, one shard per UTC month of the leg's arrival:
    # routes_m_<YYYY-MM>.json  {"tsA-tsB": [polyline5, km]}; the feed fetches the
    # month(s) of the day it draws. Stale shards are removed first.
    import glob as _glob
    for _stale in _glob.glob(os.path.join(args.output_dir, "routes_m_*.json")):
        os.remove(_stale)
    _by_month: dict = {}
    for _k, _v in _all_routes.items():
        _ym = datetime.fromtimestamp(int(_k.split("-")[1]), tz=timezone.utc).strftime("%Y-%m")
        _by_month.setdefault(_ym, {})[_k] = _v
    # The trip segments go into the same shards, so trips.html and the feed fetch
    # only the months they draw instead of all of routes.json (~2.5 MB).
    for _k, _v in _routes.items():
        _ym = datetime.fromtimestamp(int(_k.split("-")[1]), tz=timezone.utc).strftime("%Y-%m")
        _by_month.setdefault(_ym, {})[_k] = _v
    for _ym, _part in _by_month.items():
        Path(os.path.join(args.output_dir, f"routes_m_{_ym}.json")).write_text(
            json.dumps(_part, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    Path(os.path.join(args.output_dir, "routes_months.json")).write_text(
        json.dumps(sorted(_by_month)), encoding="utf-8")

    # ── Load tips for recent section ─────────────────────────────────────────
    # Resolve tips.json next to the input CSV so CI (private-data/checkins.csv →
    # private-data/tips.json) and local (data/checkins.csv → data/tips.json) both work.
    tips_path = Path(args.input).resolve().parent / "tips.json"
    tips_recent_json = '{"total":0,"items":[]}'
    all_tips: list = []
    if tips_path.exists():
        # Import CTRY_NORM from gen_tips for country-name normalisation
        try:
            from gen_tips import CTRY_NORM as _CTRY_NORM
        except ImportError:
            _CTRY_NORM = {}
        _city_merge = mappings.get("city_merge", {})

        all_tips = json.loads(tips_path.read_text(encoding="utf-8"))
        all_tips.sort(key=lambda t: -t.get("ts", 0))
        _place_tips(all_tips, rows)
        recent30 = []
        for t in all_tips[:30]:
            ts = t.get("ts", 0)
            date_str = ""
            if ts:
                date_str = _local_dt(ts, t.get("lat"), t.get("lng"), t.get("country")).strftime("%d %b %Y")
            raw_country = t.get("country") or ""
            raw_city = t.get("city") or ""
            nc = _CTRY_NORM.get(raw_country, raw_country)
            nci = _city_merge.get(raw_city, raw_city)
            recent30.append({
                "id":          t.get("id", ""),
                "ts":          ts,
                "date":        date_str,
                "text":        t.get("text", ""),
                "venue":       t.get("venue", ""),
                "venue_id":    t.get("venue_id", ""),
                "city":        raw_city,
                "country":     raw_country,
                "nc":          nc,
                "nci":         nci,
                "category":    t.get("category", ""),
                "agree_count": t.get("agree_count", 0),
                "closed":      bool(t.get("closed", False)),
                "photo":       (_pix_dir_uri + "/" + t["photo"]) if t.get("photo") and _pix_dir_uri else "",
            })
        tips_recent_json = json.dumps(
            {"total": len(all_tips), "items": recent30},
            ensure_ascii=False
        ).replace("</", "<\\/")
        log.info("Loaded %d tips (recent %d) from %s", len(all_tips), len(recent30), tips_path)

    tips_count = len(all_tips)

    # ── Build per-venue metadata from checkins (first & last visit per venue) ──
    # Used by both ratings and lists loading blocks below.
    _venue_meta: dict = {}
    for r in sorted(rows, key=lambda x: int(x.get("date", 0) or 0)):
        vid = r.get("venue_id", "").strip()
        if not vid:
            continue
        _ts = int(r.get("date", 0) or 0)
        _first_ts = _venue_meta[vid]["first_ts"] if vid in _venue_meta else _ts
        _day = _row_local(r).strftime("%d %b %Y") if _ts else ""
        _venue_meta[vid] = {
            "city":     venue_city(r),
            "cityless": cityless(r),
            "country":  r.get("country", ""),
            "category": r.get("category", ""),
            "lat":      r.get("lat", ""),
            "lng":      r.get("lng", ""),
            "last_ts":  _ts,
            "first_ts": _first_ts,
            "last_d":   _day,
            "first_d":  _venue_meta[vid]["first_d"] if vid in _venue_meta else _day,
        }

    # Closed venues: the same set the stats "Gone" card counts (closed_marks.load_closed)
    _closed_venues = load_closed(_beside_input(args, "venue_closed.json"), tips_path)
    # Foursquare's own ratings (import_venue_scores.py): {venue_id: rating}
    _scores = load_scores(_beside_input(args, "venue_scores.json"))

    # ── Load venue ratings for index.html feed and ratings.html ──────────────
    ratings_path = Path(args.ratings) if args.ratings else Path(args.input).resolve().parent / "venueRatings.json"
    ratings_recent_json = "[]"
    ratings_counts_json = '{"likes":0,"neutral":0,"dislikes":0}'
    _all_ratings: dict = {"venueLikes": [], "venueOkays": [], "venueDislikes": []}
    if ratings_path.exists():
        _all_ratings = json.loads(ratings_path.read_text(encoding="utf-8"))

        def _enrich(entries: list, rating: str) -> list:
            result = []
            for i, e in enumerate(entries):
                vid = e.get("id", "").strip()
                if not vid:
                    continue
                meta = _venue_meta.get(vid, {})
                raw_country = meta.get("country", "")
                raw_city = meta.get("city", "")
                nc  = _CTRY_NORM.get(raw_country, raw_country)
                nci = _city_merge.get(raw_city, raw_city)
                last_ts = meta.get("last_ts", 0)
                date_str = meta.get("last_d", "")
                created_at = int(e.get("createdAt") or 0) or int(meta.get("first_ts") or 0)
                result.append({
                    "id":         vid,
                    "name":       e.get("name", ""),
                    "url":        e.get("url", ""),
                    "rating":     rating,
                    "city":       raw_city,
                    "country":    raw_country,
                    "nc":         nc,
                    "nci":        nci,
                    "category":   meta.get("category", ""),
                    "lat":        meta.get("lat", ""),
                    "lng":        meta.get("lng", ""),
                    "last_ts":    last_ts,
                    "last_date":  date_str,
                    "closed":     vid in _closed_venues,
                    "fr":         _scores.get(vid),
                    "rate_idx":   i,
                    "created_at": created_at,
                })
            # The list is newest like first but carries no dates: the year is worked out
            # from the order. "Okay" is not kept in order, so it has none.
            if rating != "neutral":
                from metrics.pages import like_years
                _firsts = [(x["created_at"], _local_dt(x["created_at"], x["lat"], x["lng"], x["country"]).year
                            if x["created_at"] else 0) for x in result]
                for x, _ly in zip(result, like_years(_firsts), strict=True):
                    x["like_year"] = _ly
            # Preserve the source list order (rate_idx = position in venueRatings.json).
            # For API-fetched items this IS the exact chronological like order
            # (index 0 = most recently liked). created_at = the first visit.
            result.sort(key=lambda x: x["rate_idx"])
            return result

        _likes    = _enrich(_all_ratings.get("venueLikes",   []), "like")
        _neutral  = _enrich(_all_ratings.get("venueOkays",   []), "neutral")
        _dislikes = _enrich(_all_ratings.get("venueDislikes",[]), "dislike")

        ratings_counts_json = json.dumps({
            "likes":   len(_likes),
            "neutral": len(_neutral),
            "dislikes": len(_dislikes),
        })
        ratings_recent_json = json.dumps(_likes[:30], ensure_ascii=False).replace("</", "<\\/")
        log.info("Loaded ratings: %d likes, %d neutral, %d dislikes",
                 len(_likes), len(_neutral), len(_dislikes))
    else:
        _likes = _neutral = _dislikes = []

    # ── Collections and habits: stats cards, "Who reigned" (life), next round number (index) ──
    _reign: dict = {}
    _hidden = settings.get("hidden_cards") or []
    try:
        from metrics.portrait import compute_portrait, round_number
        _portrait = compute_portrait(rows, config_dir, _all_ratings, _scores, home_venue_ids, _hidden)
        _reign = _portrait.pop("reign", {})
        data.setdefault("explore", {}).update(_portrait)
        data["next_round"] = {} if "next_round" in _hidden else round_number(rows)
    except Exception as _pte:
        _pass_failed("portrait", _pte, critical=True)

    # ── stats.html: race of the years, week by the hour, cities by year ──
    try:
        from metrics.patterns import compute_patterns
        data["patterns"] = compute_patterns(rows, data["heatmap"], home_city, home_history, _hidden)
    except Exception as _pne:
        _pass_failed("patterns", _pne, critical=True)

    # ── Compute total photo count and recent 30 photos for index.html ─────────
    tip_photo_count = sum(1 for t in all_tips if t.get("photo")) if _pix_dir_uri else 0
    total_photos = (sum(len(v) for v in _photos_by_checkin.values()) if _photos_by_checkin else 0) + tip_photo_count
    recent_photos_json = "[]"
    if _photos_by_checkin and _pix_dir_uri:
        _photo_rows = [
            (r, _photos_by_checkin[r.get("checkin_id", "")])
            for r in rows
            if r.get("checkin_id", "") in _photos_by_checkin
            and _photos_by_checkin[r.get("checkin_id", "")]
        ]
        _photo_rows.sort(key=lambda x: -int(x[0].get("date", 0) or 0))
        _recent_photos = []
        for _r, _photos in _photo_rows[:30]:
            _ts = int(_r.get("date", 0) or 0)
            _date_str = ""
            if _ts:
                _date_str = _row_local(_r).strftime("%d %b %Y")
            _recent_photos.append({
                "srcs":     [_pix_dir_uri + "/" + f for f in _photos],
                "venue":    _r.get("venue", ""),
                "venue_id": _r.get("venue_id", ""),
                "city":     _r.get("city", ""),
                "date":     _date_str,
            })
        recent_photos_json = json.dumps(_recent_photos, ensure_ascii=False).replace("</", "<\\/")

    # ── Load lists.json for lists.html ───────────────────────────────────────
    lists_path = Path(args.lists) if args.lists else Path(args.input).resolve().parent / "lists.json"
    _lists_data_json = "[]"
    _lists_extra: dict = {}
    _lists_countries: set[str] = set()
    if lists_path.exists():
        try:
            _raw_lists = json.loads(lists_path.read_text(encoding="utf-8"))
            _raw_items = _raw_lists if isinstance(_raw_lists, list) else _raw_lists.get("items", [])
            # Build rating lookup: venue_id → rating string
            _rating_lookup: dict = {}
            for _rv in _all_ratings.get("venueLikes",   []):
                if _rv.get("id"): _rating_lookup[_rv["id"]] = "like"
            for _rv in _all_ratings.get("venueOkays",   []):
                if _rv.get("id"): _rating_lookup[_rv["id"]] = "neutral"
            for _rv in _all_ratings.get("venueDislikes",[]):
                if _rv.get("id"): _rating_lookup[_rv["id"]] = "dislike"
            # Build visited set: venue_ids that appear in checkins
            _visited_vids: set = {r.get("venue_id","").strip() for r in rows if r.get("venue_id","").strip()}
            _lists_out = []
            for lst in _raw_items:
                _photo = lst.get("photo") or {}
                _cover = ""
                if _photo.get("prefix") and _photo.get("suffix"):
                    _cover = _photo["prefix"] + "100x100" + _photo["suffix"]
                _list_items = (lst.get("listItems") or {}).get("items") or []
                _venues_out = []
                for li in _list_items:
                    _v = li.get("venue") or {}
                    _vid = str(_v.get("id") or "").strip()
                    if not _vid:
                        continue
                    _meta = _venue_meta.get(_vid, {})
                    _vloc = _v.get("location") or {}
                    _raw_country = _meta.get("country", "") or (_vloc.get("country") or "").strip()
                    _raw_city    = "" if _meta.get("cityless") else _meta.get("city", "") or _vloc.get("city", "")
                    _nc  = _CTRY_NORM.get(_raw_country, _raw_country)
                    _nci = _city_merge.get(_raw_city, _raw_city)
                    _last_ts  = _meta.get("last_ts", 0)
                    _first_ts = _meta.get("first_ts", 0)
                    _ld = _meta.get("first_d", "")
                    _vout: dict = {"id": _vid, "n": (_v.get("name") or "").strip()}
                    _u = (_v.get("canonicalUrl") or "").strip()
                    if _u: _vout["u"] = _u
                    _cat = _meta.get("category", "")
                    if not _cat:
                        _vcats = _v.get("categories") or []
                        if _vcats:
                            _cat = ((_vcats[0].get("name") or "").strip())
                    if _cat: _vout["cat"] = _cat
                    _lat = _meta.get("lat", "") or str(_vloc.get("lat", "") or "")
                    _lng = _meta.get("lng", "") or str(_vloc.get("lng", "") or "")
                    if _lat: _vout["lat"] = _lat
                    if _lng: _vout["lng"] = _lng
                    if _last_ts: _vout["lts"] = _last_ts
                    if _ld: _vout["ld"] = _ld
                    if _vid in _closed_venues: _vout["cl"] = True
                    if _vid in _scores: _vout["fr"] = _scores[_vid]
                    _r = _rating_lookup.get(_vid)
                    if _r: _vout["r"] = _r
                    _nc_val = _nc or _raw_country
                    _nci_val = _nci or _raw_city
                    if _nc_val: _vout["nc"] = _nc_val
                    if _nci_val: _vout["nci"] = _nci_val
                    if _raw_city: _vout["city"] = _raw_city
                    if _raw_country: _vout["country"] = _raw_country
                    _vout["visited"] = _vid in _visited_vids
                    _venues_out.append(_vout)
                _upd_raw = lst.get("updatedAt") or 0
                try:
                    _upd_ts = int(_upd_raw)
                except (ValueError, TypeError):
                    try:
                        from datetime import datetime as _dt2
                        _upd_ts = int(_dt2.fromisoformat(str(_upd_raw).replace("Z","")).timestamp())
                    except Exception:
                        _upd_ts = 0
                _lists_out.append({
                    "id":       str(lst.get("id") or ""),
                    "name":     (lst.get("name") or "").strip(),
                    "url":      (lst.get("canonicalUrl") or "").strip(),
                    "cover":    _cover,
                    "count":    len(_venues_out),
                    "venues":   _venues_out,
                    "updatedAt": _upd_ts,
                })
            # Each list's venues go to their own file, fetched when the list opens; the
            # page keeps only what the cover grid needs (visited, top country, last visit).
            import hashlib as _hl
            from collections import Counter as _LCounter
            from metrics.pages import lists_left, saved_nearby
            _lists_extra = {"left": lists_left(_lists_out), "near": saved_nearby(_lists_out, rows)}
            Path(args.output_dir).mkdir(parents=True, exist_ok=True)
            for _stale in Path(args.output_dir).glob("list_venues_*.json"):
                _stale.unlink()
            for _l in _lists_out:
                _vs: list[dict] = _l.pop("venues")  # type: ignore[assignment]
                _ct = _LCounter(v.get("nc") or v.get("country") for v in _vs if (v.get("nc") or v.get("country")))
                _lists_countries |= {str(c) for c in _ct}
                _l["nv"] = sum(1 for v in _vs if v.get("visited"))
                _l["ctop"] = _ct.most_common(1)[0][0] if _ct else ""
                _l["lts"] = max((v.get("lts") or 0 for v in _vs), default=0)
                _vj = json.dumps(_vs, ensure_ascii=False, separators=(",", ":"))
                _lslug = "".join(ch for ch in str(_l["id"]) if ch.isalnum()) or _hl.md5(str(_l["name"]).encode()).hexdigest()[:12]
                (Path(args.output_dir) / f"list_venues_{_lslug}.json").write_text(_vj, encoding="utf-8")
                _l["vf"] = f"/list_venues_{_lslug}.json?v={_hl.md5(_vj.encode()).hexdigest()[:10]}"
            _lists_data_json = json.dumps(_lists_out, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
            log.info("Loaded %d lists from %s", len(_lists_out), lists_path)
        except Exception as _le:
            _pass_failed("lists.json load", _le)
    else:
        log.info("lists.json not found at %s — skipping lists.html", lists_path)

    # ── Load checkins_anomalies.json (generated by fetch_checkins.py) ────────────
    _anomalies_path = Path(args.input).resolve().parent / "checkins_anomalies.json"
    _anomalies_html = ""
    if _anomalies_path.exists():
        try:
            _anom = json.loads(_anomalies_path.read_text(encoding="utf-8"))
            # Use _meta counts (set by fetch_checkins.py at write time) — more reliable
            # than len() which includes stale historical accumulations in "missing".
            _meta = _anom.get("_meta", {})
            _n_dup = _meta.get("duplicates_count", len(_anom.get("duplicates", [])))
            # "missing" is a historical accumulator (grows unboundedly as check-ins age
            # off the API). Don't surface it in the widget — it's not actionable.
            if _n_dup:
                _anomalies_html = (
                    '<div id="anomaly-widget" style="display:flex;gap:12px;align-items:center;'
                    'padding:6px 14px;border-radius:8px;background:rgba(244,131,31,.08);'
                    'border:1px solid rgba(244,131,31,.25);font-family:\'DM Mono\',monospace;'
                    'font-size:.65rem;flex-wrap:wrap;">'
                    f'<span title="Check-in ids stored on more than one CSV row" style="color:#f4831f">'
                    f'⚠ {_n_dup} duplicate check-in{"s" if _n_dup != 1 else ""}</span>'
                    '</div>'
                )
                log.info("Anomalies: %d duplicate pair(s)", _n_dup)
        except Exception as _ae:
            _pass_failed("anomalies", _ae)

    # ── Extract shouts, then merge per-check-in comment threads ─────────────────
    # comments.json (reply threads under check-ins, distinct from shouts) lives
    # next to checkins.csv. The merged list (shouts + comment-only check-ins,
    # sorted newest-first, threads attached) feeds BOTH the shouts page and the
    # index recent-strip so comments interleave with shouts by date.
    from metrics import shout_records as _shout_records
    from metrics import merge_comments_into_shouts as _merge_comments
    all_shouts = _shout_records(rows)

    _comments_path = Path(args.input).resolve().parent / "comments.json"
    _comments_map: dict = {}
    if _comments_path.exists():
        try:
            _comments_map = json.loads(
                _comments_path.read_text(encoding="utf-8")
            ).get("comments", {}) or {}
        except Exception as _ce:  # noqa: BLE001
            _pass_failed(f"comments ({_comments_path.name})", _ce)
    shouts_for_page = _merge_comments(all_shouts, rows, _comments_map)
    _n_threads = sum(1 for s in shouts_for_page if s.get("comments"))
    log.info("Shouts page: %d entr(y/ies), %d with comment threads (%d comment-only)",
             len(shouts_for_page), _n_threads, len(shouts_for_page) - len(all_shouts))

    # Comment tallies (mine vs others) across every thread — surfaced in the index
    # strip subtitle and the shouts-page insight. "Mine" = comment author matches
    # our Foursquare user id; everything else is a friend's reply.
    _cmt_total = _cmt_mine = _cmt_threads = 0
    for _s in shouts_for_page:
        _cl = _s.get("comments") or []
        if not _cl:
            continue
        _cmt_threads += 1
        for _c in _cl:
            _cmt_total += 1
            if str(_c.get("author_id") or "") == str(fs_user_id or ""):
                _cmt_mine += 1
    _cmt_others = _cmt_total - _cmt_mine
    log.info("Comments: %d total (%d mine, %d others) on %d check-ins",
             _cmt_total, _cmt_mine, _cmt_others, _cmt_threads)

    # Recent strip for index: newest 30 across the merged list (shouts +
    # comment-only), each carrying its comment thread.
    _recent_shouts = []
    for s in shouts_for_page[:30]:
        try:
            _d = _local_dt(s["ts"], s.get("lat"), s.get("lng"), s.get("country"))
            _date_str = _d.strftime("%d %b %Y")
        except (ValueError, OSError):
            _date_str = ""
        _recent_shouts.append({
            "ts":         s["ts"],
            "date":       _date_str,
            "text":       s["text"],
            "venue":      s.get("venue", ""),
            "venue_id":   s.get("venue_id", ""),
            "city":       s.get("city", ""),
            "country":    s.get("country", ""),
            "category":   s.get("category", ""),
            "checkin_id": s.get("checkin_id", ""),
            "companions": s.get("companions", []),
            "comments":   s.get("comments", []),
        })
    shouts_recent_json = json.dumps(
        {"total": len(all_shouts),
         "cmt_total": _cmt_total, "cmt_mine": _cmt_mine,
         "cmt_others": _cmt_others, "cmt_threads": _cmt_threads,
         "items": _recent_shouts},
        ensure_ascii=False,
    ).replace("</", "<\\/")
    log.info("Loaded %d shouts (recent %d)", len(all_shouts), len(_recent_shouts))

    # Load canonical country flag map (English name -> ISO 3166 alpha-2)
    _flags_path = config_dir / "country_flags.json"
    if _flags_path.exists():
        _ctry_flags = json.loads(_flags_path.read_text(encoding="utf-8"))
        # Skip _comment-prefixed keys reserved for inline documentation
        _ctry_flags = {k: v for k, v in _ctry_flags.items() if not k.startswith("_")}
    else:
        _ctry_flags = {}
        log.warning("country_flags.json missing at %s — flag icons will be empty", _flags_path)
    _ctry_flags_json = json.dumps(_ctry_flags, ensure_ascii=False)

    # Load canonical category icon map (category name -> [emoji, color])
    _cat_icon_path = config_dir / "category_icons.json"
    if _cat_icon_path.exists():
        _cat_icons = json.loads(_cat_icon_path.read_text(encoding="utf-8"))
        _cat_icons = {k: v for k, v in _cat_icons.items() if not k.startswith("_")}
    else:
        _cat_icons = {}
        log.warning("category_icons.json missing at %s — category icons will be empty", _cat_icon_path)
    _cat_icons_json = json.dumps(_cat_icons, ensure_ascii=False)

    os.makedirs(args.output_dir, exist_ok=True)
    build(data, trips, out_dir=args.output_dir,
          pix_dir_json=json.dumps(_pix_dir_uri),
          extra_replacements={
              "{{ANOMALIES}}":             _anomalies_html,
              "{{TIPS_RECENT}}":           tips_recent_json,
              "{{TIPS_COUNT}}":            f"{tips_count:,}",
              "{{PHOTOS_KPI}}":            f'<div class="kpi"><div class="num">{total_photos:,}</div><div class="lbl">Photos</div></div>' if total_photos else '',
              "{{PHOTOS_RECENT_JSON}}":    recent_photos_json,
              "{{SWARM_USER_ID}}":         fs_user_id,
              "{{RATINGS_RECENT_JSON}}":   ratings_recent_json,
              "{{RATINGS_COUNTS}}":        ratings_counts_json,
              "{{LISTS_COUNT}}":           str(len(json.loads(_lists_data_json))),
              "{{SHOUTS_RECENT}}":         shouts_recent_json,
              "{{SHOUTS_COUNT}}":          f"{len(all_shouts):,}",
              "{{CTRY_CODE_JSON}}":        _ctry_flags_json,
              "{{CAT_ICON_JSON}}":         _cat_icons_json,
          })

    if args.cat_list:
        save_category_list(rows, os.path.join(args.output_dir, "category_list.txt"))

    # ── Generate companion, feed, world-cities, tips pages ──
    # Templates use {{CTRY_CODE_JSON}} placeholder — substituted in a post-
    # process pass below from the single canonical config/country_flags.json.
    _here = _SCRIPT_DIR
    _gen_outputs: list[str] = []
    for gen_script, gen_out, gen_tmpl, gen_kwargs in [
        (_here / "gen_companions.py", "companions.html",   "companions.html.tmpl",   {"social_data": data, "photos_by_checkin": _photos_by_checkin,
                                                                                      "pix_url": _pix_dir_uri, "trips": trips,
                                                                                      "likes_by_checkin": _checkin_likes, "rows": rows}),
        (_here / "gen_feed.py",       "feed.html",         "feed.html.tmpl",         {"swarm_user_id": fs_user_id}),
        (_here / "gen_worldcities.py","world_cities.html", "world_cities.html.tmpl", {"cities_data": data.get("cities"), "country_count": len(data['countries']),
                                                                                      "rows": [] if "so_close" in _hidden else rows,
                                                                                      "city_merge": mappings.get("city_merge", {})}),
        (_here / "gen_venues.py",     "venues.html",       "venues.html.tmpl",       {"photos_by_checkin": _photos_by_checkin, "pix_url": _pix_dir_uri,
                                                                                      "rows": rows, "homes": [*home_history, (0, home_city)]}),
        (_here / "gen_tips.py",       "tips.html",         "tips.html.tmpl",         {"tips_path": str(tips_path), "pix_url": _pix_dir_uri, "rows": rows, "country_count": len(data['countries'])}),
        (_here / "gen_stats.py",      "stats.html",        "stats.html.tmpl",        {"stats_data": data, "anomalies_html": _anomalies_html}),
        (_here / "gen_search.py",     "search.html",       "search.html.tmpl",       {"rows": rows, "all_tips": all_tips, "trips": trips, "metrics": data}),
        (_here / "gen_ratings.py",    "ratings.html",      "ratings.html.tmpl",      {"likes": _likes, "neutral": _neutral, "dislikes": _dislikes, "country_count": len(data['countries']),
                                                                                      "taste": bool((data.get("explore") or {}).get("taste"))}),
        (_here / "gen_lists.py",      "lists.html",        "lists.html.tmpl",        {"lists_data_json": _lists_data_json, "extra": _lists_extra, "country_count": len(_lists_countries)}),
        (_here / "gen_guide.py",      "guide.html",        "guide.html.tmpl",        {"rows": rows, "mappings": mappings, "closed": _closed_venues}),
        (_here / "gen_shouts.py",     "shouts.html",       "shouts.html.tmpl",       {"shouts": shouts_for_page, "country_count": len(data['countries']), "swarm_user_id": fs_user_id}),
    ]:
        if gen_script.exists():
            import importlib.util as _ilu
            _spec = _ilu.spec_from_file_location(f"_gen_{gen_script.stem}", gen_script)
            assert _spec and _spec.loader
            _mod  = _ilu.module_from_spec(_spec)
            try:
                _spec.loader.exec_module(_mod)
                _mod.build_page(
                    csv_path   = args.input,
                    config_dir = str(config_dir),
                    out_path   = os.path.join(args.output_dir, gen_out),
                    tmpl_path  = str(_TEMPLATES_DIR / gen_tmpl),
                    **gen_kwargs,
                )
                _gen_outputs.append(os.path.join(args.output_dir, gen_out))
            except Exception as _e:
                _pass_failed(gen_script.name, _e, critical=True)
        else:
            log.warning("Generator not found: %s", gen_script)

    # ── Generate flights.html (dedicated page) ───────────────────────────────
    _gen_flights = _SCRIPT_DIR / "gen_flights.py"
    if _gen_flights.exists() and flights_path.exists():
        try:
            import importlib.util as _ilu_f
            _spec_f = _ilu_f.spec_from_file_location("gen_flights", _gen_flights)
            assert _spec_f and _spec_f.loader
            _mod_f  = _ilu_f.module_from_spec(_spec_f)
            _spec_f.loader.exec_module(_mod_f)
            from flights import (
                load_flights as _lf,
                build_iata_coords as _bic,
                summarise as _summ,
            )
            _all_fl2 = _lf(flights_path)
            _iata2 = _bic(rows, _all_fl2)
            _mod_f.build_page(
                csv_path=args.input, config_dir=str(config_dir),
                out_path=os.path.join(args.output_dir, "flights.html"),
                tmpl_path="",
                flights_data=_all_fl2,
                flight_history=_summ(_all_fl2, _iata2),
                iata_coords=_iata2,
            )
        except Exception as _fle:
            _pass_failed("gen_flights", _fle, critical=True)

    # ── Generate years.html (overview index of year cards) ──────────────────
    _gen_yix = _SCRIPT_DIR / "gen_years_index.py"
    if _gen_yix.exists():
        try:
            import importlib.util as _ilu_yi
            _spec_yi = _ilu_yi.spec_from_file_location("gen_years_index", _gen_yix)
            assert _spec_yi and _spec_yi.loader
            _mod_yi  = _ilu_yi.module_from_spec(_spec_yi)
            _spec_yi.loader.exec_module(_mod_yi)
            _mod_yi.build_page(
                csv_path=args.input, config_dir=str(config_dir),
                out_path=os.path.join(args.output_dir, "years.html"),
                tmpl_path="",
                stats_data=data, photos_by_checkin=_photos_by_checkin,
                rows=rows, pix_url=_pix_dir_uri,
            )
        except Exception as _yie:
            _pass_failed("gen_years_index", _yie, critical=True)

    # ── Cultural chronicle: IMDb + Vivino + Last.fm joined to check-ins ───────
    # Sources sit next to checkins.csv (missing ones just mean "no culture").
    # Computed before the year pages, which carry a "Year in culture" section;
    # culture.html and the trip modal read the same result later.
    _culture: dict = {}
    try:
        from culture_sources import load_imdb_any, load_scrobbles, load_stage, load_vivino_any
        from metrics.culture import compute_culture
        _cdir = Path(args.input).resolve().parent
        _culture = compute_culture(
            rows, trips,
            films=load_imdb_any(_cdir),
            wines=load_vivino_any(_cdir),
            scrobbles=_scrobbles or load_scrobbles(_cdir / "lastfm"),
            stage=load_stage(_cdir / "stage.csv"),
        )
    except Exception as _cue:
        _pass_failed("culture data", _cue)

    # ── Generate year-YYYY.html album pages ─────────────────────────────────
    _gen_year = _SCRIPT_DIR / "gen_year_pages.py"
    if _gen_year.exists():
        try:
            import importlib.util as _ilu_y
            _spec_y = _ilu_y.spec_from_file_location("gen_year_pages", _gen_year)
            assert _spec_y and _spec_y.loader
            _mod_y  = _ilu_y.module_from_spec(_spec_y)
            _spec_y.loader.exec_module(_mod_y)
            # Load flights once for the year pages (re-parses if available)
            _flights_list = []
            if flights_path.exists():
                try:
                    from flights import load_flights as _load_flights2
                    _flights_list = _load_flights2(flights_path)
                except Exception:
                    pass
            # Last.fm per-year music aggregate (sibling of checkins.csv, like flights.csv).
            _music_by_year: dict = {}
            _lastfm_path = Path(args.input).resolve().parent / "lastfm_years.json"
            if _lastfm_path.exists():
                try:
                    _lf_music = json.loads(_lastfm_path.read_text(encoding="utf-8"))
                    _music_by_year = _lf_music.get("years", {}) or {}
                    log.info("Last.fm: %d years of scrobble stats loaded", len(_music_by_year))
                except Exception as _lfe:
                    _pass_failed("lastfm_years.json load", _lfe)
            _mod_y.build_page(
                csv_path=args.input,
                config_dir=str(config_dir),
                out_path=args.output_dir,
                tmpl_path="",                           # not used; template inlined
                rows=rows,
                stats_data=data,
                photos_by_checkin=_photos_by_checkin,
                pix_url=_pix_dir_uri,
                trips=trips,
                flight_history=data.get("flight_history"),
                flights_data=_flights_list,
                music_by_year=_music_by_year,
                culture_by_year=_culture.get("years", {}),
            )
        except Exception as _ye:
            _pass_failed("gen_year_pages", _ye, critical=True)

    # ── Generate country-<slug>.html per-country pages ──────────────────────────
    _gen_ctry = _SCRIPT_DIR / "gen_country_pages.py"
    if _gen_ctry.exists():
        try:
            import importlib.util as _ilu_c
            _spec_c = _ilu_c.spec_from_file_location("gen_country_pages", _gen_ctry)
            assert _spec_c and _spec_c.loader
            _mod_c  = _ilu_c.module_from_spec(_spec_c)
            _spec_c.loader.exec_module(_mod_c)
            _mod_c.build_page(
                csv_path=args.input,
                config_dir=str(config_dir),
                out_path=args.output_dir,
                tmpl_path="",                           # not used; template inlined
                rows=rows,
                stats_data=data,
                photos_by_checkin=_photos_by_checkin,
                pix_url=_pix_dir_uri,
                trips=trips,
                home_city=home_city,
                home_history=home_history,
                closed=set(_closed_venues),
                boundaries=(json.loads(_bnd.read_text(encoding="utf-8"))
                            if (_bnd := Path(args.boundaries) if args.boundaries
                                else _beside_input(args, "boundaries.json")) and _bnd.exists() else None),
            )
        except Exception as _ce:
            _pass_failed("gen_country_pages", _ce, critical=True)

    # ── Generate venue.html + venue_data_<xx>.json shards ──────────────────────
    _gen_venue = _SCRIPT_DIR / "gen_venue_page.py"
    if _gen_venue.exists():
        try:
            import importlib.util as _ilu_v
            _spec_v = _ilu_v.spec_from_file_location("gen_venue_page", _gen_venue)
            assert _spec_v and _spec_v.loader
            _mod_v  = _ilu_v.module_from_spec(_spec_v)
            _spec_v.loader.exec_module(_mod_v)
            _mod_v.build_page(
                out_path=args.output_dir,
                rows=rows,
                photos_by_checkin=_photos_by_checkin,
                pix_url=_pix_dir_uri,
                likes_by_checkin=_checkin_likes,
                scores=_scores,
            )
        except Exception as _ve:
            _pass_failed("gen_venue_page", _ve, critical=True)

    # ── Generate compare.html + year_facts.json (years / home eras side by side) ─
    _gen_cmp = _SCRIPT_DIR / "gen_compare.py"
    if _gen_cmp.exists():
        try:
            import importlib.util as _ilu_cmp
            _spec_cmp = _ilu_cmp.spec_from_file_location("gen_compare", _gen_cmp)
            assert _spec_cmp and _spec_cmp.loader
            _mod_cmp  = _ilu_cmp.module_from_spec(_spec_cmp)
            _spec_cmp.loader.exec_module(_mod_cmp)
            _mod_cmp.build_page(
                out_path=args.output_dir,
                rows=rows,
                trips=trips,
                stats_data=data,
                photos_by_checkin=_photos_by_checkin,
                home_city=home_city,
                home_history=home_history,
                config_dir=str(config_dir),
                pix_url=_pix_dir_uri,
                closed=_closed_venues,
            )
        except Exception as _cmpe:
            _pass_failed("gen_compare", _cmpe, critical=True)

    # ── Generate life.html + life_data.json ("Life in stripes") ─────────────────
    _gen_life = _SCRIPT_DIR / "gen_life.py"
    if _gen_life.exists():
        try:
            import importlib.util as _ilu_l
            _spec_l = _ilu_l.spec_from_file_location("gen_life", _gen_life)
            assert _spec_l and _spec_l.loader
            _mod_l  = _ilu_l.module_from_spec(_spec_l)
            _spec_l.loader.exec_module(_mod_l)
            _life_music: dict = {}
            _life_lf = Path(args.input).resolve().parent / "lastfm_years.json"
            if _life_lf.exists():
                _life_music = json.loads(_life_lf.read_text(encoding="utf-8")).get("years", {}) or {}
            _mod_l.build_page(
                out_path=args.output_dir,
                rows=rows,
                trips=trips,
                home_city=home_city,
                home_history=home_history,
                music_by_year=_life_music,
                reign=_reign,
                country_total=len(data['countries']),
            )
        except Exception as _le:
            _pass_failed("gen_life", _le, critical=True)

    # ── Generate culture.html + culture_data.json (sound · taste · frame) ─────
    _gen_cult = _SCRIPT_DIR / "gen_culture.py"
    if _gen_cult.exists():
        try:
            import importlib.util as _ilu_cu
            _spec_cu = _ilu_cu.spec_from_file_location("gen_culture", _gen_cult)
            assert _spec_cu and _spec_cu.loader
            _mod_cu  = _ilu_cu.module_from_spec(_spec_cu)
            _spec_cu.loader.exec_module(_mod_cu)
            _cu_music: dict = {}
            _cu_lf = Path(args.input).resolve().parent / "lastfm_years.json"
            if _cu_lf.exists():
                _cu_music = json.loads(_cu_lf.read_text(encoding="utf-8")).get("years", {}) or {}
            _mod_cu.build_page(
                out_path=args.output_dir,
                culture=_culture,
                music_by_year=_cu_music,
                profiles=settings.get("culture") or {},
            )
        except Exception as _cue2:
            _pass_failed("gen_culture", _cue2, critical=True)

    # ── visits.html: the owner's private view of /api/visits (STATS_KEY-gated) ──
    try:
        import gen_visits
        gen_visits.build_page(out_path=args.output_dir)
    except Exception as _vse:
        _pass_failed("gen_visits", _vse)

    # ── Link city names to city-<slug>.html (gen_country_pages fills data["city_pages"]) ──
    _city_pages_json = json.dumps(data.get("city_pages") or {}, ensure_ascii=False, separators=(",", ":"))
    for _cp_name in ("index.html", "world_cities.html", "trips.html", "search.html", "feed.html", "venue.html"):
        _cp = Path(args.output_dir) / _cp_name
        if _cp.exists() and "{{CITY_PAGES_JSON}}" in (_cp_txt := _cp.read_text(encoding="utf-8")):
            _cp.write_text(_cp_txt.replace("{{CITY_PAGES_JSON}}", _city_pages_json), encoding="utf-8")

    # ── Post-process: substitute canonical placeholders in every generated file ──
    # Single source of truth: config/country_flags.json + config/category_icons.json
    # (both loaded once above).  Done after generators run so we don't need to
    # thread these through every gen_*.py kwarg signature.
    _post_subs = {
        "{{CTRY_CODE_JSON}}": _ctry_flags_json,
        "{{CAT_ICON_JSON}}":  _cat_icons_json,
        "{{ACCIDENTAL_JSON}}": json.dumps(sorted(mappings.get("accidental") or {})),
    }
    for _out_file in _gen_outputs:
        try:
            _p = Path(_out_file)
            if not _p.exists():
                continue
            _txt = _p.read_text(encoding="utf-8")
            _dirty = False
            for _k, _v in _post_subs.items():
                if _k in _txt:
                    _txt = _txt.replace(_k, _v)
                    _dirty = True
            if _dirty:
                _p.write_text(_txt, encoding="utf-8")
        except Exception as _e:
            _pass_failed(f"post-process substitution ({_out_file})", _e, critical=True)

    # ── Generate photos.html (all photos gallery) ────────────────────────────
    if args.photos and _photos_by_checkin:
        gen_photos_script = _SCRIPT_DIR / "gen_photos.py"
        if gen_photos_script.exists():
            import importlib.util as _ilu
            _spec = _ilu.spec_from_file_location("gen_photos", gen_photos_script)
            assert _spec and _spec.loader
            _mod  = _ilu.module_from_spec(_spec)
            try:
                _spec.loader.exec_module(_mod)
                _mod.build_page(
                    photos_by_checkin=_photos_by_checkin,
                    csv_path=args.input,
                    rows=rows,
                    pix_dir_uri=_pix_dir_uri,
                    out_path=os.path.join(args.output_dir, "photos.html"),
                    tips=all_tips if _pix_dir_uri else [],
                    city_merge=mappings.get("city_merge", {}),
                    ctry_norm=_CTRY_NORM,
                    country_count=len(data['countries']),
                    private_ids=home_venue_ids,
                )
                # Post-process the canonical placeholders.
                _photos_html = Path(args.output_dir) / "photos.html"
                if _photos_html.exists():
                    _txt = _photos_html.read_text(encoding="utf-8")
                    _dirty = False
                    for _k, _v in _post_subs.items():
                        if _k in _txt:
                            _txt = _txt.replace(_k, _v)
                            _dirty = True
                    if _dirty:
                        _photos_html.write_text(_txt, encoding="utf-8")
            except Exception as _e:
                _pass_failed("gen_photos.py", _e, critical=True)
        else:
            log.warning("gen_photos.py not found — skipping photos.html")

    # ── Inject shared site.css (content-hashed) ───────────────────────────────
    # assets/site.css holds the byte-identical side-nav rail pulled out of the 12
    # page templates. Copy it into the output root under a content-hashed name and
    # replace the {{SITE_CSS_LINK}} placeholder in EVERY generated page in one pass
    # — index/trips (built via build()), all _gen_outputs, photos, years, trips and
    # flights — so no page can ship an unsubstituted placeholder (which would fail
    # validate_html). Pages without the placeholder (year/trip pages that still
    # inline their nav CSS) are simply left untouched.
    _site_css_src = _PROJECT_ROOT / "assets" / "site.css"
    if _site_css_src.exists():
        import hashlib as _hashlib
        _css_bytes = _site_css_src.read_bytes()
        _css_hash = _hashlib.sha1(_css_bytes).hexdigest()[:8]
        _css_name = f"site-{_css_hash}.css"
        (Path(args.output_dir) / _css_name).write_bytes(_css_bytes)
        _n_linked = 0
        for _html in Path(args.output_dir).glob("*.html"):
            _txt = _html.read_text(encoding="utf-8")
            if "{{SITE_CSS_LINK}}" in _txt:
                _html.write_text(_txt.replace("{{SITE_CSS_LINK}}", _css_name), encoding="utf-8")
                _n_linked += 1
        log.info("Injected %s into %d pages", _css_name, _n_linked)
    else:
        log.warning("assets/site.css not found — {{SITE_CSS_LINK}} left unsubstituted")

    # ── CLOSED marks: closedTag() for page scripts, markers in generated lists ──
    log.info("CLOSED marks: %d closed venues, %d pages", len(_closed_venues),
             apply_closed_marks(Path(args.output_dir), _closed_venues, _scores,
                                {(r.get("venue_id") or "").strip() for r in rows},
                                load_deleted(_beside_input(args, "venue_closed.json")),
                                near_cities(rows, config_dir)))

    # ── The menu of all pages on a phone (page_menu.py) ──────────────────────────
    log.info("Phone menu: %d pages", apply_page_menu(Path(args.output_dir), set() if lists_path.exists() else {"lists"}))

    # ── CARTO basemap key ─────────────────────────────────────────────────────
    # Since Sep 2026 basemaps.cartocdn.com answers keyless requests with an
    # "API KEY REQUIRED" watermark tile. Every Leaflet tile URL carries
    # ?key={{CARTO_KEY}}; fill it in every page (the key is public by design —
    # it ships in the browser — and is domain-restricted on CARTO's side).
    # env CARTO_API_KEY wins over settings.yaml basemap.carto_key.
    _carto_key = (os.environ.get("CARTO_API_KEY")
                  or (settings.get("basemap") or {}).get("carto_key") or "").strip()
    if not _carto_key:
        log.warning("No CARTO key (settings.yaml basemap.carto_key / env CARTO_API_KEY) — maps will show the CARTO watermark")
    _n_keyed = 0
    for _html in Path(args.output_dir).glob("*.html"):
        _txt = _html.read_text(encoding="utf-8")
        if "{{CARTO_KEY}}" in _txt:
            _html.write_text(_txt.replace("{{CARTO_KEY}}", _carto_key), encoding="utf-8")
            _n_keyed += 1
    log.info("CARTO key injected into %d pages", _n_keyed)

    # ── Check-in count in meta descriptions ("71,000+", rounded down) ─────────
    _checkins_plus = f"{(data['total'] // 1000) * 1000:,}+"
    for _html in Path(args.output_dir).glob("*.html"):
        _txt = _html.read_text(encoding="utf-8")
        if "{{CHECKINS_PLUS}}" in _txt:
            _html.write_text(_txt.replace("{{CHECKINS_PLUS}}", _checkins_plus), encoding="utf-8")

    # ── site_stats.json: headline numbers for the README (sync_readme_stats.py
    # reads the deployed copy monthly, so no data checkout is needed there) ───
    _out = Path(args.output_dir)
    (_out / "site_stats.json").write_text(json.dumps({
        "checkins": data["total"],
        "places": data["unique_places_count"],
        "countries": len(data["countries"]),
        "km": round(data["total_km"]),
        "photos": total_photos,
        "years": int(data["date_max"][:4]) - int(data["date_min"][:4]) + 1,   # calendar years, inclusive
        "year_pages": len(list(_out.glob("year-*.html"))),
        "country_pages": len(list(_out.glob("country-*.html"))),
        "date_max": data["date_max"],
    }, indent=1) + "\n", encoding="utf-8")

    # ── Photo thumbs: pix/t/<name> with a fallback to the original ────────────
    # Grids, tiles and covers point at the small copy (scripts/make_thumbs.py,
    # thumbs.yml); the lightbox keeps the original. A thumb that is not in R2
    # yet falls back here: an <img> error swaps /pix/t/ back to /pix/, and an
    # inline background-image is probed once the DOM is ready (a CSS background
    # has no error event). pixT() is what page scripts call for a thumb URL.
    _thumbs_js = (
        "<script data-thumbs>window.pixT=function(u){return u?String(u).replace(/\\/pix\\/(?!t\\/)/,'/pix/t/'):u};"
        "addEventListener('error',function(e){var i=e.target;"
        "if(i&&i.tagName==='IMG'&&i.src.indexOf('/pix/t/')>0)i.src=i.src.replace('/pix/t/','/pix/')},true);"
        "addEventListener('DOMContentLoaded',function(){"
        "document.querySelectorAll('[style*=\"/pix/t/\"]').forEach(function(el){"
        "var m=/url\\(['\"]?([^'\")]*\\/pix\\/t\\/[^'\")]*)/.exec(el.style.backgroundImage||'');if(!m)return;"
        "var p=new Image();p.onerror=function(){el.style.backgroundImage=\"url('\"+m[1].replace('/pix/t/','/pix/')+\"')\"};p.src=m[1]})})"
        "</script>"
    )
    _n_thumbs = 0
    for _html in Path(args.output_dir).glob("*.html"):
        _txt = _html.read_text(encoding="utf-8")
        if "data-thumbs" in _txt or "</head>" not in _txt:
            continue
        _html.write_text(_txt.replace("</head>", _thumbs_js + "</head>", 1), encoding="utf-8")
        _n_thumbs += 1
    log.info("Photo-thumb fallback injected into %d pages", _n_thumbs)

    # ── PWA: manifest + service worker (versioned per build) ──────────────────
    # Render templates/{manifest.webmanifest,sw.js}.tmpl into the output root,
    # stamping the SW cache name with this build's UTC timestamp so every deploy
    # invalidates the previous service-worker cache. Then inject the manifest
    # link + theme-color + SW registration into every generated page before
    # </head> (idempotent — skips a page that already carries the link).
    _sw_version = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
    _manifest_src = _TEMPLATES_DIR / "manifest.webmanifest.tmpl"
    _sw_src = _TEMPLATES_DIR / "sw.js.tmpl"
    if _manifest_src.exists() and _sw_src.exists():
        (Path(args.output_dir) / "manifest.webmanifest").write_text(
            _manifest_src.read_text(encoding="utf-8"), encoding="utf-8")
        (Path(args.output_dir) / "sw.js").write_text(
            _sw_src.read_text(encoding="utf-8").replace("{{SW_VERSION}}", _sw_version),
            encoding="utf-8")
        _pwa_head = (
            '<link rel="manifest" href="/manifest.webmanifest">'
            '<meta name="theme-color" content="#0b0d13">'
            "<script>if('serviceWorker'in navigator){"
            "addEventListener('load',function(){"
            "navigator.serviceWorker.register('/sw.js').catch(function(){})})}</script>"
            # "/" (or Ctrl/Cmd+K) searches from any page: the index's own search box,
            # the search page's input, or a jump to search.html everywhere else
            "<script>addEventListener('keydown',function(e){"
            "var k=e.key==='/'&&!e.ctrlKey&&!e.metaKey&&!e.altKey,c=(e.ctrlKey||e.metaKey)&&e.key==='k';"
            "if(!k&&!c)return;var t=e.target,n=t&&t.tagName;"
            "if(k&&(n==='INPUT'||n==='TEXTAREA'||n==='SELECT'||(t&&t.isContentEditable)))return;"
            "if(window.openSearch){if(k){e.preventDefault();window.openSearch()}return}"
            "var q=document.getElementById('qInput');e.preventDefault();"
            "if(q){q.focus();q.select()}else location.href='/search.html'})</script>"
        )
        _n_pwa = 0
        for _html in Path(args.output_dir).glob("*.html"):
            _txt = _html.read_text(encoding="utf-8")
            if 'rel="manifest"' in _txt or "</head>" not in _txt:
                continue
            _html.write_text(_txt.replace("</head>", _pwa_head + "</head>", 1), encoding="utf-8")
            _n_pwa += 1
        log.info("PWA: manifest + sw.js (v%s) injected into %d pages", _sw_version, _n_pwa)
    else:
        log.warning("PWA templates missing — skipping manifest/sw.js")

    # ── Cloudflare Web Analytics beacon on EVERY page ──────────────────────────
    # It used to live in 10 hand-edited templates only, so year/country/trip/
    # venue/compare/life/culture pages were never counted. Pages already carrying
    # it (the templates) are left alone; Google verification stubs have no body.
    _cf_beacon = ("<!-- Cloudflare Web Analytics --><script defer src='https://static.cloudflareinsights.com/beacon.min.js' "
                  "data-cf-beacon='{\"token\": \"096ba3d9093f4c629948d81ef8438a34\"}'></script><!-- End Cloudflare Web Analytics -->")
    # Plus our own counter (functions/api/hit.js → D1 `visits`, private view in
    # visits.html): one page-view beacon with path/referrer/visitor ID plus browser
    # language, device timezone, screen, device type, owner flag and the landing
    # URL's utm_* tags. Later beacons patch the Android model (when exposed) and
    # visible duration onto that exact row. ?fsq_owner=1 / ?fsq_owner=0 on any page
    # marks this browser as the owner's (not counted) or a visitor's, then drops
    # the parameter from the address bar — handy on a phone without the STATS_KEY.
    # The leave beacon also carries scroll depth and Web Vitals (LCP/INP/CLS/TTFB);
    # site-search queries (once typing pauses for 2 s) and outbound link clicks go
    # as small {t:'ev'} events. No template needs to call anything.
    _hit_js = r"""<script>(function(){
try {
  var s=localStorage, v=s.getItem('fsq_vid');
  if(!v){v=Math.random().toString(36).slice(2)+Date.now().toString(36);s.setItem('fsq_vid',v)}
  var u='';
  try {
    var q=new URLSearchParams(location.search), om=q.get('fsq_owner'), tags=[];
    if(om==='1'||om==='0'){
      s.setItem('fsq_owner',om); q.delete('fsq_owner');
      history.replaceState(history.state,'',location.pathname+(q.toString()?'?'+q.toString():'')+location.hash);
    }
    ['source','medium','campaign','content','term'].forEach(function(n){var x=q.get('utm_'+n);if(x)tags.push(n+'='+x.slice(0,60))});
    u=tags.join('&');
  } catch(e){}
  var p=location.pathname+(/\/venue(\.html)?$/.test(location.pathname)?location.hash:'');  // Pages serves /venue without .html
  var k=Math.random().toString(36).slice(2,12)+Date.now().toString(36);
  var ua=navigator.userAgent||'', mobile=false, tablet=false;
  try { if(navigator.userAgentData && typeof navigator.userAgentData.mobile==='boolean') mobile=navigator.userAgentData.mobile; } catch(e){}
  tablet=/iPad|Tablet|PlayBook|Silk/i.test(ua) ||
    (navigator.platform==='MacIntel' && navigator.maxTouchPoints>1) ||
    (/Android/i.test(ua) && !/Mobile/i.test(ua));
  var dev=tablet?'tablet':((mobile||/Mobi|iPhone|iPod|Windows Phone/i.test(ua))?'phone':'desktop');
  var tz='', scr='';
  try { tz=Intl.DateTimeFormat().resolvedOptions().timeZone||''; } catch(e){}
  try { var sc=window.screen; if(sc) scr=String(sc.width)+'x'+String(sc.height)+'@'+String(window.devicePixelRatio||1); } catch(e){}
  function send(data){try{navigator.sendBeacon('/api/hit',JSON.stringify(data))}catch(e){}}
  var viewSent=false;
  function view(m){
    if(viewSent) return; viewSent=true;
    send({p:p,r:document.referrer||'',v:v,k:k,o:s.getItem('fsq_owner')==='1'?1:0,
      l:navigator.language||'',z:tz,s:scr,d:dev,u:u,m:m||''});
  }
  // High-entropy client hints expose the Android model only in browsers that permit it.
  // The view waits up to 500 ms for it so the row is written with the model at once;
  // a later answer still patches it in through the {t:'meta'} beacon.
  try {
    if(navigator.userAgentData && navigator.userAgentData.getHighEntropyValues) {
      var hintWait=setTimeout(function(){view('')},500);
      navigator.userAgentData.getHighEntropyValues(['model']).then(function(h){
        clearTimeout(hintWait);
        var m=h && h.model ? String(h.model).slice(0,60) : '';
        if(!viewSent) view(m);
        else if(m) send({t:'meta',p:p,v:v,k:k,m:m,l:navigator.language||'',z:tz,s:scr,d:dev});
      }).catch(function(){clearTimeout(hintWait);view('')});
    } else view('');
  } catch(e){view('')}
  function ev(kind,data){send({t:'ev',p:p,v:v,k:k,o:s.getItem('fsq_owner')==='1'?1:0,e:kind,x:String(data).slice(0,200)});}
  // Site search: the global box (#gsInput), search.html (#qInput) or any type=search field.
  var lastQ='', qWait=0;
  document.addEventListener('input',function(e){
    var el=e.target;
    if(!el||!el.matches||!el.matches('#qInput,#gsInput,input[type=search]')) return;
    clearTimeout(qWait);
    qWait=setTimeout(function(){
      var q=String(el.value||'').trim();
      if(q.length>=2&&q!==lastQ){lastQ=q;ev('search',(el.id||'search')+':'+q);}
    },2000);
  },true);
  // Outbound clicks (left or middle button) on links to another host.
  function outClick(e){
    var a=e.target&&e.target.closest?e.target.closest('a[href]'):null;
    if(!a) return;
    var h=a.href||'';
    if(!/^https?:/i.test(h)) return;
    try { if(new URL(h).host===location.host) return; } catch(x){ return; }
    ev('out',h);
  }
  document.addEventListener('click',outClick,true);
  document.addEventListener('auxclick',outClick,true);
  // Scroll depth: the deepest point of the page reached, in %.
  var maxScroll=0;
  function trackScroll(){
    try {
      var de=document.documentElement, b=document.body;
      var h=Math.max(de.scrollHeight,b?b.scrollHeight:0), vh=window.innerHeight||de.clientHeight;
      var pct=h<=vh?100:Math.round(100*((window.scrollY||de.scrollTop||0)+vh)/h);
      if(pct>maxScroll) maxScroll=Math.min(100,pct);
    } catch(e){}
  }
  window.addEventListener('scroll',trackScroll,{passive:true});
  window.addEventListener('load',trackScroll);
  // Web Vitals of this view: LCP, INP (slowest interaction), CLS (×1000), TTFB.
  var vit={};
  try { var nav=performance.getEntriesByType('navigation')[0]; if(nav&&nav.responseStart>0) vit.ttfb=Math.round(nav.responseStart); } catch(e){}
  function observe(type,cb,opts){
    try {
      var o=new PerformanceObserver(function(list){list.getEntries().forEach(cb)});
      var cfg={type:type,buffered:true}; for(var key in (opts||{})) cfg[key]=opts[key];
      o.observe(cfg);
    } catch(e){}
  }
  observe('largest-contentful-paint',function(en){vit.lcp=Math.round(en.startTime)});
  var clsSum=0;
  observe('layout-shift',function(en){if(!en.hadRecentInput){clsSum+=en.value;vit.cls=Math.round(clsSum*1000)}});
  observe('event',function(en){if(en.interactionId&&(!vit.inp||en.duration>vit.inp))vit.inp=Math.round(en.duration)},{durationThreshold:40});
  var visibleStart=document.visibilityState==='hidden'?0:Date.now(), visibleMs=0;
  function durationBeacon(){
    view('');
    trackScroll();
    if(visibleStart){visibleMs+=Math.max(0,Date.now()-visibleStart);visibleStart=0;}
    send({t:'leave',p:p,v:v,k:k,dur:Math.min(86400,Math.round(visibleMs/1000)),sc:maxScroll,
      lcp:vit.lcp,cls:vit.cls,inp:vit.inp,ttfb:vit.ttfb});
  }
  document.addEventListener('visibilitychange',function(){
    if(document.visibilityState==='hidden') durationBeacon();
    else if(!visibleStart) visibleStart=Date.now();
  });
  window.addEventListener('pagehide',durationBeacon);
} catch(e){}
})();</script>"""
    _n_beacon = _n_hit = 0
    for _html in Path(args.output_dir).glob("*.html"):
        _txt = _html.read_text(encoding="utf-8")
        if "</body>" not in _txt:
            continue
        _add = ""
        if "cloudflareinsights.com/beacon" not in _txt:
            _add += _cf_beacon
            _n_beacon += 1
        if "/api/hit" not in _txt and _html.name != "visits.html":   # the owner's page never counts
            _add += _hit_js
            _n_hit += 1
        if _add:
            _i = _txt.rfind("</body>")
            _html.write_text(_txt[:_i] + _add + _txt[_i:], encoding="utf-8")
    log.info("Web Analytics beacon added to %d more pages, visit counter to %d", _n_beacon, _n_hit)

    # ── Syndication feeds: feed.xml (RSS 2.0) + feed.json (JSON Feed 1.1) ──────
    # Built from the metrics recent[] list (30 newest check-ins). The CI cp glob
    # already ships *.xml/*.json, and both are gitignored like other generated
    # output. index.html links feed.xml via <link rel="alternate">.
    try:
        _gen_feeds = _SCRIPT_DIR / "gen_feeds.py"
        if _gen_feeds.exists():
            import importlib.util as _ilu_gf
            _spec_gf = _ilu_gf.spec_from_file_location("gen_feeds", _gen_feeds)
            assert _spec_gf and _spec_gf.loader
            _mod_gf = _ilu_gf.module_from_spec(_spec_gf)
            _spec_gf.loader.exec_module(_mod_gf)
            _mod_gf.build_feeds(data.get("recent", []), args.output_dir,
                                swarm_user_id=fs_user_id)
            log.info("Syndication: feed.xml + feed.json written")
    except Exception as _fe:
        _pass_failed("gen_feeds", _fe, critical=True)

    # ── Search engines + link previews (seo.py) ───────────────────────────────
    # Extensionless canonical URLs (Pages 308s every *.html), og:image + the
    # generated og-card.png, JSON-LD, 404.html, and sitemap.xml with each page's
    # real lastmod. Runs after every other pass that writes pages.
    try:
        import gen_country_pages as _gcp_seo
        import seo as _seo
        _gcp_seo._load_flags(config_dir)
        _n_cities = len({(r.get("city") or "").strip() for r in rows} - {""})
        _seo_n = _seo.finish_site(
            Path(args.output_dir), SITE_URL, rows, data.get("city_pages") or {}, _gcp_seo.country_slug,
            headline=_seo.SITE_NAME,
            subline=f"{_checkins_plus} check-ins · {len(data['countries'])} countries · {_n_cities:,} cities",
            extra=[_PROJECT_ROOT / "solution.html"])
        log.info("SEO: %d pages finished, sitemap %d URLs, og card %s",
                 _seo_n["pages"], _seo_n["sitemap"], "written" if _seo_n["card"] else "skipped")
    except Exception as _seo_e:
        _pass_failed("seo", _seo_e, critical=True)

    # ── Opt-in: standalone travel-atlas journal (gen_travel_atlas.py) ──────────
    # Written last, after the PWA/placeholder passes, so the file stays a clean
    # standalone page. Fed the exact rows/stats/trips the site rendered from.
    if args.travel_atlas_out:
        try:
            from gen_tips import CTRY_NORM as _ta_ctry
            import gen_travel_atlas as _ta
            _ta_meta = _ta.write_page(args.travel_atlas_out, rows, data, trips, _photos_by_checkin,
                                      all_tips, config_dir, ctry_norm=_ta_ctry, pix_url=_pix_dir_uri)
            log.info("Travel atlas → %s (%d check-ins, %d countries, %d trips, %d photos)",
                     args.travel_atlas_out, _ta_meta["checkins"], _ta_meta["countries"],
                     _ta_meta["trips"], _ta_meta["photos"])
        except Exception as _tae:
            _pass_failed("gen_travel_atlas", _tae)

    # ── Every counter shown twice, recounted from the rows (check_consistency.py) ─
    # Reads the finished pages, writes consistency.json; never stops the build.
    try:
        import check_consistency as _cons
        _cons.run(args.output_dir, rows, _photos_by_checkin, config_dir,
                  data_dir=Path(args.input).resolve().parent)
    except Exception as _cce:
        _pass_failed("check_consistency", _cce)

    _rc = report_pass_failures(args.allow_partial)
    if _rc:
        sys.exit(_rc)
    log.info("Done!")