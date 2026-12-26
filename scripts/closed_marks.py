# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The CLOSED mark next to a venue's name: one set of ids, one badge, every page.

`load_closed` is the only place that decides which venues are closed: the check-in
venues' own flag (`venue_closed.json`, written by fetch_checkins.py) plus the venues
of tips already known closed. Pages show the mark in one of two ways:

* a page script calls ``closedTag(venueId)`` (or ``closedTag(true)``) and gets the badge or ''. The ids are
  one shared, content-hashed ``closed-<hash>.js`` loaded by the pages that call it;
* a Python generator puts ``marker(venue_id)`` after the name. The last build pass
  (`apply`) turns it into the badge, or into nothing when the place is open.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

BADGE = '<span class="closed-tag" title="Foursquare marks this place closed">CLOSED</span>'
STYLE = ("<style data-closed>.closed-tag{display:inline-block;font-family:'DM Mono',monospace;font-size:.5rem;"
         "font-weight:400;letter-spacing:.04em;line-height:1.4;color:#ef4444;-webkit-text-fill-color:#ef4444;"
         "border:1px solid rgba(239,68,68,.45);border-radius:3px;padding:1px 4px;margin-left:5px;"
         "vertical-align:middle;white-space:nowrap;text-transform:none;}</style>")
_MARKER = re.compile(r"<!--closed:([^>]*?)-->")


def load_closed(venue_closed: Path | None, tips: Path | None) -> set[str]:
    """Venue ids Foursquare marks closed. A missing or broken file adds nothing."""
    out: set[str] = set()
    try:
        if venue_closed and venue_closed.exists():
            out |= {k for k, v in json.loads(venue_closed.read_text(encoding="utf-8")).items() if v}
    except (OSError, ValueError, AttributeError):
        pass
    try:
        if tips and tips.exists():
            tj = json.loads(tips.read_text(encoding="utf-8"))
            out |= {t["venue_id"] for t in (tj if isinstance(tj, list) else tj.get("tips", []))
                    if t.get("closed") and t.get("venue_id")}
    except (OSError, ValueError, AttributeError):
        pass
    return out


def marker(venue_id: str | None) -> str:
    """What a generator writes after a venue's name; `apply` resolves it."""
    vid = (venue_id or "").strip()
    return f"<!--closed:{vid}-->" if vid else ""


def apply(out_dir: Path, closed: set[str]) -> int:
    """Resolve the markers and give closedTag() to the pages that call it. → pages changed."""
    body = ("window.CLOSED=new Set('" + " ".join(sorted(closed)) + "'.split(' '));\n")
    name = f"closed-{hashlib.sha1(body.encode('utf-8')).hexdigest()[:8]}.js"
    for stale in out_dir.glob("closed-*.js"):
        stale.unlink()
    (out_dir / name).write_text(body, encoding="utf-8")
    # The function is inline, so a page still renders if the id file does not load.
    script = (f'<script src="/{name}"></script><script>window.closedTag=function(id){{'
              f"return id&&(id===true||(window.CLOSED&&CLOSED.has(id)))?{json.dumps(BADGE)}:''}};</script>").replace("</span>", "<\\/span>")
    n = 0
    for page in out_dir.glob("*.html"):
        txt = page.read_text(encoding="utf-8")
        new = _MARKER.sub(lambda m: BADGE if m.group(1) in closed else "", txt)
        if "data-closed" not in new and "</head>" in new:
            if "closedTag(" in new:
                new = new.replace("</head>", STYLE + script + "</head>", 1)
            elif BADGE in new:
                new = new.replace("</head>", STYLE + "</head>", 1)
        if new != txt:
            page.write_text(new, encoding="utf-8")
            n += 1
    return n
