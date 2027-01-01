# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The whole history seen as collections and habits (metrics package).

* full_sets    — minutes of the day, hours of the week, dates, city letters: how full, what is missing
* date_map     — every calendar date with the countries it was spent in
* paths        — the pairs of places visited one straight after the other
* seasons      — the peak month of a few kinds of places
* taste        — Foursquare ratings of the places you liked against the neutral ones
* reign        — the most visited place of each quarter (month in a short history), for life.html
* round_number — when the next round number of check-ins is due, for the index

Reconstructed check-ins have no real time of day, so only round_number, which
continues the site's headline total, counts them. Times are local to the place.
"""
from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .explore import _is_rf, _skip_cats
from .localtime import row_local
from transform import venue_city

Pt = tuple[dict, datetime]

SEASON_KINDS = ("Beach", "Mosque", "Gym", "Shopping Mall", "Park", "Church")
SEASON_MIN = 100          # check-ins, below that a month is one trip
PATH_GAP = 3 * 3600       # the next place within three hours
MOVING = {"Road", "Bus Line"}   # not a place you stay at
STEPS = (1, 1.5, 2, 2.5, 3, 4, 5, 6, 7, 7.5, 8, 9)
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _day(d: datetime | date) -> str:
    return d.strftime("%Y-%m-%d")


def points(rows: list[dict]) -> list[Pt]:
    """Check-ins with a real time, oldest first, each with its local datetime."""
    out: list[tuple[int, dict, datetime]] = []
    for r in rows:
        if _is_rf(r):
            continue
        try:
            out.append((int(r["date"]), r, row_local(r)))
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda x: x[0])
    return [(r, t) for _, r, t in out]


def _letter(city: str) -> str:
    c = unicodedata.normalize("NFD", city.strip())[:1].upper()
    return c if "A" <= c <= "Z" else ""


def full_sets(pts: list[Pt]) -> dict:
    if not pts:
        return {}
    mins = [0] * 1440
    first: dict[str, dict[Any, tuple[str, str]]] = {"minutes": {}, "hours": {}, "dates": {}, "letters": {}}
    for r, t in pts:
        m = t.hour * 60 + t.minute
        mins[m] += 1
        first["minutes"].setdefault(m, (_day(t), ""))
        first["hours"].setdefault(t.weekday() * 24 + t.hour, (_day(t), ""))
        first["dates"].setdefault((t.month, t.day), (_day(t), ""))
        c = (r.get("city") or "").strip()
        if _letter(c):
            first["letters"].setdefault(_letter(c), (_day(t), c))
    year = [date(2024, 1, 1) + timedelta(days=i) for i in range(366)]
    universe: dict[str, list[tuple[Any, str]]] = {
        "minutes": [(m, f"{m // 60:02}:{m % 60:02}") for m in range(1440)],
        "hours": [(h, f"{WEEKDAYS[h // 24]} {h % 24:02}:00") for h in range(168)],
        "dates": [((d.month, d.day), f"{d.day} {d:%b}") for d in year],
        "letters": [(chr(c), chr(c)) for c in range(65, 91)],
    }
    out: dict = {"mins": mins, "sets": []}
    for kind, all_keys in universe.items():
        got = first[kind]
        # dict order is time order: the last key is the one that was filled last
        last = list(got)[-1] if got else None
        missing = [lbl for k, lbl in all_keys if k not in got]
        out["sets"].append({
            "kind": kind, "n": len(got), "of": len(all_keys),
            "missing": missing if len(missing) <= 30 else [],
            "last": dict(all_keys)[last] if last is not None else "",
            "last_date": got[last][0] if last is not None else "",
            "last_city": got[last][1] if last is not None else ""})
        if kind == "minutes":
            out["last_min"] = last
    return out


def date_map(pts: list[Pt]) -> dict:
    """{names, days: [[month, day, [[country index, [years]], ...]], ...]}"""
    by: dict[tuple[int, int], dict[str, list[int]]] = defaultdict(dict)
    for r, t in pts:
        c = (r.get("country") or "").strip()
        if c:
            years = by[(t.month, t.day)].setdefault(c, [])
            if t.year not in years:
                years.append(t.year)
    if not by:
        return {}
    names = sorted({c for d in by.values() for c in d})
    idx = {c: i for i, c in enumerate(names)}
    days: list[list[Any]] = [[m, d, [[idx[c], y] for c, y in by[(m, d)].items()]] for m, d in sorted(by)]
    return {"names": names, "days": days,
            "avg": round(sum(len(x[2]) for x in days) / len(days), 1)}


def paths(pts: list[Pt], skip: set[str], top: int = 10) -> list[dict]:
    """The most repeated A → B, both real places, B within PATH_GAP of A."""
    n: Counter[tuple[str, str]] = Counter()
    seen: dict[str, dict] = {}
    for (a, _), (b, _) in zip(pts, pts[1:]):
        va, vb = a.get("venue_id") or "", b.get("venue_id") or ""
        if not va or not vb or va == vb or not 0 < int(b["date"]) - int(a["date"]) < PATH_GAP:
            continue
        if (a.get("category") or "") in skip or (b.get("category") or "") in skip:
            continue
        n[(va, vb)] += 1
        seen[va], seen[vb] = a, b

    def end(v: str) -> list[str]:
        return [seen[v].get("venue") or "", v, venue_city(seen[v])]

    return [{"a": end(a), "b": end(b), "n": k} for (a, b), k in n.most_common(top) if k > 2]


def seasons(pts: list[Pt], kinds: tuple[str, ...] = SEASON_KINDS) -> list[dict]:
    """Share of each month's check-ins, relative to the kind's average month (1.0)."""
    total = Counter(t.month for _, t in pts)
    by: dict[str, Counter[int]] = defaultdict(Counter)
    years: dict[tuple[str, int], set[int]] = defaultdict(set)
    for r, t in pts:
        c = r.get("category") or ""
        if c in kinds:
            by[c][t.month] += 1
            years[(c, t.month)].add(t.year)
    out = []
    for k in kinds:
        n = sum(by[k].values())
        if n < SEASON_MIN:
            continue
        share = [by[k][m] / total[m] if total[m] else 0.0 for m in range(1, 13)]
        avg = sum(share) / 12
        peak = share.index(max(share)) + 1
        out.append({"kind": k, "n": n, "peak": peak, "years": len(years[(k, peak)]),
                    "rel": [round(s / avg, 2) for s in share]})
    return out


def taste(rows: list[dict], ratings: dict, scores: dict, top: int = 6) -> dict:
    """Foursquare's rating of liked and neutral places, in half-point bins from 4.0."""
    visits = Counter(r.get("venue_id") or "" for r in rows)
    city = {r.get("venue_id") or "": venue_city(r) for r in rows}
    out: dict = {}
    for key, src in (("liked", "venueLikes"), ("neutral", "venueOkays")):
        every = ratings.get(src) or []
        have = [(float(scores[v["id"]]), v) for v in every if scores.get(v.get("id"))]
        if len(have) < 30:
            return {}
        bins = [0] * 11
        for s, _ in have:
            bins[max(0, min(10, int(s * 2) - 8))] += 1
        # a favourite is a place you came back to; a neutral one is telling at any count
        pool = [x for x in have if visits[x[1]["id"]] >= 10] if key == "liked" else have
        pool.sort(key=lambda x: (x[0] if key == "liked" else -x[0], -visits[x[1]["id"]], x[1]["id"]))
        out[key] = {"n": len(have), "all": len(every), "bins": bins,
                    "avg": round(sum(s for s, _ in have) / len(have), 1),
                    "list": [[v.get("name") or "", v["id"], city.get(v["id"], ""), s, visits[v["id"]]]
                             for s, v in pool[:top]]}
    return out


def reign(pts: list[Pt], skip: set[str]) -> dict:
    """The #1 place of every quarter; of every month when the history is under five years."""
    if not pts:
        return {}
    y0, y1 = pts[0][1].year, pts[-1][1].year
    monthly = (pts[-1][1] - pts[0][1]).days < 5 * 365
    size = 1 if monthly else 3
    by: dict[tuple[int, int], Counter[str]] = defaultdict(Counter)
    seen: dict[str, dict] = {}
    for r, t in pts:
        v = r.get("venue_id") or ""
        if v and (r.get("category") or "") not in skip and v not in skip:
            by[(t.year, (t.month - 1) // size)][v] += 1
            seen[v] = r
    start = (pts[0][1].month - 1) // size
    end = (pts[-1][1].month - 1) // size
    per = 12 // size
    periods = [(y, k) for y in range(y0, y1 + 1) for k in range(per)
               if (y, k) >= (y0, start) and (y, k) <= (y1, end)]
    cells: list = []
    for p in periods:
        two = by[p].most_common(2)
        cells.append([p[0], p[1] + 1, two[0][0], two[0][1],
                      seen[two[1][0]].get("venue") or "" if len(two) > 1 else "",
                      two[1][1] if len(two) > 1 else 0] if two else [p[0], p[1] + 1, "", 0, "", 0])
    if len(cells) > 1 and cells[-1][3] < 3:
        cells.pop()                     # the period has only begun: one visit is no reign yet
    return {"unit": "month" if monthly else "quarter", "cells": cells,
            "venues": {c[2]: [seen[c[2]].get("venue") or "", venue_city(seen[c[2]])]
                       for c in cells if c[2]}}


def _ladder(total: int) -> list[int]:
    out: list[int] = []
    k = 100
    while len(out) < 3 or k <= total * 10:
        out += [int(s * k) for s in STEPS if s * k > total]
        k *= 10
    return out


def round_number(rows: list[dict]) -> dict:
    """The next round numbers of check-ins and when they are due at the last year's pace."""
    days = []
    for r in rows:
        try:
            days.append(row_local(r).date())
        except (KeyError, TypeError, ValueError):
            continue
    if not days:
        return {}
    last, total = max(days), len(rows)
    pace = sum(1 for d in days if (last - d).days < 365)
    if pace < 50 or total < 100:
        return {}
    ladder = _ladder(total)
    power = next(n for n in ladder if str(n).strip("0") == "1")
    picks = ladder[:2] + [power if power > ladder[1] and (power - total) / pace <= 10 else ladder[2]]
    due = [[n, _day(last + timedelta(days=round((n - total) / pace * 365)))] for n in picks]
    return {"total": total, "pace": pace, "due": due}


def compute_portrait(rows: list[dict], config_dir: Path | str, ratings: dict | None = None,
                     scores: dict | None = None, home_venues: set[str] | None = None,
                     hidden: list[str] | None = None) -> dict:
    """Every card above but round_number; `hidden` (settings.yaml) leaves some out."""
    pts = points(rows)
    skip = _skip_cats(Path(config_dir)) | MOVING
    out = {"full_sets": full_sets(pts), "date_map": date_map(pts), "paths": paths(pts, skip),
           "seasons": seasons(pts), "taste": taste(rows, ratings or {}, scores or {}),
           "reign": reign(pts, skip | set(home_venues or ()))}
    return {k: v for k, v in out.items() if v and k not in (hidden or ())}
