# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The live feed (functions/api/feed.js) shows the same local date and time as the pages.

2026-12-30: 1,366 check-ins were an hour or two off (Argentina, Chile, Luxembourg,
Kaliningrad, Novosibirsk had no zone in the JS table) and every September day was
missing from the feed calendar, because en-GB writes "Sept".
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from metrics.localtime import local_dt
from metrics.trips import _COUNTRY_TZ

FEED_JS = (Path(__file__).resolve().parents[1] / "functions" / "api" / "feed.js").read_text(encoding="utf-8")
SEARCH_JS = (Path(__file__).resolve().parents[1] / "functions" / "api" / "search.js").read_text(encoding="utf-8")


def _block(js: str, start: str, end: str) -> str:
    a = js.index(start)
    return js[a:js.index(end, a) + len(end)]


def test_every_country_zone_of_the_pages_is_in_the_feed():
    js = dict(re.findall(r"'([^']+)':'([^']+)'", _block(FEED_JS, "const COUNTRY_TZ = {", "};")))
    assert {k: js.get(k) for k in _COUNTRY_TZ} == _COUNTRY_TZ


def test_month_names_come_from_our_table_not_the_locale():
    body = _block(FEED_JS, "function formatLocal(", "\n}")
    assert "month: 'short'" not in body and "MONTHS[" in body


def test_both_functions_share_one_search_term_builder():
    assert _block(FEED_JS, "function ftsTerm(", "\n}") == _block(SEARCH_JS, "function ftsTerm(", "\n}")


POINTS = [  # country, lat, lng — one per zone the archive has seen
    ("Belarus", 53.9, 27.56), ("Moldova", 47.02, 28.83), ("Argentina", -34.6, -58.4), ("Chile", -33.45, -70.66),
    ("Luxembourg", 49.61, 6.13), ("Liechtenstein", 47.14, 9.52), ("Hong Kong", 22.3, 114.17), ("Macao", 22.2, 113.55),
    ("Brazil", -22.9, -43.2), ("Russia", 54.71, 20.5), ("Russia", 55.75, 37.6), ("Russia", 55.79, 49.1),
    ("Russia", 56.84, 60.6), ("Russia", 54.98, 73.37), ("Russia", 55.03, 82.92), ("Russia", 56.01, 92.87),
    ("Russia", 52.29, 104.3), ("Russia", 51.83, 107.6),
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_feed_clock_matches_the_pages():
    ts = [1662854400, 1735682400, 1782000000]  # September, New Year's Eve, summer
    code = "\n".join([_block(FEED_JS, "const COUNTRY_TZ = {", "};"), re.search(r"const MONTHS = .*", FEED_JS)[0],
                      _block(FEED_JS, "function getTz(", "\n}"), _block(FEED_JS, "function formatLocal(", "\n}"),
                      f"const P={json.dumps(POINTS)},T={json.dumps(ts)};",
                      "console.log(JSON.stringify(P.map(p=>T.map(t=>formatLocal(t,getTz(p[0],p[2])).join(' ')))))"])
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    want = [[local_dt(t, la, ln, c).strftime("%d %b %Y %H:%M") for t in ts] for c, la, ln in POINTS]
    assert json.loads(out) == want
