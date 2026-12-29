"""Which stretches between two check-ins were flown — the one answer every page uses
(transport modes, CO2, trip and feed icons, land borders).

With a flight diary (flights.csv) the diary is the whole truth: its flights are the
only flights; a fast stretch or an airport it does not know is not one. A stretch that
begins at a "Plane" check-in counts where the diary says nothing yet: after its last
flight (it is fetched weekly), or everywhere when there is no diary."""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timezone

from flights import build_iata_coords
from transform import _haversine

from .distance import km_rows

MIN_KM = 100.0      # shorter than this between two check-ins is not a flight
DAY = 86400


def _day(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def mark_flown(rows: list[dict], flights: list[dict]) -> int:
    """Set `flown` on every check-in you flew to, → how many. For each diary flight it is
    the end of the stretch, within a day of it, whose ends lie nearest to its airports."""
    kept = km_rows(rows)
    pts = [(int(r["date"]), float(r["lat"]), float(r["lng"])) for r in kept]
    far = [i for i in range(1, len(pts)) if _haversine(*pts[i - 1][1:], *pts[i][1:]) > MIN_KM]
    iata = build_iata_coords(rows, flights) if flights else {}
    got: set[int] = set()
    for f in flights:
        a, b = iata.get(f["from_iata"]), iata.get(f["to_iata"])
        if not (a and b):
            continue
        t = _day(f["date"])
        near = [(_haversine(*pts[i - 1][1:], a[0], a[1]) + _haversine(*pts[i][1:], b[0], b[1]), i)
                for i in far if pts[i][0] > t - DAY and pts[i - 1][0] < t + 2 * DAY]
        if near and min(near)[0] < _haversine(a[0], a[1], b[0], b[1]) / 2:
            got.add(min(near)[1])
    known_to = max((_day(f["date"]) + DAY for f in flights), default=0)
    got |= {i for i in far if (kept[i - 1].get("category") or "").strip() == "Plane"
            and pts[i - 1][0] > known_to and pts[i][0] - pts[i - 1][0] <= DAY}
    for i in got:
        kept[i]["flown"] = "1"
    return len(got)


def arrivals(rows: list[dict]) -> list[int]:
    """Timestamps of the check-ins mark_flown marked, in time order."""
    return sorted(int(r["date"]) for r in rows if r.get("flown"))


def flew(landed: list[int], ts_a: int, ts_b: int) -> bool:
    """Is there a flight between two check-ins? `landed`: arrivals()."""
    return bisect_right(landed, ts_a) < bisect_right(landed, ts_b)
