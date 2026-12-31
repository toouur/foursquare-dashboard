"""The main page is split into tabs: every block sits in one, and links to a block know which."""
import re
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "templates" / "index.html.tmpl").read_text(encoding="utf-8-sig")
TABS = re.findall(r'data-tab="(\w+)"', HTML)
PANES = dict(re.findall(r'<div class="hpart" id="hmp-(\w+)"(.*?)(?=<div class="hpart"|<script>\s*const S=)', HTML, re.S))
SECTION = dict(re.findall(r"'(s-\w+)':'(\w+)'", re.search(r"SECTION=\{(.*?)\}", HTML).group(1)))


def test_every_tab_has_its_part():
    assert TABS == ["latest", "year", "travel", "places", "people"]
    assert list(PANES) == TABS
    for key in TABS:
        assert f"html[data-hm={key}] #hmp-{key}" in HTML


def test_links_to_a_block_open_its_tab():
    blocks = {b: tab for tab, body in PANES.items() for b in re.findall(r'id="(s-\w+)"', body)}
    assert blocks == SECTION
    assert set(re.findall(r"homeGo\('(s-\w+)'\)", HTML)) <= set(SECTION)


def test_no_block_is_left_outside_or_doubled():
    ids = re.findall(r'\sid="([\w-]+)"', re.sub(r"<script>.*?</script>", "", HTML, flags=re.S))
    # tabHeat is written twice on one element, long before the tabs
    assert not {i for i in ids if ids.count(i) > 1} - {"tabHeat"}
    before = HTML[:HTML.index('<div class="hpart"')]
    assert 'class="recent-section"' not in before and '<div class="grid">' not in before
    for part in ("recentScroll", "onThisDaySection", "tipsFeedSection", "shoutsFeedSection", "ratingsFeedSection",
                 "photosFeedSection", "flightsFeedSection", "yearsFeedSection", "companionsList", "explorerList"):
        assert sum(f'id="{part}"' in body for body in PANES.values()) == 1, part


def test_the_tabs_do_not_borrow_a_class():
    """hm-bar is a row of the year card: the first draft of the tabs restyled it."""
    bar = re.search(r'<div class="(\w+)" id="hmBar"', HTML)
    assert bar and len(re.findall(rf'class="[^"]*\b{bar[1]}\b', HTML)) == 1
