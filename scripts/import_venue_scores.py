#!/usr/bin/env python3
# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
import_venue_scores.py — take Foursquare's 0–10 place ratings from a collected file.

The project's own token gets no `rating` on any free call, so CI cannot fetch them.
A private page collects them through the Swarm connector and saves
foursquare-ratings.json: {"at": ms, "ratings": {venue_id: rating, 0 = none}}.

This merges that file into venue_scores.json beside checkins.csv, {venue_id: [rating, day]}
with day = days since 1970 of the answer. A partial file is fine: a place it does not
mention keeps its old rating, a place that answered 0 loses it.

Places that were asked and have no rating are kept too, in venue_scores_none.json beside
it, {venue_id: day}: the next queue leaves them out instead of asking again, and the day
says which ones are worth another look later.

Usage:
    python scripts/import_venue_scores.py --file foursquare-ratings.json --out $DATA/venue_scores.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

_ID = re.compile(r"[0-9a-f]{24}")


def merge(old: dict[str, list], got: dict) -> dict[str, list]:
    """`old` with the answers of the collected file `got` on top; an older file never
    overwrites a newer answer."""
    day = int(got["at"]) // 86_400_000
    out = dict(old)
    for vid, rating in got["ratings"].items():
        if not _ID.fullmatch(vid) or isinstance(rating, bool) or not isinstance(rating, (int, float)) or not 0 <= rating <= 10:
            raise ValueError(f"not a rating: {vid!r}: {rating!r}")
        if vid in out and out[vid][1] > day:
            continue
        if rating:
            out[vid] = [round(float(rating), 1), day]
        else:
            out.pop(vid, None)
    return out


def merge_none(none: dict[str, int], scores: dict[str, list], got: dict) -> dict[str, int]:
    """The places asked without finding a rating, with the day of the last answer."""
    day = int(got["at"]) // 86_400_000
    out = {v: d for v, d in none.items() if v not in scores}
    for vid, rating in got["ratings"].items():
        if not rating and vid not in scores:
            out[vid] = max(day, out.get(vid, 0))
    return out


def _write(path: Path, data: dict) -> None:
    body = ",\n".join(f"{json.dumps(k)}:{json.dumps(data[k], separators=(',', ':'))}" for k in sorted(data))
    path.write_text("{\n" + body + "\n}\n", encoding="utf-8", newline="\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--file", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    old = json.loads(a.out.read_text(encoding="utf-8")) if a.out.exists() else {}
    got = json.loads(a.file.read_text(encoding="utf-8"))
    new = merge(old, got)
    _write(a.out, new)
    none_path = a.out.with_name("venue_scores_none.json")
    none = merge_none(json.loads(none_path.read_text(encoding="utf-8")) if none_path.exists() else {}, new, got)
    _write(none_path, none)
    print(f"{len(new)} rated places ({len(new.keys() - old.keys())} new, {len(old.keys() - new.keys())} gone), {len(none)} asked without one")


if __name__ == "__main__":
    main()
