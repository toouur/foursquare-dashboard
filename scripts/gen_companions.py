# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

#!/usr/bin/env python3
"""Generate companions.html on every build."""
import csv, hashlib, json, logging, sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


SOCIAL_KEYS = ('solo_vs_group_totals', 'companions', 'solo_vs_group_by_year', 'companion_countries',
               'companion_reach')

log = logging.getLogger(__name__)


def load_companion_countries(config_dir) -> dict:
    """config/companion_countries.json: name -> home country (keys starting with _ ignored)."""
    p = Path(config_dir) / "companion_countries.json"
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return {k: str(v).strip() for k, v in data.items()
            if not k.startswith("_") and str(v).strip()}


def companion_country(name: str, rows: list, overrides: dict) -> str:
    """The flag country for one companion.

    The configured home country wins. Otherwise the country MOST of the shared
    check-ins are in — not the latest one, which flipped Darya, Nikita and the
    Bryksenkovs to Moldova the moment home moved to Chișinău (29.07.2026).
    """
    if name in overrides:
        return overrides[name]
    c = Counter((r.get('country') or '').strip() for r in rows)
    c.pop('', None)
    return c.most_common(1)[0][0] if c else ''


def trips_lite(trips) -> list:
    """[id, name, start_ts, end_ts, cover photo key, check-ins, days, first_ts, last_ts,
    departure city, single-city flag] — what the profile needs to decide which trips a
    companion was really on (a cover from the middle of the trip). first/last are the
    trip's own first and last check-in: a day trip must not absorb an evening spent at
    home on the same date. The departure city is where the trip's first check-in is: a
    shared check-in THERE is a send-off, not a trip together."""
    out = []
    for t in trips or []:
        try:
            a = int(datetime.strptime(t["start_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
            b = int(datetime.strptime(t["end_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) + 86400
        except (KeyError, ValueError):
            continue
        cis = t.get("checkins") or []
        shots = [c["photos"][0] for c in cis if c.get("photos")]
        tss = [int(c["ts"]) for c in cis if c.get("ts")]
        first = min((c for c in cis if c.get("ts")), key=lambda c: int(c["ts"]), default=None)
        cities = {(c.get("city") or "").strip() for c in cis} - {""}
        out.append([t["id"], t.get("name", ""), a, b, shots[len(shots) // 2] if shots else "",
                    int(t.get("checkin_count") or 0), int(t.get("duration") or 1),
                    min(tss) if tss else a, max(tss) if tss else b,
                    ((first or {}).get("city") or "").strip(), 1 if len(cities) <= 1 else 0])
    return out


def likers(likes_by_checkin, aliases=None) -> list:
    """[[user_id, name, check-ins liked], …] — everyone who likes your check-ins, most
    first. All of them, not a top 40: a companion's profile reads its like count from
    this list, and Joanna K. (61, #41) silently lost hers."""
    n: Counter = Counter()
    names: dict = {}
    for v in (likes_by_checkin or {}).values():
        for uid, name in v.get("by") or []:
            a = (aliases or {}).get(str(uid))   # companion_aliases.json: one person
            if isinstance(a, dict) and a.get("id"):
                uid, name = str(a["id"]), a.get("name") or name
            n[uid] += 1
            names[uid] = name
    return [[uid, names[uid], c] for uid, c in n.most_common()]


def build_page(csv_path, config_dir, out_path, tmpl_path=None, social_data=None,
               photos_by_checkin=None, pix_url="", trips=None, likes_by_checkin=None, rows=None):
    """`rows`: build.py's transformed rows (backfill merged, rentals pinned) — the ONE source
    every number on the site comes from. Re-reading csv_path alone made this page's counts
    drift from "Across the Map" (Darya 4,152 vs 4,132, 2026-12-20)."""
    TEMPLATE = Path(tmpl_path).read_text(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).parent))
    from transform import load_mappings, apply_transforms, build_blank_city_resolver
    mappings = load_mappings(config_dir)
    if rows is None:
        rows = list(csv.DictReader(open(csv_path, encoding='utf-8')))
        review_csv = Path(config_dir) / "city_merge_normalized_review.csv"
        blank_resolver = build_blank_city_resolver(review_csv)
        rows = apply_transforms(rows, mappings, blank_city_resolver=blank_resolver)
    name_to_uid = {}
    for r in rows:
        names = [n.strip() for n in r.get('with_name','').split(',') if n.strip()]
        ids = [i.strip() for i in r.get('with_id','').split(',') if i.strip()]
        for n, i in zip(names, ids):
            if n not in name_to_uid:
                name_to_uid[n] = i
        cb_name = r.get('created_by_name', '').strip()
        cb_id = r.get('created_by_id', '').strip()
        if cb_name and cb_id and cb_name not in name_to_uid:
            name_to_uid[cb_name] = cb_id
        ov_names = [n.strip() for n in r.get('overlaps_name','').split(',') if n.strip()]
        ov_ids = [i.strip() for i in r.get('overlaps_id','').split(',') if i.strip()]
        for n, i in zip(ov_names, ov_ids):
            if n not in name_to_uid:
                name_to_uid[n] = i
    comp_rows = defaultdict(list)
    for r in rows:
        seen_in_row = set()
        for name in [n.strip() for n in r.get('with_name','').split(',') if n.strip()]:
            if name in seen_in_row:     # one person tagged twice (two accounts) counts once
                continue
            comp_rows[name].append(r)
            seen_in_row.add(name)
        cb_name = r.get('created_by_name', '').strip()
        if cb_name and cb_name not in seen_in_row:
            comp_rows[cb_name].append(r)
            seen_in_row.add(cb_name)
        for name in [n.strip() for n in r.get('overlaps_name','').split(',') if n.strip() and n.strip() != '-']:
            if name not in seen_in_row:
                comp_rows[name].append(r)
                seen_in_row.add(name)
    comp_sorted = sorted(comp_rows.items(), key=lambda x: -len(x[1]))
    comp_data = []
    from metrics.venues import _Localiser, _f
    local = _Localiser()
    overrides = load_companion_countries(config_dir)
    # Everyone, not a top 30: once the sweeps found more people, a one-check-in
    # companion (Anna Grosul) silently fell off the bottom of the list.
    for name, checkins in comp_sorted:
        ci = []
        for r in sorted(checkins, key=lambda x: int(x.get('date',0) or 0), reverse=True):
            ts = int(r.get('date',0) or 0)
            if not ts: continue
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            ph = (photos_by_checkin or {}).get(r.get('checkin_id', '')) or []
            # the venue's local weekday × hour (0..167) for the profile's rhythm grid
            ld = local(dt, _f(r.get('lat')), _f(r.get('lng')), (r.get('country') or '').strip())
            ci.append([ts, dt.strftime('%d %b %Y'), dt.strftime('%H:%M'),
                       r.get('venue',''), r.get('city',''), r.get('country',''),
                       r.get('category',''), r.get('venue_id',''), ph[0] if ph else '',
                       ld.weekday() * 24 + ld.hour])
        # [5] cities / [6] countries seen together — computed once here so the profile and
        # "Across the Map" show the same figure (a city is a city+country pair)
        n_cities = len({((r.get('city') or '').strip(), (r.get('country') or '').strip())
                        for r in checkins if (r.get('city') or '').strip()})
        n_ctry = len({(r.get('country') or '').strip() for r in checkins} - {''})
        comp_data.append([name, len(checkins), ci, name_to_uid.get(name, ''),
                          companion_country(name, checkins, overrides), n_cities, n_ctry])
        if name not in overrides and len(checkins) >= 20:
            log.info("companions: %r (%d shared) has no home country in "
                     "companion_countries.json — flag from shared check-ins: %s",
                     name, len(checkins), comp_data[-1][4])
    # Each companion's shared check-ins go to their own file, fetched when the
    # profile opens (inline, all of them were ~2.7 MB of the page).
    out_dir = Path(out_path).parent
    for stale in out_dir.glob('comp_ci_*.json'):
        stale.unlink()
    for c in comp_data:
        cj = json.dumps(c[2], ensure_ascii=False, separators=(',', ':'))
        key = hashlib.md5(c[0].encode('utf-8')).hexdigest()[:12]
        (out_dir / f'comp_ci_{key}.json').write_text(cj, encoding='utf-8')
        c[2] = f"/comp_ci_{key}.json?v={hashlib.md5(cj.encode('utf-8')).hexdigest()[:10]}"
    comp_json = json.dumps(comp_data, ensure_ascii=False, separators=(',',':'))
    # The page reads only these keys; the caller hands over the whole stats dict
    # (unique_places + venues_heatmap alone were ~4.4 MB of dead weight inline).
    if social_data is not None:
        social_data = {k: social_data[k] for k in SOCIAL_KEYS if k in social_data}
    social_json = json.dumps(social_data, ensure_ascii=False, separators=(',',':')) if social_data is not None else 'null'
    html = TEMPLATE.replace('COMP_DATA_PLACEHOLDER', comp_json)
    html = html.replace('SOCIAL_STATS_PLACEHOLDER', social_json)
    html = html.replace('TRIPS_LITE_PLACEHOLDER', json.dumps(trips_lite(trips), ensure_ascii=False, separators=(',', ':')))
    html = html.replace('PIX_URL_PLACEHOLDER', json.dumps(pix_url or ""))
    html = html.replace('LIKERS_PLACEHOLDER', json.dumps(likers(likes_by_checkin, mappings.get("companion_aliases")), ensure_ascii=False, separators=(',', ':')))
    Path(out_path).write_text(html, encoding='utf-8')
    print(f"companions.html -> {out_path}  ({Path(out_path).stat().st_size//1024}KB)")

if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--input', required=True)
    p.add_argument('--config-dir', default='config')
    p.add_argument('--output', default='companions.html')
    a = p.parse_args()
    build_page(a.input, a.config_dir, a.output)
