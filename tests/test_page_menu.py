"""The phone menu (page_menu.py): every page of the build, a button on every page."""
import json
import re
from pathlib import Path

import page_menu as pm

ROOT = Path(pm.__file__).resolve().parent.parent


def test_only_pages_of_the_build_are_listed():
    js = pm.script({"feed", "stats", "index"})
    groups = json.loads(re.search(r"var G=(\[.*?\]),X=(\[.*?\]),CSS=", js)[1])
    assert [(g, [p[0] for p in links]) for g, links in groups] == [("Journal", ["feed"]), ("Insights", ["stats"])]
    assert "culture" not in js and '"culture"' in pm.script({"culture"})


def test_the_rail_has_no_page_the_menu_lacks():
    listed = {p[0] for _, links in pm.GROUPS for p in links} | {p[0] for p in pm.EXTRA}
    for f in (ROOT / "templates").glob("*.tmpl"):
        for nav in re.findall(r'<nav class="side-nav".*?</nav>', f.read_text(encoding="utf-8"), re.S):
            assert set(re.findall(r'href="(\w+)\.html"', nav)) - {"index", "guide"} <= listed, f.name


def test_button_places():
    bar = pm.with_button('<body><nav class="topnav"><a>x</a>\n</nav><nav class="topnav"></nav>')
    assert bar.index(pm.BUTTON) < bar.index("</nav>") and bar.count(pm.OPENER) == 1
    assert pm.with_button(bar) == bar
    crumb = pm.with_button('<a class="crumb" href="/">←</a><header>')
    assert crumb.startswith('<a class="crumb" href="/">←</a><button') and "pm-fix" in crumb
    assert pm.with_button("<body><header>").startswith("<body><button")
    assert pm.with_button("<p>") == "<p>"


def test_apply(tmp_path):
    for name in ("index", "stats", "visits"):
        opener = f"<button {pm.OPENER}>" if name == "index" else '<nav class="topnav"></nav>'
        (tmp_path / f"{name}.html").write_text(f"<head></head><body>{opener}", encoding="utf-8")
    (tmp_path / "menu-old.js").write_text("", encoding="utf-8")
    assert pm.apply(tmp_path) == 2 and pm.apply(tmp_path) == 0
    js = [p.name for p in tmp_path.glob("menu-*.js")]
    assert len(js) == 1 and f'src="/{js[0]}"' in (tmp_path / "stats.html").read_text(encoding="utf-8")
    assert "menu-" not in (tmp_path / "visits.html").read_text(encoding="utf-8")
    # built, but never published (no lists.json): not in the menu
    (tmp_path / "lists.html").write_text("", encoding="utf-8")
    pm.apply(tmp_path, {"lists"})
    assert '"lists"' not in next(tmp_path.glob("menu-*.js")).read_text(encoding="utf-8")


def test_full_height_panes_fit_the_visible_screen():
    """On a phone 100vh counts the space under the browser bars, so the end of a
    full-height scroller is cut off: every `height:100vh` needs a dynamic unit after it."""
    bad = []
    for f in sorted((ROOT / "templates").glob("*.tmpl")):
        for m in re.finditer(r"(?<![-\w])height:\s*100vh;(?!\s*height:\s*100[ds]vh)", f.read_text(encoding="utf-8")):
            bad.append(f"{f.name}:{m.start()}")
    assert bad == []
