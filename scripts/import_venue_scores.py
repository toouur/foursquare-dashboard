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


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--file", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    old = json.loads(a.out.read_text(encoding="utf-8")) if a.out.exists() else {}
    new = merge(old, json.loads(a.file.read_text(encoding="utf-8")))
    body = ",\n".join(f"{json.dumps(k)}:{json.dumps(new[k], separators=(',', ':'))}" for k in sorted(new))
    a.out.write_text("{\n" + body + "\n}\n", encoding="utf-8", newline="\n")
    print(f"{len(new)} rated places ({len(new.keys() - old.keys())} new, {len(old.keys() - new.keys())} gone)")


if __name__ == "__main__":
    main()
