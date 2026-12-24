# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""Resolve a rebase conflict on the route-geometry cache between two data commits.

warm-routes.yml spends up to ~1.5 h between checking the data repo out and
pushing its warmed routes_cache.json (the geo-context step alone may take 50
minutes). update-dashboard and recheck-enrich warm the same cache and push in
between, and routes_cache.json is a single line, so git cannot merge the two by
lines: `git pull --rebase` stops with a conflict and the run fails
(2026-11-28, 2026-12-08).

The cache only maps a segment key to its geometry ({"p": polyline5, "km": …}
or {"x": 1} for no route), so the conflict is a three-way merge by key, the
same rule resolve_recheck_rebase.merge_json uses: a key this run added, changed
or removed relative to the base takes this run's version, every other key keeps
the other side's. Nothing either side fetched is lost.

Any other conflicted file is not ours to guess: exit 1 and let the caller abort.

Run inside a stopped rebase (stage 1 = base, stage 2 = upstream, stage 3 = the
commit being replayed).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from resolve_recheck_rebase import _git, _stage, merge_json  # noqa: E402

RESOLVABLE = {"routes_cache.json"}


def dump_routes(data: dict) -> str:
    """The way route_paths.RouteCache.save writes it: one line, compact."""
    return json.dumps(data, separators=(",", ":"))


def main() -> int:
    conflicted = [f for f in _git("diff", "--name-only", "--diff-filter=U").stdout.split() if f]
    other = sorted(set(conflicted) - RESOLVABLE)
    if other or not conflicted:
        print(f"cannot resolve: {', '.join(other) or 'no conflicted file'}")
        return 1
    for f in conflicted:
        try:
            parsed = [json.loads(s) if s.strip() else {} for s in (_stage(1, f), _stage(2, f), _stage(3, f))]
        except ValueError:
            print(f"cannot resolve: {f} is not valid JSON on one side")
            return 1
        if not all(isinstance(p, dict) for p in parsed):
            print(f"cannot resolve: {f} is not a JSON object on one side")
            return 1
        with open(f, "w", encoding="utf-8", newline="") as fh:
            fh.write(dump_routes(merge_json(*parsed)))
        _git("add", f)
        print(f"resolved {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
