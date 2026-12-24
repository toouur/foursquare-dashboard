# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
fetch_lists.py — Incrementally fetch Foursquare user lists into lists.json.

Fetches all lists created by the user from the Foursquare v2 API.
Only re-fetches items of lists whose updatedAt or place count changed (Foursquare
does not always move updatedAt when a place disappears from a list).

A short answer never shrinks the file: an incomplete list directory aborts the
run, and a list whose items did not all arrive keeps its stored items AND its
stored updatedAt, so the next run tries it again.

Usage:
    python scripts/fetch_lists.py --token "$FOURSQUARE_TOKEN"
    python scripts/fetch_lists.py --token "$FOURSQUARE_TOKEN" --out data/lists.json

Outputs:
  - Writes lists.json in the same format as the Foursquare data export.
  - Prints CHANGED=true/false and FAILED=<lists not refreshed> to stdout
    (for GitHub Actions >> $GITHUB_OUTPUT). Exit 1 = nothing could be read.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")

BASE      = "https://api.foursquare.com/v2"
API_V     = "20231201"
SLEEP     = 0.35
LIST_LIMIT = 50    # for /users/self/lists
ITEM_LIMIT = 200   # for /lists/{id}


def _get(url: str, params: dict, timeout: int = 30) -> dict:
    params.setdefault("v", API_V)
    r = requests.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    d = r.json()
    if d.get("meta", {}).get("code") != 200:
        raise RuntimeError(f"API error {url}: {d.get('meta')}")
    return d.get("response", {})


def fetch_list_directory(token: str) -> list[dict]:
    """Return {id, name, updatedAt, canonicalUrl, photo, count} for all user lists.
    Raises when Foursquare returns fewer lists than it says exist."""
    all_lists: list[dict] = []
    offset = total = 0
    while True:
        resp = _get(
            f"{BASE}/users/self/lists",
            {"oauth_token": token, "group": "created", "limit": LIST_LIMIT, "offset": offset},
        )
        items = resp.get("lists", {}).get("items", [])
        total = resp.get("lists", {}).get("count", 0) or total
        if not items:
            break
        for lst in items:
            all_lists.append({
                "id":          str(lst.get("id") or ""),
                "name":        (lst.get("name") or "").strip(),
                "canonicalUrl": (lst.get("canonicalUrl") or "").strip(),
                "updatedAt":   lst.get("updatedAt") or 0,
                "photo":       lst.get("photo") or {},
                "count":       (lst.get("listItems") or {}).get("count"),
            })
        log.info("Fetched %d / %d lists", len(all_lists), total)
        if len(all_lists) >= total:
            break
        offset += LIST_LIMIT
        time.sleep(SLEEP)
    if not all_lists or len(all_lists) < total:
        raise RuntimeError(f"list directory incomplete: {len(all_lists)} of {total}")
    return all_lists


def fetch_list_items(token: str, list_id: str) -> list[dict]:
    """Fetch all venue items from a list. Raises when some did not arrive."""
    items: list[dict] = []
    offset = seen = total = 0
    while True:
        resp = _get(
            f"{BASE}/lists/{list_id}",
            {"oauth_token": token, "limit": ITEM_LIMIT, "offset": offset},
        )
        block = resp.get("list", {}).get("listItems", {})
        raw = block.get("items", [])
        total = block.get("count", 0) or total
        if not raw:
            break
        seen += len(raw)   # items without a venue (a photo, a deleted place) count too
        for item in raw:
            venue = item.get("venue") or {}
            vid = str(venue.get("id") or "").strip()
            if not vid:
                continue
            items.append({
                "createdAt": int(item.get("createdAt") or 0),
                "venue": {
                    "id":           vid,
                    "name":         (venue.get("name") or "").strip(),
                    "canonicalUrl": (venue.get("canonicalUrl") or "").strip(),
                    "location":     venue.get("location") or {},
                    "categories":   venue.get("categories") or [],
                },
            })
        log.info("  List %s: %d / %d items", list_id, seen, total)
        if seen >= total:
            break
        offset += len(raw)
        time.sleep(SLEEP)
    if seen < total:
        raise RuntimeError(f"incomplete: {seen} of {total} items")
    return items


def resolve_token(cli_token: str | None) -> str:
    cli = (cli_token or "").strip()
    if cli:
        return cli
    return os.environ.get("FOURSQUARE_TOKEN", "").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", default="", help="Foursquare OAuth token")
    parser.add_argument("--out",   default="", help="Output lists.json path (auto-resolved if omitted)")
    parser.add_argument("--full",  action="store_true", help="Re-fetch all lists regardless of updatedAt")
    args = parser.parse_args(argv)

    token = resolve_token(args.token)
    if not token:
        log.error("Missing token. Provide --token or set FOURSQUARE_TOKEN.")
        print("CHANGED=false")
        return 1

    # Resolve output path
    if args.out:
        out_path = Path(args.out)
    else:
        candidates = [
            Path("data/lists.json"),
            Path("C:/Users/toouur/Documents/GitHub/foursquare-data/lists.json"),
        ]
        out_path = next((p for p in candidates if p.exists()), candidates[0])

    # Load existing. An unreadable file must stop the run: carrying on would
    # rewrite it without the items of every list that then fails to load.
    existing_by_id: dict[str, dict] = {}
    if out_path.exists():
        raw = json.loads(out_path.read_text(encoding="utf-8"))
        existing_items = raw if isinstance(raw, list) else raw.get("items", [])
        for lst in existing_items:
            lid = str(lst.get("id") or "")
            if lid:
                existing_by_id[lid] = lst

    log.info("Fetching list directory…")
    try:
        directory = fetch_list_directory(token)
    except Exception as exc:
        log.error("List directory not read, %s left as is: %s", out_path,
                  str(exc).replace(token, "***"))
        print("CHANGED=false")
        return 1
    log.info("Found %d lists", len(directory))

    changed = False
    fetched = failed = 0
    out_lists: list[dict] = []

    for meta in directory:
        lid = meta["id"]
        existing = existing_by_id.get(lid, {})
        existing_updated = existing.get("updatedAt", 0)
        fresh_updated = meta["updatedAt"]

        # Convert string timestamps from export format
        if isinstance(existing_updated, str):
            try:
                from datetime import datetime as _dt
                existing_updated = int(_dt.fromisoformat(existing_updated.replace("Z","")).timestamp())
            except Exception:
                existing_updated = 0

        old_items = (existing.get("listItems") or {}).get("items", [])
        # `count` compares Foursquare's own numbers of then and now; files written
        # before it was stored fall back to the number of items they hold.
        old_count = existing.get("remoteCount", len(old_items))
        needs_refetch = (args.full or fresh_updated != existing_updated or "listItems" not in existing
                         or (meta["count"] is not None and meta["count"] != old_count))
        remote_count = meta["count"]

        if needs_refetch:
            log.info("Fetching items for '%s' (updated: %s)", meta["name"], fresh_updated)
            try:
                list_items = fetch_list_items(token, lid)
                fetched += 1
                old_ids = {i["venue"]["id"] for i in old_items}
                new_ids = {i["venue"]["id"] for i in list_items}
                if old_ids != new_ids:
                    log.info("  '%s': +%d / -%d places", meta["name"],
                             len(new_ids - old_ids), len(old_ids - new_ids))
                changed = True
            except Exception as exc:
                # requests puts the full URL, token included, into its messages.
                log.error("Failed to fetch items for list %s: %s", lid, str(exc).replace(token, "***"))
                failed += 1
                # Keep the stored items and the stored marks → retried next run.
                list_items = old_items
                fresh_updated = existing_updated
                remote_count = existing.get("remoteCount", -1)
        else:
            log.info("Skipping '%s' (unchanged)", meta["name"])
            list_items = old_items

        out_lists.append({
            "id":          lid,
            "name":        meta["name"],
            "canonicalUrl": meta["canonicalUrl"],
            "updatedAt":   fresh_updated,
            "photo":       meta["photo"],
            "remoteCount": remote_count,
            "listItems": {
                "count": len(list_items),
                "items": list_items,
            },
        })

    # Lists deleted (or added) on Foursquare
    gone = [lst for lid, lst in existing_by_id.items() if lid not in {m["id"] for m in directory}]
    for lst in gone:
        log.info("List '%s' no longer exists on Foursquare", lst.get("name"))
    if gone or len(out_lists) != len(existing_by_id):
        changed = True
    if failed and not fetched:
        log.error("No list could be refreshed (%d failed), %s left as is", failed, out_path)
        print(f"CHANGED=false\nFAILED={failed}")
        return 1

    if changed:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps({"items": out_lists}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log.info("Wrote %d lists → %s", len(out_lists), out_path)
    else:
        log.info("No changes detected in any list.")

    print(f"CHANGED={'true' if changed else 'false'}\nFAILED={failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
