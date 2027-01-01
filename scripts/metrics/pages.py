# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""What single pages say about themselves, worked out from the check-ins:

- `like_years`     Rated: the year each place was liked, from the order of the list
- `opening`        country / city pages: a short story on top
- `venues_now`     Venues: the places of the last 12 months against the 12 before
- `month_sheet`    Photos: one picture for every month
- `tip_returns`    Tips: how often you came back after writing one
- `lists_left`     Lists: the almost finished ones; `saved_nearby` - saved places in one city
- `near_misses`    World cities: big cities passed close by and never checked in to
"""
from __future__ import annotations

import bisect
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date
from statistics import median
from typing import Any

from metrics.coverage import _haversine
from metrics.localtime import row_local
from transform import venue_city

DAY = 86400
_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


def _ts(r: dict) -> int:
    try:
        return int(r.get("date") or 0)
    except (TypeError, ValueError):
        return 0


def _vid(r: dict) -> str:
    return (r.get("venue_id") or "").strip()


def _point(r: dict) -> tuple[float, float] | None:
    try:
        la, lo = float(r.get("lat") or 0), float(r.get("lng") or 0)
    except (TypeError, ValueError):
        return None
    return (la, lo) if la or lo else None


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    return _haversine(a[0], a[1], b[0], b[1])


# ── Rated ────────────────────────────────────────────────────────────────────

def like_years(first_visits: list[tuple[int, int]]) -> list[int]:
    """Year each place was liked. Foursquare gives the list newest like first but no
    dates. A place is normally liked after the first visit, so going from the end of
    the list to its top the first visits can only get newer; the longest such run is
    the timeline, and a place takes the year of the nearest run member below it
    (its like is at least that recent).

    `first_visits`: (timestamp, local year) in list order; timestamp 0 = never been.
    """
    n = len(first_visits)
    tails: list[int] = []
    tail_at: list[int] = []
    prev: dict[int, int | None] = {}
    for i in range(n - 1, -1, -1):
        ts = first_visits[i][0]
        if not ts:
            continue
        p = bisect.bisect_right(tails, ts)
        prev[i] = tail_at[p - 1] if p else None
        if p == len(tails):
            tails.append(ts)
            tail_at.append(i)
        else:
            tails[p], tail_at[p] = ts, i
    chain: list[int] = []
    at: int | None = tail_at[-1] if tail_at else None
    while at is not None:
        chain.append(at)
        at = prev[at]
    if not chain:
        return [0] * n
    out, j = [], 0
    for i in range(n):
        while j < len(chain) - 1 and chain[j] < i:
            j += 1
        out.append(first_visits[chain[j]][1])
    return out


# ── Country and city pages ───────────────────────────────────────────────────

def _day(d: date) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"


def _my(d: date) -> str:
    return f"{_MONTHS[d.month - 1]} {d.year}"


_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def _num(n: int) -> str:
    return _WORDS[n] if n < len(_WORDS) else f"{n:,}"


def _pl(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _stays(days: list[date], gap: int = 3) -> list[tuple[date, date]]:
    """Runs of days with check-ins no more than `gap` days apart."""
    out: list[tuple[date, date]] = []
    for d in days:
        if out and (d - out[-1][1]).days <= gap:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def _span(a: date, b: date) -> str:
    if a == b:
        return f"on {_day(a)}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}–{_day(b)}"
    if a.year == b.year:
        return f"{a.day} {_MONTHS[a.month - 1]} – {_day(b)}"
    return f"{_day(a)} – {_day(b)}"


def _times(x: float) -> str:
    """How many times bigger, in words that do not overstate it: 2.84 = almost three times."""
    whole = int(x)
    if x - whole >= 0.8:
        return f"almost {_num(whole + 1)} times"
    if x - whole <= 0.15:
        return "twice" if whole == 2 else f"{_num(whole)} times"
    return "more than twice" if whole == 2 else f"more than {_num(whole)} times"


def _home_line(spans: list[tuple[int, int]], home_now: bool) -> str:
    """'Home until 2012, and home again since 2026'. A span's first year 0 = from the start."""
    bits = []
    for k, (y0, y1) in enumerate(spans):
        if home_now and k == len(spans) - 1:
            bits.append(f"since {y0}" if y0 else "from the very start")
        elif y0:
            bits.append(f"from {y0} to {y1}" if y1 != y0 else f"in {y0}")
        else:
            bits.append(f"until {y1}")
    line = "Home " + bits[0]
    for b in bits[1:]:
        line += f", and home again {b}"
    return line


def opening(rows: list[dict], *, today: date, n_days: int = 0,
            home_spans: list[tuple[int, int]] | None = None, home_now: bool = False,
            regions: tuple[int, int] | None = None, closed: Iterable[str] = ()) -> list[str]:
    """Sentences for the top of a country or city page, the first one being the headline.

    `today` is the day of the newest check-in anywhere, `n_days` the page's own day count
    (transit does not make a day), `regions` = (visited, all)."""
    dated = sorted((r for r in rows if _ts(r)), key=_ts)
    if not dated:
        return []
    closed = set(closed)
    n = len(rows)
    loc = [row_local(r).date() for r in dated]
    days = sorted(set(loc))
    first, last = days[0], days[-1]
    years = Counter(d.year for d in loc)
    peak_y, peak_n = max(years.items(), key=lambda kv: (kv[1], kv[0]))
    stays = _stays(days)
    names: dict[str, str] = {}
    visits: Counter = Counter()
    for r in dated:
        if _vid(r):
            visits[_vid(r)] += 1
            names[_vid(r)] = (r.get("venue") or "").strip()
    top2 = visits.most_common(2)
    if len(visits) > 2 and top2[-1][1] == visits.most_common(3)[2][1]:
        top2 = []                                   # a tie for second place: no clear pair
    out: list[str] = []

    def closed_line() -> str:
        if len(top2) == 2 and top2[1][1] >= 5 and all(v in closed for v, _ in top2):
            return (f"The two places you went to most, {names[top2[0][0]]} and {names[top2[1][0]]}, "
                    "are both closed now.")
        if top2 and top2[0][1] >= 5 and top2[0][0] in closed:
            return f"The place you went to most, {names[top2[0][0]]}, is closed now."
        return ""

    def region_line() -> str:
        if not regions or not regions[1]:
            return ""
        left = regions[1] - regions[0]
        if left <= 0:
            return f"All {regions[1]} regions visited."
        return f"{left} of the {regions[1]} regions {'is' if left == 1 else 'are'} still waiting."

    if home_spans:
        this, before = years.get(today.year, 0), max((v for y, v in years.items() if y != today.year), default=0)
        line = _home_line(home_spans, home_now)
        if home_now and before and this >= 1.5 * before:
            out += [line + ".", f"This year alone holds {this:,} of all {n:,} check-ins, "
                                f"{_times(this / before)} the previous record."
                    if this >= 1.9 * before else
                    f"This year alone holds {this:,} of all {n:,} check-ins, more than any other."]
        else:
            out.append(f"{line}: {_pl(n, 'check-in')}" + (f" on {_pl(n_days, 'day')}." if n_days else "."))
        gap = max(((b - a).days, a, b) for a, b in zip(days, days[1:], strict=False)) if len(days) > 1 else None
        if gap and gap[0] >= 180:
            out.append(f"The longest silence ran from {_my(gap[1])} to {_my(gap[2])}.")
        out += [x for x in (closed_line(), region_line()) if x]
        if not home_now:
            out.append(f"The last visit was on {_day(last)}.")
        return out

    away = (today - last).days
    if not n_days:                                  # only transit points: never a day of its own
        when = f"on {_day(first)}" if first == last else f"between {_my(first)} and {_my(last)}"
        if first != last and _my(first) == _my(last):
            when = f"in {_my(first)}"
        return ["Only passed through.", f"{_pl(n, 'check-in')} on the way, {when}."]
    if n == 1:
        out = [f"One check-in, {_span(first, last)}.", f"The place was {(dated[0].get('venue') or '').strip()}."]
    elif len(stays) == 1:
        head = f"One day, {_day(first)}" if first == last else f"One stay, {_span(first, last)}"
        out = [f"{head}.", f"{_pl(n, 'check-in')} at {_pl(len(visits) or 1, 'place')}."]
        if len(days) > 2:
            busiest, bn = max(Counter(loc).items(), key=lambda kv: kv[1])
            if bn >= 20 and bn * len(days) >= 1.4 * n:
                out.append(f"The busiest day was {busiest.day} {_MONTHS[busiest.month - 1]}, with {bn:,}.")
    else:
        ys = sorted(years)
        silent = round((next((d for d in days if d.year > ys[0]), last)
                        - max(d for d in days if d.year == ys[0])).days / 365.25)
        half = peak_n >= 10 and peak_n * 2 > n
        if years[ys[0]] <= 3 and silent >= 2:
            times = "a single check-in" if years[ys[0]] == 1 else f"{_num(years[ys[0]])} check-ins"
            out = [f"First seen in {ys[0]}, for {times}, then nothing for {_num(silent)} years."]
        elif half and peak_y == ys[0] and len(ys) > 1:
            out = [f"First seen in {_my(first)}, and that first year holds more than half: "
                   f"{peak_n:,} of {n:,} check-ins."]
        else:
            out = [f"First seen in {_my(first)}."]
        if half and peak_y != ys[0]:
            out.append(f"More than half came in {peak_y}: {peak_n:,} of {n:,} check-ins.")
        elif not half and len(ys) > 1 and peak_n >= 10:
            out.append(f"The biggest year was {peak_y}, with {peak_n:,} of {n:,} check-ins.")
        elif not half or len(ys) == 1:
            out.append(f"{_pl(n, 'check-in')} at {_pl(len(visits) or 1, 'place')}.")
        rate = round(n / n_days)
        out.append(f"In all, {_pl(n_days, 'day')} over {len(stays):,} visits"
                   + (f", about {rate:,} check-ins a day." if rate >= 10 else "."))
    out += [x for x in (closed_line(), region_line() if regions and regions[0] * 2 >= regions[1] else "") if x]
    if away >= 730:
        out.append(f"Not seen for {_num(away // 365)} years now.")
    return out


# ── Venues ───────────────────────────────────────────────────────────────────

def venues_now(rows: list[dict], top: int = 40, homes: list[tuple[int, str]] | None = None) -> dict:
    """The most visited places of the last 12 months against the 12 before; 90 days
    while the history is shorter than two years. Windows end at the newest check-in.
    `homes`: (until, city) of every home in order, the last one open-ended; a change of
    home inside the two windows is named ("move": [new, old])."""
    dated = [r for r in rows if _ts(r) and _vid(r)]
    if not dated:
        return {}
    end, start = max(map(_ts, dated)), min(map(_ts, dated))
    days = 365 if end - start >= 2 * 365 * DAY else 90
    a, b = end - days * DAY, end - 2 * days * DAY
    now: Counter = Counter()
    was: Counter = Counter()
    first: dict[str, int] = {}
    last: dict[str, dict] = {}
    for r in dated:
        t, v = _ts(r), _vid(r)
        first[v] = min(first.get(v, t), t)
        if t >= _ts(last.get(v, {})):
            last[v] = r
        if t > a:
            now[v] += 1
        elif t > b:
            was[v] += 1
    out = []
    for v, k in sorted(now.items(), key=lambda kv: (-kv[1], -_ts(last[kv[0]])))[:top]:
        r = last[v]
        out.append([(r.get("venue") or "").strip(), venue_city(r), (r.get("country") or "").strip(),
                    (r.get("category") or "").strip(), k, was[v], v, 1 if first[v] > a else 0])
    move: list[str] = []
    for (until, old), (_, new) in zip(homes or [], (homes or [])[1:], strict=False):
        if b < until <= end and old != new:
            move = [new, old]
    return {"days": days, "rows": out, "places": len(now), "checkins": sum(now.values()), "move": move,
            "new": sum(1 for v in now if first[v] > a)}


# ── Photos ───────────────────────────────────────────────────────────────────

_SCENIC = re.compile(r"\b(Monument|Park|Bridge|Church|Plaza|Scenic|Beach|Historic|Castle|Mosque|Fountain|Waterfront|"
                     r"River|Lake|Mountain|Art|Museum|Garden|Temple|Palace|Lighthouse|Island|Cathedral|Monastery)\b")
_PRIVATE = {"Home (private)", "Apartment or Condo", "Residential Building", "Housing Development", "Office",
            "Coworking Space", "Vacation Rental", "Hotel", "Hostel", "Hospital", "Doctor's Office"}
SHEET_MIN_MONTHS = 6


def month_sheet(rows: list[dict], photos: dict[str, list[str]], pins: dict[str, str] | None = None,
                private_ids: Iterable[str] = ()) -> dict:
    """{"years": [newest..oldest], "cells": {"YYYY-MM": [file, venue, city, photos]}}.

    A sight is taken before anything else, then the check-in with the most photos, then
    the latest. Homes, offices and rooms are never picked: such a month has file "".
    `pins` (config/photo_sheet.json) = {"YYYY-MM": photo file name}. The sheet starts with
    the first year after which every year has photos in at least six months."""
    pins, private = pins or {}, set(private_ids)
    best: dict[tuple[int, int], tuple[tuple, str, dict]] = {}
    count: Counter = Counter()
    owner: dict[str, dict] = {}
    for r in rows:
        files = photos.get((r.get("checkin_id") or "").strip()) or []
        if not files or not _ts(r):
            continue
        d = row_local(r)
        ym = (d.year, d.month)
        count[ym] += len(files)
        for f in files:
            owner[f] = r
        cat = (r.get("category") or "").strip()
        if cat in _PRIVATE or _vid(r) in private:
            continue
        score = (bool(_SCENIC.search(cat)), len(files), _ts(r))
        if ym not in best or score > best[ym][0]:
            best[ym] = (score, files[0], r)
    if not count:
        return {}
    months: Counter = Counter(y for y, _ in count)
    last_year = max(months)
    first = last_year
    while months.get(first - 1, 0) >= SHEET_MIN_MONTHS:
        first -= 1
    cells: dict[str, list] = {}
    for (y, m), n in count.items():
        if y < first:
            continue
        key = f"{y}-{m:02d}"
        f, row = (best[(y, m)][1], best[(y, m)][2]) if (y, m) in best else ("", {})
        if pins.get(key) in owner:
            f, row = pins[key], owner[pins[key]]
        cells[key] = [f, (row.get("venue") or "").strip(), (row.get("city") or "").strip(), n]
    return {"years": list(range(last_year, first - 1, -1)), "cells": cells}


# ── Tips ─────────────────────────────────────────────────────────────────────

def tip_returns(tips: list[dict], rows: list[dict], top: int = 6) -> dict:
    """Sets `since` on every tip (check-ins at the place from the next day on) and returns
    the totals plus the tips followed by the most check-ins, one per place."""
    visits: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        if _vid(r) and _ts(r):
            visits[_vid(r)].append(_ts(r))
    for v in visits.values():
        v.sort()
    for t in tips:
        ts, vs = int(t.get("ts") or 0), visits.get((t.get("venue_id") or "").strip()) or []
        t["since"] = len(vs) - bisect.bisect_right(vs, ts + DAY) if ts else 0
    best: list[int] = []
    seen: set[str] = set()
    for i in sorted(range(len(tips)), key=lambda i: -tips[i]["since"]):
        t = tips[i]
        v = (t.get("venue_id") or "").strip()
        if t["since"] < 2 or len(best) == top:
            break
        if v in seen or not (t.get("text") or "").strip():
            continue
        seen.add(v)
        best.append(i)
    return {"back": sum(1 for t in tips if t["since"]), "closed": sum(1 for t in tips if t.get("closed")), "top": best}


# ── Lists ────────────────────────────────────────────────────────────────────

def lists_left(lists: list[dict], top: int = 6, min_size: int = 8, share: float = 0.6) -> list[dict]:
    """Lists nearly done: at least `share` visited and something open still to see.
    A saved place that closed is not left to do."""
    out: list[dict[str, Any]] = []
    for i, lst in enumerate(lists):
        vs: list[dict] = lst.get("venues") or []
        been = sum(1 for v in vs if v.get("visited"))
        left = [v.get("n") or "" for v in vs if not v.get("visited") and not v.get("cl")]
        if len(vs) >= min_size and left and been / len(vs) >= share:
            out.append({"i": i, "name": lst.get("name") or "", "been": been, "of": len(vs), "left": len(left),
                        "names": left[:3]})
    out.sort(key=lambda x: (-x["been"] / x["of"], x["left"]))
    return out[:top]


def saved_nearby(lists: list[dict], rows: list[dict], top: int = 12) -> dict:
    """Saved open places never visited in the city of the newest check-in, nearest to the
    middle of the places visited there first."""
    dated = sorted((r for r in rows if _ts(r) and (r.get("city") or "").strip()), key=_ts)
    if not dated:
        return {}
    city = dated[-1]["city"].strip()
    pts = {_vid(r): p for r in dated if r["city"].strip() == city and (p := _point(r))}
    if not pts:
        return {}
    mid = (median(p[0] for p in pts.values()), median(p[1] for p in pts.values()))
    found: dict[str, tuple[float, dict]] = {}
    for lst in lists:
        for v in lst.get("venues") or []:
            p = _point(v)
            if v.get("visited") or v.get("cl") or not p or not v.get("id"):
                continue
            km = _km(mid, p)
            if (v.get("nci") or v.get("city") or "") == city or km <= 3:
                found[v["id"]] = (km, v)
    near = sorted(found.values(), key=lambda x: x[0])
    return {"city": city, "n": len(near),
            "top": [[v.get("n") or "", v.get("u") or "", v.get("cat") or "", round(km, 1)] for km, v in near[:top]]}


# ── World cities ─────────────────────────────────────────────────────────────

NEAR_KM = 10.0


def near_misses(cities: list[list[Any]], rows: list[dict], skip: Iterable[str] = ()) -> list[list[Any]]:
    """[world city, km, nearest city, year] for every city of the list ([name, lat, lng,
    millions, continent]) whose centre is within 10 km of a check-in. The page drops the
    ones it counts as visited. `skip`: names merged into a neighbour by the city config, or
    used by Foursquare itself for one of the check-ins - been there, not a miss."""
    skip = {s.strip().casefold() for s in skip}
    grid: dict[tuple[int, int], list[tuple[tuple[float, float], dict]]] = defaultdict(list)
    for r in rows:
        p = _point(r)
        if not p or not _ts(r) or r.get("accidental") or r.get("no_point"):
            continue
        grid[(int(p[0] // 1), int(p[1] // 1))].append((p, r))
    out: list[list[Any]] = []
    for name, la, lo, *_ in cities:
        if name.casefold() in skip:
            continue
        best: tuple[float, dict] | None = None
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                for p, r in grid.get((int(la // 1) + i, int(lo // 1) + j), ()):
                    if abs(p[0] - la) > 0.1:
                        continue
                    km = _km((la, lo), p)
                    if km < NEAR_KM and (best is None or km < best[0]):
                        best = (km, r)
        if best:
            out.append([name, max(1, round(best[0])), (best[1].get("city") or "").strip(), row_local(best[1]).year])
    out.sort(key=lambda x: x[1])
    return out
