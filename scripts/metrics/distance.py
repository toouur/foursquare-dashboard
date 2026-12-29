"""Which check-ins the kilometres are counted between (total, per year, per trip).

Every check-in stays on every page; only the distance skips three kinds of points:
  * `accidental` — config/accidental_checkins.json: checked in by mistake, you were not there;
  * `no_point`   — a whole country or region with nothing around it in time, so its
                   point is still the middle of the area (transform.place_area_points);
  * impossible jumps — a sea, a lake or a mis-pinned venue far away between two
                   check-ins close to each other: there and back faster than JUMP_KMH within JUMP_HOURS,
                   or one way faster than any plane (LEG_KMH)."""
from __future__ import annotations

from transform import _haversine

JUMP_KM = 20.0      # both legs longer than this,
DETOUR_KM = 25.0    # together this much longer than going straight,
JUMP_KMH = 250.0    # faster than this,
JUMP_HOURS = 3.0    # there and back within this (a real flight and return takes longer)
LEG_KMH = 1200.0    # one leg alone at this speed: no plane does it door to door


def _point(r: dict) -> tuple[int, float, float] | None:
    try:
        t, la, lo = int(r.get("date") or 0), float(r["lat"]), float(r["lng"])
    except (KeyError, TypeError, ValueError):
        return None
    return None if la == 0.0 and lo == 0.0 else (t, la, lo)


def km_rows(rows: list[dict]) -> list[dict]:
    """The rows distance is measured between, in time order."""
    pts = sorted(((p, r) for r in rows if not r.get("accidental") and not r.get("no_point")
                  and (p := _point(r))), key=lambda x: x[0][0])
    out: list[tuple[tuple[int, float, float], dict]] = []
    for i, (p, r) in enumerate(pts):
        if out and i + 1 < len(pts):
            a, b = out[-1][0], pts[i + 1][0]
            d1, d2 = _haversine(a[1], a[2], p[1], p[2]), _haversine(p[1], p[2], b[1], b[2])
            if d1 > JUMP_KM and d2 > JUMP_KM:
                hours = max((b[0] - a[0]) / 3600, 0.05)
                leg = max(d1 / max((p[0] - a[0]) / 3600, 0.05), d2 / max((b[0] - p[0]) / 3600, 0.05))
                straight = _haversine(a[1], a[2], b[1], b[2])
                # A place on the way, logged in one minute with the next one, is no
                # jump: for a single fast leg the neighbours must be close together.
                if (d1 + d2 - straight > DETOUR_KM
                        and (leg > LEG_KMH and straight * 4 < d1 + d2
                             or hours < JUMP_HOURS and (d1 + d2) / hours > JUMP_KMH)):
                    continue
        out.append((p, r))
    return [r for _, r in out]
