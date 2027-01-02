# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
check_consistency.py — one number, one rule: every counter shown on more than one
page is recounted from the check-ins and compared with what the pages carry.

build.py runs it as its last pass on the finished site (`run`), logs what differs
and writes consistency.json next to the pages. It never stops a build: a wrong
counter is better than a stale site. The update workflow then calls

    python scripts/check_consistency.py --notify consistency.json \\
        --live https://<site>/consistency.json [--other NAME=https://<site>/consistency.json]

which compares the file with the copy still online and reports only what is NEW or
has gone away since the last deploy (Telegram when TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID are set, the run log otherwise).

By hand, against a built site (~40 s):

    python scripts/check_consistency.py --site _site --data ../foursquare-data
"""
from __future__ import annotations

import argparse
import csv
import html as _html
import json
import logging
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

log = logging.getLogger(__name__)
OUT_NAME = "consistency.json"

# check name -> how the Telegram message calls it
RU = {
    "index countries": "страны на главной",
    "index cities": "города на главной",
    "year totals": "чекины по годам",
    "country pages": "страницы стран",
    "city pages": "страницы городов",
    "years": "годы: страница года, Compare и главная",
    "farthest": "самая дальняя точка",
    "flights": "перелёты",
    "shouts": "шауты",
    "companions": "компаньоны",
    "photo countries": "фото по странам",
    "tips places": "города и страны в Tips",
    "ratings places": "города и страны в Ratings",
    "trips": "число поездок",
    "world cities": "карта городов",
    "placeholders": "незаполненные места в шаблонах",
    "gone from swarm": "отметки, которых больше нет в Swarm",
}


def js_const(page: str, name: str) -> Any:
    """The JSON value of `const NAME = …` in a page, None when it is not there."""
    m = re.search(r"(?:const|var|let)\s+" + name + r"\s*=\s*", page)
    return json.JSONDecoder().raw_decode(page[m.end():])[0] if m else None


def first_diff(page: dict, data: dict) -> str:
    """'Minsk: 5 / 6 (+2 more)', the page's value first."""
    bad = [k for k in sorted(set(page) | set(data), key=str) if page.get(k) != data.get(k)]
    if not bad:
        return ""
    k = bad[0]
    more = f" (+{len(bad) - 1} more)" if len(bad) > 1 else ""
    return f"{k or '(blank)'}: {page.get(k)} / {data.get(k)}{more}"


def _num(s: str) -> int:
    return int(s.replace(",", ""))


def _kpis(page: str) -> dict[str, int]:
    return {lbl: _num(n) for n, lbl in
            re.findall(r'kpi-num"[^>]*>([\d,]+)</div><div class="kpi-lbl">([^<]*)', page)}


def _bars(page: str) -> dict[int, int]:
    return {int(y): int(n) for n, y in re.findall(r'yr-n">(\d+)</span>.*?yr-lbl" title="(\d+)"', page) if int(n)}


class Site:
    """The finished pages plus the transformed check-ins they were built from."""

    def __init__(self, site: Path, rows: list[dict], photos: dict | None = None,
                 config_dir: str | Path = "config") -> None:
        from metrics.localtime import row_local
        self.dir = site
        self.config_dir = Path(config_dir)
        self.photos = photos or {}
        # by date: the place of a venue checked in from many towns (a road)
        # is the one of its latest check-in
        self.rows = sorted((r for r in rows if r.get("date")), key=lambda r: int(r["date"]))
        self.year = [str(row_local(r).year) for r in self.rows]
        self._pages: dict[str, str] = {}
        self.index = js_const(self.page("index.html"), "S")

    def has(self, name: str) -> bool:
        return (self.dir / name).exists()

    def page(self, name: str) -> str:
        if name not in self._pages:
            self._pages[name] = (self.dir / name).read_text(encoding="utf-8")
        return self._pages[name]

    def by_days(self, kind: str) -> dict[str, int]:
        return {x[0]: x[1] for x in self.index[f"{kind}_by_days"]}


def _index_counter(field: str, key: str) -> Callable[[Site], str]:
    def check(s: Site) -> str:
        return first_diff({x[0]: x[1] for x in s.index[key]},
                          dict(Counter(r[field] for r in s.rows if r.get(field))))
    return check


def _year_totals(s: Site) -> str:
    return first_diff({str(z["year"]): z["total"] for z in s.index["year_summaries"]}, dict(Counter(s.year)))


def _place_page(s: Site, page: str, picked: list[int], days: int | None) -> tuple[tuple, tuple]:
    from gen_country_pages import _ONE
    plural = {one: many for many, one in _ONE.items()}         # a country with one check-in says "check-in"
    k = {plural.get(lbl, lbl): n for lbl, n in _kpis(page).items()}
    rows = [s.rows[i] for i in picked]
    places = {r.get("venue_id") or r.get("venue") for r in rows} - {"", None}
    # a page may call it "days in transit" (an airport town): nothing to compare then
    shown = (k["check-ins"], k["venues"], k.get("days", days), _bars(page))
    return shown, (len(rows), len(places), days, dict(Counter(int(s.year[i]) for i in picked)))


def _country_pages(s: Site) -> str:
    import gen_country_pages as gen
    gen._load_flags(s.config_dir)
    groups: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(s.rows):
        groups[r.get("country") or ""].append(i)
    days, bad = s.by_days("countries"), []
    for name, picked in groups.items():
        fname = f"country-{gen.country_slug(name)}.html" if name else ""
        if fname and s.has(fname):
            shown, real = _place_page(s, s.page(fname), picked, days.get(name))
            if shown != real:
                bad.append(f"{name}: {shown[:3]} / {real[:3]}")
    return "; ".join(bad[:3]) + (f" (+{len(bad) - 3} more)" if len(bad) > 3 else "")


def _city_pages(s: Site) -> str:
    groups: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(s.rows):
        groups[r.get("city") or ""].append(i)
    days, bad = s.by_days("cities"), []
    for f in sorted(s.dir.glob("city-*.html")):
        page = s.page(f.name)
        m = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
        name = _html.unescape(re.sub("<[^>]+>", "", m.group(1) if m else "")).strip()
        shown, real = _place_page(s, page, groups.get(name, []), days.get(name))
        if shown != real:
            bad.append(f"{name}: {shown[:3]} / {real[:3]}")
    return "; ".join(bad[:3]) + (f" (+{len(bad) - 3} more)" if len(bad) > 3 else "")


def _years(s: Site) -> str:
    facts = json.loads(s.page("year_facts.json"))["years"]
    bad = []
    for z in s.index["year_summaries"]:
        y = str(z["year"])
        q = facts[y]
        a = (q["checkins"], q["cities"], q["countries"], q["new_cities"], len(q["new_countries"]),
             q["trips"], round(q["farthest_km"] or 0))
        b = (z["total"], z["cities"], z["countries"], z["new_cities"], z["new_countries"],
             z["trip_count"], round(z["farthest_km"] or 0))
        if a != b:
            bad.append(f"{y} compare {a} / index {b}")
        if s.has(f"year-{y}.html"):
            k = {lbl.lower(): int(v) for v, lbl in re.findall(
                r'data-count="(\d+)">[^<]*</div><div class="kpi-lbl">([^<]*)', s.page(f"year-{y}.html"))}
            a4 = (k.get("check-ins"), k.get("cities", k.get("city")), k.get("countries", k.get("country")),
                  k.get("new countries", 0))
            b4 = (z["total"], z["cities"], z["countries"], z["new_countries"])
            if a4 != b4:
                bad.append(f"{y} year page {a4} / index {b4}")
    return "; ".join(bad[:3])


def _farthest(s: Site) -> str:
    a = max((round(z["farthest_km"] or 0) for z in s.index["year_summaries"]), default=0)
    kpis = (js_const(s.page("stats.html"), "S") or {}).get("nomad_kpis") or {}
    b = round(kpis.get("max_dist_km") or 0)
    return "" if a == b else f"years {a} km / stats {b} km"


def _flights(s: Site) -> str:
    a = ((js_const(s.page("stats.html"), "S") or {}).get("transport_kpis") or {}).get("flights")
    m = re.search(r"<h1>([\d,]+) flights", s.page("flights.html"))
    b = _num(m.group(1)) if m else 0
    c = sum(bool(r.get("flown")) for r in s.rows)      # icons on trips and the feed, land borders
    return "" if a == b == c else f"stats {a} / flights page {b} / check-ins {c}"


def _shouts(s: Site) -> str:
    a = sum(bool(x.get("text")) for x in js_const(s.page("shouts.html"), "ALL") or [])
    b = sum(q["shouts"] or 0 for q in json.loads(s.page("year_facts.json"))["years"].values())
    return "" if a == b else f"shouts page {a} / compare {b}"


def _companions(s: Site) -> str:
    from metrics.companions import collect_companions
    page = s.page("companions.html")
    m = re.search(r"(?:const|var|let) (\w+)\s*=\s*\[\[", page)
    if not m:
        return "" if not any(collect_companions(r) for r in s.rows) else "no companions on the page"
    shown = {x[0]: x[1] for x in js_const(page, m.group(1))}
    real = Counter(c for r in s.rows for c in collect_companions(r))
    return first_diff(shown, {k: real[k] for k in shown})


def _photo_countries(s: Site) -> str:
    country = {r.get("checkin_id"): r.get("country") for r in s.rows}
    real: Counter = Counter()
    for cid, files in s.photos.items():
        if cid in country:
            real[country[cid]] += len(files)
    shown = {x["country"]: x["count"] for x in js_const(s.page("photos.html"), "COUNTRIES") or []}
    return first_diff(shown, dict(real))


def _venue_places(fname: str) -> Callable[[Site], str]:
    from transform import venue_city

    def check(s: Site) -> str:
        place = {r["venue_id"]: (venue_city(r), r.get("country") or "") for r in s.rows if r.get("venue_id")}
        bad = []
        for x in js_const(s.page(fname), "ALL") or []:
            vid = x.get("venue_id") or x.get("id")
            shown = (x.get("nci") or "", x.get("nc") or "")
            if vid in place and shown != place[vid]:
                bad.append(f"{vid}: {shown} / {place[vid]}")
        return bad[0] + (f" (+{len(bad) - 1} more)" if len(bad) > 1 else "") if bad else ""
    return check


def _trips(s: Site) -> str:
    a = len(js_const(s.page("trips.html"), "TRIPS") or [])
    b = sum(z["trip_count"] for z in s.index["year_summaries"])
    return "" if a == b else f"trips page {a} / index by year {b}"


def _world_cities(s: Site) -> str:
    shown = js_const(s.page("world_cities.html"), "VISITED") or {}
    return first_diff({k: v if isinstance(v, int) else v[0] for k, v in shown.items()},
                      dict(Counter(r["city"] for r in s.rows if r.get("city"))))


def _placeholders(s: Site) -> str:
    bad = []
    for f in sorted(s.dir.glob("*.html")):
        if f.name == "solution.html":     # hand-written page ABOUT the templates: quotes their marks
            continue
        m = re.search(r"\{\{[A-Z_]+\}\}", s.page(f.name))
        if m:
            bad.append(f"{f.name}: {m.group(0)}")
    return "; ".join(bad[:3])


# (name, pages it needs, check). A check returns "" or what differs, page / data.
CHECKS: list[tuple[str, tuple[str, ...], Callable[[Site], str]]] = [
    ("index countries", (), _index_counter("country", "countries")),
    ("index cities", (), _index_counter("city", "cities")),
    ("year totals", (), _year_totals),
    ("country pages", (), _country_pages),
    ("city pages", (), _city_pages),
    ("years", ("year_facts.json",), _years),
    ("farthest", ("stats.html",), _farthest),
    ("flights", ("stats.html", "flights.html"), _flights),
    ("shouts", ("shouts.html", "year_facts.json"), _shouts),
    ("companions", ("companions.html",), _companions),
    ("photo countries", ("photos.html",), _photo_countries),
    ("tips places", ("tips.html",), _venue_places("tips.html")),
    ("ratings places", ("ratings.html",), _venue_places("ratings.html")),
    ("trips", ("trips.html",), _trips),
    ("world cities", ("world_cities.html",), _world_cities),
    ("placeholders", (), _placeholders),
]


def gone_undecided(data_dir: Path, rows: list[dict]) -> str:
    """Check-ins Swarm no longer has and the monthly re-fetch did not dare to drop: it could
    not prove that the place still exists (fetch_checkins.keep_deleted_venues). A number
    only, consistency.json is public; the rows are in checkins_anomalies.json."""
    def load(name: str) -> dict:
        p = data_dir / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    marked = {v for v, x in load("venue_closed.json").items() if x == "deleted"}
    here = {r.get("checkin_id") for r in rows}
    n = sum(1 for r in load("checkins_anomalies.json").get("missing", [])
            if r.get("checkin_id") in here and r.get("venue_id") not in marked)
    return f"{n} check-in(s), see checkins_anomalies.json" if n else ""


def run(site: str | Path, rows: list[dict], photos: dict | None = None,
        config_dir: str | Path = "config", write: bool = True, data_dir: str | Path | None = None) -> list[dict]:
    """[{check, detail}] for every counter that differs; also consistency.json."""
    s = Site(Path(site), rows, photos, config_dir)
    problems, done = [], 0
    for name, needs, check in CHECKS:
        if any(not s.has(n) for n in needs) or (name == "photo countries" and not s.photos):
            continue
        try:
            detail = check(s)
        except Exception as exc:  # noqa: BLE001 — a page that changed shape is itself a finding
            detail = f"could not be checked: {type(exc).__name__} {exc}"
        done += 1
        if detail:
            problems.append({"check": name, "detail": detail[:400]})
            log.warning("consistency: %s — %s", name, detail[:400])
    if data_dir is not None:
        done += 1
        if detail := gone_undecided(Path(data_dir), rows):
            problems.append({"check": "gone from swarm", "detail": detail})
            log.warning("consistency: gone from swarm — %s", detail)
    log.info("consistency: %d checks, %d differ", done, len(problems))
    if write:
        (Path(site) / OUT_NAME).write_text(
            json.dumps({"checks": done, "problems": problems}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return problems


# ── Reporting after the build ────────────────────────────────────────────────

def _fetch(url: str) -> dict | None:
    import requests
    try:
        r = requests.get(url, timeout=20)
        return r.json() if r.ok else None
    except (requests.RequestException, ValueError):
        return None


def news(label: str, now: list[dict], before: set[str]) -> list[str]:
    """Message lines for what appeared or went away since the last report."""
    names = {p["check"] for p in now}
    out = [f"⚠️ {label}, не сходится: {RU.get(p['check'], p['check'])}\n{p['detail']}"
           for p in now if p["check"] not in before]
    out += [f"✅ {label}, снова сходится: {RU.get(n, n)}" for n in sorted(before - names)]
    return out


def notify(path: Path, live: str, others: list[str], fetch: Callable[[str], dict | None] = _fetch,
           send: Callable[[str], None] | None = None) -> list[str]:
    """Report the changes against the copy online. The state is the deployed file
    itself: what the other sites showed is stored in it under `others`."""
    cur = json.loads(path.read_text(encoding="utf-8"))
    prev = fetch(live) or {}
    lines = news("Дашборд", cur["problems"], {p["check"] for p in prev.get("problems", [])})
    seen: dict[str, list[str]] = {}
    for spec in others:
        name, _, url = spec.partition("=")
        before = prev.get("others", {}).get(name, [])
        doc = fetch(url)
        if doc is None:          # not reachable now: keep what is known, say nothing
            seen[name] = before
            continue
        seen[name] = sorted(p["check"] for p in doc.get("problems", []))
        lines += news(name, doc.get("problems", []), set(before))
    if others:
        cur["others"] = seen
        path.write_text(json.dumps(cur, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if lines and send:
        send("\n\n".join(lines))
    return lines


def _telegram(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        return
    import telegram_send
    ok, err = telegram_send.send_message(token, chat, text[:4000], html=False)
    if not ok:
        print(f"::warning title=Consistency::Telegram message not sent: {err}")


def _load_rows(data: Path, config_dir: Path) -> list[dict]:
    import transform
    rows: list[dict] = []
    for f in ("checkins.csv", "backfill.csv"):
        if (data / f).exists():
            with open(data / f, encoding="utf-8-sig", newline="") as fh:
                rows += [dict(r) for r in csv.DictReader(fh)]
    transform.apply_transforms(rows, transform.load_mappings(config_dir),
                               transform.build_blank_city_resolver(config_dir / "city_merge_normalized_review.csv"))
    from flights import load_flights
    from metrics.flown import mark_flown
    diary = data / "flights.csv"
    mark_flown(rows, load_flights(diary) if diary.exists() else [])
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compare the counters of every page with the check-ins")
    ap.add_argument("--site", help="built site to check")
    ap.add_argument("--data", help="data folder: checkins.csv, backfill.csv, photos.json")
    ap.add_argument("--config-dir", default="config")
    ap.add_argument("--notify", metavar="FILE", help="report the changes of FILE against --live")
    ap.add_argument("--live", default="", help="URL of the consistency.json online now")
    ap.add_argument("--other", action="append", default=[], metavar="NAME=URL",
                    help="also watch another site's consistency.json")
    args = ap.parse_args(argv)
    if args.notify:
        lines = notify(Path(args.notify), args.live, args.other, send=_telegram)
        for ln in lines:
            print("::warning title=Consistency::" + ln.replace("\n", " "))
        print("nothing new" if not lines else f"{len(lines)} change(s) reported")
        return 0
    if not args.site or not args.data:
        ap.error("--site and --data, or --notify")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    data, cfg = Path(args.data), Path(args.config_dir)
    ph = data / "photos.json"
    problems = run(args.site, _load_rows(data, cfg), json.loads(ph.read_text(encoding="utf-8")) if ph.exists() else {},
                   cfg, write=False, data_dir=data)
    for p in problems:
        print(f"DIFF {p['check']}: {p['detail']}")
    print(f"{len(problems)} of the counters differ")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
