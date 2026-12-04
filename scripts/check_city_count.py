#!/usr/bin/env python3
# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""check_city_count.py — watch the *normalized* distinct-city set for drift.

Unlike check_city_drift.py (which scans RAW city values for coverage gaps),
this gate runs the full transform pipeline and inspects the actual set of
cities the dashboard would display. It answers the question the raw scan
can't: "did the count of distinct cities change, and if so, is a new entry a
genuinely new place or a normalization miss (e.g. Foursquare renamed a city,
or returned it in NFD, so it slipped past every string-keyed rule)?"

Two independent checks:

1. INVARIANTS (stateless, always run, hard-fail) — precise, low-false-positive
   signals that a displayed city is really a normalization miss:
     • non-NFC       — the city string isn't NFC-normalized (decomposed
                       diacritics). transform.py NFC-normalizes now, so this
                       should stay empty; a hit means a path bypassed it.
     • fold-collision — two distinct displayed cities collapse to the same key
                       under NFC + apostrophe-fold + casefold. One is redundant
                       (same place, different encoding/case/spelling), e.g. an
                       NFD "Sóc Sơn" living alongside the NFC one.

2. BASELINE DIFF (optional, --baseline) — compares the current {city: count}
   snapshot to a stored one, reports the count delta and the added/removed
   cities, and auto-judges each *added* city:
     • MISS      — trips an invariant above.
     • RENAME?   — its check-in count exactly matches a simultaneously-removed
                   city (Foursquare likely renamed the venue's city string).
     • REVIEW    — non-ASCII and not a known canonical/merge value.
     • new       — looks like a legitimate new place.

3. SPELLING TWINS (always, soft) — two displayed cities whose transliteration-
   folded names match and whose check-ins sit close together (Zaslawye /
   Zaslaŭje / Zaslavye). Known distinct pairs go in config/city_twins_ok.json.

Severity split so the hourly deploy isn't blocked by normal travel:
  • HARD (exit 1) — invariant hits (non-NFC / fold-collision). These can't happen
    on correctly-normalized output, so they're real bugs worth stopping a deploy.
  • SOFT (exit 0, reported) — added-city verdicts RENAME?/REVIEW. Surfaced for a
    human to glance at; a genuinely new city is expected and must not block CI.
Use --strict to make SOFT findings exit 1 too. --warn-only forces exit 0 always.
Refresh the baseline after an intentional change with --update-baseline.

Usage:
    python scripts/check_city_count.py --csv data/checkins.csv --config-dir config
    python scripts/check_city_count.py --csv data/checkins.csv \\
        --baseline config/city_count_baseline.json
    python scripts/check_city_count.py --csv data/checkins.csv \\
        --baseline config/city_count_baseline.json --update-baseline
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

_APOS = {"’": "'", "‘": "'"}


def _fold(s: str) -> str:
    """Collapse encoding/case/apostrophe/diacritic variants of the same place name.

    Diacritics are stripped so an ASCII spelling and its accented twin collide
    ('Dusseldorf' vs 'Dūsseldorf' vs 'Düsseldorf'). Without this, the only
    duplicates caught were pure encoding/case variants, and every
    ASCII-vs-accent pair passed the gate as two separate cities.
    """
    s = unicodedata.normalize("NFC", s)
    for a, b in _APOS.items():
        s = s.replace(a, b)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.casefold().strip()


def compute_city_counts(csv_path: str, config_dir: str,
                        backfill_path: str | None = None,
                        ) -> tuple[Counter, dict[str, tuple[float, float]]]:
    """Run the real transform pipeline: displayed city counts + their centroids.

    build.py merges backfill.csv into `rows` BEFORE apply_transforms, so the
    reconstructed rows reach the site through the same normalisation and show up
    in the same city list. Checking checkins.csv alone therefore under-reports
    what the dashboard displays — and a duplicate spelling that lives only in the
    backfill (Затока next to Zatoka) is invisible. Pass --backfill to mirror the
    build.
    """
    sys.path.insert(0, str(Path(__file__).parent))
    from transform import load_mappings, apply_transforms, build_blank_city_resolver

    with open(csv_path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if backfill_path and Path(backfill_path).exists():
        with open(backfill_path, encoding="utf-8") as f:
            rows += list(csv.DictReader(f))
        rows.sort(key=lambda r: int(r.get("date") or 0))
    mappings = load_mappings(config_dir)
    # Mirror build.py: the blank-city resolver reads the review CSV beside config/.
    review_csv = Path(config_dir) / "city_merge_normalized_review.csv"
    resolver = build_blank_city_resolver(review_csv)
    rows = apply_transforms(rows, mappings, blank_city_resolver=resolver)
    counts = Counter(r["city"] for r in rows if (r.get("city") or "").strip())
    acc: dict[str, list] = {}
    for r in rows:
        city = (r.get("city") or "").strip()
        if not city:
            continue
        try:
            lat, lng = float(r["lat"]), float(r["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        a = acc.setdefault(city, [0.0, 0.0, 0])
        a[0] += lat
        a[1] += lng
        a[2] += 1
    centroids = {c: (a[0] / a[2], a[1] / a[2]) for c, a in acc.items() if a[2]}
    return counts, centroids


def load_shape_patterns(config_dir: str) -> list:
    """Patterns that mark a string as NOT a settlement name.

    `city_canonical.yaml: skip_patterns` already lists the administrative-unit
    shapes the blank-city resolver refuses to adopt ("… район", "… область",
    "д. X"). The same shapes must never reach a DISPLAYED city either — a
    `city_fixes` value bypasses city_merge entirely (transform.py returns early),
    so nothing downstream would catch them. Reusing that list keeps one source of
    truth; the extras below cover shapes the resolver never sees because they
    arrive as explicit overrides.
    """
    import re
    import yaml
    pats: list = []
    canon = Path(config_dir) / "city_canonical.yaml"
    if canon.exists():
        try:
            cd = yaml.safe_load(canon.read_text(encoding="utf-8")) or {}
            pats += [re.compile(p) for p in (cd.get("skip_patterns") or [])]
        except Exception:
            pass
    pats += [
        re.compile(r"\s[-—]\s"),          # "Sejny - Lazdijai" — a pair of places
        re.compile(r"/"),                  # "РФ / РБ" — a border label
        re.compile(r"\bProvince\b", re.I),
        re.compile(r"^(stancyja|станция|ст\.)\s", re.I),
        re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]"),   # CJK from a localised card
    ]
    return pats


def is_not_a_city(city: str, shape_patterns: list,
                  canonical_values: set[str] | None = None) -> bool:
    """True when the displayed name looks like an administrative unit, a pair of
    places or a station label rather than a settlement.

    A name that is the TARGET of a city_merge mapping (or whitelisted in
    valid_canonical) is approved by construction: the house style deliberately
    keeps region labels such as "Smolensk Region" when the check-in genuinely
    happened in the region with no finer settlement, and real names can carry an
    odd shape (the bilingual Swiss city "Biel/Bienne"). Only unvouched names are
    flagged.
    """
    if canonical_values and city in canonical_values:
        return False
    return any(p.search(city) for p in shape_patterns)


def load_canonical(config_dir: str) -> tuple[set[str], set[str]]:
    """Return (merge_keys, canonical_values) — the strings that are legitimately
    allowed to appear non-ASCII (targets of a mapping / whitelisted canonicals)."""
    import yaml
    cfg = Path(config_dir)
    keys: set[str] = set()
    values: set[str] = set()
    cm = cfg / "city_merge.yaml"
    if cm.exists():
        data = yaml.safe_load(cm.read_text(encoding="utf-8")) or {}
        for k, v in data.items():
            if isinstance(k, str) and k.strip():
                keys.add(k.strip())
            if isinstance(v, str) and v.strip():
                values.add(v.strip())
    canon = cfg / "city_canonical.yaml"
    if canon.exists():
        try:
            cd = yaml.safe_load(canon.read_text(encoding="utf-8")) or {}
            values |= set(cd.get("valid_canonical", []))
        except Exception:
            pass
    # venue_fixes.json pins a city per venue_id and outranks every other rule
    # (transform.py applies it first). A label chosen there — e.g. the M1 border
    # post deliberately assigned to "Vitebsk Region" on the Belarusian side — is
    # as vouched as a city_merge target and must not read as an unvouched shape.
    vf = cfg / "venue_fixes.json"
    if vf.exists():
        try:
            import json as _json
            for entry in (_json.loads(vf.read_text(encoding="utf-8")) or {}).values():
                if isinstance(entry, dict):
                    city = (entry.get("city") or "").strip()
                    if city:
                        values.add(city)
        except Exception:
            pass
    return keys, values


def find_fold_collisions(counts: Counter, canonical_values: set[str]) -> dict[str, str]:
    """Return {redundant_spelling: keeper} for displayed cities that fold to the
    same key. The keeper is the canonical / highest-count spelling; ties break
    toward the accented form, matching the house convention in city_merge.yaml
    (accented spelling is canonical, ASCII maps onto it)."""
    groups: dict[str, list[str]] = {}
    for city in counts:
        groups.setdefault(_fold(city), []).append(city)

    merges: dict[str, str] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        def rank(c: str) -> tuple:
            return (c in canonical_values, counts[c], not c.isascii())
        members.sort(key=rank, reverse=True)
        keep = members[0]
        for other in members[1:]:
            merges[other] = keep
    return merges


def find_invariant_hits(counts: Counter, canonical_values: set[str]) -> list[tuple[str, str]]:
    """Return [(city, reason)] for cities that are demonstrably normalization
    misses: non-NFC strings, or fold-collisions with another displayed city."""
    hits: list[tuple[str, str]] = []
    # non-NFC
    for city in counts:
        if city != unicodedata.normalize("NFC", city):
            hits.append((city, "non-NFC (decomposed diacritics)"))
    for other, keep in find_fold_collisions(counts, canonical_values).items():
        hits.append((other, f"fold-collision with {keep!r} (same place)"))
    return hits


# Settlement-type prefixes Foursquare sometimes leaves in the city field
# ("д. Чернещино", "пгт. Хлебодарское", "аг. Ратомка"). The prefix is never
# part of the place name, so stripping it is a mechanical, safe repair.
_SETTLEMENT_PREFIX = re.compile(
    r"^(?:(?:д|дер|в|с|п|пос|пгт|рп|гп|аг|г|х|хут|ст-ца|сл)\.\s*"
    r"|(?:деревня|село|посёлок|поселок|вёска|аграгарадок|агрогородок|хутор)\s+)",
    re.I)


def find_prefix_strips(counts: Counter, canonical_values: set[str],
                       shape_patterns: list | None = None) -> dict[str, str]:
    """Return {"д. X": target} for displayed cities that still carry a
    settlement-type prefix. The target is a displayed/canonical city that folds
    to the bare name when one exists (so "д. Мокраны" joins "Мокраны"),
    otherwise the bare name itself. Vouched names (merge targets, valid
    canonicals, venue_fixes cities) are left alone, and so is a bare name that
    is itself not a settlement — that one still needs a human."""
    rx = _SETTLEMENT_PREFIX
    by_fold: dict[str, str] = {}
    for c in sorted(canonical_values) + sorted(counts, key=lambda c: -counts[c]):
        by_fold.setdefault(_fold(c), c)
    out: dict[str, str] = {}
    for city in counts:
        if city in canonical_values:
            continue
        m = rx.match(city)
        if not m:
            continue
        bare = city[m.end():].strip()
        if not bare or rx.match(bare):
            continue
        if shape_patterns and any(p.search(bare) for p in shape_patterns):
            continue
        out[city] = by_fold.get(_fold(bare), bare)
    return out


def apply_auto_merge(merges: dict[str, str], config_dir: str,
                     reason: str = "fold-collision with canonical spelling") -> int:
    """Self-heal: append each {variant: keeper} pair to config/city_merge.yaml so
    the next build normalizes it away. Returns the number of rules written.

    Callers pass only provably-safe pairs: spellings that fold to the same key
    (`find_fold_collisions`) or a name that differs from its keeper only by a
    settlement-type prefix like "д. " (`find_prefix_strips`). Entries already
    present are skipped, making repeated runs idempotent; `reason` lands in the
    `# auto — …` comment so a reviewer can tell the two kinds apart.
    """
    cm = Path(config_dir) / "city_merge.yaml"
    if not merges or not cm.exists():
        return 0

    import yaml
    existing = yaml.safe_load(cm.read_text(encoding="utf-8")) or {}
    new = {k: v for k, v in merges.items() if k not in existing}
    if not new:
        return 0

    lines = []
    if "AUTO-MERGED" not in cm.read_text(encoding="utf-8"):
        lines += ["", "  # ══ AUTO-MERGED (check_city_count.py --auto-merge) ══"]
    for variant, keep in sorted(new.items()):
        lines.append(f'  "{variant}": "{keep}"  # auto — {reason}')

    # The file is CRLF; match it so the append doesn't produce mixed endings.
    eol = "\r\n" if "\r\n" in cm.read_bytes().decode("utf-8") else "\n"
    with cm.open("a", encoding="utf-8", newline="") as f:
        f.write(eol.join(lines) + eol)
    return len(new)


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    import math
    r, (p1, l1), (p2, l2) = 6371.0, a, b
    f1, f2 = math.radians(p1), math.radians(p2)
    h = (math.sin((f2 - f1) / 2) ** 2
         + math.cos(f1) * math.cos(f2) * math.sin(math.radians(l2 - l1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(h))


def looks_like_a_district(city: str, count: int, centroids: dict, counts: Counter,
                          baseline: dict) -> str | None:
    """A new name sitting inside an established city is usually its district.

    'Buiucani' is a sector of Chișinău, 'Tirane' is Tirana spelled without the
    final vowel — neither trips a fold-collision or a name-shape rule, because
    both read as ordinary city names. What gives them away is geography: their
    check-ins land a couple of km from a city that already has orders of
    magnitude more. Reported, never blocking — real settlements do sit next to
    bigger neighbours (Varnița by Bender, Geldrop by Eindhoven).
    """
    here = centroids.get(city)
    if not here:
        return None
    best = None
    for other, there in centroids.items():
        if other == city or other not in baseline:
            continue
        if counts.get(other, 0) < 20 * count:
            continue
        d = _km(here, there)
        if d <= 5.0 and (best is None or d < best[0]):
            best = (d, other)
    if not best:
        return None
    return f"DISTRICT? {best[0]:.1f} km from {best[1]!r} (x{counts[best[1]]}) — a sector or a spelling of it?"


# Spellings that differ only by transliteration school: Belarusian w/ŭ vs
# Russian v, h vs g, kh vs h, y/j vs i, doubled letters.
_SOUND = (("kh", "h"), ("g", "h"), ("y", "i"), ("j", "i"), ("w", "v"), ("ie", "e"),
          ("ia", "a"), ("iu", "u"), ("ts", "c"), ("tz", "c"), ("sh", "s"),
          ("ch", "c"), ("zh", "z"), ("ii", "i"))


def _sound_key(city: str) -> str:
    sys.path.insert(0, str(Path(__file__).parent))
    from gen_country_pages import city_slug
    s = city_slug(city).replace("-", "")
    for a, b in _SOUND:
        s = s.replace(a, b)
    return "".join(c for i, c in enumerate(s) if i == 0 or c != s[i - 1])


def load_twin_allowlist(config_dir: str) -> set[frozenset[str]]:
    """Pairs a human checked and found to be two places (config/city_twins_ok.json)."""
    p = Path(config_dir) / "city_twins_ok.json"
    if not p.exists():
        return set()
    data = json.loads(p.read_text(encoding="utf-8"))
    return {frozenset(pair) for pair in data.get("pairs", []) if len(pair) == 2}


def find_spelling_twins(counts: Counter, centroids: dict,
                        allow: set[frozenset[str]] | None = None) -> list[tuple[str, str, float, float]]:
    """[(smaller, bigger, similarity, km)] for displayed cities that look like
    one place written twice: Zaslawye / Zaslaŭje / Zaslavye, Kalodziščy /
    Kolodishchi. Fold-collision misses them — the letters really differ — so
    this compares transliteration-folded keys and requires the two to be close
    on the map. Same key: within 150 km. Similar key: within 8 km (or 40 km when
    nearly identical). Real neighbours with similar names (Brașov / Râșnov,
    Trușeni / Strășeni) sit below those bars or go in city_twins_ok.json."""
    import difflib
    allow = allow or set()
    keys = {c: _sound_key(c) for c in counts if c in centroids}
    names = sorted(keys)
    out = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if frozenset((a, b)) in allow:
                continue
            d = _km(centroids[a], centroids[b])
            if d > 150:
                continue
            ka, kb = keys[a], keys[b]
            r = 1.0 if ka == kb else difflib.SequenceMatcher(None, ka, kb).ratio()
            if (ka == kb) or (r >= 0.8 and d <= 8) or (r >= 0.86 and d <= 40):
                small, big = sorted((a, b), key=lambda c: (counts[c], c))
                out.append((small, big, r, d))
    return sorted(out, key=lambda t: (-t[2], t[3]))


def judge_added(city: str, count: int, removed: dict[str, int],
                invariant_cities: set[str], canonical_values: set[str],
                shape_patterns: list | None = None,
                centroids: dict | None = None, counts: Counter | None = None,
                baseline: dict | None = None) -> str:
    if city in invariant_cities:
        return "MISS"
    if shape_patterns and is_not_a_city(city, shape_patterns, canonical_values):
        return "NOT-A-CITY (administrative unit / pair / station, needs a city_merge rule)"
    # rename: a removed city carried the same check-in count
    for rc, rn in removed.items():
        if rn == count:
            return f"RENAME? (was {rc!r}, {rn} check-ins)"
    if centroids is not None and counts is not None and baseline is not None:
        verdict = looks_like_a_district(city, count, centroids, counts, baseline)
        if verdict:
            return verdict
    if not city.isascii() and city not in canonical_values:
        return "REVIEW (non-ASCII, not a known canonical)"
    return "new"


def main() -> int:
    # Output carries → / Δ and non-Latin city names; a cp1252 Windows console
    # would raise UnicodeEncodeError mid-report.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--config-dir", default="config")
    ap.add_argument("--backfill", default=None,
                    help="Also count backfill.csv — build.py merges it before "
                         "transform, so the site shows both sets as one city list")
    ap.add_argument("--baseline", help="Path to city_count_baseline.json")
    ap.add_argument("--update-baseline", action="store_true",
                    help="Write the current snapshot to --baseline and exit 0")
    ap.add_argument("--strict", action="store_true",
                    help="Also exit 1 on soft findings (RENAME?/REVIEW added cities)")
    ap.add_argument("--warn-only", action="store_true",
                    help="Report but always exit 0 (non-blocking CI use)")
    ap.add_argument("--auto-merge", action="store_true",
                    help="Self-heal: write fold-collision duplicates into "
                         "config/city_merge.yaml instead of failing on them")
    args = ap.parse_args()

    try:
        import yaml  # noqa: F401  (used transitively; fail early if missing)
    except ImportError:
        print("ERROR: pyyaml required (pip install pyyaml)", file=sys.stderr)
        return 2

    counts, centroids = compute_city_counts(args.csv, args.config_dir, args.backfill)
    _, canonical_values = load_canonical(args.config_dir)
    total_cities = len(counts)
    total_checkins = sum(counts.values())

    # ── update-baseline short-circuit ────────────────────────────────────────
    if args.update_baseline:
        if not args.baseline:
            print("ERROR: --update-baseline requires --baseline", file=sys.stderr)
            return 2
        snapshot = {
            "total_cities": total_cities,
            "total_checkins": total_checkins,
            "counts": dict(sorted(counts.items())),
        }
        Path(args.baseline).write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"Baseline written: {args.baseline} "
              f"({total_cities} cities / {total_checkins} check-ins)")
        return 0

    # ── self-heal (optional) ─────────────────────────────────────────────────
    # Duplicate spellings are mechanically fixable: fold-collision proves the two
    # strings are the same place, so write the mapping and re-run the pipeline.
    # Whatever survives is a real problem worth reporting below.
    if args.auto_merge:
        merges = find_fold_collisions(counts, canonical_values)
        strips = find_prefix_strips(counts, canonical_values,
                                    load_shape_patterns(args.config_dir))
        written = apply_auto_merge(merges, args.config_dir)
        written += apply_auto_merge({k: v for k, v in strips.items() if k not in merges},
                                    args.config_dir, "settlement prefix stripped")
        if written:
            for variant, keep in sorted({**strips, **merges}.items()):
                print(f"AUTO-MERGE: {variant!r} → {keep!r}")
            print(f"Wrote {written} rule(s) to {args.config_dir}/city_merge.yaml")
            counts, centroids = compute_city_counts(args.csv, args.config_dir, args.backfill)
            _, canonical_values = load_canonical(args.config_dir)
            total_cities = len(counts)
            total_checkins = sum(counts.values())
        gho = os.environ.get("GITHUB_OUTPUT")
        if gho:
            with open(gho, "a", encoding="utf-8") as f:
                f.write(f"AUTO_MERGED={written}\n")

    # ── invariant checks (always) ────────────────────────────────────────────
    invariant_hits = find_invariant_hits(counts, canonical_values)
    invariant_cities = {c for c, _ in invariant_hits}
    shape_patterns = load_shape_patterns(args.config_dir)

    # A non-settlement name must be caught even when it was ALREADY displayed:
    # the baseline can predate the mistake, and then it never shows as "added".
    shape_all = sorted((c, n) for c, n in counts.items()
                       if is_not_a_city(c, shape_patterns, canonical_values))

    print(f"Cities displayed: {total_cities}  (from {total_checkins} check-ins)")

    if invariant_hits:
        print(f"\nNORMALIZATION MISS — {len(invariant_hits)} displayed "
              f"city(ies) are encoding/spelling duplicates:")
        for city, reason in sorted(invariant_hits):
            print(f"  {counts[city]:5} × {city!r}  — {reason}")
        print("\nFix: add a mapping to config/city_merge.yaml (NFC key), or check "
              "that transform.py NFC-normalizes this field.")

    # ── baseline diff (optional) ─────────────────────────────────────────────
    verdicts: list[tuple[str, str]] = []
    base_counts: dict[str, int] = {}
    if args.baseline and Path(args.baseline).exists():
        base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        base_counts = base.get("counts", {})
        added = {c: n for c, n in counts.items() if c not in base_counts}
        removed = {c: n for c, n in base_counts.items() if c not in counts}
        delta = total_cities - base.get("total_cities", len(base_counts))

        print(f"\nBaseline: {base.get('total_cities', len(base_counts))} cities "
              f"→ now {total_cities}  (Δ {delta:+d})")
        if added:
            print(f"\n  Added ({len(added)}):")
            for city, n in sorted(added.items(), key=lambda kv: -kv[1]):
                v = judge_added(city, n, removed, invariant_cities,
                                canonical_values, shape_patterns,
                                centroids, counts, base_counts)
                verdicts.append((city, v))
                print(f"    {n:5} × {city!r}  → {v}")
        if removed:
            print(f"\n  Removed ({len(removed)}):")
            for city, n in sorted(removed.items(), key=lambda kv: -kv[1]):
                print(f"    {n:5} × {city!r}")
    elif args.baseline:
        print(f"\n(no baseline at {args.baseline} yet — "
              f"run with --update-baseline to create one)")

    # Split by baseline: a name already displayed when the baseline was taken is
    # existing debt, not a regression, so it reports without failing the run. A
    # name that appeared since is exactly what this check exists to stop.
    shape_new = [(c, n) for c, n in shape_all if c not in base_counts]
    shape_old = [(c, n) for c, n in shape_all if c in base_counts]

    if shape_new:
        print(f"\nNOT A CITY — {len(shape_new)} NEW displayed name(s) are administrative "
              f"units, pairs of places or station labels:")
        for c, n in shape_new:
            print(f"    {n:5} × {c!r}")
        print("\nFix: add a mapping to config/city_merge.yaml. NOTE: a city_fixes.json "
              "value bypasses city_merge (transform.py returns early), so such a value "
              "must be written already-canonical.")
    if shape_old:
        print(f"\nNot-a-city debt — {len(shape_old)} name(s) already in the baseline "
              f"(reported, not blocking):")
        for c, n in shape_old:
            print(f"    {n:5} × {c!r}")

    twins = find_spelling_twins(counts, centroids, load_twin_allowlist(args.config_dir))
    if twins:
        print(f"\nSPELLING TWIN? — {len(twins)} pair(s) of displayed cities look like one "
              f"place in two transliterations (reported, not blocking):")
        for small, big, r, d in twins:
            print(f"    {counts[small]:5} × {small!r} ~ {big!r} (x{counts[big]})  "
                  f"similarity {r:.2f}, {d:.1f} km")
        print("\nFix: a city_merge.yaml rule onto the canonical spelling, or list the "
              "pair in config/city_twins_ok.json when they really are two places.")

    # ── verdict ──────────────────────────────────────────────────────────────
    # HARD: invariant hits (or an added city that trips one). SOFT: RENAME?/REVIEW.
    hard = (bool(invariant_hits) or bool(shape_new)
            or any(v == "MISS" or v.startswith("NOT-A-CITY") for _, v in verdicts))
    soft = (bool(shape_old) or bool(twins)
            or any(v.startswith(("RENAME", "REVIEW", "DISTRICT")) for _, v in verdicts))

    if not hard and not soft:
        print("\nOK — no normalization misses.")
        return 0
    if soft and not hard:
        print("\nReview the soft findings above (not blocking).")
    if args.warn_only:
        print("\n(--warn-only: reporting only, exit 0)")
        return 0
    if hard:
        return 1
    return 1 if args.strict else 0


if __name__ == "__main__":
    sys.exit(main())
