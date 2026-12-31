#!/usr/bin/env python3
# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
page_menu.py — the menu of all pages on a phone.

The side rail is hidden below 900 px, and nothing stood in for it there. This build
pass puts one bottom sheet on every page: the links in the rail's groups, search and
the theme switch. It opens from the More button of the main page's bottom bar and from
a ☰ button at the top of the other pages. Only pages that exist in the build are listed.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

GROUPS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("Journal", [("feed", "📰", "Feed"), ("tips", "💬", "Tips"), ("ratings", "⭐", "Rated"),
                 ("shouts", "💭", "Shouts"), ("photos", "📷", "Photos")]),
    ("Places", [("trips", "✈️", "Trips"), ("flights", "🛫", "Flights"), ("lists", "📋", "Lists"),
                ("world_cities", "🌐", "World Cities"), ("venues", "🏢", "Total Places")]),
    ("Insights", [("stats", "📊", "Stats"), ("years", "🗓", "Years"), ("compare", "⚖️", "Compare"),
                  ("life", "🧬", "Life"), ("companions", "👥", "With")]),
]
EXTRA = [("culture", "🍷", "Culture")]
SKIP = {"404.html", "visits.html"}

OPENER = "data-pm-open"      # what a button needs to open the sheet; the main page's More has it in the template
BUTTON = f'<button type="button" class="pm-open" {OPENER} aria-haspopup="dialog" aria-label="All pages">☰</button>'
STYLE = ("<style data-menu>.pm-open{display:none;}@media(max-width:900px){.pm-open{display:inline-flex;align-items:center;"
         "justify-content:center;flex:none;width:42px;height:36px;padding:0;border:1px solid var(--border);border-radius:9px;"
         "background:var(--card2,#181b26);color:var(--text);font-size:1rem;line-height:1;cursor:pointer;}"
         # pages without a top bar: the button floats in the corner, level with the back link
         ".pm-open.pm-fix{position:fixed;top:10px;right:14px;z-index:1200;backdrop-filter:blur(8px);}}"
         # a top bar with one more link (trips): the search button keeps only its icon
         "@media(max-width:480px){.topnav:has(>:nth-child(5)) .gs-btn{font-size:0;gap:0;}"
         ".topnav:has(>:nth-child(5)) .gs-btn span{font-size:1rem;}}</style>")

_CSS = """
.pm{position:fixed;inset:0;z-index:9500;display:flex;align-items:flex-end;background:rgba(0,0,0,.55);opacity:0;visibility:hidden;transition:opacity .2s,visibility .2s;}
.pm.on{opacity:1;visibility:visible;}
.pm-box{width:100%;max-height:92vh;overflow-y:auto;overscroll-behavior:contain;box-sizing:border-box;background:var(--card);border-top:1px solid var(--border);border-radius:18px 18px 0 0;padding:8px 14px calc(18px + env(safe-area-inset-bottom,0px));box-shadow:0 -18px 50px rgba(0,0,0,.5);transform:translateY(100%);transition:transform .26s cubic-bezier(.2,.8,.2,1);}
.pm.on .pm-box{transform:none;}
.pm-grab{display:block;width:100%;height:20px;margin:-6px 0 0;padding:0;border:0;background:none;cursor:pointer;}
.pm-grab::before{content:'';display:block;width:38px;height:4px;margin:0 auto;border-radius:2px;background:var(--muted);opacity:.5;}
.pm-h{font-family:'DM Mono',monospace;font-size:.62rem;font-weight:400;letter-spacing:.14em;text-transform:uppercase;color:var(--gold);margin:12px 4px 6px;}
.pm-h:first-of-type{margin-top:2px;}
.pm-g{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px;}
.pm .pm-t,.pm .pm-t:visited{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;min-width:0;min-height:62px;margin:0;padding:4px 2px;border-radius:11px;background:var(--card2);border:1px solid var(--border);color:var(--text);text-decoration:none;font-family:'DM Sans',sans-serif;font-size:.68rem;letter-spacing:0;text-transform:none;line-height:1.1;text-align:center;cursor:pointer;}
.pm-t b{font-size:1.2rem;line-height:1;font-weight:400;}
.pm .pm-t[aria-current]{border-color:var(--gold);color:var(--gold);}
.pm-f{display:flex;gap:6px;margin-top:14px;}
.pm .pm-f .pm-t{flex:1;flex-direction:row;gap:8px;min-height:44px;font-size:.74rem;}
.pm-f .pm-t b{font-size:1rem;}
.pm-t:focus-visible,.pm-grab:focus-visible,.pm-open:focus-visible{outline:2px solid var(--gold);outline-offset:2px;}
@media(min-width:901px){.pm{display:none;}}
@media(prefers-reduced-motion:reduce){.pm,.pm-box{transition:none;}}
"""

_JS = """(function(){
var G=__GROUPS__,X=__EXTRA__,CSS=__CSS__;
var here=location.pathname.split('/').pop().replace(/\\.html$/,'').replace(/^year-.*/,'years');
var pm,box,back;
function tile(p){return '<a class="pm-t" href="/'+p[0]+'"'+(p[0]===here?' aria-current="page"':'')+'><b aria-hidden="true">'+p[1]+'</b>'+p[2]+'</a>';}
function light(){return document.body.classList.contains('light');}
function themeTile(){var t=pm.querySelector('[data-pm=theme]');t.innerHTML=light()?'<b aria-hidden="true">🌙</b>Dark':'<b aria-hidden="true">☀️</b>Light';}
function make(){
  var s=document.createElement('style');s.textContent=CSS;document.head.appendChild(s);
  pm=document.createElement('div');pm.className='pm';
  pm.innerHTML='<div class="pm-box" role="dialog" aria-modal="true" aria-label="All pages"><button type="button" class="pm-grab" aria-label="Close"></button>'
    +G.map(function(g){return '<h2 class="pm-h">'+g[0]+'</h2><div class="pm-g">'+g[1].map(tile).join('')+'</div>';}).join('')
    +'<div class="pm-f">'+X.map(tile).join('')
    +'<button type="button" class="pm-t" data-pm="search"><b aria-hidden="true">⌕</b>Search</button><button type="button" class="pm-t" data-pm="theme"></button></div></div>';
  document.body.appendChild(pm);box=pm.firstChild;
  pm.addEventListener('click',function(e){
    var b=e.target.closest('button');
    if(e.target===pm||(b&&b.className==='pm-grab')){close();return;}
    if(!b)return;
    if(b.dataset.pm==='search'){close();var f=window.openSearch||window.gsOpen;if(f)f();else location.href='/search';}
    if(b.dataset.pm==='theme'){
      var own=document.getElementById('snThemeToggle');
      if(own)own.click();
      else{var l=document.body.classList.toggle('light');try{localStorage.setItem('fsq-theme',l?'light':'dark');}catch(_){}}
      themeTile();
    }
  });
  document.addEventListener('keydown',function(e){
    if(!pm.classList.contains('on'))return;
    if(e.key==='Escape'){close();return;}
    if(e.key!=='Tab')return;
    var a=box.querySelectorAll('a,button'),f=a[0],z=a[a.length-1];
    if(e.shiftKey&&document.activeElement===f){e.preventDefault();z.focus();}
    else if(!e.shiftKey&&document.activeElement===z){e.preventDefault();f.focus();}
  });
  // a pull down closes the sheet
  var y0=null;
  box.addEventListener('touchstart',function(e){y0=box.scrollTop<=0?e.touches[0].clientY:null;},{passive:true});
  box.addEventListener('touchmove',function(e){if(y0!==null&&e.touches[0].clientY-y0>70){y0=null;close();}},{passive:true});
}
function open(e){
  if(!pm){make();void box.offsetHeight;}
  back=e&&e.currentTarget;themeTile();
  pm.classList.add('on');document.documentElement.style.overflow='hidden';
  if(back)back.setAttribute('aria-expanded','true');
  box.firstChild.focus({preventScroll:true});
}
function close(){
  pm.classList.remove('on');document.documentElement.style.overflow='';
  if(back){back.setAttribute('aria-expanded','false');back.focus({preventScroll:true});}
}
document.querySelectorAll('[data-pm-open]').forEach(function(b){b.addEventListener('click',open);});
addEventListener('pageshow',function(e){if(e.persisted&&pm)close();});
})();
"""


def script(pages: set[str]) -> str:
    """The sheet's code with the links of `pages` (names without .html)."""
    def j(o: object) -> str:
        return json.dumps(o, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    groups = [(name, [p for p in links if p[0] in pages]) for name, links in GROUPS]
    return (_JS.replace("__GROUPS__", j([g for g in groups if g[1]]))
            .replace("__EXTRA__", j([p for p in EXTRA if p[0] in pages])).replace("__CSS__", j(_CSS)))


def with_button(html: str) -> str:
    """The ☰ button: last in the top bar; without one, in the corner by the back link or the header."""
    if OPENER in html:
        return html
    new, n = re.subn(r'(<nav class="topnav"[^>]*>.*?)(\s*</nav>)', lambda m: m[1] + BUTTON + m[2], html, count=1, flags=re.S)
    if n:
        return new
    fixed = BUTTON.replace('class="pm-open"', 'class="pm-open pm-fix"')
    for spot in (r'<a class="crumb"[^>]*>.*?</a>', r'(?=<header)'):
        new, n = re.subn(spot, lambda m: m[0] + fixed, html, count=1, flags=re.S)
        if n:
            return new
    return html


def apply(out_dir: Path, without: set[str] | None = None) -> int:
    """Write the script and give the menu to every page that has a place for it. → pages changed.

    `without`: pages that are built but never published (lists.html where there is no lists.json)."""
    body = script({p.stem for p in out_dir.glob("*.html")} - (without or set()))
    name = f"menu-{hashlib.sha1(body.encode('utf-8')).hexdigest()[:8]}.js"
    for stale in out_dir.glob("menu-*.js"):
        stale.unlink()
    (out_dir / name).write_text(body, encoding="utf-8")
    n = 0
    for page in out_dir.glob("*.html"):
        txt = page.read_text(encoding="utf-8")
        if page.name in SKIP or "data-menu" in txt:
            continue
        new = with_button(txt)
        if OPENER not in new:
            continue
        new = new.replace("</head>", f'{STYLE}<script src="/{name}" defer></script></head>', 1)
        page.write_text(new, encoding="utf-8")
        n += 1
    return n
