# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The marks next to a venue's name, CLOSED and Foursquare's rating: one source, every page.

`load_closed` is the only place that decides which venues are closed: the check-in
venues' own flag (`venue_closed.json`, written by fetch_checkins.py) plus the venues
of tips already known closed. Pages show the mark in one of two ways:

* a page script calls ``closedTag(venueId)`` (or ``closedTag(true)``) and gets the badge or ''. The ids are
  one shared, content-hashed ``closed-<hash>.js`` loaded by the pages that call it;
* a Python generator puts ``marker(venue_id)`` after the name. The last build pass
  (`apply`) turns it into the badge, or into nothing when the place is open.

In a row that shortens long names the name goes in ``<span class="nt">`` and the marks after it.

The rating (`venue_scores.json`, import_venue_scores.py) goes the same ways:
``scoreTag(venueId or rating)`` in page scripts, and `marker` writes both.
Each page gets the ratings of the ids in its own text; ``scores.json`` holds all of
them for venues.html, which loads its full list later.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

BADGE = '<span class="closed-tag" title="Foursquare marks this place closed">CLOSED</span>'
STYLE = ("<style data-closed>.closed-tag,.score-tag{display:inline-block;font-family:'DM Mono',monospace;font-size:.5rem;"
         "font-weight:400;letter-spacing:.04em;line-height:1.4;color:#ef4444;-webkit-text-fill-color:#ef4444;"
         "border:1px solid rgba(239,68,68,.45);border-radius:3px;padding:1px 4px;margin-left:5px;"
         "vertical-align:middle;white-space:nowrap;text-transform:none;flex:none;}"
         # one-line rows: a long name (.nt) is shortened, the marks after it stay in sight
         ":has(>.nt){display:flex!important;align-items:center;min-width:0;}"
         ".nt{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}"
         ".score-tag{color:#e8b86d;-webkit-text-fill-color:#e8b86d;border-color:rgba(232,184,109,.45);}</style>")
_ID = re.compile(r"\b[0-9a-f]{24}\b")
_BY_ID = re.compile(r"scoreTag\((?!v\.fr\b)")      # v.fr = the page already holds the rating itself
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


def load_scores(path: Path | None) -> dict[str, float]:
    """{venue_id: rating} of the places Foursquare rates."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        return {k: float(v[0]) for k, v in raw.items() if v[0]}
    except (OSError, ValueError, AttributeError, TypeError, IndexError):
        return {}


def score_badge(score: float | None) -> str:
    return f'<span class="score-tag" title="Foursquare rating, out of 10">★ {score:.1f}</span>' if score else ""


def marker(venue_id: str | None) -> str:
    """What a generator writes after a venue's name; `apply` resolves it."""
    vid = (venue_id or "").strip()
    return f"<!--closed:{vid}-->" if vid else ""


def apply(out_dir: Path, closed: set[str], scores: dict[str, float] | None = None,
          visited: set[str] | None = None) -> int:
    """Resolve the markers and give closedTag() and scoreTag() to the pages that call
    them. `visited` limits scores.json to checked-in places. → pages changed."""
    scores = scores or {}
    (out_dir / "scores.json").write_text(json.dumps(
        {k: v for k, v in scores.items() if visited is None or k in visited}, separators=(",", ":")), encoding="utf-8")
    body = ("window.CLOSED=new Set('" + " ".join(sorted(closed)) + "'.split(' '));\n")
    name = f"closed-{hashlib.sha1(body.encode('utf-8')).hexdigest()[:8]}.js"
    for stale in out_dir.glob("closed-*.js"):
        stale.unlink()
    (out_dir / name).write_text(body, encoding="utf-8")
    # The function is inline, so a page still renders if the id file does not load.
    script = (f'<script src="/{name}"></script><script>window.closedTag=function(id){{'
              f"return id&&(id===true||(window.CLOSED&&CLOSED.has(id)))?{json.dumps(BADGE)}:''}};</script>").replace("</span>", "<\\/span>")
    score_js = ("<script>window.SCORES=%s;window.scoreTag=function(s,big){s=typeof s==='string'?SCORES[s]:s;"
                "return s?'<span class=\"score-tag\" title=\"Foursquare rating, out of 10\">'+(big?'Foursquare ':'')+'★ '+s.toFixed(1)+"
                "'<\\/span>':''};</script>")
    n = 0
    for page in out_dir.glob("*.html"):
        txt = page.read_text(encoding="utf-8")
        new = _MARKER.sub(lambda m: score_badge(scores.get(m.group(1))) + (BADGE if m.group(1) in closed else ""), txt)
        if "data-closed" not in new and "</head>" in new:
            if "closedTag(" in new or "scoreTag(" in new:
                own = {v: scores[v] for v in set(_ID.findall(new)) if v in scores} if _BY_ID.search(new) else {}
                new = new.replace("</head>", STYLE + script + score_js.replace("%s", json.dumps(own, separators=(",", ":")), 1)
                                  + "</head>", 1)
            elif BADGE in new or 'class="score-tag"' in new:
                new = new.replace("</head>", STYLE + "</head>", 1)
        if new != txt:
            page.write_text(new, encoding="utf-8")
            n += 1
    return n
