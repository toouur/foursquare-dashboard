#!/usr/bin/env python3
# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
fetch_venue_scores.py — Foursquare's own 0–10 rating of the places you checked in at.

`/v2/venues/{id}` is a paid call, but two free ones carry the same number inside
their venue object:

  1. `/v2/lists/{id}`: 200 places a call. Your lists, likes and saved places go
     first, once every LISTS_EVERY days.
  2. `/v2/checkins/{id}`: one place a call, through your latest check-in there.
     Never asked places first, the most visited of them ahead; after that the ones
     whose answer is older than RECHECK_DAYS.

A run stops at --max-calls, or when the hourly limit is nearly used up (KEEP_FREE
calls are left for the hourly update), and the next one goes on from there.

Output: venue_scores.json beside checkins.csv, {venue_id: [rating, votes, day]}.
rating 0 = Foursquare has none (most places); day = days since 1970 of the answer;
"_lists" = day of the last pass over the lists.

Usage:
    python scripts/fetch_venue_scores.py --token "$FOURSQUARE_TOKEN" --csv $DATA/checkins.csv \
        --lists $DATA/lists.json --out $DATA/venue_scores.json [--max-calls 400]
Prints CHANGED=true|false and LEFT=<places never asked> for the workflow.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from collections import Counter
from pathlib import Path

import requests

log = logging.getLogger("venue_scores")
BASE = "https://api.foursquare.com/v2"
API_V = "20250101"
SLEEP = 0.25
PAGE = 200
KEEP_FREE = 80
LISTS_EVERY = 30
RECHECK_DAYS = 180
MAX_ERRORS = 5          # in a row: the API is down, not one odd place


class Stop(Exception):
    """No more calls this run (limit, budget, refused)."""


class Api:
    def __init__(self, token: str, max_calls: int, getter=None, sleep: float = SLEEP):
        self.token, self.left, self.sleep = token, max_calls, sleep
        self.get = getter or requests.get
        self.calls = self.errors = 0

    def __call__(self, path: str, **params) -> dict | None:
        """The `response` object; None = this one thing has no answer (deleted, denied)."""
        if self.left <= 0:
            raise Stop("call budget used")
        self.left -= 1
        self.calls += 1
        try:
            r = self.get(f"{BASE}/{path}", params={"oauth_token": self.token, "v": API_V, **params}, timeout=30)
        except requests.RequestException as exc:
            return self._error(str(exc).replace(self.token, "***"))
        if self.calls == 1:
            log.info("hourly limit: %s, remaining %s", r.headers.get("X-RateLimit-Limit"),
                     r.headers.get("X-RateLimit-Remaining"))
        if r.status_code in (401, 402, 429):
            raise Stop(f"HTTP {r.status_code} on {path.split('/')[0]}")
        remaining = r.headers.get("X-RateLimit-Remaining") or ""
        if remaining.isdigit() and int(remaining) < KEEP_FREE:
            self.left = 0
        if self.sleep:
            time.sleep(self.sleep)
        if r.status_code in (400, 403, 404):
            self.errors = 0
            return None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or not isinstance(body.get("response"), dict):
            return self._error(f"HTTP {r.status_code}")
        self.errors = 0
        return body["response"]

    def _error(self, what: str):
        self.errors += 1
        log.warning("%s", what)
        if self.errors >= MAX_ERRORS:
            raise Stop(f"{MAX_ERRORS} errors in a row")
        raise LookupError(what)          # not an answer: ask again next time


def entry(venue: dict, day: int) -> list:
    rating = venue.get("rating")
    return [round(float(rating), 1), int(venue.get("ratingSignals") or 0), day] if rating else [0, 0, day]


def read_lists(api: Api, list_ids: list[str], scores: dict, day: int) -> bool:
    """Every place of these lists, visited or only saved. → every list was read to its end?"""
    whole = True
    for lid in list_ids:
        offset = 0
        while True:
            try:
                resp = api(f"lists/{lid}", limit=PAGE, offset=offset)
            except LookupError:
                whole = False
                break
            block = ((resp or {}).get("list") or {}).get("listItems") or {}
            items = block.get("items") or []
            for it in items:
                v = it.get("venue") or {}
                if v.get("id"):
                    scores[v["id"]] = entry(v, day)
            offset += len(items)
            if not items or offset >= int(block.get("count") or 0):
                break
    return whole


def queue(rows: list[dict], scores: dict, day: int) -> list[tuple[str, str]]:
    """[(venue_id, latest check-in id)] still to ask, in order."""
    visits: Counter[str] = Counter()
    latest: dict[str, tuple[int, str]] = {}
    for r in rows:
        vid, cid = (r.get("venue_id") or "").strip(), (r.get("checkin_id") or "").strip()
        if not vid or not cid or cid.startswith("rf"):
            continue
        visits[vid] += 1
        ts = int(r.get("date") or 0)
        if ts >= latest.get(vid, (-1, ""))[0]:
            latest[vid] = (ts, cid)
    new = sorted((v for v in latest if v not in scores), key=lambda v: (-visits[v], -latest[v][0]))
    old = sorted((v for v in latest if v in scores and day - scores[v][2] > RECHECK_DAYS),
                 key=lambda v: (not scores[v][0], scores[v][2]))      # rated ones change, ask them first
    return [(v, latest[v][1]) for v in new + old]


def update(rows: list[dict], list_ids: list[str], scores: dict, api: Api, day: int) -> str:
    """Fill `scores` in place until the run has to stop. → why it stopped."""
    try:
        if day - scores.get("_lists", -LISTS_EVERY - 1) > LISTS_EVERY:
            if read_lists(api, list_ids, scores, day):
                scores["_lists"] = day
        for vid, cid in queue(rows, scores, day):
            try:
                resp = api(f"checkins/{cid}")
            except LookupError:
                continue
            venue = ((resp or {}).get("checkin") or {}).get("venue") or {}
            if venue.get("id") and venue["id"] != vid:
                scores[venue["id"]] = entry(venue, day)      # merged since: the answer is for the new id
                venue = {}
            scores[vid] = entry(venue, day)
    except Stop as why:
        return str(why)
    return "all places asked"


def probe(token: str, cid: str, getter=None) -> int:
    """Which call and parameters return a rating? `cid`: a check-in at a place known to have one."""
    get = getter or requests.get
    found = 0
    for path in (f"checkins/{cid}", "lists/self/venuelikes", "users/self/venuelikes", "users/self/checkins",
                 "users/self/venuehistory"):
        for extra in ({}, {"m": "foursquare"}, {"m": "swarm"}, {"v": "20180323"}, {"v": "20231010", "m": "foursquare"},
                      {"v": "20260601", "m": "swarm"}):
            r = get(f"{BASE}/{path}", params={"oauth_token": token, "v": API_V, "limit": 100, **extra}, timeout=30)
            n = r.text.count('"rating":')
            found += n
            log.info("%-26s %-40s HTTP %s, %d ratings, %d signals", path.split("/" + cid)[0], extra, r.status_code, n,
                     r.text.count('"ratingSignals":'))
            time.sleep(SLEEP)
    return found


def dump(scores: dict) -> str:
    return "{\n" + ",\n".join(f"{json.dumps(k)}:{json.dumps(scores[k], separators=(',', ':'))}"
                              for k in sorted(scores)) + "\n}\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Foursquare ratings of visited places, through free calls.")
    ap.add_argument("--token", required=True)
    ap.add_argument("--csv", required=True, type=Path)
    ap.add_argument("--lists", type=Path, help="lists.json, for the ids of your lists")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--max-calls", type=int, default=400)
    ap.add_argument("--probe", metavar="CHECKIN_ID", help="only report which calls return a rating")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)

    if a.probe:
        probe(a.token, a.probe)
        print("CHANGED=false")
        return 0

    with open(a.csv, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    # An unreadable file must stop the run: carrying on would start from nothing.
    before = a.out.read_text(encoding="utf-8") if a.out.exists() else ""
    scores = json.loads(before) if before else {}
    list_ids = ["self/venuelikes", "self/todos"]
    if a.lists and a.lists.exists():
        raw = json.loads(a.lists.read_text(encoding="utf-8"))
        list_ids += [str(x["id"]) for x in (raw if isinstance(raw, list) else raw.get("items", [])) if x.get("id")]

    day = int(time.time() // 86400)
    api = Api(a.token, a.max_calls)
    why = update(rows, list_ids, scores, api, day)
    body = dump(scores)
    if body != before:
        a.out.write_text(body, encoding="utf-8", newline="\n")
    left = sum(1 for v, _ in queue(rows, scores, day) if v not in scores)
    known = [v for k, v in scores.items() if k != "_lists"]
    log.info("%d calls, stopped: %s. %d places asked so far, %d with a rating, %d never asked",
             api.calls, why, len(known), sum(1 for v in known if v[0]), left)
    print(f"CHANGED={'true' if body != before else 'false'}\nLEFT={left}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
