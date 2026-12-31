# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
gen_photos.py — Generate photos.html: full gallery of all 21k+ photos.

Called by build.py when --photos path is supplied.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import light_theme
from metrics.localtime import row_local, wall_ts
from metrics.pages import month_sheet


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


PIX_PREFIX = "29447180_"   # the R2 key prefix nearly every photo shares


FIRST_PAGE = 300   # photos inline in the page; the rest come from photos_data.json


def pack_photos(photos: list[dict], pix_dir_uri: str) -> dict:
    """The photo list as string tables + rows — 24k objects with a full URL and
    a repeated venue/city/country each were ~6 MB inline. unpackPhotos() in the
    page rebuilds the same {src, venue, city, country, date, ts} objects.
    A row is [file, venue#, city#, country#, ts, venue id#], ts being the wall-clock time at the
    place (the page only formats it as a date); file drops PIX_PREFIX, or
    starts with '!' when it does not have it."""
    tables: dict[str, dict[str, int]] = {"V": {}, "C": {}, "K": {}, "I": {}}

    def ix(t: str, s: str) -> int:
        return tables[t].setdefault(s, len(tables[t]))

    base = pix_dir_uri.rstrip("/") + "/"
    rows = []
    for p in photos:
        f = p["src"][len(base):] if p["src"].startswith(base) else p["src"]
        f = f[len(PIX_PREFIX):] if f.startswith(PIX_PREFIX) else "!" + f
        rows.append([f, ix("V", p["venue"]), ix("C", p["city"]), ix("K", p["country"]), p.get("wall") or p["ts"],
                     ix("I", p.get("venue_id", ""))])
    return {"base": base, "pfx": PIX_PREFIX, "r": rows,
            **{t: list(m) for t, m in tables.items()}}


def _sheet_html(sheet: dict, pix_dir_uri: str) -> str:
    """One photo for every month, years as rows. A tap shows that month's photos below."""
    if not sheet:
        return ""
    base = pix_dir_uri.rstrip("/")
    mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    years, cells = sheet["years"], sheet["cells"]
    out = "<span></span>" + "".join(f'<span class="ms-m">{m}</span>' for m in mon)
    for y in years:
        out += f'<span class="ms-y">{y}</span>'
        for m in range(1, 13):
            c = cells.get(f"{y}-{m:02d}")
            if not c:
                out += "<i></i>"
                continue
            f, venue, city, n = c
            where = ", ".join(x for x in (venue, city) if x)
            label = f"{mon[m - 1]} {y}: {n:,} photo{'' if n == 1 else 's'}" + (f". {where}" if where else "")
            img = f'<img src="{base}/t/{_esc(f)}" loading="lazy" alt="">' if f else f"<em>{n}</em>"
            out += (f'<button type="button" data-ym="{y}-{m:02d}" title="{_esc(label)}" aria-label="{_esc(label)}" '
                    f'aria-pressed="false" onclick="setMonth(this.dataset.ym)">{img}</button>')
    head = f"One photo for every month since {years[-1]}" if len(years) > 1 else f"One photo for every month of {years[0]}"
    return (f'<section class="msheet"><h2 id="msT">{head}</h2>'
            f'<p id="msN">Tap a month to see its photos.</p><div class="ms-g">{out}</div></section>')


def build_page(
    photos_by_checkin: dict[str, list[str]],
    csv_path: str,
    pix_dir_uri: str,
    out_path: str,
    tips: list | None = None,
    rows: list | None = None,
    city_merge: dict | None = None,
    ctry_norm: dict | None = None,
    country_count: int = 0,
    private_ids: set[str] | None = None,
) -> None:
    city_merge = city_merge or {}
    ctry_norm = ctry_norm or {}

    # Use pre-normalized rows from build.py if provided; otherwise read raw CSV
    if rows is None:
        with open(csv_path, encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))

    # Build checkin metadata map: checkin_id → {venue, city, country, date, ts}
    ci_meta: dict[str, dict] = {}
    for r in rows:
        cid = r.get("checkin_id", "").strip()
        if not cid:
            continue
        ts = int(r.get("date", 0) or 0)
        date_str, wall = "", 0
        if ts:
            date_str = row_local(r).strftime("%d %b %Y")
            wall = wall_ts(r)
        raw_city = r.get("city", "")
        raw_country = r.get("country", "")
        ci_meta[cid] = {
            "venue":   r.get("venue", ""),
            "venue_id": r.get("venue_id", ""),
            "city":    city_merge.get(raw_city, raw_city),
            "country": ctry_norm.get(raw_country, raw_country),
            "date":    date_str,
            "ts":      ts,
            "wall":    wall,
        }

    # Build flat photo list sorted by timestamp desc.
    # Skip photos whose check-in no longer exists (deleted check-in that left a
    # stale photos.json key): with no metadata they rendered as a blank card at
    # ts=0, i.e. pinned to the very bottom of the page.
    all_photos: list[dict] = []
    orphaned = 0
    for cid, filenames in photos_by_checkin.items():
        meta = ci_meta.get(cid)
        if meta is None:
            orphaned += len(filenames)
            continue
        ts = meta.get("ts", 0)
        for fname in filenames:
            all_photos.append({
                "src":     pix_dir_uri + "/" + fname,
                "venue":   meta.get("venue", ""),
                "venue_id": meta.get("venue_id", ""),
                "city":    meta.get("city", ""),
                "country": meta.get("country", ""),
                "date":    meta.get("date", ""),
                "ts":      ts,
                "wall":    meta.get("wall", 0),
            })
    if orphaned:
        print(f"  gen_photos: skipped {orphaned} photo(s) with no matching check-in "
              f"(run delete_checkin.py --prune-orphans to clean photos.json)")
    all_photos.sort(key=lambda p: -p["ts"])
    total = len(all_photos)
    # The first page of photos is inline so the grid paints at once; the whole
    # packed set is its own file (photos_data.json, cached between deploys while it
    # does not change), fetched right after for the filters, sorting and paging.
    _full = json.dumps(pack_photos(all_photos, pix_dir_uri), ensure_ascii=False, separators=(",", ":"))
    _ver = hashlib.md5(_full.encode("utf-8")).hexdigest()[:10]
    (Path(out_path).parent / "photos_data.json").write_text(_full, encoding="utf-8")
    photos_json = json.dumps(pack_photos(all_photos[:FIRST_PAGE], pix_dir_uri), ensure_ascii=False,
                             separators=(",", ":")).replace("</", "<\\/")
    photos_url_json = json.dumps(f"/photos_data.json?v={_ver}")

    # The sheet on top; a month's frame can be chosen by hand in config/photo_sheet.json
    pins_file = Path(__file__).resolve().parent.parent / "config" / "photo_sheet.json"
    pins = json.loads(pins_file.read_text(encoding="utf-8")) if pins_file.exists() else {}
    sheet_html = _sheet_html(month_sheet(rows, photos_by_checkin, pins, private_ids or ()), pix_dir_uri)

    # Build tip photos list
    tip_photos: list[dict] = []
    for t in (tips or []):
        if not t.get("photo"):
            continue
        ts = t.get("ts", 0)
        date_str = ""
        if ts:
            date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y")
        raw_city = t.get("city", "")
        raw_country = t.get("country", "")
        tip_photos.append({
            "src":     pix_dir_uri.rstrip("/") + "/" + t["photo"],
            "venue":   t.get("venue", ""),
            "venue_id": t.get("venue_id", ""),
            "city":    city_merge.get(raw_city, raw_city),
            "country": ctry_norm.get(raw_country, raw_country),
            "date":    date_str,
            "text":    t.get("text", ""),
            "ts":      ts,
        })
    tip_photos.sort(key=lambda p: -p["ts"])
    tip_photos_json = json.dumps(tip_photos, ensure_ascii=False).replace("</", "<\\/")

    # Build country→cities hierarchy for the filter accordion
    from collections import Counter, defaultdict
    # every photo counts for its country; the city pills list cities with 5+ photos
    country_counts: Counter = Counter(p["country"] for p in all_photos if p.get("country"))
    city_country: dict[str, str] = {}
    for p in all_photos:
        if p.get("city") and p.get("country"):
            city_country[p["city"]] = p["country"]
    city_counts = Counter(p["city"] for p in all_photos if p.get("city"))
    country_cities: dict[str, list] = defaultdict(list)
    for city, count in city_counts.items():
        if count < 5:
            continue
        country = city_country.get(city, "")
        country_cities[country].append({"city": city, "count": count})
    # Sort countries by total photo count, cities within by count
    countries_data = []
    for country, ctotal in sorted(country_counts.items(), key=lambda x: -x[1]):
        cities_sorted = sorted(country_cities[country], key=lambda x: -x["count"])
        countries_data.append({"country": country, "count": ctotal, "cities": cities_sorted})
    countries_json = json.dumps(countries_data, ensure_ascii=False).replace("</", "<\\/")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>Photos — Check-in Journal</title>
<meta name="description" content="Venue and place photos from Foursquare check-ins, organised by trip and location across {len(country_counts) or country_count} countries.">
<link rel="canonical" href="https://4sq.andrei-patsiomkin.workers.dev/photos.html">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Check-in Journal">
<meta property="og:title" content="Photos — Check-in Journal">
<meta property="og:description" content="Venue and place photos from Foursquare check-ins, organised by trip and location across {len(country_counts) or country_count} countries.">
<meta property="og:url" content="https://4sq.andrei-patsiomkin.workers.dev/photos.html">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="Photos — Check-in Journal">
<meta name="twitter:description" content="Venue and place photos from Foursquare check-ins, organised by trip and location across {len(country_counts) or country_count} countries.">
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=DM+Mono:wght@400;500&family=DM+Sans:wght@400;500;600&display=swap" rel="stylesheet">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/flag-icons@7.2.3/css/flag-icons.min.css">
<style>
:root{{--bg:#0b0d13;--card:#12151f;--card2:#181c28;--border:#222738;--gold:#e8b86d;--teal:#4ecdc4;--muted:#8790b4;--text:#cdd5f0;--text2:#7a85a8;}}
*{{margin:0;padding:0;box-sizing:border-box;}}
body{{background:var(--bg);color:var(--text);font-family:'DM Sans',sans-serif;}}
a{{color:inherit;text-decoration:none;}}

.topnav{{display:flex;align-items:center;gap:20px;padding:18px 48px;border-bottom:1px solid var(--border);background:var(--card);position:sticky;top:0;z-index:100;}}
.topnav-logo{{font-family:'Playfair Display',serif;font-size:1.1rem;font-weight:700;color:var(--gold);}}
.topnav a{{font-family:'DM Mono',monospace;font-size:0.62rem;text-transform:uppercase;letter-spacing:0.14em;color:var(--muted);transition:color .2s;}}
.topnav a:hover{{color:var(--gold);}}
.topnav-current{{font-family:'DM Mono',monospace;font-size:0.62rem;text-transform:uppercase;letter-spacing:0.14em;color:var(--text);}}
.gs-btn{{font-family:'DM Mono',monospace;font-size:.60rem;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);background:var(--card2);border:1px solid var(--border);border-radius:6px;padding:7px 14px;cursor:pointer;display:flex;align-items:center;gap:7px;transition:all .2s;white-space:nowrap;}}
.gs-btn:hover{{border-color:var(--gold);color:var(--gold);}}
.gs-btn kbd{{font-family:'DM Mono',monospace;font-size:.52rem;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.15);border-radius:3px;padding:1px 5px;letter-spacing:0;}}
@media(max-width:520px){{.gs-btn kbd{{display:none;}}}}
.gs-overlay{{display:none;position:fixed;inset:0;background:rgba(0,0,0,.65);z-index:10000;backdrop-filter:blur(4px);align-items:flex-start;justify-content:center;padding-top:16vh;}}.gs-overlay.open{{display:flex;}}
.gs-modal{{background:var(--card);border:1px solid var(--border);border-radius:14px;width:min(560px,92vw);overflow:hidden;box-shadow:0 24px 64px rgba(0,0,0,.7);}}
.gs-input-wrap{{display:flex;align-items:center;gap:10px;padding:14px 18px;}}
.gs-icon{{font-size:1rem;color:var(--muted);}}
.gs-input{{flex:1;background:transparent;border:none;outline:none;color:var(--text);font-family:'DM Sans',sans-serif;font-size:.95rem;}}
.gs-input::placeholder{{color:var(--muted);}}
.gs-esc-hint{{font-family:'DM Mono',monospace;font-size:.52rem;color:var(--muted);background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.15);border-radius:3px;padding:2px 6px;cursor:pointer;flex-shrink:0;}}
.side-nav{{position:fixed;right:0;top:50%;transform:translateY(-50%);z-index:4000;display:flex;flex-direction:column;gap:0;background:rgba(18,21,31,0.92);border:1px solid var(--border);border-right:none;border-radius:10px 0 0 10px;backdrop-filter:blur(10px);overflow:hidden;}}
.side-nav a{{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;width:52px;padding:10px 4px;color:var(--muted);text-decoration:none;transition:color .15s,background .15s;}}
.side-nav a:hover{{background:rgba(255,255,255,.06);color:var(--text);}}
.side-nav a.active{{color:var(--gold);}}
.sn-icon{{font-size:.95rem;line-height:1;}}
.sn-lbl{{font-family:'DM Mono',monospace;font-size:.42rem;text-transform:uppercase;letter-spacing:.05em;line-height:1;white-space:nowrap;}}
.sn-sep{{width:32px;height:1px;background:var(--border);margin:0 auto;}}
.side-nav .sn-grp{{font-family:'DM Mono',monospace;font-size:.4rem;line-height:1;text-transform:uppercase;letter-spacing:.08em;text-align:center;color:var(--gold);border-top:1px solid var(--border);margin-top:2px;padding:5px 0 2px;}}
.side-nav .sn-sep:last-child{{display:none;}}
@media(max-width:900px){{.side-nav{{display:none;}}}}

.page-hero{{padding:40px 48px 28px;border-bottom:1px solid var(--border);}}
.page-hero h1{{font-family:'Playfair Display',serif;font-size:clamp(1.8rem,4vw,3rem);font-weight:900;background:linear-gradient(130deg,#f5d48a 0%,#e8b86d 45%,#b97c30 100%);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;margin-bottom:4px;}}
.page-hero-sub{{font-family:'DM Mono',monospace;font-size:.65rem;color:var(--muted);}}

/* one photo per month */
.msheet{{padding:22px 24px 10px;}}
@media(min-width:901px){{.msheet{{padding-right:84px;}}}}   /* clear of the side rail */
.msheet h2{{font-family:'Playfair Display',serif;font-size:clamp(1.3rem,2.6vw,1.8rem);font-weight:900;line-height:1.2;}}
.msheet p{{color:var(--muted);font-size:.84rem;margin:4px 0 14px;min-height:1.5em;}}
.ms-g{{display:grid;grid-template-columns:44px repeat(12,minmax(0,1fr));gap:3px;align-items:center;}}
.ms-m,.ms-y{{font-family:'DM Mono',monospace;font-size:.66rem;color:var(--muted);}}.ms-m{{text-align:center;padding-bottom:4px;}}
.ms-g button,.ms-g i{{display:block;aspect-ratio:4/3;width:100%;border:0;padding:0;border-radius:5px;overflow:hidden;background:var(--card2);}}
.ms-g button{{cursor:pointer;}}.ms-g i{{opacity:.35;}}
.ms-g img{{display:block;width:100%;height:100%;object-fit:cover;transition:filter .15s;}}.ms-g button:hover img{{filter:brightness(1.2);}}
.ms-g em{{font-style:normal;font-family:'DM Mono',monospace;font-size:.66rem;color:var(--muted);}}
.ms-g button[aria-pressed=true],.ms-g button:focus-visible{{outline:3px solid var(--gold);outline-offset:0;}}
@media(max-width:600px){{.msheet{{padding:16px 8px 6px;}}.ms-g{{grid-template-columns:26px repeat(12,minmax(0,1fr));gap:2px;}}.ms-g button,.ms-g i{{aspect-ratio:3/4;border-radius:3px;}}.ms-m,.ms-y{{font-size:.5rem;}}}}
.gallery-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:4px;padding:16px 24px 72px;}}
.ph-item{{position:relative;overflow:hidden;border-radius:4px;cursor:pointer;aspect-ratio:4/3;background:var(--card2);}}
.ph-item img{{width:100%;height:100%;object-fit:cover;display:block;transition:transform .2s,opacity .2s;}}
.ph-item:hover img{{transform:scale(1.05);opacity:.85;}}
.ph-tooltip{{position:absolute;bottom:0;left:0;right:0;padding:24px 8px 7px;background:linear-gradient(transparent,rgba(0,0,0,.75));font-size:.64rem;color:#fff;opacity:0;transition:opacity .2s;pointer-events:none;}}
.ph-tooltip .pv{{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}}
.ph-tooltip .pd{{font-family:'DM Mono',monospace;font-size:.56rem;color:rgba(255,255,255,.6);margin-top:1px;}}
.ph-item:hover .ph-tooltip{{opacity:1;}}

#gallery{{display:none;position:fixed;inset:0;background:rgba(0,0,0,.94);z-index:9999;flex-direction:column;align-items:center;justify-content:center;}}
#gallery.open{{display:flex;}}
#gallery-img{{max-width:90vw;max-height:82vh;object-fit:contain;border-radius:6px;}}
.gal-nav{{position:absolute;top:50%;transform:translateY(-50%);font-size:2.2rem;color:#fff;cursor:pointer;padding:18px 22px;opacity:.5;transition:opacity .2s;background:none;border:none;user-select:none;}}
.gal-nav:hover{{opacity:1;}}
#gal-prev{{left:0;}}#gal-next{{right:0;}}
.gal-close{{position:absolute;top:18px;right:24px;font-size:1.5rem;color:#fff;cursor:pointer;opacity:.5;background:none;border:none;}}.gal-close:hover{{opacity:1;}}
.gal-counter{{position:absolute;bottom:18px;font-family:'DM Mono',monospace;font-size:.70rem;color:rgba(255,255,255,.55);}}
.gal-caption{{position:absolute;bottom:40px;font-family:'DM Sans',sans-serif;font-size:.76rem;color:rgba(255,255,255,.65);max-width:80vw;text-align:center;pointer-events:none;}}
.gal-caption a{{pointer-events:auto;color:#fff;text-decoration:underline;text-underline-offset:3px;}}

.load-more{{display:block;margin:0 auto 48px;padding:11px 32px;background:var(--card);border:1px solid var(--border);border-radius:8px;font-family:'DM Mono',monospace;font-size:.64rem;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);cursor:pointer;transition:all .2s;}}
.load-more:hover{{border-color:var(--gold);color:var(--gold);}}
.sort-pills{{display:flex;gap:8px;margin-top:14px;}}
.sort-pill{{padding:5px 13px;border-radius:6px;font-family:'DM Mono',monospace;font-size:.60rem;text-transform:uppercase;letter-spacing:.1em;cursor:pointer;border:1px solid var(--border);background:var(--card2);color:var(--text2);transition:all .2s;}}
.sort-pill.active{{background:var(--gold);color:#0b0d13;border-color:var(--gold);}}
.sort-pill:hover:not(.active){{border-color:var(--gold);color:var(--gold);}}
.city-filter{{padding:8px 48px 0;}}
.country-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(175px,1fr));gap:0;}}
.country-row{{display:flex;align-items:center;gap:5px;padding:3px 6px;cursor:pointer;user-select:none;border-radius:5px;transition:background .15s;}}
.country-row:hover,.country-row.open{{background:var(--card2);}}
.country-label{{font-family:'DM Mono',monospace;font-size:.60rem;color:var(--text2);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
.country-count{{font-family:'DM Mono',monospace;font-size:.56rem;color:var(--muted);flex-shrink:0;}}
.country-arrow{{font-size:.50rem;color:var(--muted);transition:transform .2s;flex-shrink:0;}}
.country-row.open .country-arrow{{transform:rotate(90deg);}}
.cities-panel{{display:none;flex-wrap:wrap;gap:4px;padding:8px 48px 10px;border-top:1px solid var(--border);margin-top:4px;}}
.cities-panel.open{{display:flex;}}
.city-pill{{padding:2px 9px;border-radius:20px;font-family:'DM Mono',monospace;font-size:.57rem;cursor:pointer;border:1px solid var(--border);background:var(--card2);color:var(--text2);transition:all .2s;white-space:nowrap;}}
.city-pill.active{{background:var(--teal);color:#0b0d13;border-color:var(--teal);}}
.city-pill:hover:not(.active){{border-color:var(--teal);color:var(--teal);}}
.city-pill-all{{border-color:var(--gold);color:var(--gold);}}
.city-pill-all:hover,.city-pill-all.active{{background:var(--gold);color:#0b0d13;border-color:var(--gold);}}
@media(max-width:700px){{
  .topnav{{padding:12px 16px;gap:12px;}}
  .page-hero{{padding:22px 16px 16px;}}
  .city-filter{{padding:6px 16px 0;}}
  .cities-panel{{padding:6px 16px 8px;}}
  .gallery-grid{{padding:10px 10px 48px;}}
}}
@media(max-width:480px){{
  .topnav{{padding:10px 12px;gap:8px;}}
  .topnav a{{font-size:.56rem;letter-spacing:.08em;}}
  .page-hero{{padding:16px 12px 12px;}}
  .page-hero h1{{font-size:1.6rem;}}
  .page-hero-sub{{font-size:.60rem;}}
  .sort-pills{{gap:5px;margin-top:10px;}}
  .sort-pill{{font-size:.55rem;padding:4px 9px;}}
  .city-filter{{padding:4px 12px 0;}}
  .country-label{{font-size:.56rem;}}
  .cities-panel{{padding:4px 12px 6px;gap:3px;}}
  .city-pill{{font-size:.52rem;padding:2px 7px;}}
  .gallery-grid{{grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:3px;padding:8px 8px 32px;}}
  .load-more{{padding:9px 20px;font-size:.58rem;}}
}}

/* ── new look: same content, sorts and filters ── */
.page-hero{{padding:42px 48px 6px;border-bottom:none;max-width:1500px;}}
.ph-eyebrow{{font-family:'DM Mono',monospace;font-size:.62rem;letter-spacing:.22em;text-transform:uppercase;color:var(--gold);}}
.page-hero h1{{font-size:clamp(2.2rem,5.4vw,4.2rem);line-height:1.02;margin:10px 0 12px;color:#eef0f6;background:none;-webkit-text-fill-color:currentColor;}}
.page-hero h1 em{{font-style:normal;background:linear-gradient(135deg,#f6d38b,#ff9a6b 55%,#ff6fae);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;}}
.ph-facts{{display:flex;gap:6px;flex-wrap:wrap;}}
.ph-chip{{font-family:'DM Mono',monospace;font-size:.6rem;letter-spacing:.04em;padding:4px 10px;border-radius:999px;background:var(--card2);color:#d6d9e4;}}
.ph-chip a{{color:var(--gold);}}
.ph-bar{{position:sticky;top:57px;z-index:90;display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:12px 48px;background:linear-gradient(var(--bg) 72%,transparent);}}
.sort-pills{{display:inline-flex;gap:0;margin:0;background:var(--card);border:1px solid var(--border);border-radius:999px;padding:3px;}}
.sort-pill{{border:none;background:none;border-radius:999px;padding:8px 16px;font-size:.62rem;color:var(--text2);}}
.sort-pill.active{{background:linear-gradient(135deg,#f6d38b,#ff9a6b 55%,#ff6fae);color:#1a1206;border:none;}}
.sort-pill:hover:not(.active){{color:var(--text);border:none;}}
.ph-count{{margin-left:auto;font-family:'DM Mono',monospace;font-size:.6rem;color:var(--text2);}}
.city-filter{{padding:4px 48px 0;max-width:1500px;}}
.country-grid{{grid-template-columns:repeat(auto-fill,minmax(172px,1fr));gap:6px;}}
.country-row{{position:relative;overflow:hidden;gap:8px;padding:8px 10px;background:var(--card);border:1px solid var(--border);border-radius:12px;}}
.country-row:hover,.country-row.open{{background:var(--card);border-color:rgba(255,154,107,.55);}}
.country-row .fi{{font-size:1.05em!important;border-radius:3px!important;z-index:1;}}
.country-label{{font-family:'DM Sans',sans-serif;font-size:.78rem;color:var(--text);z-index:1;}}
.country-count{{font-size:.62rem;color:var(--gold);z-index:1;}}
.country-arrow{{display:none;}}
.country-share{{position:absolute;left:0;bottom:0;height:2px;background:linear-gradient(90deg,#f6d38b,#ff9a6b 60%,#ff6fae);opacity:.75;}}
.cities-panel{{gap:6px;padding:12px 48px 4px;border-top:none;}}
.city-pill{{padding:5px 11px;font-size:.6rem;border-radius:999px;}}
.city-pill.active{{background:#2fd6b5;border-color:#2fd6b5;}}
.city-pill-all:hover,.city-pill-all.active{{background:linear-gradient(135deg,#f6d38b,#ff9a6b);border-color:transparent;}}
.gallery-grid{{grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px;padding:18px 48px 72px;max-width:1500px;}}
.ph-item{{border-radius:14px;cursor:zoom-in;}}
.ph-item img{{transition:transform .5s,filter .3s;}}
.ph-item:hover img{{transform:scale(1.06);opacity:1;filter:saturate(1.1);}}
.ph-tooltip{{padding:28px 12px 10px;background:linear-gradient(transparent,rgba(9,11,16,.92));font-size:.8rem;transform:translateY(6px);transition:opacity .25s,transform .25s;}}
.ph-item:hover .ph-tooltip{{transform:none;}}
.ph-tooltip .pv{{color:#fff;}}
.ph-tooltip .pd{{display:flex;align-items:center;gap:5px;font-size:.58rem;color:#d0d4e0;margin-top:3px;}}
.load-more{{border-radius:999px;padding:11px 28px;color:var(--text);background:var(--card2);}}
#tipPhotosSection{{max-width:1500px;padding:0 48px 24px!important;}}
/* keep clear of the fixed side rail on wide screens */
@media(min-width:901px){{.city-filter,.gallery-grid,.cities-panel,.ph-bar{{padding-right:76px;}}}}
@media(max-width:700px){{
  .page-hero{{padding:26px 14px 4px;}}
  .ph-bar{{top:49px;padding:10px 14px;}}
  .ph-count{{margin-left:0;width:100%;}}
  .city-filter{{padding:4px 0 0 14px;}}
  .country-grid{{display:flex;overflow-x:auto;scrollbar-width:none;padding-right:14px;}}
  .country-grid::-webkit-scrollbar{{display:none;}}
  .country-row{{flex:0 0 auto;}}
  .country-label{{overflow:visible;}}
  .cities-panel{{padding:10px 14px 4px;}}
  .gallery-grid{{grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;padding:12px 8px 40px;}}
  .ph-item{{border-radius:8px;aspect-ratio:1;}}
  .ph-tooltip{{display:none;}}
  #tipPhotosSection{{padding:0 8px 24px!important;}}
}}
{light_theme.CSS}body.light .page-hero h1{{color:var(--text);}}
body.light .page-hero h1 em{{background-image:var(--sun);}}
body.light .ph-chip{{color:var(--text);}}
body.light .country-share{{background:var(--sun);}}
body.light .gs-btn kbd,body.light .gs-esc-hint{{background:rgba(0,0,0,.06);border-color:rgba(0,0,0,.2);}}
body.light .side-nav{{background:rgba(220,215,208,.97);}}
body.light .side-nav a:hover{{background:rgba(0,0,0,.08);}}
</style>
</head>
<body>
{light_theme.BOOT}

<nav class="topnav">
  <a href="index.html" class="topnav-logo">Check-in Journal</a>
  <span class="topnav-current">Photos</span>
  <button class="gs-btn" style="margin-left:auto" onclick="gsOpen()"><span>⌕</span> Search<kbd>⌘K</kbd></button>
</nav>
<div class="gs-overlay" id="gsOverlay" onclick="if(event.target===this)gsClose()">
  <div class="gs-modal"><div class="gs-input-wrap"><span class="gs-icon">⌕</span><input class="gs-input" id="gsInput" type="text" placeholder="Search venues, cities, trips…" autocomplete="off" spellcheck="false"><span class="gs-esc-hint" onclick="gsClose()">esc</span></div></div>
</div>

<div class="page-hero">
  <div class="ph-eyebrow">Photos · every picture from a check-in</div>
  <h1>{total + len(tip_photos):,} photos, <em id="phCountries">all countries</em></h1>
  <div class="ph-facts"><span class="ph-chip" id="phCities"></span><span class="ph-chip" id="phYears"></span>{f'<span class="ph-chip"><a href="#tipPhotosSection">+ {len(tip_photos)} tip photos ↓</a></span>' if tip_photos else ''}</div>
</div>
{sheet_html}
<div class="ph-bar" id="phBar">
  <div class="sort-pills">
    <div class="sort-pill active" id="sAll" onclick="resetAll()">All Photos</div>
    <div class="sort-pill" id="sNewest" onclick="setSort('newest')">Newest first</div>
    <div class="sort-pill" id="sOldest" onclick="setSort('oldest')">Oldest first</div>
  </div>
  <span class="ph-count" id="phCount"></span>
</div>

<div class="city-filter" id="cityFilter"></div>
<div class="cities-panel" id="citiesPanel"></div>

<div class="gallery-grid" id="galleryGrid"></div>
<button class="load-more" id="loadMore" onclick="loadMore()">Load more</button>

<div id="tipPhotosSection" style="display:none;padding:0 24px 24px;">
  <div style="font-family:'Playfair Display',serif;font-size:1.4rem;font-weight:700;color:var(--gold);padding:32px 0 12px;border-top:1px solid var(--border);">Tip Photos</div>
  <div class="gallery-grid" id="tipGalleryGrid" style="padding:0;"></div>
</div>

<div id="gallery" onclick="if(event.target===this)closeGallery()">
  <img id="gallery-img" alt="">
  <button class="gal-nav" id="gal-prev" onclick="event.stopPropagation();galPrev()">&#8592;</button>
  <button class="gal-nav" id="gal-next" onclick="event.stopPropagation();galNext()">&#8594;</button>
  <button class="gal-close" onclick="closeGallery()">&#10005;</button>
  <div class="gal-caption" id="gal-caption"></div>
  <div class="gal-counter" id="gal-counter"></div>
</div>

<script>
// Packed by gen_photos.pack_photos(): string tables + [file, venue#, city#, country#, ts] rows.
const _MON = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
function unpackPhotos(P) {{
  return P.r.map(a => {{
    const d = a[4] ? new Date(a[4] * 1000) : null;
    return {{
      src: P.base + (a[0][0] === '!' ? a[0].slice(1) : P.pfx + a[0]),
      venue: P.V[a[1]], venue_id: P.I[a[5]], city: P.C[a[2]], country: P.K[a[3]], ts: a[4],
      date: d ? String(d.getUTCDate()).padStart(2, '0') + ' ' + _MON[d.getUTCMonth()] + ' ' + d.getUTCFullYear() : '',
    }};
  }});
}}
// the first page is inline; the full set (photos_data.json) replaces it once fetched
let PHOTOS_NEWEST = unpackPhotos({photos_json});
let PHOTOS_OLDEST = [...PHOTOS_NEWEST].reverse();
const TIP_PHOTOS = {tip_photos_json};
const COUNTRIES = COUNTRIES_PLACEHOLDER;
const PAGE = 300;
let sorted = PHOTOS_NEWEST, loaded = 0, galleryIdx = 0;
let tipGalIdx = 0, galMode = 'photos'; // 'photos' or 'tips'
let activeMonth = null, activeCity = null, sortOrder = 'newest';

const CTRY_CODE = {{{{CTRY_CODE_JSON}}}};
function flag(c){{const code=(CTRY_CODE[c]||'').toLowerCase();return code?`<span class="fi fi-${{code}}" style="border-radius:2px;font-size:.9em;vertical-align:middle;flex-shrink:0"></span>`:''}}

function esc(s){{return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}}

// Build country grid + full-width cities panel
let openCountry = null;
const citiesPanel = document.getElementById('citiesPanel');
(function(){{
  const wrap = document.getElementById('cityFilter');
  const grid = document.createElement('div');
  grid.className = 'country-grid';
  wrap.appendChild(grid);
  const maxCtr = Math.max(1, ...COUNTRIES.map(c => c.count));
  COUNTRIES.forEach(ctr => {{
    const row = document.createElement('div');
    row.className = 'country-row';
    row.id = 'ctr-' + ctr.country;
    row.innerHTML = `${{flag(ctr.country)}}<span class="country-label">${{esc(ctr.country)}}</span><span class="country-count">${{ctr.count}}</span><span class="country-arrow">▶</span><i class="country-share" style="width:${{Math.max(4, Math.round(100 * ctr.count / maxCtr))}}%"></i>`;
    row.onclick = () => toggleCountry(ctr);
    grid.appendChild(row);
  }});
}})();

function toggleCountry(ctr){{
  const row = document.getElementById('ctr-' + ctr.country);
  if(openCountry === ctr.country){{
    // close — back to unfiltered state
    row.classList.remove('open');
    citiesPanel.classList.remove('open');
    citiesPanel.innerHTML = '';
    openCountry = null;
    activeCity = null;
    sortOrder = 'newest';
    document.getElementById('sAll').classList.add('active');
    document.getElementById('sNewest').classList.remove('active');
    document.getElementById('sOldest').classList.remove('active');
    applyFilter();
    return;
  }}
  // close previous
  if(openCountry){{
    const prev = document.getElementById('ctr-' + openCountry);
    if(prev) prev.classList.remove('open');
  }}
  row.classList.add('open');
  openCountry = ctr.country;
  // Build cities panel
  citiesPanel.innerHTML = '';
  // "All" pill
  const all = document.createElement('div');
  all.className = 'city-pill city-pill-all';
  all.id = 'city-all';
  all.textContent = 'All ' + ctr.country;
  all.onclick = () => setCity(null);
  citiesPanel.appendChild(all);
  ctr.cities.forEach(c => {{
    const p = document.createElement('div');
    p.className = 'city-pill';
    p.dataset.city = c.city;
    p.textContent = c.city + ' ' + c.count;
    p.onclick = () => setCity(c.city);
    citiesPanel.appendChild(p);
  }});
  citiesPanel.classList.add('open');
  document.getElementById('sAll').classList.remove('active');
  setCity(null); // reset city filter, apply country filter
}}

function applyFilter(){{
  const base = sortOrder==='oldest' ? PHOTOS_OLDEST : PHOTOS_NEWEST;
  sorted = activeCity ? base.filter(p => p.city === activeCity) : (openCountry ? base.filter(p => p.country === openCountry) : base);
  if(activeMonth) sorted = sorted.filter(p => p.ts && new Date(p.ts * 1000).toISOString().slice(0, 7) === activeMonth);
  document.getElementById('galleryGrid').innerHTML='';
  loaded=0;
  loadMore();
}}
function setSort(order){{
  sortOrder=order;
  document.getElementById('sAll').classList.remove('active');
  document.getElementById('sNewest').classList.toggle('active', order==='newest');
  document.getElementById('sOldest').classList.toggle('active', order==='oldest');
  applyFilter();
}}
// A month of the sheet: its photos fill the grid; the same month again, or All Photos, clears it.
const MS_NOTE = (document.getElementById('msN') || {{}}).textContent;
function markMonth(){{
  document.querySelectorAll('.ms-g button').forEach(b => b.setAttribute('aria-pressed', b.dataset.ym === activeMonth));
  const n = document.getElementById('msN'), b = activeMonth && document.querySelector('.ms-g button[data-ym="' + activeMonth + '"]');
  if(n) n.textContent = b ? b.title : MS_NOTE;
}}
function setMonth(ym){{
  const on = ym !== activeMonth;
  resetAll();
  if(!on) return;
  activeMonth = ym; markMonth();
  document.getElementById('sAll').classList.remove('active');
  history.replaceState(null, '', '#' + ym);
  applyFilter();
  document.getElementById('phBar').scrollIntoView({{behavior: 'smooth'}});
}}
function resetAll(){{
  activeCity=null;
  activeMonth=null; markMonth();
  if(/^#[0-9]{{4}}-[0-9]{{2}}$/.test(location.hash)) history.replaceState(null, '', location.pathname);
  if(openCountry){{
    const prev=document.getElementById('ctr-'+openCountry);
    if(prev) prev.classList.remove('open');
  }}
  openCountry=null;
  citiesPanel.classList.remove('open');
  citiesPanel.innerHTML='';
  sortOrder='newest';
  document.getElementById('sAll').classList.add('active');
  document.getElementById('sNewest').classList.remove('active');
  document.getElementById('sOldest').classList.remove('active');
  applyFilter();
}}
function setCity(city){{
  activeCity=city;
  // update pill highlights
  citiesPanel.querySelectorAll('.city-pill').forEach(p=>p.classList.remove('active'));
  if(!city){{
    const allPill = document.getElementById('city-all');
    if(allPill) allPill.classList.add('active');
  }} else {{
    citiesPanel.querySelectorAll('.city-pill[data-city]').forEach(p=>{{
      if(p.dataset.city===city) p.classList.add('active');
    }});
  }}
  // switch to oldest when a city is selected
  if(city){{
    sortOrder='oldest';
    document.getElementById('sAll').classList.remove('active');
    document.getElementById('sNewest').classList.remove('active');
    document.getElementById('sOldest').classList.add('active');
  }}
  applyFilter();
}}

function renderBatch(start, end){{
  const grid = document.getElementById('galleryGrid');
  const frag = document.createDocumentFragment();
  for(let i=start;i<end&&i<sorted.length;i++){{
    const p=sorted[i];
    const div=document.createElement('div');
    div.className='ph-item';
    div.innerHTML=`<img src="${{pixT(p.src)}}" loading="lazy" alt="${{esc(p.venue)}}"><div class="ph-tooltip"><div class="pv">${{esc(p.venue)}}</div><div class="pd">${{flag(p.country)}} ${{esc(p.city||p.country||'')}}${{p.city&&p.date?' · ':''}}${{esc(p.date||'')}}</div></div>`;
    div.onclick=(()=>{{const idx=i;return()=>openGallery(idx);}})();
    frag.appendChild(div);
  }}
  grid.appendChild(frag);
}}

function loadMore(){{
  const end=Math.min(loaded+PAGE, sorted.length);
  renderBatch(loaded, end);
  loaded=end;
  document.getElementById('phCount').textContent=sorted.length.toLocaleString('en-US')+' photos'+(activeMonth?' · '+_MON[+activeMonth.slice(5)-1]+' '+activeMonth.slice(0,4):'')+(activeCity?' · '+activeCity:(openCountry?' · '+openCountry:activeMonth?'':' · tap a country to filter'));
  document.getElementById('loadMore').style.display=loaded>=sorted.length?'none':'block';
}}
loadMore();
fetch({photos_url_json}).then(r=>{{if(!r.ok)throw new Error('HTTP '+r.status);return r.json();}}).then(P=>{{
  PHOTOS_NEWEST=unpackPhotos(P); PHOTOS_OLDEST=[...PHOTOS_NEWEST].reverse();
  if(activeMonth||activeCity||openCountry||sortOrder==='oldest') applyFilter();
  else {{ sorted=PHOTOS_NEWEST; loadMore(); }}
  photoStats();
}}).catch(()=>{{}});
if(/^#[0-9]{{4}}-[0-9]{{2}}$/.test(location.hash) && document.querySelector('.ms-g button[data-ym="' + location.hash.slice(1) + '"]')) setMonth(location.hash.slice(1));
photoStats();
function photoStats(){{
  // distinct cities of the photos themselves (COUNTRIES only lists each country's top cities)
  const nCities=new Set(PHOTOS_NEWEST.map(p=>p.city).filter(Boolean)).size;
  document.getElementById('phCountries').textContent=COUNTRIES.length+' countries';
  document.getElementById('phCities').textContent=nCities.toLocaleString('en-US')+' cities';
  const ys=PHOTOS_NEWEST.map(p=>p.ts).filter(Boolean);
  if(ys.length) document.getElementById('phYears').textContent=new Date(Math.min(...ys)*1000).getUTCFullYear()+' – '+new Date(Math.max(...ys)*1000).getUTCFullYear();
}}

function openGallery(idx){{galMode='photos';galleryIdx=idx;showGalItem();document.getElementById('gallery').classList.add('open');}}
function galCaption(p){{
  // the place opens its own page, like everywhere else on the site
  document.getElementById('gal-caption').innerHTML=(p.venue_id?`<a href="/venue.html#${{esc(p.venue_id)}}">${{esc(p.venue)}}</a>`:esc(p.venue))+(p.date?' · '+esc(p.date):'');
}}
function showGalItem(){{
  if(galMode==='tips'){{const p=TIP_PHOTOS[tipGalIdx];document.getElementById('gallery-img').src=p.src;document.getElementById('gal-counter').textContent=(tipGalIdx+1)+' / '+TIP_PHOTOS.length;galCaption(p);return;}}
  const p=sorted[galleryIdx];document.getElementById('gallery-img').src=p.src;document.getElementById('gal-counter').textContent=(galleryIdx+1)+' / '+sorted.length;galCaption(p);
}}
function closeGallery(){{document.getElementById('gallery').classList.remove('open');document.getElementById('gallery-img').src='';}}
function galPrev(){{if(galMode==='tips'){{tipGalIdx=(tipGalIdx-1+TIP_PHOTOS.length)%TIP_PHOTOS.length;}}else{{galleryIdx=(galleryIdx-1+sorted.length)%sorted.length;}}showGalItem();}}
function galNext(){{if(galMode==='tips'){{tipGalIdx=(tipGalIdx+1)%TIP_PHOTOS.length;}}else{{galleryIdx=(galleryIdx+1)%sorted.length;}}showGalItem();}}
document.addEventListener('keydown',e=>{{const g=document.getElementById('gallery');if(!g.classList.contains('open'))return;if(e.key==='ArrowLeft')galPrev();else if(e.key==='ArrowRight')galNext();else if(e.key==='Escape')closeGallery();}});

// ── Tip photos section ──
if(TIP_PHOTOS.length){{
  document.getElementById('tipPhotosSection').style.display='';
  const grid=document.getElementById('tipGalleryGrid');
  const frag=document.createDocumentFragment();
  TIP_PHOTOS.forEach((p,i)=>{{
    const div=document.createElement('div');
    div.className='ph-item';
    div.innerHTML=`<img src="${{pixT(p.src)}}" loading="lazy" alt="${{esc(p.venue)}}"><div class="ph-tooltip"><div class="pv">${{esc(p.venue)}}</div><div class="pd">${{esc(p.text||'').slice(0,60)}}${{p.text&&p.text.length>60?'…':''}}</div></div>`;
    div.onclick=(()=>{{const idx=i;return()=>openTipGallery(idx);}})();
    frag.appendChild(div);
  }});
  grid.appendChild(frag);
}}

function openTipGallery(idx){{galMode='tips';tipGalIdx=idx;showGalItem();document.getElementById('gallery').classList.add('open');}}
</script>
<script>
function gsOpen(){{document.getElementById('gsOverlay').classList.add('open');document.getElementById('gsInput').focus();}}
function gsClose(){{document.getElementById('gsOverlay').classList.remove('open');}}
document.getElementById('gsInput').addEventListener('keydown',function(e){{if(e.key==='Enter'&&this.value.trim()){{location.href='search.html?q='+encodeURIComponent(this.value.trim());}}if(e.key==='Escape')gsClose();}});
document.addEventListener('keydown',function(e){{if((e.metaKey||e.ctrlKey)&&e.key==='k'){{e.preventDefault();gsOpen();}}if(e.key==='Escape'&&document.getElementById('gsOverlay').classList.contains('open'))gsClose();}});
</script>
<nav class="side-nav" aria-label="Page shortcuts">
  <a href="index.html"><span class="sn-icon">🏠</span><span class="sn-lbl">Home</span></a>
  <div class="sn-grp">Journal</div>
  <a href="feed.html"><span class="sn-icon">📰</span><span class="sn-lbl">Feed</span></a>
  <a href="tips.html"><span class="sn-icon">💬</span><span class="sn-lbl">Tips</span></a>
  <a href="ratings.html"><span class="sn-icon">⭐</span><span class="sn-lbl">Rated</span></a>
  <a href="photos.html" class="active"><span class="sn-icon">📷</span><span class="sn-lbl">Photos</span></a>
  <div class="sn-grp">Places</div>
  <a href="trips.html"><span class="sn-icon">✈</span><span class="sn-lbl">Trips</span></a>
  <a href="lists.html"><span class="sn-icon">📋</span><span class="sn-lbl">Lists</span></a>
  <a href="world_cities.html"><span class="sn-icon">🌐</span><span class="sn-lbl">Cities</span></a>
  <a href="venues.html"><span class="sn-icon">🏢</span><span class="sn-lbl">Venues</span></a>
  <div class="sn-grp">Insights</div>
  <a href="stats.html"><span class="sn-icon">📊</span><span class="sn-lbl">Stats</span></a>
  <a href="companions.html"><span class="sn-icon">👥</span><span class="sn-lbl">With</span></a>
</nav>
</body>
</html>"""

    html = html.replace("COUNTRIES_PLACEHOLDER", countries_json)
    Path(out_path).write_text(html, encoding="utf-8")
    print(f"photos.html → {out_path}  ({total:,} photos, {Path(out_path).stat().st_size//1024:,} KB)", file=sys.stderr)
