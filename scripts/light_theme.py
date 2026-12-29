# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""The light theme of the generated pages: one palette and one switch.

The theme is picked on the main pages (`localStorage['fsq-theme']`); a page without a
button of its own follows it. `BOOT` goes right after ``<body>``, before anything is
painted, so a light page never flashes dark. `CSS` goes at the end of the page's
``<style>``: the palette plus what these pages share. What only one page has stands
next to it, in that page's own template, as ``body.light …`` rules.
"""

BOOT = ("<script>try{document.body.classList.toggle('light',localStorage.getItem('fsq-theme')==='light');}"
        "catch(e){}</script>")

CSS = """/* light theme */
body.light{--bg:#e9e4dc;--card:#f0ece3;--card2:#e5e0d7;--border:#aaa49a;--gold:#7a3e00;--teal:#155c58;--rose:#a2303f;--muted:#54576a;--text:#15172a;--text2:#373b58;--accent:#94401f;--sun:linear-gradient(135deg,#a8661a 0%,#c4552d 55%,#b8336a 100%);--cool:linear-gradient(135deg,#1d5aa6,#5a45ad);--sea:linear-gradient(135deg,#155c58,#1d5aa6);}
body.light .crumb{background:rgba(240,236,227,.92);}
body.light .wrap .hero-name{background-image:var(--sun);}
"""
