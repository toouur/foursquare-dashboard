# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""One answer to "what day / month / year was this check-in" for every page.

The date is the one on the wall where the check-in happened. Pages that took it
from the UTC timestamp instead put New Year's Eve check-ins in another year than
the pages that did not: 2026 had 8,528 check-ins in one place and 8,519 in
another (2026-12-24).
"""
from __future__ import annotations

from datetime import datetime, timezone

from .milestones import _f, _Localiser

_LOCAL = _Localiser()


def local_dt(ts: int, lat: object, lng: object, country: str | None) -> datetime:
    """Local datetime of a moment at a place (UTC when the place has no zone)."""
    return _LOCAL(datetime.fromtimestamp(ts, tz=timezone.utc), _f(lat), _f(lng), (country or "").strip())


def row_local(r: dict) -> datetime:
    """Local datetime of a check-in row; raises ValueError on a missing or bad date."""
    return local_dt(int(r.get("date") or ""), r.get("lat"), r.get("lng"), r.get("country"))


def wall_ts(r: dict) -> int:
    """The local wall-clock time written as if it were UTC, for pages that format a
    timestamp in the browser with getUTC*()."""
    return int(row_local(r).replace(tzinfo=timezone.utc).timestamp())
