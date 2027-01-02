# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
fetch_checkins.py  –  Fetch check-ins from Foursquare/Swarm API and merge into
checkins.csv. Designed for GitHub Actions and local manual runs.

Usage examples:
    python scripts/fetch_checkins.py --token "$FOURSQUARE_TOKEN" --csv data/checkins.csv
    python scripts/fetch_checkins.py --full

Token resolution order:
    1) --token
    2) FOURSQUARE_TOKEN environment variable

Modes:
  - Incremental (default when CSV exists): fetch check-ins newer than latest CSV row.
  - Full (when --full is passed, or CSV does not exist): fetch complete history.

Outputs:
  - Always exits 0 for expected no-change situations.
  - Prints CHANGED=true/false to stdout for workflow conditions.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")

API_BASE = "https://api.foursquare.com/v2/users/self/checkins"
API_V = "20231201"
LIMIT = 250
SLEEP = 0.35
IS_CI = bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))

# ── CSV schema (must match existing checkins.csv) ──────────────────────────────
FIELDS = [
    "date", "venue", "venue_id", "venue_url", "city", "state", "country",
    "neighborhood", "lat", "lng", "address", "category", "shout",
    "source_app", "source_url", "with_name", "with_id",
    "created_by_name", "created_by_id",
    "overlaps_name", "overlaps_id",
    "city_inferred",
    "checkin_id",
]


def resolve_token(cli_token: str | None) -> str:
    cli = (cli_token or "").strip()
    if cli:
        return cli
    env_fsq = os.environ.get("FOURSQUARE_TOKEN", "").strip()
    if env_fsq:
        return env_fsq
    return ""


def load_existing(csv_path: Path) -> list[dict]:
    if not csv_path.exists():
        return []
    with open(csv_path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def row_key(row: dict) -> tuple[str, str]:
    """Stable dedupe key: the check-in id, or (venue_id, date) for a row without one.

    Keyed by id because two genuine check-ins can share venue AND second (a double
    tap in the app — twelve such pairs 2013-2022): a (venue_id, date) key folded
    each pair into one fetched row, so the CSV held the first id twice and the
    second check-in's id, likes and companions were lost.
    """
    cid = str(row.get("checkin_id", "")).strip()
    if cid:
        return ("id", cid)
    return (row.get("venue_id", "").strip(), str(row.get("date", "")).strip())


def request_checkins(token: str, params: dict, retries: int = 120) -> dict:
    """Fetch checkins with resilience for 500s during timestamp pagination."""
    for attempt in range(retries):
        try:
            resp = requests.get(
                API_BASE,
                params={"oauth_token": token, "v": API_V, **params},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Network error contacting Foursquare API: {exc}") from exc

        if resp.status_code == 500 and "beforeTimestamp" in params:
            params["beforeTimestamp"] = int(params["beforeTimestamp"]) - 1
            if attempt % 10 == 0:
                log.warning(
                    "500 near beforeTimestamp=%s; nudging 1s back (attempt %d/%d)",
                    params["beforeTimestamp"],
                    attempt + 1,
                    retries,
                )
            time.sleep(1)
            continue

        try:
            resp.raise_for_status()
        except requests.HTTPError as exc:
            detail = ""
            try:
                payload = resp.json()
                detail = f" | meta={payload.get('meta')}"
            except ValueError:
                detail = f" | body={resp.text[:300]}"
            raise RuntimeError(f"HTTP error from Foursquare API: {exc}{detail}") from exc

        data = resp.json()
        code = data.get("meta", {}).get("code")
        if code != 200:
            raise RuntimeError(f"API error: {data.get('meta')}")
        return data.get("response", {}).get("checkins", {})

    raise RuntimeError("Too many API retries while fetching check-ins")


# Likes seen on the check-ins this run touched: checkin_id → {"n": count, "by": [[id, name], …]}.
# Kept OUT of checkins.csv (the monthly --full re-fetch rewrites that file and D1 copies it
# column for column): save_likes() merges it into checkin_likes.json next to the CSV.
LIKES_SEEN: dict[str, dict] = {}


def note_likes(ci: dict) -> None:
    cid = str(ci.get("id", "") or "")
    lk = ci.get("likes")
    if not cid or not isinstance(lk, dict) or "count" not in lk:
        return
    # Only friends come back by name. Your own like has no group at all (summary
    # "You"), and people outside your friends are an "others" group with a count
    # but no items — the page shows them as "you" and "+N others".
    by = []
    for g in lk.get("groups") or []:
        for u in g.get("items") or []:
            name = (u.get("firstName", "") + " " + u.get("lastName", "")).strip()
            by.append([str(u.get("id", "")), name])
    v: dict = {"n": int(lk.get("count") or 0), "by": by}
    if str(lk.get("summary") or "").startswith("You"):
        v["me"] = 1
    LIKES_SEEN[cid] = v


# Venues seen this run → closed? Merged into venue_closed.json next to the CSV (the
# stats "Gone" card); kept out of checkins.csv for the same reason as the likes.
CLOSED_SEEN: dict[str, bool] = {}
# Venues Foursquare answers "deleted": true for (probe_venue_deleted). Stored in the same
# file with the value "deleted": the pages mark them, and their check-ins never leave the CSV.
DELETED_SEEN: set[str] = set()
# Venues that came back with a category: most deleted ones lose theirs, some keep it.
CATEGORY_SEEN: set[str] = set()


def save_closed(path: Path) -> bool:
    """Merge CLOSED_SEEN into `path` ({venue_id: true}, closed ones only). → changed?
    "manual" instead of true = closed by the owner's word: Foursquare still calling the
    place open does not remove it. "deleted" = the venue itself was deleted on Foursquare:
    it stays so until the venue comes back with a category."""
    old: dict = {}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
    new = dict(old)
    for vid, closed in CLOSED_SEEN.items():
        if new.get(vid) == "deleted" and vid not in CATEGORY_SEEN:
            continue
        if closed:
            new[vid] = True
        elif new.get(vid) != "manual":
            new.pop(vid, None)
    new.update(dict.fromkeys(DELETED_SEEN, "deleted"))
    if new == old:
        return False
    body = ",\n".join(f"{json.dumps(k)}:{json.dumps(new[k])}" for k in sorted(new))
    path.write_text("{\n" + body + "\n}\n" if new else "{}\n", encoding="utf-8", newline="\n")
    return True


def save_likes(path: Path) -> bool:
    """Merge LIKES_SEEN into `path` (only check-ins with likes are stored). → changed?
    Also writes venue_closed.json beside it (save_closed)."""
    save_closed(path.parent / "venue_closed.json")
    old: dict = {}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
    new = dict(old)
    for cid, v in LIKES_SEEN.items():
        if v["n"]:
            new[cid] = v
        else:
            new.pop(cid, None)
    if new == old:
        return False
    body = ",\n".join(f"{json.dumps(k)}:{json.dumps(new[k], ensure_ascii=False, separators=(',', ':'))}"
                      for k in sorted(new))
    path.write_text("{\n" + body + "\n}\n", encoding="utf-8", newline="\n")
    return True


def api_to_row(ci: dict) -> dict:
    note_likes(ci)
    venue = ci.get("venue", {})
    loc = venue.get("location", {})
    cats = venue.get("categories", [])
    primary = next((c for c in cats if c.get("primary")), cats[0] if cats else {})

    with_items = ci.get("with", [])
    with_names = ", ".join(
        (w.get("firstName", "") + " " + w.get("lastName", "")).strip()
        for w in with_items
    ).strip()
    with_ids = ", ".join(str(w.get("id", "")) for w in with_items)

    overlap_items = ci.get("overlaps", {}).get("items", [])
    overlap_users = [item.get("user", {}) for item in overlap_items if item.get("user")]
    overlaps_names = ", ".join(
        (u.get("firstName", "") + " " + u.get("lastName", "")).strip()
        for u in overlap_users
    ).strip()
    overlaps_ids = ", ".join(str(u.get("id", "")) for u in overlap_users)

    source = ci.get("source", {})
    vid = str(venue.get("id", "") or "")
    if vid:
        CLOSED_SEEN[vid] = bool(venue.get("closed"))
        if primary.get("name"):
            CATEGORY_SEEN.add(vid)

    # created_by: populated only when a friend checked you in on your behalf
    created_by = ci.get("createdBy", {})
    owner_id = str(ci.get("user", {}).get("id", "") or "")
    creator_id = str(created_by.get("id", "") or "")
    if creator_id and creator_id != owner_id:
        created_by_name = (created_by.get("firstName", "") + " " + created_by.get("lastName", "")).strip()
        created_by_id = creator_id
    else:
        created_by_name = ""
        created_by_id = ""

    return {
        "date": str(ci.get("createdAt", "")),
        "venue": venue.get("name", ""),
        "venue_id": vid,
        "venue_url": f"https://foursquare.com/v/{vid}" if vid else "",
        "city": loc.get("city", ""),
        "state": loc.get("state", ""),
        "country": loc.get("country", ""),
        "neighborhood": loc.get("neighborhood", ""),
        "lat": str(loc.get("lat", "")),
        "lng": str(loc.get("lng", "")),
        "address": loc.get("address", ""),
        "category": primary.get("name", ""),
        "shout": ci.get("shout", ""),
        "source_app": source.get("name", ""),
        "source_url": source.get("url", ""),
        "with_name": with_names,
        "with_id": with_ids,
        "created_by_name": created_by_name,
        "created_by_id": created_by_id,
        "overlaps_name": overlaps_names,
        "overlaps_id": overlaps_ids,
        "city_inferred": "0",
        "checkin_id": str(ci.get("id", "") or ""),
    }


def fetch_incremental(token: str, after_ts: int) -> list[dict]:
    rows: list[dict] = []
    before_ts: int | None = None

    while True:
        params: dict[str, int] = {"limit": LIMIT, "afterTimestamp": after_ts}
        if before_ts:
            params["beforeTimestamp"] = before_ts

        data = request_checkins(token, params)
        items = data.get("items", [])
        total = data.get("count", 0)

        if not items:
            break

        rows.extend(api_to_row(ci) for ci in items)
        log.info("Incremental fetched: %d / %d", len(rows), total)

        if len(rows) >= total:
            break

        before_ts = int(items[-1]["createdAt"]) - 1
        time.sleep(SLEEP)

    return rows


def fetch_full_offset(token: str) -> list[dict]:
    rows: list[dict] = []
    offset = 0

    first = request_checkins(token, {"limit": 1})
    total = first.get("count", 0)
    log.info("Full fetch strategy: offset | server total=%s", total)

    while True:
        data = request_checkins(token, {"limit": LIMIT, "offset": offset})
        items = data.get("items", [])
        if not items:
            break

        rows.extend(api_to_row(ci) for ci in items)
        log.info("Full fetched: %d / %d", len(rows), total)

        if len(rows) >= total:
            break

        offset += LIMIT
        time.sleep(SLEEP)

    return rows


def fetch_full_timestamp(token: str) -> tuple[list[dict], bool]:
    """
    Fetch all check-ins walking backwards via beforeTimestamp.
    Returns (rows, completed).  completed=False when a quota/rate-limit error
    interrupts the fetch — partial rows are still returned so callers can
    merge them with the existing CSV rather than discarding the work done.
    """
    rows: list[dict] = []
    before_ts: int | None = None

    first = request_checkins(token, {"limit": 1})
    total = first.get("count", 0)
    log.info("Full fetch strategy: beforeTimestamp | server total=%s", total)

    while True:
        params: dict[str, int] = {"limit": LIMIT}
        if before_ts:
            params["beforeTimestamp"] = before_ts

        try:
            data = request_checkins(token, params)
        except RuntimeError as exc:
            msg = str(exc).lower()
            if "rate_limit" in msg or "quota" in msg or "403" in msg:
                log.warning(
                    "Quota/rate-limit hit after %d rows — saving partial results.", len(rows)
                )
                return rows, False
            raise

        items = data.get("items", [])
        if not items:
            break

        rows.extend(api_to_row(ci) for ci in items)
        log.info("Full fetched: %d / %d", len(rows), total)

        if len(rows) >= total:
            break

        before_ts = int(items[-1]["createdAt"]) - 1
        time.sleep(SLEEP)

    # Complete only when the walk actually reached the server's own count: an
    # empty page before that (a 500 nudged past a check-in, a page boundary
    # splitting one second) means rows are missing, and missing must never be
    # read as "deleted in Swarm".
    got = len({r["checkin_id"] for r in rows if r.get("checkin_id")})
    if total and got < total:
        log.warning("Full fetch ended at %d of %d check-ins — treated as incomplete.", got, total)
        return rows, False
    return rows, True


def enrich_overlaps(token: str, rows: list[dict], max_calls: int = 0,
                    csv_path: Path | None = None, save_every: int = 200) -> int:
    """Fetch individual check-in details to populate overlaps_name/overlaps_id.

    Only processes rows that have a checkin_id and empty overlaps_name.
    Rows are processed newest-first so recent check-ins are filled first.
    Progress is saved to csv_path every save_every calls so the job is
    resumable across runs if interrupted (already-enriched rows are skipped).
    max_calls=0 means unlimited.
    Returns number of rows where overlaps were found.
    """
    # Skip rows already checked: overlaps_id="-" means checked but no overlaps / access denied
    # Deduplicate by checkin_id — duplicate CSV rows share the same check-in, fetch it once
    seen_cids: set[str] = set()
    cid_to_rows: dict[str, list[dict]] = {}
    for r in rows:
        cid = r.get("checkin_id", "")
        if cid and r.get("overlaps_id", "") == "":
            cid_to_rows.setdefault(cid, []).append(r)
            seen_cids.add(cid)

    to_enrich_cids = sorted(seen_cids,
                            key=lambda c: int(cid_to_rows[c][0].get("date", 0) or 0),
                            reverse=True)
    if max_calls:
        to_enrich_cids = to_enrich_cids[:max_calls]

    if not to_enrich_cids:
        return 0

    log.info("Enriching overlaps for %d check-in(s) via individual API calls …", len(to_enrich_cids))
    found = 0
    for i, cid in enumerate(to_enrich_cids, 1):
        row_group = cid_to_rows[cid]
        try:
            resp = requests.get(
                f"https://api.foursquare.com/v2/checkins/{cid}",
                params={"oauth_token": token, "v": API_V},
                timeout=30,
            )
            resp.raise_for_status()
            ci = resp.json().get("response", {}).get("checkin", {})
            note_likes(ci)
            overlap_items = ci.get("overlaps", {}).get("items", [])
            overlap_users = [item.get("user", {}) for item in overlap_items if item.get("user")]
            overlaps_name = ", ".join(
                (u.get("firstName", "") + " " + u.get("lastName", "")).strip()
                for u in overlap_users
            ).strip()
            overlaps_id = ", ".join(str(u.get("id", "")) for u in overlap_users) or "-"
            for r in row_group:
                r["overlaps_name"] = overlaps_name
                r["overlaps_id"] = overlaps_id
            if overlaps_name:
                found += 1
                log.info("  overlaps found: %s @ %s — %s", overlaps_name, row_group[0].get("venue", ""), cid)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 403:
                for r in row_group:
                    r["overlaps_id"] = "-"  # access denied — don't retry
            log.warning("Failed to enrich overlaps for checkin %s: %s", cid, exc)
        except Exception as exc:
            log.warning("Failed to enrich overlaps for checkin %s: %s", cid, exc)
            # Don't mark as checked — transient errors should be retried
        time.sleep(SLEEP)

        # Save periodically so progress survives interruptions
        if csv_path and i % save_every == 0:
            save_rows(csv_path, rows)
            log.info("  checkpoint: saved after %d/%d enrichment calls.", i, len(to_enrich_cids))

    log.info("Overlaps enrichment done: %d/%d had overlapping friends.", found, len(to_enrich_cids))
    return found


def save_rows(csv_path: Path, rows: list[dict]) -> None:
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


# A real month deletes a handful of check-ins (a duplicate posted twice, one a
# friend created for you). More than this at once is not housekeeping — it is
# an API/pagination fault, and nothing is deleted until a human looks.
MAX_AUTO_DELETE = 50


def swarm_deletion_candidates(
    existing_rows: list[dict], fetched_rows: list[dict], complete: bool,
) -> tuple[list[dict], str]:
    """Check-ins the CSV holds but a full fetch no longer returns.

    Matched by checkin_id, never by (venue_id, date): a venue merge or rename
    keeps the id but changes venue_id, and must update the row, not delete it.
    Returns (candidates, skip_reason) — skip_reason is non-empty when the
    candidates must NOT be acted on.
    """
    fetched_ids = {r.get("checkin_id", "") for r in fetched_rows} - {""}
    seen: set[str] = set()
    out: list[dict] = []
    for r in existing_rows:
        cid = r.get("checkin_id", "")
        if not cid or cid in fetched_ids or cid in seen:
            continue
        seen.add(cid)
        out.append(r)
    out.sort(key=lambda r: int(r.get("date") or 0))
    if not complete:
        return out, "full fetch did not reach the server total"
    if len(out) > MAX_AUTO_DELETE:
        return out, f"{len(out)} candidates > {MAX_AUTO_DELETE} — looks like an API fault"
    return out, ""


def confirm_deleted(token: str, rows: list[dict], getter=None) -> list[dict]:
    """Keep only the rows Swarm itself reports as gone.

    Each id is asked for directly: a deleted check-in answers 400 "Invalid
    checkin id" (or 404). Anything else — 200, an auth error, a timeout — keeps
    the row, so a flaky API can only ever delay a deletion, never cause one.
    """
    get = getter or requests.get
    gone: list[dict] = []
    for r in rows:
        cid = r["checkin_id"]
        try:
            resp = get(f"https://api.foursquare.com/v2/checkins/{cid}",
                       params={"oauth_token": token, "v": API_V}, timeout=30)
        except requests.RequestException as exc:
            log.warning("  keep %s — probe failed: %s", cid, exc)
            continue
        detail = ""
        try:
            detail = str(resp.json().get("meta", {}).get("errorDetail", ""))
        except ValueError:
            pass
        if resp.status_code == 404 or (
                resp.status_code == 400 and "invalid checkin id" in detail.lower()):
            log.info("  deleted in Swarm: %s  %s  %s", cid, r.get("date", ""), r.get("venue", ""))
            gone.append(r)
        else:
            log.warning("  keep %s (%s) — probe answered %s %s",
                        cid, r.get("venue", ""), resp.status_code, detail)
        time.sleep(SLEEP)
    return gone


def probe_venue_deleted(token: str, vid: str, getter=None) -> bool | None:
    """Was the VENUE deleted on Foursquare? None = no clear answer.

    A deleted venue still answers 200, with "deleted": true and mostly no categories."""
    get = getter or requests.get
    try:
        resp = get(f"https://api.foursquare.com/v2/venues/{vid}",
                   params={"oauth_token": token, "v": API_V}, timeout=30)
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("  venue %s — probe failed: %s", vid, exc)
        return None
    finally:
        time.sleep(SLEEP)
    if resp.status_code == 404:
        return True
    if resp.status_code != 200 or not body.get("response", {}).get("venue"):
        return None
    return bool(body["response"]["venue"].get("deleted"))


def venue_is_alive(token: str, row: dict, getter=None) -> bool:
    """Does Foursquare's search still show this venue at its own point?

    Search is free, unlike /v2/venues/{id} (402 for our token), and leaves deleted places
    out. Only the venue's own id counts, never a namesake. False = not proven."""
    get = getter or requests.get
    name = (row.get("venue") or "").strip()
    if not (name and row.get("lat") and row.get("lng") and row.get("venue_id")):
        return False
    bare = re.sub(r"\s*\([^()]*\)", "", name).strip()     # "Minsk (Мінск)" is two names in one
    for query in dict.fromkeys(q for q in (name, bare) if q):
        try:
            resp = get("https://api.foursquare.com/v2/venues/search",
                       params={"oauth_token": token, "v": API_V, "ll": f"{row['lat']},{row['lng']}", "query": query,
                               "intent": "browse", "radius": "1000", "limit": "50"}, timeout=30)
            found = resp.json().get("response", {}).get("venues") or []
        except (requests.RequestException, ValueError, AttributeError) as exc:
            log.warning("  search for venue %s failed: %s", row["venue_id"], exc)
            continue
        finally:
            time.sleep(SLEEP)
        if resp.status_code != 200:
            log.warning("  search for venue %s answered %s", row["venue_id"], resp.status_code)
        elif any(v.get("id") == row["venue_id"] for v in found):
            return True
    return False


def keep_deleted_venues(token: str, gone: list[dict], known: set[str], fetched_rows: list[dict],
                        getter=None) -> list[dict]:
    """Of the check-ins gone from Swarm, only those their owner surely deleted.

    RULE: when somebody deletes a VENUE on Foursquare, the visit stays in our history
    even if Swarm stops returning it. So a row leaves the CSV only on proof that the
    place did not take it along: Swarm still returns another check-in there, or search
    still shows the place. Without proof, or with the venue marked "deleted" in
    venue_closed.json, the row stays. The unproven ones are listed in
    checkins_anomalies.json and reported through consistency.json for a person to
    decide: delete_checkin.py, or the "deleted" mark on the venue."""
    still_there = {r.get("venue_id") for r in fetched_rows} - {"", None}
    out: list[dict] = []
    for r in gone:
        vid = (r.get("venue_id") or "").strip()
        what = f"{r['checkin_id']} ({r.get('venue', '')})"
        if vid in known:
            log.warning("  keep %s — its venue was deleted on Foursquare", what)
            DELETED_SEEN.add(vid)
        elif not vid or vid in still_there:
            out.append(r)
        elif venue_is_alive(token, r, getter):
            log.info("  drop %s — the place is alive, the check-in is not", what)
            out.append(r)
        else:
            log.warning("  keep %s — not proven that its venue still exists; a person decides", what)
    return out


VENUE_FIELDS = ("venue", "venue_id", "venue_url", "city", "state", "country", "neighborhood", "lat", "lng",
                "address", "category")


def restore_venue_fields(fetched_rows: list[dict], existing_rows: list[dict]) -> int:
    """A deleted venue comes back without its category (and may lose more): what the CSV
    already knows about the place is kept. → rows changed"""
    old = {r["checkin_id"]: r for r in existing_rows if r.get("checkin_id")}
    n = 0
    for row in fetched_rows:
        prev = old.get(row.get("checkin_id", ""))
        if row.get("category") or not prev or (row.get("venue_id") and row["venue_id"] != prev.get("venue_id")):
            continue
        lost = {f: prev[f] for f in VENUE_FIELDS if not row.get(f) and prev.get(f)}
        if lost:
            row.update(lost)
            n += 1
    return n


def load_deleted_venues(path: Path) -> set[str]:
    try:
        return {k for k, v in json.loads(path.read_text(encoding="utf-8")).items() if v == "deleted"}
    except (OSError, ValueError, AttributeError):
        return set()


def update_anomalies(
    csv_path: Path,
    dup_rows: list[dict],
    dup_key_count: int,
    missing_rows: list[dict],
    replace_missing: bool = False,
) -> None:
    """
    Merge duplicate and missing rows into <csv_dir>/checkins_anomalies.json.
    Duplicates (one check-in id on several rows) are replaced by this run's list;
    missing entries are merged (keyed by venue_id+date).
    replace_missing=True (a verified-complete fetch) rewrites "missing" to this
    run's list, so it states what Swarm lacks NOW instead of accumulating every
    row a truncated run once failed to see.
    """
    anomaly_path = csv_path.parent / "checkins_anomalies.json"
    existing: dict = {}
    if anomaly_path.exists():
        try:
            existing = json.loads(anomaly_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            existing = {}

    # Duplicates are recomputed from the CSV on every full fetch, so this run's
    # list replaces the old one (accumulating kept pairs that had been repaired).
    dup_index: dict[str, dict] = {}
    for r in dup_rows:
        dup_index[str(r.get("checkin_id") or f"{r.get('venue_id','')}|{r.get('date','')}")] = r

    # Merge missing: accumulate by (venue_id, date) key
    miss_index: dict[str, dict] = {} if replace_missing else {
        f"{r.get('venue_id','')}|{r.get('date','')}" : r
        for r in existing.get("missing", [])
    }
    for r in missing_rows:
        k = f"{r.get('venue_id','')}|{r.get('date','')}"
        miss_index[k] = r

    import datetime as _dt
    today = _dt.date.today().isoformat()
    out = {
        "_meta": {
            "description": "Tracked CSV anomalies: duplicate rows and check-ins missing from API responses.",
            "updated": today,
            "duplicates_count": dup_key_count,
            "missing_count": len(miss_index),
        },
        "duplicates": sorted(dup_index.values(), key=lambda r: int(r.get("date") or 0)),
        "missing":    sorted(miss_index.values(), key=lambda r: int(r.get("date") or 0)),
    }
    anomaly_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(
        "Updated %s — %d duplicate row(s), %d missing row(s)",
        anomaly_path, len(dup_index), len(miss_index),
    )


def max_timestamp(rows: list[dict]) -> int:
    valid = [int(r["date"]) for r in rows if str(r.get("date", "")).strip().isdigit()]
    return max(valid) if valid else 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", default="", help="Foursquare OAuth token")
    parser.add_argument("--csv", default="data/checkins.csv", help="Path to checkins CSV")
    parser.add_argument("--full", action="store_true", help="Force full re-fetch")
    parser.add_argument("--recheck-recent-hours", type=int, default=0,
                        help="Re-fetch overlaps for check-ins within the last N hours "
                             "(resets cached status so late companions are captured)")
    parser.add_argument("--deleted-out", default="",
                        help="Full mode: write the ids of check-ins confirmed deleted in "
                             "Swarm here, one per line (removal is delete_checkin.py's job)")
    parser.add_argument("--recheck-ids", default="",
                        help="Comma/space-separated check-in IDs or Swarm URLs to force "
                             "overlap re-fetch regardless of cached status")
    parser.add_argument("--likes-recent-days", type=int, default=0,
                        help="Also re-read the last N days of check-ins (1-2 list calls) only to "
                             "refresh their likes in checkin_likes.json — likes arrive after a "
                             "check-in is first fetched")
    parser.add_argument("--likes-out", default="",
                        help="Path of the likes sidecar (default: checkin_likes.json next to --csv)")
    args = parser.parse_args()

    token = resolve_token(args.token)
    if not token:
        log.error(
            "Missing API token. Provide --token, or set FOURSQUARE_TOKEN in environment."
        )
        print("CHANGED=false")
        return

    csv_path = Path(args.csv)
    likes_path = Path(args.likes_out) if args.likes_out else csv_path.parent / "checkin_likes.json"
    existing_rows = load_existing(csv_path)
    existing_keys = {row_key(r) for r in existing_rows}

    after_ts = max_timestamp(existing_rows)
    do_full = args.full or not csv_path.exists() or not existing_rows

    if do_full:
        log.info("Mode: FULL %s", "(forced)" if args.full else "(csv missing/empty)")
        # Two strategies for a full fetch:
        #
        # fetch_full_offset  — uses ?offset=N pagination. Simple and reliable
        #   locally, but the Foursquare API silently caps offset at ~2,500,
        #   so histories longer than that are silently truncated.
        #
        # fetch_full_timestamp — walks backwards through history using
        #   ?beforeTimestamp=T.  No hard cap; handles large histories and the
        #   500-retry logic in request_checkins() covers occasional API gaps.
        #   Used in CI where a correct full history matters most.
        #   Returns (rows, completed); if quota is hit, partial rows are merged
        #   with existing CSV so the work done is not discarded.
        try:
            if IS_CI:
                fetched_rows, completed = fetch_full_timestamp(token)
                if not completed:
                    log.warning(
                        "Full fetch incomplete. Merging %d partial rows with existing %d.",
                        len(fetched_rows), len(existing_rows),
                    )
            else:
                fetched_rows = fetch_full_offset(token)
                # The offset walk is capped by the API (~2,500): never complete
                # enough to infer deletions from.
                completed = False
        except RuntimeError as exc:
            log.error("Full fetch failed: %s", exc)
            print("CHANGED=false")
            return

        # Detect and log duplicates in existing CSV (same row_key, i.e. one check-in id,
        # appearing >1 time). Two check-ins at one venue and second are NOT duplicates.
        existing_key_count: dict[tuple[str, str], int] = {}
        for row in existing_rows:
            k = row_key(row)
            existing_key_count[k] = existing_key_count.get(k, 0) + 1
        dup_keys = {k for k, c in existing_key_count.items() if c > 1}
        if dup_keys:
            dup_log_path = csv_path.parent / "duplicate_checkins.csv"
            dup_rows = [r for r in existing_rows if row_key(r) in dup_keys]
            with open(dup_log_path, "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(dup_rows)
            log.warning(
                "%d duplicate check-in id(s) in existing CSV (%d rows) — saved to %s",
                len(dup_keys), len(dup_rows), dup_log_path,
            )

        # Places Foursquare deleted: found by their missing category, asked for by id,
        # marked in venue_closed.json; the fields they lost are kept from the CSV.
        known_deleted = load_deleted_venues(csv_path.parent / "venue_closed.json")
        no_category = {r["venue_id"] for r in fetched_rows if r.get("venue_id") and not r.get("category")}
        for vid in sorted(no_category - known_deleted)[:MAX_AUTO_DELETE]:
            if probe_venue_deleted(token, vid):
                DELETED_SEEN.add(vid)
        # Some deleted places keep their category: the mark goes only on a clear "not deleted".
        for vid in sorted(known_deleted & CATEGORY_SEEN):
            if probe_venue_deleted(token, vid) is not False:
                DELETED_SEEN.add(vid)
        restored = restore_venue_fields(fetched_rows, existing_rows)
        log.info("Venues deleted on Foursquare: %d known, %d asked and confirmed; %d row(s) keep their old venue fields.",
                 len(known_deleted), len(DELETED_SEEN), restored)

        # Merge: preserve existing rows (including any duplicates); update venue info
        # from fetched rows where keys match; append genuinely new rows.
        existing_map: dict[tuple[str, str], dict] = {}
        for r in existing_rows:
            existing_map.setdefault(row_key(r), r)
        fetched_map: dict[tuple[str, str], dict] = {row_key(r): r for r in fetched_rows}
        existing_key_set = {row_key(r) for r in existing_rows}
        all_rows = [fetched_map.get(row_key(r), r) for r in existing_rows]
        for row in fetched_rows:
            if row_key(row) not in existing_key_set:
                all_rows.append(row)
        all_rows.sort(key=lambda r: int(r.get("date", 0) or 0))

        # Resolve timestamp conflicts: same date, different venue_ids.
        # When the API returns (NEW_VID, TS) but existing has (OLD_VID, TS), both end up
        # in all_rows because row_key includes venue_id.  Prefer the API version — it means
        # the venue was renamed/merged on Foursquare and the old row is stale.
        # Exception: if ALL rows at a timestamp came from the API (genuine simultaneous
        # check-ins), keep them all.
        from collections import defaultdict as _dd
        by_date: dict[str, list] = _dd(list)
        for row in all_rows:
            by_date[row["date"]].append(row)
        resolved: list[dict] = []
        stale_removed = 0
        for date, group in by_date.items():
            if len(group) == 1:
                resolved.append(group[0])
                continue
            unique_vids = {r["venue_id"] for r in group}
            if len(unique_vids) == 1:
                # Same venue_id at same timestamp — keep all rows as-is
                resolved.extend(group)
                continue
            # Different venue_ids at same timestamp
            from_api   = [r for r in group if row_key(r) in fetched_map]
            stale_only = [r for r in group if row_key(r) not in fetched_map]
            at_deleted = [r for r in stale_only if r["venue_id"] in known_deleted | DELETED_SEEN]
            stale_only = [r for r in stale_only if r not in at_deleted]
            resolved.extend(at_deleted)        # not superseded: the place itself is gone
            if from_api and stale_only:
                # API superseded the old venue(s) — discard stale rows
                for s in stale_only:
                    log.warning(
                        "Discarding stale row ts=%s vid=%s (%s) — superseded by API vid=%s (%s)",
                        date, s["venue_id"], s.get("venue", ""), from_api[0]["venue_id"], from_api[0].get("venue", ""),
                    )
                    stale_removed += 1
                resolved.extend(from_api)
            else:
                # All from API (genuine simultaneous check-ins) — keep all
                resolved.extend(r for r in group if r not in at_deleted)
        if stale_removed:
            log.info("Removed %d stale/duplicate row(s) during archive merge.", stale_removed)
        all_rows = resolved

        # Backfill overlaps from existing snapshot when the fresh fetch returned nothing.
        # The bulk checkins endpoint rarely includes overlaps; individual enrichment
        # calls ("-" sentinel) should not be lost on a full re-fetch.
        existing_by_id = {r["checkin_id"]: r for r in existing_rows if r.get("checkin_id")}
        overlap_restored = 0
        for row in all_rows:
            if row.get("overlaps_name") or row.get("overlaps_id"):
                continue  # fresh fetch returned overlap data — keep it
            # By id as well: a venue merge changes venue_id, hence row_key.
            prev = existing_map.get(row_key(row)) or existing_by_id.get(row.get("checkin_id", ""))
            if prev and prev.get("overlaps_id"):  # non-empty incl. "-" sentinel
                row["overlaps_name"] = prev.get("overlaps_name", "")
                row["overlaps_id"] = prev.get("overlaps_id", "")
                overlap_restored += 1
        if overlap_restored:
            log.info("Backfilled overlaps from previous snapshot for %d row(s).", overlap_restored)

        # Detect check-ins Swarm no longer returns (by checkin_id — a merged or
        # renamed venue keeps its id and was already updated above).
        missing_rows, skip = swarm_deletion_candidates(existing_rows, fetched_rows, completed)
        deleted_rows: list[dict] = []
        if missing_rows:
            log.warning("%d check-in(s) in existing CSV not returned by API.", len(missing_rows))
            if skip:
                log.warning("Not probing them for deletion: %s.", skip)
            else:
                deleted_rows = keep_deleted_venues(token, confirm_deleted(token, missing_rows), known_deleted, fetched_rows)
                log.info("%d of %d confirmed deleted in Swarm.", len(deleted_rows), len(missing_rows))
        if args.deleted_out:
            Path(args.deleted_out).write_text(
                "".join(r["checkin_id"] + "\n" for r in deleted_rows), encoding="utf-8")
        print(f"SWARM_DELETED={len(deleted_rows)}")

        # Update anomalies file (duplicates + missing). Only a complete fetch
        # may speak about missing rows: a truncated one would record every row
        # it failed to reach (14k on 2026-04-21) and the list never shrank.
        dead = {r["checkin_id"] for r in deleted_rows}
        dup_rows_for_anomaly = [r for r in existing_rows if row_key(r) in dup_keys] if dup_keys else []
        update_anomalies(csv_path, dup_rows_for_anomaly, len(dup_keys),
                         [r for r in missing_rows if r["checkin_id"] not in dead] if completed else [],
                         replace_missing=completed)

        changed = all_rows != existing_rows
        if changed:
            save_rows(csv_path, all_rows)
            log.info("Wrote %d total rows → %s", len(all_rows), csv_path)
        else:
            log.info("No content changes after full fetch.")

        print(f"CHANGED={'true' if changed else 'false'}")
        print(f"LIKES_CHANGED={'true' if save_likes(likes_path) else 'false'}")
        return

    log.info("Mode: INCREMENTAL (latest timestamp=%d)", after_ts)
    try:
        new_rows = fetch_incremental(token, after_ts)
    except RuntimeError as exc:
        log.error("Incremental fetch failed: %s", exc)
        print("CHANGED=false")
        return
    log.info("API returned %d candidate rows", len(new_rows))
    if args.likes_recent_days > 0:
        try:
            fetch_incremental(token, int(time.time()) - args.likes_recent_days * 86400)
        except RuntimeError as exc:
            log.warning("Likes refresh failed: %s", exc)
    print(f"LIKES_CHANGED={'true' if save_likes(likes_path) else 'false'}")

    added = [r for r in new_rows if row_key(r) not in existing_keys]
    log.info("New (de-duped): %d", len(added))

    # --recheck-ids: force re-fetch overlaps for specific check-in IDs regardless of cache
    import re as _re, time as _time
    recheck_rows: list[dict] = []
    recheck_id_set: set[str] = set()
    if args.recheck_ids:
        for token_str in _re.split(r'[\s,]+', args.recheck_ids.strip()):
            token_str = token_str.strip()
            if not token_str:
                continue
            m = _re.search(r'([0-9a-f]{24})', token_str)
            recheck_id_set.add(m.group(1) if m else token_str)
        for r in existing_rows:
            if r.get("checkin_id", "") in recheck_id_set:
                r["overlaps_id"] = ""
                r["overlaps_name"] = ""
                recheck_rows.append(r)
        log.info("--recheck-ids: reset %d row(s) for overlap re-fetch", len(recheck_rows))

    # --recheck-recent-hours: reset overlap cache for check-ins within the last N hours
    if args.recheck_recent_hours > 0:
        cutoff = int(_time.time()) - args.recheck_recent_hours * 3600
        for r in existing_rows:
            ts = int(r.get("date", 0) or 0)
            if ts >= cutoff and r.get("checkin_id", "").strip():
                r["overlaps_id"] = ""
                r["overlaps_name"] = ""
                recheck_rows.append(r)
        log.info("--recheck-recent-hours %d: reset %d row(s) for overlap re-fetch",
                 args.recheck_recent_hours, len(recheck_rows))

    if not added and not recheck_rows:
        print("CHANGED=false")
        return

    if not added:
        # Recheck-only run: enrich only the rows we explicitly reset
        enrich_overlaps(token, recheck_rows, max_calls=0, csv_path=None)
        save_rows(csv_path, existing_rows)
        log.info("Overlap recheck complete — %d row(s) processed", len(recheck_rows))
        print("CHANGED=true")
        return

    # Enrich overlaps for newly added rows before saving (no cap — few rows in incremental)
    enrich_overlaps(token, added, max_calls=0, csv_path=None)

    # Also enrich any existing rows that were reset by --recheck-* flags
    if recheck_rows:
        enrich_overlaps(token, recheck_rows, max_calls=0, csv_path=None)

    all_rows = existing_rows + added
    all_rows.sort(key=lambda r: int(r.get("date", 0) or 0))
    save_rows(csv_path, all_rows)

    log.info("Wrote %d total rows → %s", len(all_rows), csv_path)
    print("CHANGED=true")


if __name__ == "__main__":
    main()