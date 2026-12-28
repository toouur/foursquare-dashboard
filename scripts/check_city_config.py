"""
Consistency check for city normalization configs.

Validates:
  1. city_canonical.yaml: every canonical_map value is in valid_canonical
  2. city_canonical.yaml: every large_canonical entry is in valid_canonical
  3. city_canonical.yaml: every threshold key is in valid_canonical
  4. city_fixes.json:     keys (timestamps) are unique numeric ids; values
                          look like reasonable city names (no leading/trailing space).
  5. companion_fixes.json: keys are 24-char hex check-in ids; each value sets at
                          least one known companion column, trimmed and non-empty.
  6. city_merge.yaml:     every raw key has a non-empty canonical value.

Exits non-zero on failure so CI can gate merges.
"""
from __future__ import annotations
import json, re, sys, io
from pathlib import Path
import yaml

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

ROOT = Path(__file__).resolve().parent.parent
CANONICAL = ROOT / 'config' / 'city_canonical.yaml'
CITY_FIXES = ROOT / 'config' / 'city_fixes.json'
VENUE_FIXES = ROOT / 'config' / 'venue_fixes.json'
COMPANION_FIXES = ROOT / 'config' / 'companion_fixes.json'
CITY_MERGE = ROOT / 'config' / 'city_merge.yaml'
BORDER_SIDES = ROOT / 'config' / 'border_sides.json'

errors: list[str] = []
warnings: list[str] = []


def check_canonical():
    cfg = yaml.safe_load(CANONICAL.read_text(encoding='utf-8'))
    cmap = cfg.get('canonical_map', {})
    valid = set(cfg.get('valid_canonical', []))
    large = set(cfg.get('large_canonical', []))
    thresh = cfg.get('thresholds', {}) or {}

    missing = sorted({v for v in cmap.values() if v not in valid})
    if missing:
        errors.append(
            f'city_canonical.yaml: canonical_map values missing from valid_canonical: {missing}'
        )

    bad_large = sorted(large - valid)
    if bad_large:
        errors.append(
            f'city_canonical.yaml: large_canonical entries missing from valid_canonical: {bad_large}'
        )

    bad_thresh = sorted(set(thresh.keys()) - valid)
    if bad_thresh:
        errors.append(
            f'city_canonical.yaml: thresholds keys missing from valid_canonical: {bad_thresh}'
        )


def check_city_fixes():
    raw = json.loads(CITY_FIXES.read_text(encoding='utf-8'))
    # Accept either unix-timestamp (numeric) or 24-char hex Foursquare object id.
    key_re = re.compile(r'^(-?\d+|[0-9a-f]{24})$')
    bad_keys = [k for k in raw if not k.startswith('_') and not key_re.match(k)]
    if bad_keys:
        errors.append(f'city_fixes.json: non-numeric (non-comment) keys: {bad_keys[:5]}{"..." if len(bad_keys) > 5 else ""}')
    bad_vals = [
        (k, v) for k, v in raw.items()
        if not k.startswith('_') and isinstance(v, str) and v != v.strip()
    ]
    if bad_vals:
        errors.append(f'city_fixes.json: values with leading/trailing whitespace: {bad_vals[:5]}')


def check_venue_fixes():
    if not VENUE_FIXES.exists():
        return
    raw = json.loads(VENUE_FIXES.read_text(encoding='utf-8'))
    hex_re = re.compile(r'^[0-9a-f]{24}$')
    for k, v in raw.items():
        if k.startswith('_'):
            continue
        if not hex_re.match(k):
            errors.append(f'venue_fixes.json: key is not a 24-char hex venue_id: {k!r}')
            continue
        if not isinstance(v, dict):
            errors.append(f'venue_fixes.json: value for {k!r} must be an object')
            continue
        lat, lng = v.get('lat'), v.get('lng')
        if (lat is None) != (lng is None):
            errors.append(f'venue_fixes.json: {k!r} needs both lat and lng')
        elif lat is not None and not (
                type(lat) in (int, float) and type(lng) in (int, float)
                and abs(lat) <= 90 and abs(lng) <= 180):
            errors.append(f'venue_fixes.json: {k!r} lat/lng must be numbers in range')
        if not v.get('city') and not v.get('country') and lat is None:
            errors.append(f'venue_fixes.json: {k!r} has neither city, country nor a point')
        for fld in ('city', 'country'):
            val = v.get(fld)
            if val is not None and (not isinstance(val, str) or val != val.strip() or not val):
                errors.append(f'venue_fixes.json: {k!r} {fld} must be a non-empty trimmed string')


def check_companion_fixes():
    """companion_fixes.json: keys are 24-char hex check-in ids, values objects
    carrying at least one of the four companion columns. A typo'd key silently
    matches nothing, so validate it here rather than letting the override
    quietly not apply."""
    if not COMPANION_FIXES.exists():
        return
    raw = json.loads(COMPANION_FIXES.read_text(encoding='utf-8'))
    hex_re = re.compile(r'^[0-9a-f]{24}$')
    fields = ('with_name', 'with_id', 'overlaps_name', 'overlaps_id', 'remove_ids')
    for k, v in raw.items():
        if k.startswith('_'):
            continue
        if not hex_re.match(k):
            errors.append(f'companion_fixes.json: key is not a 24-char hex checkin_id: {k!r}')
            continue
        if not isinstance(v, dict):
            errors.append(f'companion_fixes.json: value for {k!r} must be an object')
            continue
        if not any(v.get(f) for f in fields) and 'shout' not in v:
            errors.append(f'companion_fixes.json: {k!r} sets none of {fields}')
        for fld in fields:
            val = v.get(fld)
            if val is not None and (not isinstance(val, str) or not val or val != val.strip()):
                errors.append(f'companion_fixes.json: {k!r} {fld} must be a non-empty trimmed string')
        if 'shout' in v and not isinstance(v['shout'], str):
            errors.append(f'companion_fixes.json: {k!r} shout must be a string ("" hides the shout)')
        rm = v.get('remove_ids')
        if isinstance(rm, str) and rm and not re.fullmatch(r'\d+(,\d+)*', rm):
            errors.append(f'companion_fixes.json: {k!r} remove_ids must be comma-separated numeric user ids')
        names, ids = v.get('with_name', ''), v.get('with_id', '')
        if isinstance(names, str) and isinstance(ids, str) and names and ids:
            if len(names.split(',')) != len(ids.split(',')):
                errors.append(f'companion_fixes.json: {k!r} with_name/with_id have different counts')


def check_city_merge():
    cm = yaml.safe_load(CITY_MERGE.read_text(encoding='utf-8'))
    if not isinstance(cm, dict):
        errors.append('city_merge.yaml: expected top-level mapping')
        return
    empties = [k for k, v in cm.items() if not v or not str(v).strip()]
    if empties:
        errors.append(f'city_merge.yaml: empty canonical for keys: {empties[:5]}')


def check_border_sides():
    """border_sides.json: 'City|Country' or a venue id -> {country entered: settlement}."""
    if not BORDER_SIDES.exists():
        return
    for k, v in json.loads(BORDER_SIDES.read_text(encoding='utf-8')).items():
        if k.startswith('_'):
            continue
        left = k.split('|')[1] if k.count('|') == 1 else None
        if left is None and not (len(k) == 24 and all(c in '0123456789abcdef' for c in k)):
            errors.append(f'border_sides.json: key is neither "City|Country" nor a venue id: {k}')
        sides = {c: s for c, s in v.items() if not c.startswith('_')} if isinstance(v, dict) else {}
        if not sides or any(not str(s).strip() for s in sides.values()) or left in sides:
            errors.append(f'border_sides.json: {k} must name a settlement in another country')


def main() -> int:
    check_canonical()
    check_border_sides()
    check_city_fixes()
    check_venue_fixes()
    check_companion_fixes()
    check_city_merge()

    for w in warnings:
        print(f'WARN  {w}')
    for e in errors:
        print(f'ERROR {e}')

    if errors:
        print(f'\nFAIL: {len(errors)} error(s), {len(warnings)} warning(s)')
        return 1
    print(f'OK: all city normalization configs consistent ({len(warnings)} warning(s))')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
