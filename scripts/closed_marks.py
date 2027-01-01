# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The marks next to a venue: CLOSED, Foursquare's rating, its reference city. One source, every page.

`load_closed` is the only place that decides which venues are closed: the check-in
venues' own flag (`venue_closed.json`, written by fetch_checkins.py) plus the venues
of tips already known closed. Pages show the mark in one of two ways:

* a page script calls ``closedTag(venueId)`` (or ``closedTag(true)``) and gets the badge or ''. The ids are
  one shared, content-hashed ``closed-<hash>.js`` loaded by the pages that call it;
* a Python generator puts ``marker(venue_id)`` after the name. The last build pass
  (`apply`) turns it into the badge, or into nothing when the place is open.

A place Foursquare DELETED (value "deleted" in venue_closed.json, load_deleted) gets its own
mark from the same calls; ``deletedTag(venueId)`` shows only that one, for check-in cards.

In a row that shortens long names the name goes in ``<span class="nt">`` and CLOSED after it.

The rating (`venue_scores.json`, import_venue_scores.py) goes the same ways:
in lists of places it is a column of its own right before the check-in count,
``scoreCell(venueId or rating)`` / `score_cell`, empty when there is no rating; elsewhere
(podium, chips, the venue's own page) it follows the name, ``scoreTag(...)`` / `score_tag`.
Each page gets the ratings of the ids in its own text; ``scores.json`` holds all of
them for venues.html, which loads its full list later.

``placeCity(venueId, city)`` writes the city of a place, or for a place that has none (a country,
a road) the reference city of near_city.py in its own colour.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

BADGE = '<span class="closed-tag" title="This place is closed">CLOSED</span>'
DELETED_BADGE = ('<span class="closed-tag gone" title="This place was deleted from Swarm, the check-in is kept">'
                 'DELETED FROM SWARM</span>')
NEAR_TITLE = "A nearby big city or the capital: this place has no city of its own"
STYLE = ("<style data-closed>.near-city{color:#f4e04d;-webkit-text-fill-color:currentcolor;border-bottom:1px dotted currentcolor;}"
         "body.light .near-city{color:#925400;}"
         ".closed-tag,.score-tag{display:inline-block;font-family:'DM Mono',monospace;font-size:.5rem;"
         "font-weight:400;letter-spacing:.04em;line-height:1.4;color:#ef4444;-webkit-text-fill-color:#ef4444;"
         "border:1px solid rgba(239,68,68,.45);border-radius:3px;padding:1px 4px;margin-left:5px;"
         "vertical-align:middle;white-space:nowrap;text-transform:none;flex:none;}"
         "body.light .closed-tag:not(.pd *){color:#a82a28;-webkit-text-fill-color:#a82a28;border-color:rgba(168,42,40,.5);}"
         ".closed-tag.closed-tag.gone{color:var(--muted,#8b90a5)!important;-webkit-text-fill-color:currentcolor!important;"
         "border-color:currentcolor!important;}"
         # one-line rows: a long name (.nt) is shortened, the marks after it stay in sight
         ":has(>.nt){display:flex!important;align-items:center;min-width:0;}"
         ".nt{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}"
         # the rating has no frame, so that CLOSED stands out
         ".score-tag{color:var(--gold,#e8b86d);-webkit-text-fill-color:currentcolor;border:0;padding:0;font-size:.6rem;}"
         ".sc{font-family:'DM Mono',monospace;font-size:.66rem;font-weight:400;color:var(--gold,#e8b86d);min-width:42px;"
         "text-align:right;white-space:nowrap;flex:none;}</style>")
_ID = re.compile(r"\b[0-9a-f]{24}\b")
_BY_ID = re.compile(r"score(?:Tag|Cell)\((?!v\.fr\b)")      # v.fr = the page already holds the rating itself
_MARKER = re.compile(r"<!--(closed|score|cell):([^>]*?)-->")


def load_closed(venue_closed: Path | None, tips: Path | None) -> set[str]:
    """Venue ids Foursquare marks closed. A missing or broken file adds nothing."""
    out: set[str] = set()
    try:
        if venue_closed and venue_closed.exists():
            out |= {k for k, v in json.loads(venue_closed.read_text(encoding="utf-8")).items() if v and v != "deleted"}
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


def load_deleted(venue_closed: Path | None) -> set[str]:
    """Venue ids Foursquare deleted; their check-ins stay (fetch_checkins.keep_deleted_venues)."""
    try:
        raw = json.loads(venue_closed.read_text(encoding="utf-8")) if venue_closed and venue_closed.exists() else {}
        return {k for k, v in raw.items() if v == "deleted"}
    except (OSError, ValueError, AttributeError):
        return set()


def load_scores(path: Path | None) -> dict[str, float]:
    """{venue_id: rating} of the places Foursquare rates."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        return {k: float(v[0]) for k, v in raw.items() if v[0]}
    except (OSError, ValueError, AttributeError, TypeError, IndexError):
        return {}


def score_badge(score: float | None) -> str:
    return f'<span class="score-tag" title="Foursquare rating, out of 10">★ {score:.1f}</span>' if score else ""


def _cell(score: float | None) -> str:
    return (f'<span class="sc" title="Foursquare rating, out of 10">★ {score:.1f}</span>' if score
            else '<span class="sc"></span>')


def _mark(kind: str, venue_id: str | None) -> str:
    vid = (venue_id or "").strip()
    return f"<!--{kind}:{vid}-->" if vid else ""


def marker(venue_id: str | None) -> str:
    """CLOSED: what a generator writes after a venue's name; `apply` resolves it."""
    return _mark("closed", venue_id)


def score_tag(venue_id: str | None) -> str:
    """The rating right after a name, outside lists."""
    return _mark("score", venue_id)


def score_cell(venue_id: str | None) -> str:
    """The rating column of a list row; the column is there without a rating too."""
    return _mark("cell", venue_id) or _cell(None)


def apply(out_dir: Path, closed: set[str], scores: dict[str, float] | None = None,
          visited: set[str] | None = None, deleted: set[str] | None = None,
          near: dict[str, str] | None = None) -> int:
    """Resolve the markers and give closedTag(), scoreTag() and placeCity() to the pages
    that call them. `visited` limits scores.json to checked-in places. → pages changed."""
    scores = scores or {}
    deleted = deleted or set()
    (out_dir / "scores.json").write_text(json.dumps(
        {k: v for k, v in scores.items() if visited is None or k in visited}, separators=(",", ":")), encoding="utf-8")
    body = ("window.CLOSED=new Set('" + " ".join(sorted(closed)) + "'.split(' '));\n"
            "window.DELETED=new Set(" + json.dumps(sorted(deleted)) + ");\n"
            "window.NEAR=" + json.dumps(near or {}, ensure_ascii=False, separators=(",", ":")) + ";\n")
    name = f"closed-{hashlib.sha1(body.encode('utf-8')).hexdigest()[:8]}.js"
    for stale in out_dir.glob("closed-*.js"):
        stale.unlink()
    (out_dir / name).write_text(body, encoding="utf-8")
    # The function is inline, so a page still renders if the id file does not load.
    script = (f'<script src="/{name}"></script><script>window.deletedTag=function(id){{'
              f"return id&&window.DELETED&&DELETED.has(id)?{json.dumps(DELETED_BADGE)}:''}};"
              "window.closedTag=function(id){"
              f"return deletedTag(id)||(id&&(id===true||(window.CLOSED&&CLOSED.has(id)))?{json.dumps(BADGE)}:'')}};"
              "window.placeCity=function(id,c){var n=id&&window.NEAR&&NEAR[id],"
              "e=String(n||c||'').replace(/[&<>\"]/g,function(x){return '&#'+x.charCodeAt(0)+';'});"
              f"return n?'<span class=\"near-city\" title=\"{NEAR_TITLE}\">'+e+'</span>':e}};</script>").replace("</span>", "<\\/span>")
    score_js = ("<script>window.SCORES=%s;window.scoreTag=function(s,big){s=typeof s==='string'?SCORES[s]:s;"
                "return s?'<span class=\"score-tag\" title=\"Foursquare rating, out of 10\">'+(big?'Foursquare ':'')+'★ '+s.toFixed(1)+"
                "'<\\/span>':''};"
                "window.scoreCell=function(s){s=typeof s==='string'?SCORES[s]:s;"
                "return s?'<span class=\"sc\" title=\"Foursquare rating, out of 10\">★ '+s.toFixed(1)+'<\\/span>'"
                ":'<span class=\"sc\"><\\/span>'};</script>")

    def resolve(m: re.Match[str]) -> str:
        kind, vid = m.groups()
        if kind == "closed":
            return DELETED_BADGE if vid in deleted else BADGE if vid in closed else ""
        return (_cell if kind == "cell" else score_badge)(scores.get(vid))

    n = 0
    for page in out_dir.glob("*.html"):
        txt = page.read_text(encoding="utf-8")
        new = _MARKER.sub(resolve, txt)
        if "data-closed" not in new and "</head>" in new:
            if any(f in new for f in ("closedTag(", "deletedTag(", "scoreTag(", "scoreCell(", "placeCity(")):
                own = {v: scores[v] for v in set(_ID.findall(new)) if v in scores} if _BY_ID.search(new) else {}
                new = new.replace("</head>", STYLE + script + score_js.replace("%s", json.dumps(own, separators=(",", ":")), 1)
                                  + "</head>", 1)
            elif any(c in new for c in (BADGE, DELETED_BADGE, 'class="score-tag"', 'class="sc"')):
                new = new.replace("</head>", STYLE + "</head>", 1)
        if new != txt:
            page.write_text(new, encoding="utf-8")
            n += 1
    return n
