# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""Resolve a rebase conflict between the daily recheck and a newer data commit.

recheck-enrich.yml edits checkins.csv / photos.json / checkin_likes.json /
venue_closed.json a few minutes after it checked the data repo out. The hourly
update job writes the very same files, so when it pushes in between (a new
check-in, a new photo) the recheck's `git pull --rebase` collides: the hourly
rows are appended right next to the recent rows the recheck just edited, and
photos.json is a single line, so git cannot merge them by lines.

Unlike the archive snapshot, the recheck is a small edit on top of the base it
checked out, so the conflict is resolved as a three-way merge by key:

  checkins.csv  the other side's rows (it may hold new check-ins); a field the
                recheck changed from the base takes the recheck's value, every
                other field keeps the other side's. Rows only the recheck has
                are added. Duplicate check-in ids are matched by occurrence.
  *.json        (photos, likes, closed venues) — the same by top-level key: a
                key the recheck added, changed or removed relative to the base
                takes the recheck's version, every other key keeps the other
                side's.

Any other conflicted file is not ours to guess: exit 1 and let the caller abort.

Run inside a stopped rebase (stage 1 = base, stage 2 = upstream, stage 3 = the
recheck commit being replayed).
"""
from __future__ import annotations

import csv
import io
import json
import subprocess
import sys

CSV_FILES = {"checkins.csv"}
JSON_FILES = {"photos.json", "checkin_likes.json", "venue_closed.json"}
RESOLVABLE = CSV_FILES | JSON_FILES
_MISSING = object()


def _keyed(rows: list[dict]) -> dict[tuple[str, int], dict]:
    """checkin_id + occurrence → row (the CSV may hold a check-in twice)."""
    seen: dict[str, int] = {}
    out: dict[tuple[str, int], dict] = {}
    for r in rows:
        cid = r.get("checkin_id", "")
        n = seen.get(cid, 0)
        seen[cid] = n + 1
        out[(cid, n)] = r
    return out


def merge_checkins(base_csv: str, upstream_csv: str, ours_csv: str) -> str:
    base_csv, upstream_csv, ours_csv = (s.lstrip("﻿") for s in (base_csv, upstream_csv, ours_csv))
    up_reader = csv.DictReader(io.StringIO(upstream_csv))
    up = list(up_reader)
    fields = list(up_reader.fieldnames or [])
    base = _keyed(list(csv.DictReader(io.StringIO(base_csv))))
    ours_rows = list(csv.DictReader(io.StringIO(ours_csv)))
    ours = _keyed(ours_rows)

    merged: list[dict] = []
    for key, row in _keyed(up).items():
        mine, orig = ours.get(key), base.get(key)
        if mine is None and orig is not None and row == orig:
            continue                              # the recheck removed it, upstream left it alone
        if mine is not None and orig is not None:
            row = dict(row)
            for f in fields:
                if f in mine and mine.get(f) != orig.get(f):
                    row[f] = mine[f]              # a field the recheck changed
        merged.append(row)
    up_keys = set(_keyed(up))
    merged += [r for k, r in ours.items() if k not in up_keys and k not in base]
    merged.sort(key=lambda r: int(r.get("date") or 0))   # stable: duplicates keep order
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    w.writerows(merged)
    return out.getvalue()


def merge_json(base: dict, upstream: dict, ours: dict) -> dict:
    merged = dict(upstream)
    for k in set(base) | set(ours):
        mine, orig = ours.get(k, _MISSING), base.get(k, _MISSING)
        if mine == orig:
            continue                              # the recheck did not touch this key
        if mine is _MISSING:
            merged.pop(k, None)
        else:
            merged[k] = mine
    return merged


def dump_json(name: str, data: dict) -> str:
    """Write each file the way its own writer does, so the next diff stays small."""
    if name == "photos.json":
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if not data:
        return "{}\n"
    body = ",\n".join(f"{json.dumps(k)}:{json.dumps(data[k], ensure_ascii=False, separators=(',', ':'))}"
                      for k in sorted(data))
    return "{\n" + body + "\n}\n"


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], check=check, capture_output=True,
                          text=True, encoding="utf-8")


def _stage(n: int, f: str) -> str:
    res = _git("show", f":{n}:{f}", check=False)
    return res.stdout if res.returncode == 0 else ""


def main() -> int:
    conflicted = [f for f in _git("diff", "--name-only", "--diff-filter=U").stdout.split() if f]
    other = sorted(set(conflicted) - RESOLVABLE)
    if other:
        print(f"cannot resolve: {', '.join(other)}")
        return 1
    for f in conflicted:
        base, upstream, ours = _stage(1, f), _stage(2, f), _stage(3, f)
        if f in CSV_FILES:
            merged = merge_checkins(base, upstream, ours)
        else:
            try:
                parsed = [json.loads(s) if s.strip() else {} for s in (base, upstream, ours)]
            except ValueError:
                print(f"cannot resolve: {f} is not valid JSON on one side")
                return 1
            if not all(isinstance(p, dict) for p in parsed):
                print(f"cannot resolve: {f} is not a JSON object on one side")
                return 1
            merged = dump_json(f, merge_json(*parsed))
        with open(f, "w", encoding="utf-8", newline="") as fh:
            fh.write(merged)
        _git("add", f)
        print(f"resolved {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
