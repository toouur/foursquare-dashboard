# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

#!/usr/bin/env python3
"""Generate venues.html - all unique venues page.

The page inlines only the TOP_N most visited venues (with a photo each) and
writes the whole list to venues_data.json, fetched the first time the visitor
searches, filters, re-sorts or scrolls past the top — inlining all ~34k venues
(3.5 MB) made the page take 12-16 s to open.
"""
import csv, hashlib, json, sys
from collections import Counter, defaultdict
from pathlib import Path

TOP_N = 500
PRIVATE_CATS = ("Home (private)",)   # never shown with a photo


def build_page(csv_path, config_dir, out_path, tmpl_path=None, photos_by_checkin=None, pix_url="",
               rows=None, homes=None):
    """`rows`: build.py's transformed rows, which include the reconstructed backfill
    (rf*) check-ins. Re-reading csv_path alone dropped them, so this page showed
    one venue at 769 while stats/index/venue pages said 773."""
    TEMPLATE = Path(tmpl_path).read_text(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).parent))
    if rows is None:
        from transform import load_mappings, apply_transforms
        rows = list(csv.DictReader(open(csv_path, encoding='utf-8')))
        rows = apply_transforms(rows, load_mappings(config_dir))
    from metrics.localtime import row_local
    from metrics.milestones import _f
    from metrics.pages import venues_now
    from transform import venue_city
    photos_by_checkin = photos_by_checkin or {}
    vm = defaultdict(lambda: {'count':0,'name':'','city':'','country':'','category':'','vid':'','years':set(),'photo':('', 0)})
    for r in rows:
        vid = r.get('venue_id','').strip()
        vname = r.get('venue','').strip()
        if not vname: continue
        key = vid
        if not vid:
            # a reconstructed place without a Foursquare id: one per spot, as in
            # metrics.stats unique_places (this page said 34,410, the index 34,430)
            la, lo = _f(r.get('lat')), _f(r.get('lng'))
            if la is None or lo is None: continue
            key = f'@{la:.3f},{lo:.3f}'
        vm[key]['count'] += 1
        vm[key]['name'] = vname
        vm[key]['city'] = venue_city(r)
        vm[key]['country'] = r.get('country','')
        vm[key]['category'] = r.get('category','')
        vm[key]['vid'] = vid
        ts = int(r.get('date',0) or 0)
        if ts: vm[key]['years'].add(row_local(r).year)
        pics = photos_by_checkin.get(r.get('checkin_id', '')) or []
        if pics and ts >= vm[key]['photo'][1]:          # the latest photo taken there
            vm[key]['photo'] = (pics[0], ts)
    venues = sorted(vm.values(), key=lambda v: -v['count'])
    vout = [[v['name'],v['city'],v['country'],v['category'],v['count'],sorted(v['years']),v['vid']] for v in venues]
    body = json.dumps(vout, ensure_ascii=False, separators=(',',':'))
    out_dir = Path(out_path).parent
    (out_dir / "venues_data.json").write_text(body, encoding="utf-8")
    ver = hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]
    top = [row + [v['photo'][0] if v['category'] not in PRIVATE_CATS else '']
           for row, v in zip(vout[:TOP_N], venues[:TOP_N])]
    meta = {"total": len(vout), "ten_plus": sum(1 for v in vout if v[4] >= 10),
            "categories": len({v[3] for v in vout if v[3]}),
            "max_years": max((len(v[5]) for v in vout), default=0),
            "cats": sorted(((c, n) for c, n in Counter(v[3] for v in vout).items() if c), key=lambda x: -x[1])[:14]}
    privacy = Path(config_dir or "config") / "privacy.json"
    hide_home = privacy.exists() and json.loads(privacy.read_text(encoding="utf-8")).get("hide_home")
    now = venues_now([r for r in rows if r.get("category") not in PRIVATE_CATS] if hide_home else rows,
                     homes=homes)
    for v in now.get("rows") or []:
        v.append(vm[v[6]]['photo'][0] if v[3] not in PRIVATE_CATS else '')
    html = (TEMPLATE.replace('VENUES_NOW_PLACEHOLDER', json.dumps(now, ensure_ascii=False, separators=(',',':')).replace('</', '<\\/'))
            .replace('VENUES_DATA_PLACEHOLDER', json.dumps(top, ensure_ascii=False, separators=(',',':')))
            .replace('VENUES_META_PLACEHOLDER', json.dumps(meta, ensure_ascii=False, separators=(',',':')))
            .replace('VENUES_VER_PLACEHOLDER', json.dumps(ver))
            .replace('PIX_URL_PLACEHOLDER', json.dumps(pix_url or "")))
    Path(out_path).write_text(html, encoding='utf-8')
    print(f"venues.html -> {out_path}  ({Path(out_path).stat().st_size//1024}KB, top {len(top)} of {len(venues)} venues; "
          f"venues_data.json {len(body)//1024}KB)")

