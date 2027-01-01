#!/usr/bin/env python3
# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""sync_shared.py — keep the code both dashboards share identical.

swarm-journal (Darya's dashboard) runs the same pipeline with its own data and
settings. EVERY script, template and Pages Function is shared by default, after
the per-site constants in SITE_SWAPS (address, counter line, CULTURE link …) are
swapped. What differs on purpose is listed in config/shared_diffs.json:

  * "diffs": file -> {why, sha}. The sha is of the difference itself, so porting
    a change to both sides keeps it valid and a change made on one side breaks it.
  * "only_here": files the other site does not need.

    python scripts/sync_shared.py --other ../swarm-journal --check    # exit 1 on drift
    python scripts/sync_shared.py --other ../swarm-journal --write    # copy ours over
    python scripts/sync_shared.py --other ../swarm-journal --accept   # approve the listed diffs as they are now

Line endings are ignored (both repos carry a mix of CRLF and LF).
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIFFS = "config/shared_diffs.json"

CODE = ("scripts/**/*.py", "scripts/*.sql", "templates/*.tmpl", "functions/**/*.js")

# Reference tables with nothing personal in them. Every other config file
# (settings, city rules, trip names, privacy.json …) belongs to one site.
SHARED_CONFIG = (
    "config/regions_iso.json",
    "config/region_fixes.json",
    "config/categories.json",
    "config/category_icons.json",
    "config/venue_category_fixes.json",
    "config/continents.json",
    "config/chains.json",
    "config/unesco.json",
    "config/cuisines.json",
    "config/countries_geo.json",
    "config/day_skip_venues.json",
    "config/border_sides.json",
    "config/districts.json",
)

# Ours -> theirs, applied to the text of every shared file.
SITE_SWAPS = (
    (r"https://4sq\.pages\.dev", "https://swarm-journal.pages.dev"),
    (r"C:/Users/toouur/", "C:/Users/dshvvv/"),
    (r"4sq-dashboard boundaries \(\+https://github\.com/toouur/foursquare-dashboard\)",
     "swarm-journal boundaries (+https://github.com/darya-shvvv/swarm-journal)"),
    (r"foursquare-dashboard/1\.0 \(personal trip map; github\.com/toouur\)",
     "swarm-journal/1.0 (personal trip map; github.com/darya-shvvv)"),
    (r"4sq-dashboard geo-context \(\+https://github\.com/toouur/foursquare-dashboard\)",
     "swarm-journal geo-context (+https://github.com/darya-shvvv/swarm-journal)"),
    (r'"29447180(_?)"', r'"1413067054\1"'),   # Swarm user id, also the prefix of every photo
    # no culture page and no Web Analytics token on the other site
    (r'(?m)^ *<a href="culture\.html"><span class="sn-icon">.*\n', ""),
    (r'(?m)^<!-- Cloudflare Web Analytics --><script .*\n', ""),
    (r' <a href="culture\.html" [^>]*>all culture →</a>', ""),
    (r' "culture\.html",', ""),
)


def _text(p: Path) -> str:
    return p.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")


def to_other(text: str) -> str:
    for pat, repl in SITE_SWAPS:
        text = re.sub(pat, repl, text)
    return text


def diff_sha(ours: str, theirs: str) -> str:
    """Hash of the changed lines only (no positions, no context)."""
    lines = [ln for ln in difflib.unified_diff(ours.splitlines(), theirs.splitlines(), lineterm="", n=0)
             if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def code_files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for pat in CODE for p in root.glob(pat)
            if "__pycache__" not in p.parts}


def load_diffs(root: Path = ROOT) -> dict:
    p = root / DIFFS
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {"diffs": d.get("diffs", {}), "only_here": d.get("only_here", []),
            "only_there": d.get("only_there", [])}


def drift(other: Path, known: dict | None = None) -> list[str]:
    known = known or load_diffs()
    out = []
    ours, theirs = code_files(ROOT), code_files(other)
    for rel in sorted(ours | theirs | set(SHARED_CONFIG)):
        a, b = ROOT / rel, other / rel
        if not a.exists():
            if rel not in known["only_there"]:
                out.append(f"{rel}: only in {other.name}")
        elif not b.exists():
            if rel not in known["only_here"]:
                out.append(f"{rel}: missing in {other.name}")
        else:
            x, y = to_other(_text(a)), _text(b)
            if x == y:
                if rel in known["diffs"]:
                    out.append(f"{rel}: identical now, drop it from {DIFFS}")
            elif rel not in known["diffs"]:
                out.append(f"{rel}: differs")
            elif diff_sha(x, y) != known["diffs"][rel].get("sha"):
                out.append(f"{rel}: the approved difference changed")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--other", required=True, help="path to the other checkout (../swarm-journal)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--accept", action="store_true", help=f"store the current differences of the files in {DIFFS}")
    args = ap.parse_args()
    other = Path(args.other).resolve()
    if not other.is_dir():
        print(f"no such checkout: {other}", file=sys.stderr)
        return 2
    known = load_diffs()
    if args.write:
        n = 0
        for rel in sorted(code_files(ROOT) | set(SHARED_CONFIG)):
            if rel in known["diffs"] or rel in known["only_here"]:
                continue
            dst, text = other / rel, to_other(_text(ROOT / rel))
            if dst.exists() and _text(dst) == text:
                continue
            crlf = dst.exists() and b"\r\n" in dst.read_bytes()
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
            print(f"wrote {rel}")
            n += 1
        print(f"copied {n} changed shared file(s) to {other}")
    if args.accept:
        path = ROOT / DIFFS
        raw = json.loads(path.read_text(encoding="utf-8"))
        for rel, d in raw["diffs"].items():
            d["sha"] = diff_sha(to_other(_text(ROOT / rel)), _text(other / rel))
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        known = load_diffs()
    found = drift(other, known)
    for line in found:
        print(line)
    print("shared files in sync" if not found else f"{len(found)} shared file(s) drifted")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
