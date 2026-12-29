"""Every generated page follows the theme picked on the main pages (light_theme.py)."""
from pathlib import Path

import pytest

import gen_compare
import gen_country_pages
import gen_life
import gen_venue_page
import light_theme
import seo


@pytest.mark.parametrize("mod", [gen_compare, gen_country_pages, gen_life, gen_venue_page])
def test_page_template_has_the_theme(mod):
    page = mod.PAGE_TEMPLATE
    assert page.count("{light_css}") == 1 and page.index("{light_css}") < page.index("</style>")
    # right after <body>, so that a light page never flashes dark
    assert "<body>\n{light_boot}\n" in page


def test_photos_and_404_have_the_theme():
    src = Path(seo.__file__).with_name("gen_photos.py").read_text(encoding="utf-8")
    assert "{light_theme.CSS}" in src and "<body>\n{light_theme.BOOT}\n" in src
    assert "<body>\n{light_boot}\n" in seo.PAGE_404


def test_light_palette_covers_the_shared_colours():
    for var in ("bg", "card", "card2", "border", "gold", "teal", "rose", "muted", "text", "text2"):
        assert f"--{var}:" in light_theme.CSS
