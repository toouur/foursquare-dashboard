# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The reference city shown, in its own colour, beside a place that has no city of its own.

A whole country, a road, a train, a lake used from several towns is `transform.cityless`:
lists of places name no city for it and no counter of cities changes. So that the row is
not blank the pages show where to look for it: the capital of a country, for the rest the
big city nearby from config/near_city.json, else the city of its check-ins you know best.
It is a label only: `placeCity(venueId, city)` (closed_marks.py) draws it, nothing counts it.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from transform import PIN_CATEGORIES, cityless


def _load(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


def near_cities(rows: list[dict], config_dir: str | Path) -> dict[str, str]:
    """{venue_id: reference city} of every checked-in place without a city of its own."""
    capitals, chosen = _load(Path(config_dir) / "capitals.json"), _load(Path(config_dir) / "near_city.json")
    known = Counter(r.get("city") or "" for r in rows)
    own: dict[str, set[str]] = defaultdict(set)
    out: dict[str, str] = {}
    for r in rows:
        vid = (r.get("venue_id") or "").strip()
        if not vid or not cityless(r):
            continue
        if (r.get("category") or "").strip() in PIN_CATEGORIES:
            out[vid] = capitals.get((r.get("country") or "").strip(), "")
        elif r.get("city"):
            own[vid].add(r["city"])
    for vid, cities in own.items():
        out[vid] = chosen.get(vid) or max(sorted(cities), key=lambda c: known[c])
    return {v: c for v, c in sorted(out.items()) if c}
