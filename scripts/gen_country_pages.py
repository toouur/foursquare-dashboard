#!/usr/bin/env python3
# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""gen_country_pages.py — per-country detail pages (audit #10).

Emits one `country-<slug>.html` per country that appears in the check-in data,
and one `city-<slug>.html` per city with at least CITY_MIN_CHECKINS check-ins
(same layout; neighbourhoods instead of cities, home eras tinted).
Each page is a clean, self-contained magazine card (no side-nav, no external
JS) summarising everything that happened in that country:

  * hero — a photo from the country, flag, name, first/last visit; then KPIs
  * a tile-free dot map of every venue (inline SVG, top cities labelled)
  * a by-year activity bar strip over the whole 2007-now span
  * top cities / top venues / top categories
  * trips that touched the country (linking to trip-<id>.html)
  * a photo strip (when photos are available)
  * a few of the longest shouts written there

The slug is the ISO 3166-1 alpha-2 code when known (`country-by.html`,
`country-us.html`), falling back to an ASCII slug of the name. The index page's
country grid links to these with the SAME slug rule (see `countrySlug()` in
templates/index.html.tmpl), so the two must stay in lock-step.

Output is gitignored (`country-*.html`) and shipped by the CI cp glob.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import light_theme
from closed_marks import marker, score_cell, score_tag
from metrics.companions import collect_companions
from metrics.localtime import row_local
from metrics.pages import opening
from metrics.venues import _f, _Localiser, clean_shout
from transform import PIN_CATEGORIES

CTRY_CODE: dict[str, str] = {}

SITE_URL = "https://4sq.pages.dev"
CITY_MIN_CHECKINS = 20     # a city gets its own page from this many check-ins
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _load_flags(config_dir: Path) -> None:
    global CTRY_CODE
    if CTRY_CODE:
        return
    p = config_dir / "country_flags.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            CTRY_CODE = {k: v for k, v in data.items() if not k.startswith("_")}
        except Exception:
            CTRY_CODE = {}


def country_slug(country: str) -> str:
    """ISO alpha-2 (lower) when known, else an ASCII slug of the name.

    MUST mirror `countrySlug()` in templates/index.html.tmpl — the index country
    grid links here with the identical rule.
    """
    code = CTRY_CODE.get(country, "")
    if code:
        return code.lower()
    out = []
    for ch in country.lower():
        out.append(ch if ("a" <= ch <= "z" or "0" <= ch <= "9") else "-")
    slug = "".join(out)
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-") or "x"


def _flag(country: str) -> str:
    code = CTRY_CODE.get(country, "")
    return f'<span class="fi fi-{code.lower()}"></span>' if code else ""


def _esc(s) -> str:
    if s is None:
        return ""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _fmt_date(d: datetime) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"


PAGE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{site}/{page}">
<meta property="og:type" content="article">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@400;500;700;900&family=DM+Sans:wght@400;500;600;700&family=DM+Mono&display=swap" rel="stylesheet">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/flag-icon-css/6.6.6/css/flag-icons.min.css">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
:root{{--bg:#0a0c12;--card:#12141c;--card2:#181a24;--border:#222738;--text:#e0e2ec;--muted:#7a85a8;--gold:#e8b86d;--teal:#4ec9b0;--rose:#e8778a;}}
*{{box-sizing:border-box;margin:0;padding:0;}}
body{{background:var(--bg);color:var(--text);font-family:'DM Sans',sans-serif;line-height:1.55;overflow-x:hidden;}}
a{{color:var(--teal);}}
.crumb{{position:fixed;top:14px;left:18px;z-index:200;font-family:'DM Mono',monospace;font-size:.58rem;text-transform:uppercase;letter-spacing:.14em;color:var(--muted);background:rgba(18,21,31,.85);backdrop-filter:blur(8px);border:1px solid var(--border);padding:6px 12px;border-radius:6px;text-decoration:none;}}
.crumb:hover{{color:var(--gold);}}
.wrap{{max-width:960px;margin:0 auto;padding:88px 22px 120px;}}
.hero-flag{{font-size:0;line-height:0;margin-bottom:16px;}}
.hero-flag .fi{{width:96px;height:72px;border-radius:8px;box-shadow:0 8px 26px rgba(0,0,0,.5);}}
.hero-name{{font-family:'Playfair Display',serif;font-size:clamp(2.4rem,6vw,4.2rem);font-weight:900;line-height:1.08;letter-spacing:-.02em;padding-bottom:.08em;background:linear-gradient(150deg,#f5d48a 0%,#e8b86d 40%,#b97c30 100%);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;}}
.hero-sub{{font-family:'DM Mono',monospace;font-size:.66rem;text-transform:uppercase;letter-spacing:.16em;color:var(--muted);margin-top:12px;}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:34px 0 12px;}}
.kpi{{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:18px 16px;text-align:center;}}
.kpi-num{{font-family:'Playfair Display',serif;font-size:2rem;font-weight:700;color:var(--gold);line-height:1;}}
.kpi-lbl{{font-family:'DM Mono',monospace;font-size:.54rem;text-transform:uppercase;letter-spacing:.13em;color:var(--muted);margin-top:7px;}}
section{{margin-top:52px;}}
.sec-h{{font-family:'DM Mono',monospace;font-size:.6rem;text-transform:uppercase;letter-spacing:.2em;color:var(--gold);margin-bottom:16px;}}
.years{{display:flex;align-items:flex-end;gap:6px;height:148px;padding:8px 0;overflow-x:auto;overflow-y:hidden;}}
.yr-bar{{display:flex;flex-direction:column;align-items:center;gap:6px;flex:0 0 auto;min-width:34px;}}
.yr-bar .bar{{width:22px;background:linear-gradient(180deg,#f5d48a,#b97c30);border-radius:4px 4px 0 0;}}
.yr-bar .yr-lbl{{font-family:'DM Mono',monospace;font-size:.52rem;color:var(--muted);}}
.yr-bar .yr-n{{font-family:'DM Mono',monospace;font-size:.5rem;color:var(--teal);}}
.cols{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:26px;}}
.rank-list{{display:flex;flex-direction:column;gap:4px;}}
.rank-row{{display:grid;grid-template-columns:20px 1fr auto;gap:8px;align-items:center;padding:4px 6px;border-radius:6px;}}
.rank-row:hover{{background:var(--card2);}}
.rank-i{{font-family:'DM Mono',monospace;font-size:.6rem;color:var(--muted);}}
.rank-name{{font-size:.85rem;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
.rank-name a{{color:inherit;text-decoration:none;transition:color .15s;}}
.rank-row:hover .rank-name a{{color:var(--gold);}}
.rank-n{{font-family:'DM Mono',monospace;font-size:.72rem;color:var(--teal);text-align:right;}}
.rank-row.ven{{grid-template-columns:20px minmax(0,1fr) 42px 40px;}}
.trips{{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:10px;}}
.trips .trip-card.more{{display:none;}}
.trips.all .trip-card.more{{display:block;}}
.more-btn{{display:block;margin:14px auto 0;background:var(--card2);border:1px solid var(--border);border-radius:999px;padding:8px 18px;font-family:'DM Mono',monospace;font-size:.6rem;letter-spacing:.1em;color:var(--text);cursor:pointer;}}
.more-btn:hover{{border-color:var(--gold);color:var(--gold);}}
.trip-card{{display:block;background:var(--card);border:1px solid var(--border);border-radius:14px;padding:14px 16px;text-decoration:none;color:var(--text);transition:border-color .2s,transform .2s;}}
.trip-card:hover{{border-color:var(--gold);transform:translateY(-2px);}}
.trip-name{{font-family:'Playfair Display',serif;font-size:1.1rem;font-weight:700;color:var(--gold);margin-bottom:4px;}}
.trip-meta{{font-family:'DM Mono',monospace;font-size:.58rem;color:var(--muted);letter-spacing:.04em;}}
.photos{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;}}
.photos img{{width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:8px;background:var(--card2);}}
.shouts{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px;}}
.shout{{position:relative;background:var(--card);border:1px solid var(--border);border-radius:14px;padding:14px 16px 12px 22px;font-family:'Playfair Display',serif;font-style:italic;font-size:.98rem;color:#e8e9ee;line-height:1.5;}}
.shout::before{{content:'';position:absolute;left:10px;top:16px;bottom:16px;width:3px;border-radius:2px;background:linear-gradient(180deg,#f6d38b,#ff6fae);}}
.log-btn{{width:100%;display:flex;justify-content:space-between;align-items:center;gap:12px;background:var(--card);border:1px solid var(--border);border-radius:14px;padding:14px 18px;color:var(--text);font-family:'DM Sans',sans-serif;font-size:.92rem;cursor:pointer;text-align:left;}}
.log-btn:hover{{border-color:var(--gold);}}
.log-btn b{{font-family:'DM Mono',monospace;font-size:.6rem;letter-spacing:.12em;color:var(--gold);font-weight:400;white-space:nowrap;}}
.log{{display:none;margin-top:10px;}}
.log.open{{display:block;}}
.log input{{width:100%;background:var(--card);border:1px solid var(--border);border-radius:999px;padding:10px 16px;color:var(--text);font-size:.85rem;outline:none;margin-bottom:6px;}}
.log input:focus{{border-color:var(--gold);}}
.log-m{{font-family:'DM Mono',monospace;font-size:.6rem;letter-spacing:.14em;text-transform:uppercase;color:var(--gold);padding:16px 2px 6px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;}}
.log-m span{{color:var(--muted);}}
.log-r{{display:grid;grid-template-columns:104px minmax(0,1fr) auto;gap:10px;align-items:baseline;padding:7px 2px;border-bottom:1px solid rgba(255,255,255,.04);}}
.log-r .d{{font-family:'DM Mono',monospace;font-size:.62rem;color:var(--muted);white-space:nowrap;}}
.log-r .d b{{font-weight:400;margin-left:6px;color:#9aa3c0;}}
.log-r .v{{font-size:.86rem;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
.log-r .v a{{color:var(--text);text-decoration:none;}}
.log-r .v a:hover{{color:var(--gold);}}
.log-r .v i{{font-style:normal;color:var(--muted);font-size:.76rem;}}
.log-r .c{{font-family:'DM Mono',monospace;font-size:.58rem;color:var(--teal);white-space:nowrap;max-width:140px;overflow:hidden;text-overflow:ellipsis;}}
.log-r.rf .v{{opacity:.75;}}
.log-n{{font-family:'DM Mono',monospace;font-size:.6rem;color:var(--muted);padding:6px 2px;}}
@media(max-width:600px){{.log-r{{grid-template-columns:54px minmax(0,1fr);align-items:center;}}.log-r .c{{display:none;}}.log-r .d b{{display:block;margin-left:0;}}}}
.shout-meta{{font-family:'DM Mono',monospace;font-size:.55rem;color:var(--muted);margin-top:8px;font-style:normal;letter-spacing:.04em;}}
@media(max-width:600px){{.wrap{{padding:78px 16px 90px;}}}}
/* 2026 refresh: photo hero, sunset gradient, dot map, cards */
.hero{{position:relative;min-height:440px;display:flex;align-items:flex-end;overflow:hidden;}}
.hero-bg{{position:absolute;inset:0;background:var(--card2) center/cover no-repeat;filter:brightness(.42) saturate(1.05);transform:scale(1.04);}}
.hero-bg.none{{background:radial-gradient(ellipse at 30% 20%,rgba(255,154,107,.18),transparent 60%),radial-gradient(ellipse at 80% 80%,rgba(255,111,174,.12),transparent 60%);filter:none;}}
.hero::after{{content:'';position:absolute;inset:0;background:linear-gradient(180deg,rgba(10,12,18,.2) 0%,rgba(10,12,18,.35) 45%,var(--bg) 100%);}}
.hero-in{{position:relative;z-index:1;width:100%;max-width:960px;margin:0 auto;padding:110px 22px 34px;}}
.hero-name{{display:inline-block;background:linear-gradient(150deg,#f6d38b 0%,#ff9a6b 55%,#ff6fae 100%);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;}}
.hero-sub{{color:#c4cbe0;}}
.wrap{{padding-top:10px;}}
.kpis{{grid-template-columns:repeat(4,1fr);margin-top:6px;}}
.kpi{{border-radius:18px;text-align:left;background:rgba(18,21,31,.85);}}
.kpi-num{{font-size:2.1rem;background:linear-gradient(135deg,#f6d38b,#ff9a6b 55%,#ff6fae);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;}}
.sec-h{{color:#ff9a6b;}}
.cmap{{background:var(--card);border:1px solid var(--border);border-radius:20px;padding:10px;overflow:hidden;}}
.cmap svg{{display:block;width:100%;height:auto;}}
.cmap circle{{fill:#ff9a6b;fill-opacity:.55;}}
.cmap circle.hot{{fill:#f6d38b;fill-opacity:.85;}}
.cmap text{{font-family:'DM Mono',monospace;font-size:11px;fill:#e0e2ec;paint-order:stroke;stroke:#12141c;stroke-width:3px;letter-spacing:.04em;}}
.years{{gap:4px;height:130px;overflow:visible;}}
.yr-bar{{flex:1 1 0;min-width:0;}}
.yr-bar .bar{{width:100%;border-radius:6px 6px 2px 2px;background:linear-gradient(180deg,#ff9a6b,#f6d38b);}}
.yr-bar.zero .bar{{background:var(--border);}}
.yr-bar.zero .yr-n{{visibility:hidden;}}
.yr-bar .yr-n{{color:#f6b98b;}}
.cols>div{{background:var(--card);border:1px solid var(--border);border-radius:18px;padding:16px 14px 12px;}}
.rank-n{{color:#f6b98b;}}
.trip-card{{padding:0;overflow:hidden;border-radius:18px;}}
.trip-card:hover{{border-color:#ff9a6b;}}
.trip-cover{{aspect-ratio:16/9;background:var(--card2) center/cover no-repeat;}}
.trip-cover.none{{aspect-ratio:auto;height:6px;background:linear-gradient(90deg,#f6d38b,#ff9a6b 55%,#ff6fae);opacity:.7;}}
.trip-body{{padding:12px 16px 14px;}}
.trip-name{{color:#f6b98b;}}
.photos{{grid-template-columns:repeat(4,minmax(0,1fr));}}
.photos img{{border-radius:12px;}}
.photos img:first-child{{grid-column:span 2;grid-row:span 2;height:100%;aspect-ratio:auto;contain:size;}}
.log-btn:hover,.more-btn:hover{{border-color:#ff9a6b;}}
.hero-sub a{{color:#f6d38b;text-decoration:none;}}
.hero-sub a:hover{{color:#ff9a6b;}}
.home-tag{{font-weight:400;color:#0b0d13;background:#4ec9b0;border-radius:999px;padding:2px 9px;white-space:nowrap;}}
.yr-bar.home .bar{{background:linear-gradient(180deg,#7fe0cb,#3aa892);}}
/* the opening story, the years beside it */
.intro{{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:26px 44px;align-items:end;margin:10px 0 30px;}}
.story{{font-family:'Playfair Display',serif;font-size:clamp(1.12rem,2.1vw,1.42rem);font-weight:500;line-height:1.5;max-width:46ch;overflow-wrap:anywhere;}}
.story b{{font-weight:700;color:var(--gold);}}
.intro .sec-h{{margin-bottom:6px;}}
.intro .yr-bar{{max-width:52px;}}
.intro .yr-bar .yr-lbl{{font-size:.6rem;writing-mode:horizontal-tb;transform:none;}}
.years.lived .yr-bar:not(.home):not(.zero) .bar{{background:#3b4360;}}
.yr-bar.now .bar,.years.lived .yr-bar.now .bar{{background:linear-gradient(180deg,#ffe3a3,#e8b86d);}}
@media(max-width:700px){{.intro{{grid-template-columns:minmax(0,1fr);}}.many .yr-bar:nth-last-child(even) .yr-lbl{{visibility:hidden;}}.many .yr-bar .yr-lbl{{white-space:nowrap;}}}}
.legend{{float:right;color:var(--muted);letter-spacing:.12em;}}
.legend i{{display:inline-block;width:9px;height:9px;border-radius:2px;background:#4ec9b0;margin-right:6px;vertical-align:-1px;}}
.lmap{{height:440px;border-radius:20px;border:1px solid var(--border);overflow:hidden;background:#0d0f16;}}
.lmap .leaflet-control-attribution{{background:rgba(10,12,18,.7);color:#7a85a8;font-size:.55rem;}}
.lmap .leaflet-control-attribution a{{color:#9aa3c0;}}
.lmap .leaflet-bar{{border:1px solid var(--border);box-shadow:none;}}
.lmap .leaflet-bar a{{background:rgba(18,21,31,.9);color:var(--text);border-bottom-color:var(--border);}}
.lmap .leaflet-bar a:hover{{background:var(--card2);color:#ff9a6b;}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;}}
.chip{{display:inline-flex;gap:6px;align-items:baseline;padding:4px 10px;border:1px solid var(--border);border-radius:999px;background:var(--card);font-size:.78rem;color:var(--text);text-decoration:none;}}
.chip b{{font-family:'DM Mono',monospace;font-weight:400;font-size:.66rem;color:var(--muted);}}
.chip.miss{{border-style:dashed;color:var(--muted);background:none;}}
.sec-note{{color:var(--muted);font-size:.8rem;margin:-6px 0 12px;}}
a.chip{{border-color:#5a4632;color:#f6d38b;}}
a.chip b{{color:#c9a27a;}}
a.chip:hover{{border-color:#ff9a6b;color:#ff9a6b;}}
.photos img{{cursor:zoom-in;transition:filter .15s;}}
.photos img:hover{{filter:brightness(1.12);}}
.lb{{position:fixed;inset:0;z-index:1000;background:rgba(5,6,10,.94);display:none;align-items:center;justify-content:center;}}
.lb.open{{display:flex;}}
.lb img{{max-width:92vw;max-height:84vh;border-radius:10px;box-shadow:0 10px 40px rgba(0,0,0,.6);}}
.lb-cap{{position:absolute;left:0;right:0;bottom:18px;text-align:center;font-family:'DM Mono',monospace;font-size:.64rem;letter-spacing:.08em;color:#c4cbe0;padding:0 60px;}}
.lb button{{position:absolute;background:rgba(18,21,31,.8);border:1px solid var(--border);color:var(--text);border-radius:999px;width:44px;height:44px;font-size:1.3rem;cursor:pointer;}}
.lb button:hover{{border-color:#ff9a6b;color:#ff9a6b;}}
.lb-x{{top:16px;right:16px;}}
.lb-p{{left:16px;top:50%;transform:translateY(-50%);}}
.lb-n{{right:16px;top:50%;transform:translateY(-50%);}}
@media(max-width:700px){{.lmap{{height:340px;}}.lb-p,.lb-n{{top:auto;bottom:52px;transform:none;}}}}
@media(max-width:700px){{.cmap text{{font-size:26px;stroke-width:5px;}}.cmap circle{{transform-box:fill-box;}}.kpis{{grid-template-columns:1fr 1fr;}}.photos{{grid-template-columns:repeat(3,minmax(0,1fr));}}.hero{{min-height:340px;}}.yr-bar .yr-lbl{{font-size:.42rem;writing-mode:vertical-rl;transform:rotate(180deg);}}.yr-bar .yr-n{{display:none;}}}}
@media(max-width:600px){{.wrap{{padding:6px 16px 90px;}}.hero-in{{padding:96px 16px 26px;}}}}
{light_css}/* the header stays a dark photo with light text */
body.light .hero::after{{background:linear-gradient(180deg,rgba(10,12,18,.15),rgba(10,12,18,.6));}}
body.light .hero-bg.none{{background:radial-gradient(ellipse at 30% 20%,rgba(255,154,107,.3),transparent 60%),radial-gradient(ellipse at 80% 80%,rgba(255,111,174,.22),transparent 60%),#1b1822;}}
body.light .kpi{{background:var(--card);}}
body.light .kpi-num{{background-image:var(--sun);}}
body.light .sec-h,body.light .rank-n,body.light .trip-name,body.light .yr-bar .yr-n,body.light a.chip:hover{{color:var(--accent);}}
body.light .yr-bar .bar{{background:linear-gradient(180deg,#c4552d,#d9a04a);}}
body.light .yr-bar.zero .bar{{background:var(--border);}}
body.light .years.lived .yr-bar:not(.home):not(.zero) .bar{{background:#a9a497;}}
body.light .yr-bar.home .bar{{background:linear-gradient(180deg,#3aa892,#1f7a6b);}}
body.light .yr-bar.now .bar,body.light .years.lived .yr-bar.now .bar{{background:linear-gradient(180deg,#b06a12,#7a3e00);}}
body.light .legend i{{background:#2a8c7c;}}
body.light .cmap circle{{fill:#c4552d;}}
body.light .cmap circle.hot{{fill:#a8661a;}}
body.light .cmap text{{fill:var(--text);stroke:var(--card);}}
body.light .shout{{color:var(--text);}}
body.light .log-r{{border-bottom-color:rgba(0,0,0,.09);}}
body.light .log-r .d b{{color:var(--muted);}}
body.light a.chip{{border-color:#b89468;color:var(--gold);}}
body.light a.chip b{{color:#6e4a22;}}
body.light .lmap .leaflet-bar a{{color:#e0e2ec;border-bottom-color:#222738;}}
body.light .lmap .leaflet-bar a:hover{{background:#181a24;color:#ff9a6b;}}
body.light .lb{{--border:#3a4058;--text:#e0e2ec;}}
</style>
</head>
<body>
{light_boot}
<a class="crumb" href="{crumb_href}">{crumb_label}</a>
<header class="hero"><div class="hero-bg{hero_cls}"{hero_style}></div><div class="hero-in">
<div class="hero-flag">{flag_big}</div>
<h1 class="hero-name">{name}</h1>
<div class="hero-sub">{sub}</div>
</div></header>
<div class="wrap">
{intro}
<div class="kpis">{kpis}</div>
{cmap}
{cities}
{venues}
{cats}
{trips}
{photos}
{shouts}
{log}
</div>
<div class="lb" id="lb" onclick="lbClose(event)"><button class="lb-x" aria-label="Close">×</button><button class="lb-p" aria-label="Previous" onclick="lbStep(event,-1)">‹</button><img id="lbImg" alt=""><button class="lb-n" aria-label="Next" onclick="lbStep(event,1)">›</button><div class="lb-cap" id="lbCap"></div></div>
<script>
function moreTrips(b){{b.previousElementSibling.classList.add('all');b.remove();}}
// The full log loads its own file (<kind>_ck_<slug>.json) on the first open.
const LOG_URL={log_url}, MON=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'],
      WD=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'], STEP=300;
let ROWS=null, shown=0, list=[], LOGP=null;
const loadLog=()=>LOGP||(LOGP=fetch(LOG_URL).then(r=>r.json()));
// Photos: the first tiles ship inline, the rest come with the log file
const PIX={pix_json};
let PH=JSON.parse((document.getElementById('phData')||{{textContent:'[]'}}).textContent), lbI=0;
document.addEventListener('click',e=>{{const im=e.target.closest('.photos img');if(im)lbOpen(+im.dataset.i);}});
function lbOpen(i){{
  lbI=(i+PH.length)%PH.length; const [fn,v,d]=PH[lbI];
  document.getElementById('lbImg').src=PIX+'/'+fn;
  document.getElementById('lbCap').textContent=[v,d].filter(Boolean).join(' · ')+'  ·  '+(lbI+1)+' / '+PH.length;
  document.getElementById('lb').classList.add('open');
}}
function lbStep(e,k){{e.stopPropagation();lbOpen(lbI+k);}}
function lbClose(e){{if(e.target.id==='lb'||e.target.classList.contains('lb-x'))document.getElementById('lb').classList.remove('open');}}
addEventListener('keydown',e=>{{
  if(!document.getElementById('lb').classList.contains('open'))return;
  if(e.key==='Escape')document.getElementById('lb').classList.remove('open');
  else if(e.key==='ArrowLeft')lbOpen(lbI-1); else if(e.key==='ArrowRight')lbOpen(lbI+1);
}});
function morePhotos(b){{
  b.textContent='LOADING…';
  loadLog().then(j=>{{
    const g=document.getElementById('photoGrid'), have=g.children.length; PH=j.p||PH;
    g.insertAdjacentHTML('beforeend',PH.slice(have).map(([fn,v],k)=>
      `<img loading="lazy" src="${{PIX}}/t/${{esc(fn)}}" alt="${{esc(v)}}" data-i="${{have+k}}">`).join(''));
    b.remove();
  }}).catch(()=>{{b.textContent='COULD NOT LOAD';}});
}}
// Map: CARTO tiles, a dot per venue, the place's own outline from OpenStreetMap
(function(){{
  const el=document.getElementById('lmap'), dd=document.getElementById('mapData');
  if(!el||!dd||!window.L)return;
  const D=JSON.parse(dd.textContent);
  const m=L.map(el,{{preferCanvas:true,scrollWheelZoom:false}});
  L.tileLayer('https://{{s}}.basemaps.cartocdn.com/dark_all/{{z}}/{{x}}/{{y}}{{r}}.png?key={{{{CARTO_KEY}}}}',
    {{attribution:'© OpenStreetMap © CARTO',subdomains:'abcd',maxZoom:19}}).addTo(m);
  m.fitBounds(D.b,{{padding:[18,18],maxZoom:15}});
  m.createPane('bnd').style.zIndex=350;
  const top=Math.max(...D.p.map(p=>p[2]));
  D.p.forEach(([a,o,n])=>L.circleMarker([a,o],{{radius:2.2+7*Math.sqrt(n/top),stroke:false,
    fillColor:n*4>=top?'#f6d38b':'#ff9a6b',fillOpacity:n*4>=top?.9:.6,interactive:false}}).addTo(m));
  const q=D.q, key='bnd1:'+q.kind+':'+q.name+':'+q.country;
  const draw=g=>{{if(g)L.geoJSON(g,{{pane:'bnd',interactive:false,style:{{color:'#4ec9b0',weight:2,opacity:.9,
    fillColor:'#4ec9b0',fillOpacity:.06}}}}).addTo(m);}};
  if(D.g){{fetch(D.g).then(r=>r.json()).then(draw).catch(()=>{{}});return;}}
  let c=null; try{{c=localStorage.getItem(key);}}catch(e){{}}
  if(c!==null){{draw(c?JSON.parse(c):null);return;}}
  const city=q.kind==='city';
  const u='https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&polygon_geojson=1&polygon_threshold='+
    (city?'0.0005':'0.01')+'&'+(city?'city='+encodeURIComponent(q.name)+'&country='+encodeURIComponent(q.country)
    :'country='+encodeURIComponent(q.name));
  fetch(u).then(r=>r.json()).then(j=>{{
    const g=j&&j[0]&&j[0].geojson, ok=g&&/Polygon/.test(g.type)?g:null;
    try{{localStorage.setItem(key,ok?JSON.stringify(ok):'');}}catch(e){{}}
    draw(ok);
  }}).catch(()=>{{}});
}})();
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
function toggleLog(){{
  const l=document.getElementById('log'); l.classList.toggle('open');
  document.getElementById('logLbl').textContent=l.classList.contains('open')?'HIDE ▴':'OPEN ▾';
  if(ROWS===null){{ROWS=[];loadLog().then(j=>{{ROWS=j.r;filterLog('');}}).catch(()=>{{document.getElementById('logBody').textContent='Could not load the log.';}});}}
}}
function filterLog(q){{
  q=(q||'').toLowerCase();
  list=q?ROWS.filter(r=>(r[1]+' '+r[2]+' '+r[3]).toLowerCase().includes(q)):ROWS;
  shown=0; document.getElementById('logBody').innerHTML=''; moreLog();
}}
function moreLog(){{
  const body=document.getElementById('logBody'), btn=document.getElementById('logMore'); if(btn) btn.remove();
  let h='', prev=shown?list[shown-1][0].slice(0,7):'';
  const end=Math.min(list.length, shown+STEP);
  for(let k=shown;k<end;k++){{
    const [t,v,c,cat,id,rf]=list[k], m=t.slice(0,7);
    if(m!==prev){{const n=list.filter(r=>r[0].startsWith(m)).length;h+=`<div class="log-m">${{MON[+m.slice(5)-1]}} ${{m.slice(0,4)}}<span>${{n}}</span></div>`;prev=m;}}
    const d=new Date(t.slice(0,10)+'T12:00:00Z');
    h+=`<div class="log-r${{rf?' rf':''}}"><span class="d">${{WD[d.getUTCDay()]}} ${{+t.slice(8,10)}}<b>${{t.slice(11)}}</b></span>`+
       `<span class="v">${{id?`<a href="/venue.html#${{id}}">${{esc(v)}}</a>`:esc(v)}} <i>${{esc(c)}}</i></span><span class="c">${{esc(cat)}}</span></div>`;
  }}
  shown=end; body.insertAdjacentHTML('beforeend',h);
  document.getElementById('logN').textContent=list.length.toLocaleString()+' shown';
  if(shown<list.length) body.insertAdjacentHTML('beforeend',`<button class="more-btn" id="logMore" onclick="moreLog()">${{Math.min(STEP,list.length-shown)}} MORE ▾</button>`);
}}
</script>
</body>
</html>"""


_ONE = {"check-ins": "check-in", "venues": "venue", "years": "year", "cities": "city",
        "days": "day", "days in transit": "day in transit"}


def _kpi(num: str, lbl: str) -> str:
    if num == "1":
        lbl = _ONE.get(lbl, lbl)
    return f'<div class="kpi"><div class="kpi-num">{num}</div><div class="kpi-lbl">{_esc(lbl)}</div></div>'


def _trip_cover(t: dict, pix_base: str) -> str:
    """Card cover, the same pick as trips.html: a photo from the middle of the trip."""
    shots = [c["photos"][0] for c in t.get("checkins") or [] if c.get("photos")]
    if not shots or not pix_base:
        return '<div class="trip-cover none"></div>'
    return (f'<div class="trip-cover" style="background-image:url(\'{pix_base}/t/'
            f'{_esc(shots[len(shots) // 2])}\')"></div>')


def _map(crows: list[dict], kind: str, name: str, country: str, outline: str = "") -> str:
    """A Leaflet map: one dot per venue (area ~ visits) over CARTO tiles; the page
    script adds the place's outline — `outline`, the file fetch_boundaries.py
    cached at build time, else a live Nominatim lookup. The view is the 1st-99th
    percentile window, so one far-flung check-in does not zoom the map out. A
    whole-country check-in is left out: its point is the country's centre."""
    pts: Counter = Counter()
    for r in crows:
        if (r.get("category") or "").strip() in PIN_CATEGORIES:
            continue
        la, lo = _f(r.get("lat")), _f(r.get("lng"))
        if la is None or lo is None or (la == 0 and lo == 0):
            continue
        pts[(round(la, 4), round(lo, 4))] += 1
    if len(pts) < 2:
        return ""
    lats = sorted(p[0] for p in pts)
    lngs = sorted(p[1] for p in pts)
    cut = len(lats) // 100
    payload = json.dumps({
        "p": [[la, lo, n] for (la, lo), n in pts.items()],
        "b": [[lats[cut], lngs[cut]], [lats[-1 - cut], lngs[-1 - cut]]],
        "q": {"kind": kind, "name": name, "country": country},
        **({"g": outline} if outline else {}),
    }, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return ('<section><div class="sec-h">Where it happened</div><div class="lmap" id="lmap"></div>'
            f'<script type="application/json" id="mapData">{payload}</script></section>')


def _rank_list(pairs: list[tuple[str, int]], hrefs: list[str] | None = None) -> str:
    rows = []
    for i, (name, n) in enumerate(pairs, 1):
        href = hrefs[i - 1] if hrefs else ""
        label = (f'<a href="{_esc(href)}">{_esc(name)}</a>'
                 if href else _esc(name))
        ven = cell = ""
        if href.startswith("/venue.html#"):
            vid = href.partition("#")[2]
            label = f'<span class="nt">{label}</span>' + marker(vid)
            ven, cell = " ven", score_cell(vid)
        rows.append(
            f'<div class="rank-row{ven}"><span class="rank-i">{i}</span>'
            f'<span class="rank-name" title="{_esc(name)}">{label}</span>{cell}'
            f'<span class="rank-n">{n:,}</span></div>')
    return '<div class="rank-list">' + "".join(rows) + "</div>"


def _hood_spellings(crows: list[dict]) -> dict[str, str]:
    """Foursquare spells one neighbourhood two ways (Râșcani 487 / Rîșcani 2, DELCO 2011):
    î/â, cedilla/comma-below. Map every variant to the most frequent one so the table
    and the log show a single district. Only the label changes, never a check-in."""
    def key(h: str) -> str:
        return unicodedata.normalize("NFC", h).lower().replace("î", "â").replace("ş", "ș").replace("ţ", "ț")
    groups: dict[str, Counter] = defaultdict(Counter)
    for r in crows:
        h = (r.get("neighborhood") or "").strip()
        if h:
            groups[key(h)][h] += 1
    return {v: c.most_common(1)[0][0] for c in groups.values() for v in c}


def _ts(r: dict) -> int:
    try:
        return int(r.get("date", 0) or 0)
    except (ValueError, TypeError):
        return 0


def _home_at(ts: int, home_city: str, home_history: list[tuple[int, str]]) -> str:
    """Same rule as metrics.trips._home_at: an entry's city is home strictly before its until."""
    for until_ts, city in home_history:
        if ts < until_ts:
            return city
    return home_city


def _home_spans(city: str | set[str], home_city: str, home_history: list[tuple[int, str]],
                now_year: int) -> list[tuple[int, int]]:
    """(first_year, last_year) of every era the city (or one of a set) was home, oldest
    first; 0 = since the start of the data. Years are clamped to now (the open era ends far ahead)."""
    cities = {city} if isinstance(city, str) else city
    eras, start = [], 0
    for until_ts, c in home_history:
        eras.append((start, until_ts, c))
        start = until_ts
    eras.append((start, 0, home_city))
    spans: list[tuple[int, int]] = []
    for t0, t1, c in eras:
        if c not in cities:
            continue
        y0 = datetime.fromtimestamp(t0, tz=timezone.utc).year if t0 else 0
        y1 = min(now_year, datetime.fromtimestamp(t1 - 1, tz=timezone.utc).year) if t1 else now_year
        if y0 > now_year:
            continue
        if spans and y0 <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], y1))
        else:
            spans.append((y0, y1))
    return spans


_CYR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяіўєї",
                ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
                 "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "-", "y", "-", "e", "yu", "ya", "i",
                 "u", "ye", "yi"], strict=True))


_LATIN = {"ł": "l", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe", "đ": "d", "ð": "d", "þ": "th", "ı": "i", "ħ": "h"}


def city_slug(city: str) -> str:
    """ASCII slug of a city name (accents folded, Cyrillic transliterated)."""
    import unicodedata
    out = []
    for ch in unicodedata.normalize("NFKD", city.lower()):
        if "a" <= ch <= "z" or "0" <= ch <= "9":
            out.append(ch)
        elif ch in _CYR:
            out.append(_CYR[ch].strip("-"))
        elif ch in _LATIN:
            out.append(_LATIN[ch])
        elif not unicodedata.combining(ch):
            out.append("-")
    slug = "".join(out)
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")


def bnd_key(kind: str, name: str, country: str) -> str:
    """Key of a place's outline in the data repo's boundaries.json."""
    return f"{kind}|{name}|{country}"


def _big_cities(rows: list[dict], city_min_checkins: int) -> tuple[dict, dict, list[str]]:
    """(rows by city, the city's own country, cities with a page busiest first)."""
    by_city: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        cy = (r.get("city") or "").strip()
        if cy:
            by_city[cy].append(r)
    # The city's own country: where most of its check-ins are
    city_country = {cy: Counter((r.get("country") or "").strip() for r in crs).most_common(1)[0][0]
                    for cy, crs in by_city.items()}
    big = sorted((cy for cy, crs in by_city.items() if len(crs) >= city_min_checkins),
                 key=lambda cy: -len(by_city[cy]))
    return by_city, city_country, big


def page_places(rows: list[dict], city_min_checkins: int = 0) -> list[tuple[str, str, str]]:
    """(kind, name, country) of every page build_page writes — what
    fetch_boundaries.py has to find an outline for."""
    city_min_checkins = city_min_checkins or CITY_MIN_CHECKINS
    countries = sorted({(r.get("country") or "").strip() for r in rows} - {""})
    _, city_country, big = _big_cities(rows, city_min_checkins)
    return ([("country", c, c) for c in countries]
            + [("city", cy, city_country[cy]) for cy in big])


def city_slugs(cities: list[tuple[str, str]]) -> dict[str, str]:
    """{city: slug} for (city, country) pairs, busiest first; a clash gets the country code."""
    taken: set[str] = set()
    out: dict[str, str] = {}
    for city, country in cities:
        base = city_slug(city) or "city"
        slug = base
        if slug in taken:
            slug = f"{base}-{(CTRY_CODE.get(country) or country_slug(country)).lower()}"
        n = 2
        while slug in taken:
            slug, n = f"{base}-{n}", n + 1
        taken.add(slug)
        out[city] = slug
    return out


# Groups worth going back to (a bus stop visited once is not a place to return to)
RETURN_GROUPS = {"Food & Drink", "Nightlife", "Culture & Sights", "Nature & Outdoors", "Sport & Fitness"}
# Explorer groups that say nothing about a city when missing
NOT_YET_SKIP = {"Public Transit", "Airports", "Taxis & Car Sharing", "Fuel Stations", "Parking",
                "Border Crossings", "Home & Office", "Streets & Roads", "Neighborhoods",
                "Cities, Towns & Villages", "Accommodation", "Banks", "Post & Pickup Points",
                "Government & Civic", "Health", "Pharmacies", "Cemeteries", "Education", "Other Shops"}
ONCE_SHOWN = 12
NOT_YET_SHOWN = 8
NOT_YET_MIN = 20          # a group you have at least this many check-ins in elsewhere


def category_config(config_dir: Path) -> dict:
    """raw category -> category group / explorer group, from config/categories.json."""
    try:
        cfg = json.loads((config_dir / "categories.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"group": {}, "explorer": {}}
    group = {c: g for g, cats in (cfg.get("category_groups") or {}).items() for c in cats}
    explorer = {c: g for g, cats in (cfg.get("explorer_groups") or {}).items() for c in cats}
    return {"group": group, "explorer": explorer}


def _cat(r: dict) -> str:
    return (r.get("category_as") or r.get("category") or "").strip()


def _once_and_not_yet(crows: list[dict], cat_cfg: dict, global_eg: Counter) -> str:
    """City page: places you have been to only once (worth a return), newest first,
    and the kinds of places you go to a lot elsewhere but never here."""
    group, explorer = cat_cfg.get("group") or {}, cat_cfg.get("explorer") or {}
    seen: Counter = Counter()
    last: dict[str, dict] = {}
    for r in crows:
        vid = (r.get("venue_id") or "").strip()
        if not vid:
            continue
        seen[vid] += 1
        last[vid] = r
    once = [last[v] for v, n in seen.items() if n == 1 and group.get(_cat(last[v])) in RETURN_GROUPS]
    once.sort(key=_ts, reverse=True)
    out = ""
    if once:
        chips = []
        for r in once[:ONCE_SHOWN]:
            yr = row_local(r).year if _ts(r) else ""
            chips.append(f'<a class="chip" href="/venue.html#{_esc(r["venue_id"].strip())}">'
                         f'{_esc((r.get("venue") or "").strip())}{score_tag(r["venue_id"])}{marker(r["venue_id"])}<b>{yr}</b></a>')
        out += (f'<section><div class="sec-h">Been once · {len(once):,} place{'' if len(once) == 1 else 's'}</div>'
                '<div class="sec-note">Cafés, bars, sights and parks you have visited a single time, newest first.</div>'
                '<div class="chips">' + "".join(chips) + "</div></section>")
    here = {explorer.get(_cat(r)) for r in crows}
    missing = [g for g, n in global_eg.most_common()
               if n >= NOT_YET_MIN and g not in here and g not in NOT_YET_SKIP][:NOT_YET_SHOWN]
    if missing and len(crows) >= 50:
        out += ('<section><div class="sec-h">Not yet here</div>'
                '<div class="sec-note">Kinds of places you often go to elsewhere, never in this city.</div>'
                '<div class="chips">' + "".join(f'<span class="chip miss">{_esc(g)}</span>' for g in missing)
                + "</div></section>")
    return out


def _region_progress(country: str, reg_row: dict | None, iso: dict) -> str:
    """Country page: first-level regions visited out of all, the missing ones dashed."""
    if not reg_row or not reg_row.get("regions"):
        return ""
    regs = reg_row["regions"]                       # [name, check-ins, code, first year]
    of = reg_row.get("of")
    cc = (regs[0][2] or "").split("-")[0]
    names, parents = iso.get("names") or {}, iso.get("parents") or {}
    visited = {g[2] for g in regs}
    missing = sorted((names[c] for c in names
                      if c.split("-")[0] == cc and c not in visited and c not in parents), key=str.lower) if of else []
    head = f"Regions · {len(regs)} of {of}" if of else f"Regions · {len(regs)}"
    chips = [f'<span class="chip" title="first visit {g[3]}">{_esc(g[0])}<b>{g[1]:,}</b></span>' for g in regs]
    chips += [f'<span class="chip miss">{_esc(m)}</span>' for m in missing]
    note = ("Every region visited." if of and not missing
            else f"{len(missing)} still to go." if missing else "")
    return (f'<section><div class="sec-h">{head}</div>' + (f'<div class="sec-note">{note}</div>' if note else "")
            + '<div class="chips">' + "".join(chips) + "</div></section>")


def _story(lines: list[str]) -> str:
    """The opening text: the fact it starts with stands out."""
    if not lines:
        return ""
    head = lines[0]
    cut = head.find(":") if head.startswith("Home") else head.find(",") if head.startswith("First seen") else -1
    cut = cut if cut > 0 else len(head) - 1
    return (f'<p class="story"><b>{_esc(head[:cut])}</b>{_esc(head[cut:])} '
            + _esc(" ".join(lines[1:])) + "</p>")


def _render(
    *,
    kind: str,
    name: str,
    slug: str,
    crows: list[dict],
    country: str,
    out_dir: Path,
    year_span: list[int],
    trips_here: list[dict],
    photos_by_checkin: dict,
    pix_base: str,
    local: _Localiser,
    city_links: dict[str, str],
    home_spans: list[tuple[int, int]] | None = None,
    home_years: set[int] | None = None,
    boundaries: dict | None = None,
    cat_cfg: dict | None = None,
    global_eg: Counter | None = None,
    regions_by_country: dict | None = None,
    iso: dict | None = None,
    n_days: int = 0,
    home_now: bool = False,
    today: date | None = None,
    closed: set[str] | None = None,
) -> None:
    """One country-<slug>.html or city-<slug>.html page plus its log JSON."""
    is_city = kind == "city"
    dated = sorted((r for r in crows if _ts(r)), key=_ts)
    hood_name = _hood_spellings(crows) if is_city else {}

    venues: Counter = Counter()
    venue_names: dict[str, str] = {}
    venue_links: dict[str, str] = {}
    places: Counter = Counter()          # cities on a country page, neighbourhoods on a city page
    cats: Counter = Counter()
    mates: Counter = Counter()
    by_year: Counter = Counter()
    days = set()
    for r in crows:
        vid = (r.get("venue_id") or "").strip()
        vname = (r.get("venue") or "").strip()
        if vname:
            key = vid or vname
            venues[key] += 1
            venue_names.setdefault(key, vname)
            if vid:
                venue_links[key] = f"/venue.html#{vid}"   # gen_venue_page dossier
        pl = (r.get("neighborhood" if is_city else "city") or "").strip()
        if pl:
            places[hood_name.get(pl, pl)] += 1
        cat = (r.get("category") or "").strip()
        if cat:
            cats[cat] += 1
        mates.update(collect_companions(r))
        ts = _ts(r)
        if ts:
            d = row_local(r)
            by_year[d.year] += 1
            days.add(d.date())

    sub = []
    if is_city and country:
        sub.append(f'<a href="/country-{country_slug(country)}.html">{_esc(country)}</a>')
    if dated:
        sub.append(_esc(f"first visit {_fmt_date(row_local(dated[0]))} · last {_fmt_date(row_local(dated[-1]))}"))
    for y0, y1 in [(a or min(by_year, default=0), b) for a, b in home_spans or []]:
        sub.append(f'<b class="home-tag">home {y0}–{y1}</b>' if y1 != y0 else f'<b class="home-tag">home {y0}</b>')

    kpis = (
        _kpi(f"{len(crows):,}", "check-ins")
        + _kpi(f"{len(venues):,}", "venues")
        + (_kpi(f"{len(by_year):,}", "years") if is_city else _kpi(f"{len(places):,}", "cities"))
        # a border crossing or a flyover makes no day "By days": say what these days are
        + _kpi(f"{n_days or len(days):,}", "days" if n_days else "days in transit")
    )

    # Year bars (home years tinted)
    years_html = ""
    if by_year:
        ymax = max(by_year.values())
        bars = []
        for yr in year_span or sorted(by_year):
            n = by_year.get(yr, 0)
            h = max(3, round(84 * n / ymax))
            cls = (("" if n else " zero") + (" home" if home_years and yr in home_years and n else "")
                   + (" now" if today and yr == today.year and n else ""))
            bars.append(
                f'<div class="yr-bar{cls}"><span class="yr-n">{n}</span>'
                f'<div class="bar" style="height:{h}px"></div>'
                f'<span class="yr-lbl" title="{yr}">’{yr % 100:02d}</span></div>')
        lived = bool(home_years and any(by_year.get(y) for y in home_years))
        legend = '<span class="legend"><i></i>lived here</span>' if lived else ""
        years_html = (f'<div><div class="sec-h">By year{legend}</div>'
                      f'<div class="years{" lived" if lived else ""}{" many" if len(bars) > 10 else ""}">' + "".join(bars) + "</div></div>")
    reg_row = None if is_city else (regions_by_country or {}).get(name)
    story_html = _story(opening(
        crows, today=today or datetime.now(timezone.utc).date(), n_days=n_days, home_spans=home_spans,
        home_now=home_now, closed=closed or (),
        regions=(len(reg_row["regions"]), reg_row["of"]) if reg_row and reg_row.get("of") else None))
    intro_html = f'<div class="intro">{story_html}{years_html}</div>' if story_html or years_html else ""

    # Cities (or neighbourhoods) / venues / categories columns
    top_places = places.most_common(10)
    # Foursquare fills neighbourhoods for some cities only (Chișinău yes, Minsk barely)
    hoods_ok = not is_city or sum(n for _, n in top_places) * 4 >= len(crows)
    top_venue_keys = [k for k, _ in venues.most_common(10)]
    top_venues = [(venue_names[k], venues[k]) for k in top_venue_keys]
    cols = []
    if top_places and hoods_ok and (not is_city or len(places) > 1):
        hrefs = None if is_city else [f"/city-{city_links[c]}.html" if c in city_links else ""
                                      for c, _ in top_places]
        cols.append(f'<div><div class="sec-h">{"Neighbourhoods" if is_city else "Top cities"}</div>'
                    + _rank_list(top_places, hrefs) + "</div>")
    if top_venues:
        cols.append('<div><div class="sec-h">Top venues</div>'
                    + _rank_list(top_venues, [venue_links.get(k, "") for k in top_venue_keys])
                    + "</div>")
    if cats:
        cols.append('<div><div class="sec-h">Categories</div>'
                    + _rank_list(cats.most_common(10)) + "</div>")
    if mates:
        cols.append('<div><div class="sec-h">Most often with</div>'
                    + _rank_list(mates.most_common(10)) + "</div>")
    cols_html = ('<section><div class="cols">' + "".join(cols)
                 + "</div></section>") if cols else ""

    # Every city of the country, the small ones too: a chip with its count,
    # a link where the city has its own page
    all_places_html = ""
    if not is_city and len(places) > 10:
        chips = []
        for pl, n in sorted(places.items(), key=lambda kv: (-kv[1], kv[0])):
            inner = f'{_esc(pl)}<b>{n:,}</b>'
            chips.append(f'<a class="chip" href="/city-{city_links[pl]}.html">{inner}</a>' if pl in city_links
                         else f'<span class="chip">{inner}</span>')
        all_places_html = (f'<section><div class="sec-h">All {len(places):,} cities</div>'
                           '<div class="chips">' + "".join(chips) + "</div></section>")

    geom = ((boundaries or {}).get(bnd_key(kind, name, country)) or {}).get("g")
    outline = f"bnd_{kind}_{slug}.json" if geom else ""
    cmap_html = _map(crows, kind, name, country, outline)
    if cmap_html and geom:
        (out_dir / outline).write_text(json.dumps(geom, separators=(",", ":")), encoding="utf-8")

    # Trips
    trips_html = ""
    if trips_here:
        ctrips = sorted(trips_here, key=lambda t: t.get("start_date", ""), reverse=True)
        cards = []
        for k, t in enumerate(ctrips):
            cards.append(
                f'<a class="trip-card{" more" if k >= 6 else ""}" href="/trips.html#trip-{_esc(t.get("id"))}">'
                + _trip_cover(t, pix_base) +
                f'<div class="trip-body"><div class="trip-name">{_esc(t.get("name", "Trip"))}</div>'
                f'<div class="trip-meta">{_esc(t.get("start_date", ""))} → '
                f'{_esc(t.get("end_date", ""))} · {t.get("duration", 0)} day{"" if t.get("duration", 0) == 1 else "s"} · '
                f'{t.get("checkin_count", 0)} check-ins</div></div></a>')
        more = (f'<button class="more-btn" onclick="moreTrips(this)">ALL {len(ctrips)} TRIPS ▾</button>'
                if len(ctrips) > 6 else "")
        trips_html = (f'<section><div class="sec-h">Trips here · {len(ctrips)}</div>'
                      '<div class="trips">' + "".join(cards) + "</div>" + more + "</section>")

    # Photos: every one, newest first; the first 12 inline, the rest ride in the
    # log file. The hero borrows one from the middle of the page's photos.
    photos_html = ""
    hero_style, hero_cls = "", " none"
    all_photos: list[list[str]] = []
    if pix_base:
        shots = [fn for r in sorted(crows, key=_ts)
                 for fn in (photos_by_checkin.get((r.get("checkin_id") or "").strip()) or [])[:1]]
        if shots:
            hero_style = f' style="background-image:url(\'{pix_base}/t/{_esc(shots[len(shots) // 2])}\')"'
            hero_cls = ""
        for r in sorted(crows, key=_ts, reverse=True):
            day = row_local(r).strftime("%Y-%m-%d") if _ts(r) else ""
            for fn in (photos_by_checkin.get((r.get("checkin_id") or "").strip()) or []):
                all_photos.append([fn, (r.get("venue") or "").strip(), day])
        if all_photos:
            imgs = [f'<img loading="lazy" src="{pix_base}/t/{_esc(fn)}" alt="{_esc(v)}" data-i="{k}">'
                    for k, (fn, v, _) in enumerate(all_photos[:12])]
            more = (f'<button class="more-btn" onclick="morePhotos(this)">ALL {len(all_photos):,} PHOTOS ▾</button>'
                    if len(all_photos) > 12 else "")
            inline = json.dumps(all_photos[:12], ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
            photos_html = (f'<section><div class="sec-h">Photos · {len(all_photos):,}</div>'
                           '<div class="photos" id="photoGrid">' + "".join(imgs) + "</div>" + more
                           + f'<script type="application/json" id="phData">{inline}</script></section>')

    # Shouts: one per year for the six most recent years that have one, the
    # one nearest a readable length (the 3 longest were pasted walls of text)
    shouts_html = ""
    best: dict[int, tuple[int, dict, str]] = {}
    for r in crows:
        s = clean_shout(r.get("shout") or "", [])
        if not 20 <= len(s) <= 260 or s.lower().startswith(("with ", "- with")):
            continue
        try:
            yr = row_local(r).year
        except (ValueError, OSError):
            continue
        score = abs(len(s) - 110)
        if yr not in best or score < best[yr][0]:
            best[yr] = (score, r, s)
    if best:
        blocks = []
        for yr in sorted(best, reverse=True)[:6]:
            _, r, s = best[yr]
            loc = ", ".join(p for p in ((r.get("venue") or "").strip(),
                                        (r.get("city") or "").strip()) if p)
            blocks.append(f'<div class="shout">“{_esc(s)}”'
                          f'<div class="shout-meta">{yr} · {_esc(loc)}</div></div>')
        shouts_html = ('<section><div class="sec-h">In your own voice</div><div class="shouts">'
                       + "".join(blocks) + "</div></section>")

    # The full log: rows in their own file, loaded on the first open
    log_rows = []
    for r in crows:
        try:
            dt = datetime.fromtimestamp(_ts(r), tz=timezone.utc)
        except (ValueError, OSError):
            continue
        ld = local(dt, _f(r.get("lat")), _f(r.get("lng")), (r.get("country") or "").strip())
        place = (r.get("neighborhood" if is_city else "city") or "").strip()
        log_rows.append([ld.strftime("%Y-%m-%d %H:%M"), (r.get("venue") or "").strip(),
                         hood_name.get(place, place) if hoods_ok else "",
                         (r.get("category") or "").strip(),
                         (r.get("venue_id") or "").strip(),
                         1 if (r.get("source_app") or "") == "refurbished" else 0])
    log_rows.sort(key=lambda x: x[0], reverse=True)
    log_file = f"{kind}_ck_{slug}.json"
    (out_dir / log_file).write_text(json.dumps({"r": log_rows, "p": all_photos}, ensure_ascii=False,
                                               separators=(",", ":")),
                                    encoding="utf-8")
    log_html = (f'<section><button class="log-btn" onclick="toggleLog()"><span>All {len(crows):,} check-ins '
                f'in {_esc(name)}, searchable</span><b id="logLbl">OPEN ▾</b></button>'
                '<div class="log" id="log"><input type="search" placeholder="Search venues, '
                f'{"neighbourhoods" if is_city else "cities"}, categories…" '
                'oninput="filterLog(this.value)"><div class="log-n" id="logN"></div><div id="logBody"></div></div></section>')

    extra_html = (_once_and_not_yet(crows, cat_cfg or {}, global_eg or Counter()) if is_city
                  else _region_progress(name, (regions_by_country or {}).get(name), iso or {}))

    # Singapore, Luxembourg, Hong Kong: the city and the country page need titles of their own
    title = f"{name}{' city' if is_city and name == country else ''} — Check-in Journal"
    if is_city:
        desc = f"{len(crows):,} check-ins at {len(venues):,} venues in {name}" + (f", {country}." if country else ".")
        crumb = (f"/country-{country_slug(country)}.html", f"← {country}") if country else ("/index.html", "← home")
    else:
        desc = (f"{len(crows):,} check-ins across {len(places):,} cities and "
                f"{len(venues):,} venues in {name}.")
        crumb = ("/index.html#s-countries", "← all countries")
    html = PAGE_TEMPLATE.format(
        light_css=light_theme.CSS, light_boot=light_theme.BOOT,
        title=_esc(title), description=_esc(desc), site=SITE_URL, page=f"{kind}-{slug}.html",
        crumb_href=crumb[0], crumb_label=_esc(crumb[1]),
        flag_big=_flag(country), name=_esc(name), sub=" · ".join(sub),
        kpis=kpis, intro=intro_html, cmap=cmap_html, hero_style=hero_style, hero_cls=hero_cls,
        cities=cols_html, venues=all_places_html, cats=extra_html,
        trips=trips_html, photos=photos_html, shouts=shouts_html, log=log_html,
        log_url=json.dumps(f"/{log_file}"), pix_json=json.dumps(pix_base))
    (out_dir / f"{kind}-{slug}.html").write_text(html, encoding="utf-8")


def build_page(
    csv_path: str = "",
    config_dir: str = "",
    out_path: str = "",
    tmpl_path: str = "",
    rows: list | None = None,
    stats_data: dict | None = None,
    photos_by_checkin: dict | None = None,
    pix_url: str = "",
    trips: list | None = None,
    min_checkins: int = 1,
    city_min_checkins: int = CITY_MIN_CHECKINS,
    home_city: str = "",
    home_history: list[tuple[int, str]] | None = None,
    boundaries: dict | None = None,
    closed: set[str] | None = None,
    **_extra,
) -> int:
    """Write country-<slug>.html for every country and city-<slug>.html for every
    city with at least `city_min_checkins` check-ins. Returns the page count."""
    out_dir = Path(out_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    _load_flags(Path(config_dir))

    rows = rows or []
    trips = trips or []
    photos_by_checkin = photos_by_checkin or {}
    home_history = sorted(home_history or [])

    by_country: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        c = (r.get("country") or "").strip()
        if c:
            by_country[c].append(r)
    by_city, city_country, big = _big_cities(rows, city_min_checkins)

    trips_by_country: dict[str, list[dict]] = defaultdict(list)
    trips_by_city: dict[str, list[dict]] = defaultdict(list)
    for t in trips:
        for c in (t.get("countries") or []):
            trips_by_country[c].append(t)
        for cy in (t.get("cities") or []):
            # a trip "to" the city it started from (home at the time) is not a visit
            if _home_at(int(t.get("start_ts") or 0), home_city, home_history) != cy:
                trips_by_city[cy].append(t)

    pix_base = pix_url.rstrip("/") if pix_url else ""
    all_years = {row_local(r).year for r in rows if _ts(r)}
    year_span = list(range(min(all_years), max(all_years) + 1)) if all_years else []
    local = _Localiser()
    for stale in [*out_dir.glob("country_ck_*.json"), *out_dir.glob("city_ck_*.json"),
                  *out_dir.glob("city-*.html"), *out_dir.glob("bnd_*.json")]:
        stale.unlink()

    slugs = city_slugs([(cy, city_country[cy]) for cy in big])
    cat_cfg = category_config(Path(config_dir))
    global_eg: Counter = Counter(g for g in (cat_cfg["explorer"].get(_cat(r)) for r in rows) if g)
    _reg = (((stats_data or {}).get("explore") or {}).get("regions") or {})
    regions_by_country = {c["country"]: c for c in _reg.get("countries") or []}
    try:
        iso = json.loads((Path(config_dir) / "regions_iso.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        iso = {}

    common: dict[str, Any] = {"out_dir": out_dir, "year_span": year_span, "photos_by_checkin": photos_by_checkin,
                              "pix_base": pix_base, "local": local, "city_links": slugs,
                              "boundaries": boundaries or {},
                              "cat_cfg": cat_cfg, "global_eg": global_eg,
                              "regions_by_country": regions_by_country, "iso": iso, "closed": closed or set()}
    newest = max((r for r in rows if _ts(r)), key=_ts, default=None)
    common["today"] = row_local(newest).date() if newest else None
    now_year = year_span[-1] if year_span else datetime.now(timezone.utc).year
    home_today = _home_at(_ts(newest), home_city, home_history) if newest else home_city
    home_country = {c: city_country.get(c, "") for c in {home_city, *(c for _, c in home_history)}}
    # The same day counts as "By days" on the index: transit points and flyovers do
    # not make a day (Russia said 336 here and 298 there).
    days_country = {c[0]: c[1] for c in (stats_data or {}).get("countries_by_days") or []}
    days_city = {c[0]: c[1] for c in (stats_data or {}).get("cities_by_days") or []}
    n_pages = 0
    for country, crows in by_country.items():
        if len(crows) < min_checkins:
            continue
        homes = {c for c, k in home_country.items() if k == country}
        _render(kind="country", name=country, slug=country_slug(country), crows=crows, country=country,
                home_spans=_home_spans(homes, home_city, home_history, now_year),
                home_years={row_local(r).year for r in crows
                            if _ts(r) and _home_at(_ts(r), home_city, home_history) in homes} if homes else set(),
                home_now=home_today in homes,
                trips_here=trips_by_country.get(country, []), n_days=days_country.get(country, 0), **common)
        n_pages += 1

    for cy in big:
        crows = by_city[cy]
        spans = _home_spans(cy, home_city, home_history, now_year)
        home_years = {row_local(r).year for r in crows
                      if _ts(r) and _home_at(_ts(r), home_city, home_history) == cy}
        _render(kind="city", name=cy, slug=slugs[cy], crows=crows, country=city_country[cy],
                trips_here=trips_by_city.get(cy, []), home_spans=spans, home_years=home_years,
                home_now=home_today == cy,
                n_days=days_city.get(cy, 0), **common)
        n_pages += 1

    if stats_data is not None:
        stats_data["city_pages"] = slugs     # {city: slug} for the pages that link here
    return n_pages
