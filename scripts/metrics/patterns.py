# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""Three cards of stats.html drawn from the whole history (metrics package).

* race       — the running year against the record year: who led, until when. The lines
               themselves are drawn on the page from `heatmap`, so no day is shipped twice
* week_hours — check-ins by weekday and local hour, at home and away (over 50 km from the
               home of that day)
* city_years — share of every year's check-ins by city, the six biggest and the rest

Each builder returns {} when the history is too short for its card. The headline of a card
is written here, not in the template: it has to stay true on 1 January, too.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, timedelta

from .coverage import _haversine
from .localtime import row_local
from .portrait import points
from .trips import _home_at

RACE_YEARS = 3        # a race needs more than "this year and the last"
RACE_START = 14       # days: before that a lead means nothing
CITY_YEARS = 4
CITY_TOP = 6
CITY_MIN = 100        # check-ins a year needs to have a top city
AWAY_KM = 50          # the "Days away" rule
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def slot(d: date) -> int:
    """Day of a leap year, 0–365: the same date is the same slot in every year."""
    return date(2024, d.month, d.day).timetuple().tm_yday - 1


def _name(i: int) -> str:
    d = date(2024, 1, 1) + timedelta(days=i)
    return f"{d.day} {MONTHS[d.month - 1]}"


def _cum(days: dict[str, int]) -> list[int]:
    v = [0] * 366
    for k, n in days.items():
        v[slot(date.fromisoformat(k))] += n
    for i in range(1, 366):
        v[i] += v[i - 1]
    return v


def race(heatmap: dict[str, dict[str, int]]) -> dict:
    """{cur, rec, td, lead, sub} from {year: {date: count}}."""
    years = sorted(int(y) for y, d in heatmap.items() if d)
    if len(years) < RACE_YEARS:
        return {}
    cum = {y: _cum(heatmap[str(y)]) for y in years}
    cur, past = years[-1], years[:-1]
    rec = max(past, key=lambda y: (cum[y][-1], y))
    td = slot(date.fromisoformat(max(heatmap[str(cur)])))
    gap = [cum[cur][i] - cum[rec][i] for i in range(td + 1)]
    d, sub = gap[td], "Check-ins since 1 January, a line for every year."
    if td < RACE_START:
        last = past[-1]
        lead = f"{cur} has just begun. " + (
            f"{last} set the record: {cum[last][-1]:,} check-ins." if last == rec else
            f"{last} finished {cum[rec][-1] - cum[last][-1]:,} behind the record year {rec}.")
        return {"cur": cur, "rec": rec, "td": td, "lead": lead, "sub": sub}
    led = [i for i in range(RACE_START, td + 1) if gap[i] > 0]
    if cum[cur][td] > cum[rec][-1]:
        lead = f"{cur} is the new record year: {cum[cur][td]:,} check-ins, {rec} ended with {cum[rec][-1]:,}"
    elif d > 0:
        behind = [i for i in range(RACE_START, td + 1) if gap[i] <= 0]
        lead = f"{cur} is {d:,} ahead of the record year {rec}" + (
            f" and has led since {_name(behind[-1] + 1)}" if behind else " and has led all along")
    elif d == 0:
        lead = f"{cur} is level with the record year {rec}"
    elif led:
        lead = f"{cur} was ahead of the record year {rec} until {_name(led[-1])}, now it is {-d:,} behind"
    else:
        lead = f"{cur} is {-d:,} behind the record year {rec}"
    if led and max(gap) > 0:
        best = gap.index(max(gap))
        sub += f" The biggest lead was {gap[best]:,} on {_name(best)}."
    return {"cur": cur, "rec": rec, "td": td, "lead": lead, "sub": sub}


def week_hours(rows: list[dict], home_at: Callable[[int], tuple[float, float] | None]) -> dict:
    """{home, away: 7×24, lead}. Reconstructed check-ins have no real hour and are left out."""
    out = {k: [[0] * 24 for _ in range(7)] for k in ("home", "away")}
    for r, t in points(rows):
        h = home_at(int(r["date"]))
        try:
            lat, lng = float(r["lat"]), float(r["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        if h is None or (lat == 0 and lng == 0):
            continue
        out["away" if _haversine(lat, lng, *h) > AWAY_KM else "home"][t.weekday()][t.hour] += 1

    def peak(m: list[list[int]]) -> str:
        n, i, j = max(((m[i][j], -i, -j) for i in range(7) for j in range(24)))
        return f"{WEEKDAYS[-i]} {-j}:00" if n else ""

    a, h_ = peak(out["away"]), peak(out["home"])
    if not a or not h_:
        return {}
    lead = f"Home and away share the busiest hour: {a}" if a == h_ else f"Away the busiest hour is {a}, at home it is {h_}"
    return {**out, "lead": lead}


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def city_years(rows: list[dict]) -> dict:
    """{top, years: [[year, total, n of each top city…]], lead}."""
    by: dict[int, Counter[str]] = defaultdict(Counter)
    for r in rows:
        try:
            by[row_local(r).year][(r.get("city") or "").strip()] += 1
        except (KeyError, TypeError, ValueError):
            continue
    total: Counter[str] = Counter()
    for c in by.values():
        total.update(c)
    total.pop("", None)
    top = [c for c, _ in total.most_common(CITY_TOP)]
    if len(by) < CITY_YEARS or len(top) < 2:
        return {}
    first = {y: max(sorted(n for n in c if n), key=lambda n: c[n]) for y, c in sorted(by.items())
             if sum(c.values()) >= CITY_MIN and any(c)}
    lead = ""
    if first:
        ys = list(first)
        y, name = ys[-1], first[ys[-1]]
        run = 1
        while run < len(ys) and first[ys[-1 - run]] == name:
            run += 1
        before = [p for p in ys[:-run] if first[p] == name]
        lead = f"{name} is the top city of {y}, " + (
            f"for the {_nth(run)} year in a row" if run > 1 else
            f"for the first time since {before[-1]}" if before else "for the first time")
    return {"top": top, "years": [[y, sum(c.values()), *(c[n] for n in top)] for y, c in sorted(by.items())],
            "lead": lead}


def compute_patterns(rows: list[dict], heatmap: dict[str, dict[str, int]], home_city: str,
                     home_history: list[tuple[int, str]] | None = None, hidden: list[str] | None = None) -> dict:
    """The three cards; `hidden` (settings.yaml hidden_cards) leaves some out."""
    sums: dict[str, list[float]] = {c: [0.0, 0.0, 0] for c in {home_city, *(c for _, c in home_history or [])}}
    for r in rows:
        s = sums.get((r.get("city") or "").strip())
        try:
            lat, lng = float(r["lat"]), float(r["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        if s is not None and (lat or lng):
            s[0] += lat
            s[1] += lng
            s[2] += 1
    centre = {c: (s[0] / s[2], s[1] / s[2]) for c, s in sums.items() if s[2]}
    out = {"race": race(heatmap),
           "week_hours": week_hours(rows, lambda ts: centre.get(_home_at(ts, home_city, home_history or []))),
           "city_years": city_years(rows)}
    return {k: v for k, v in out.items() if v and k not in (hidden or ())}
