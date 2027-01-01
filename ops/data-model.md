# Data-model invariants

Home eras, trip-name healing, city normalization and late companion tags. Moved out of CLAUDE.md, which keeps the rules in brief.

## Home is a TIMELINE, not a constant

The dataset spans 20 years and home moved. `config/settings.yaml` →
`trip_detection.home_history` declares the eras; `trip_detection.home_city` names the
current/final one:

```yaml
trip_detection:
  home_city: Chișinău          # current era (from the last `until` onward)
  home_history:
    - city: Chișinău
      until: "2012-09-01"      # exclusive, UTC midnight
      venues: [50fbc23ae4b0afd6fe382f57]   # Str. Alecu Russo, 55
    - city: Minsk
      until: "2026-07-29"
```

Each entry names the home for every ts strictly BEFORE its `until`; at/after the last
`until`, `home_city` applies. Runtime shape:
`[(1346457600, 'Chișinău'), (1785283200, 'Minsk')]`.

- **Anything that measures distance from / membership in "home" MUST be era-aware.**
  Resolvers: `metrics.trips._home_at(ts, home_city, home_history)` (reference impl) and
  `metrics.stats.home_at_ts(ts)`, a closure built once over the era centroids. Never read
  `home_city` alone. A single flat centroid scored ~14 years of ordinary Minsk life as a
  permanent 773 km journey (the real Chișinău–Minsk centroid distance) and marked those
  stay-at-home days as nomad days — `nomad_days` read 4125 / 84.6 % instead of the correct
  1694 / 34.7 %. Fixed across three call sites (trip furthest-point KPI, the daily
  `distance_from_home` series feeding `nomad_kpis`, the per-year "farthest reach"
  narrative); pinned by `tests/test_home_eras.py`, whose third test asserts a deliberately
  flat config MISREADS the other era so the bug cannot quietly return.
- **`home_venue_ids` is a UNION across ALL eras**, not per-era. Venue
  `50fbc23ae4b0afd6fe382f57` is load-bearing twice in `trips.py`: as the homecoming target
  of the home-arrival extension, and in the `ends_at_home` guard.
- **Adding an era**: append to `home_history` AND move `home_city` to the new current city;
  the previous final era needs its own `until` row or its years get scored against the
  wrong city.
- `gen_guide.py` resolves home at the latest check-in's moment via `_home_at` (it used to
  read the flat `home_city`); pinned by `tests/test_guide_home_era.py`.

## Trip names self-heal (`config/trip_names.json`)

A trip's name is keyed by its start ts (`_name_ts`), so ANY rule that moves a start
(new departure hub, taxi before the airport, a platform counted as a station) orphans
the key: the hand-written name silently falls back to an auto-name. `scripts/metrics/
trip_names.py:heal_trip_names` runs inside `detect_trips` (before naming) and decides
per orphan key:
- **MIGRATED** — the old start is still a check-in of the trip, or sits ≤24 h before
  its new start, and no other key competes: the name moves to the new key.
- **REMOVED** — no trip at that time any more, the covering trip is already named, or
  a competing key explained the shift better ("superseded").
- **SUSPICIOUS** — shift >24 h, two named trips now one (merge), or an unexplained
  shift: the key is KEPT untouched and reported. Never guess a name onto a trip.
The same build renders the healed names. `build.py --trip-names-healed-out PATH` also
writes the heal-only file (no auto-added names) and emits `TRIP_NAMES_HEALED` /
`TRIP_NAMES_SUSPICIOUS`; `update-dashboard.yml` commits it ("Commit healed trip
names") and raises a `::warning::` on suspicious keys. Tests:
`tests/test_trip_names_heal.py`.
NOT healed: `trip_exclude.json` / `trip_tags.json` / `trip_start|end_overrides.json` are
keyed by start ts too. To audit an exclude key, build once without it and see whether a
trip appears (the dead `1767065128` — no effect either way — was removed 2026-10-13).
**Contained trips are dropped automatically** (`trips._drop_contained_trips`): a home-city
check-in mid-trip (a forest on the way back geotagged "Minsk") splits the raw sequence,
the first part's arrival extension swallows the second, and the second used to survive
as its own trip — the same check-ins shown twice. That was 21.10.2018 "Zaslawye,
Belarus" inside the Veloby bike trip, hidden by hand with exclude key `1540131430`,
removed 2026-10-13 as redundant (build identical with and without it).
Auto-name icon (`build._infer_icon`): ✈️ only for a REAL flight
(`metrics.flown`, below), otherwise the first/last-5 hub probe.

**Flights** (`metrics/flown.py`, user rule 2026-12-29: exactly the diary's, no others).
`mark_flown` sets `flown` on the check-in each flight of `flights.csv` ended at: the stretch
within a day of it whose ends lie nearest to its two airports. Everything that shows a flight
reads those marks: transport modes and CO₂ (count and km from the diary itself), trip map and
feed icons, the ✈️ in trip names, land borders. Speed and airport categories never make one.
A stretch from a "Plane" check-in counts only where the diary is silent: after its last flight
(weekly fetch) or with no diary at all (swarm-journal). Checked by `check_consistency` "flights".
The flight shown ON an airport check-in is `flights.match_to_checkins`: it left from or landed at
that very airport (40 km), nearest in local time, within 12 h; so a gate shows the flight that boards.

## City normalization pipeline (priority order)

0. `venue_fixes.json` — per-venue_id `{city, country}` override (HIGHEST priority).
   One entry pins a venue's city/country for **all past + future** check-ins.
   It may also carry `lat` + `lng`: the exact point. Foursquare's API blurs every
   "Home (private)" venue to the centre of an S2 level-13 cell (~1 km square,
   `location.isFuzzed`), for the owner too, though the Swarm app shows the real spot.
   On 2026-12-28 all such venues with a house number got their building's point from
   OpenStreetMap; a new private home needs its own entry. `--fix-city-country` (it also refreshes the `venues` table that search reads) carries
   the points to D1.
1. `country_fixes.json` — per-ts country override.
2. `city_fixes.json` — per-ts city override.
   Then `districts.json` (shared by both sites): hand-drawn outlines on the edge of a city, tried
   top to bottom (`transform.place_district`). A check-in inside takes that town. Vehicles are
   skipped, the two files above win. Since 2027-01-01: Novaya Borovaya (a quarter of the village of
   Kopishche, shown by its own name) and Kopishche (the rest, with the Lopatina street houses). The
   other villages around Minsk (Borovlyany, Kolodishchi, Zhdanovichy, Borovaya) are cities of their
   own too, no longer merged into Minsk.
   They still count as home while Minsk is home: `home_area` in `districts.json` (by town) or in a
   `venue_fixes.json` entry (by venue) marks the row, and everything that asks "home or away" reads
   `metrics.trips.home_area(row)`, never `city`. Without it an evening in Novaya Borovaya became a trip.
3. `city_merge.yaml` — raw→canonical string map for non-blank rows.
4. `fill_city_inferred.py` — centroid Haversine match for blank rows; sets `city_inferred=1` in D1.

Note: `city_fixes.json` is applied **only by unix-ts** in `transform.py`. The
~1.6k 24-char-hex keys in it are `checkin_id`s used **only** by
`check_city_drift.py` to suppress already-reviewed rows — they are NOT applied as
overrides at build. To override a single venue use `venue_fixes.json` (by
venue_id); to override a single check-in use a ts key in `city_fixes.json`.
`check_city_drift.py` is a **manual diagnostic — no workflow invokes it**; the CI
gate is `check_city_count.py` (see below).

`config/city_canonical.yaml` is the single source of truth for blank-row recovery:
`canonical_map` (raw→canonical), `valid_canonical` (whitelist), `large_canonical`
(km-bucket override), `thresholds`, `skip_set`, `skip_patterns`.
`scripts/check_city_config.py` is a CI gate verifying canonical_map values and
thresholds keys all exist in `valid_canonical`, city_fixes.json keys are
numeric ts or 24-char hex ids, venue_fixes.json keys are 24-char hex with a
non-empty city/country, and companion_fixes.json keys are 24-char hex check-in
ids setting at least one companion column (see "Late companion tags" below).

### City NFC normalization + count-drift gate

- `transform.py` NFC-normalizes every `city` value (and writes it back to the row)
  **before** any string-keyed rule runs. Foursquare sometimes returns diacritic
  city names in NFD (decomposed base char + combining mark, e.g. "Sóc Sơn" as
  `o`+U+0323); NFD strings byte-mismatch the NFC keys in `city_merge.yaml`, so
  without this they bypass EVERY rule and resurface as phantom single-count cities.
  CJK has no NFC/NFD variance — a missing CJK mapping is a plain `city_merge` gap
  (e.g. traditional `北京市海淀區` needed its own entry alongside simplified `区`).
- `scripts/check_city_count.py` runs the real transform pipeline and compares the
  distinct normalized {city:count} set to `config/city_count_baseline.json`.
  **Pass `--backfill` — the site's city list is checkins.csv AND backfill.csv.**
  `build.py` merges the reconstructed rows before `apply_transforms`, so they reach the
  display through the same normalisation; checking checkins.csv alone under-reports the
  count and cannot see a duplicate that lives only in the backfill (`Затока` sitting next
  to `Zatoka`). Both CI callers pass it, and the baseline counts the merged set.
  HARD-fails (exit 1) on invariant bugs — a displayed city that is non-NFC or
  a fold-collision (two spellings/encodings of one place) — and on a NEW displayed
  name that is not a settlement at all: an administrative unit, a pair of places or
  a station label (`Antwerp Province`, `РФ / РБ`, `Sejny - Lazdijai`,
  `stancyja Hudahaj`). That shape check reuses `city_canonical.yaml: skip_patterns`
  so there is one source of truth, and it exempts names that are TARGETS of a
  city_merge mapping — the house style deliberately keeps `Smolensk Region` when a
  check-in genuinely happened in the region, and real names can carry an odd shape
  (`Biel/Bienne`). A non-settlement already present in the baseline reports as debt
  without blocking, so the gate guards against regressions rather than failing on
  history. **This check exists because `city_fixes.json` bypasses `city_merge`**:
  `transform.py` sets the city from it and returns early, so a raw value written
  there reaches the display verbatim and no other rule sees it. SOFT findings (exit 0,
  reported): an added city that count-pairs with a removed one (`RENAME?`, likely a
  Foursquare city rename that now needs a mapping) or a non-ASCII non-canonical
  addition (`REVIEW`), or a new name whose check-ins land within 5 km of an established
  city holding 20x more of them (`DISTRICT?`). That last one is pure geography and
  exists because a district reads as an ordinary city name: `Buiucani` is a sector of
  Chișinău and `Tirane` is Tirana without the final vowel — neither trips a
  fold-collision or a shape rule, and the plain `new` verdict printed nothing at all.
  It stays soft on purpose: a sweep over the whole set gave 10 hits, 8 of them real
  neighbouring settlements (Varnița by Bender, Geldrop by Eindhoven, Maltese Pietà and
  Swieqi). `--strict` makes SOFT block too; `--warn-only` never blocks.
  The fold key strips case, apostrophe variants **and diacritics**, so an ASCII
  spelling collides with its accented twin (`Dusseldorf` vs `Düsseldorf`) — without
  that they passed as two separate cities.
  `--auto-merge` is the **self-heal**: each fold-collision is appended to
  `config/city_merge.yaml` (`variant: keeper`, keeper = canonical/highest-count,
  ties toward the accented form) instead of failing the run, the counts are
  recomputed, and `AUTO_MERGED=<n>` is emitted so CI commits the file. Only
  provably-same-place spellings qualify, so it can never merge two real cities.
  It also heals a **settlement-type prefix** (`д. `, `аг. `, `п. `, `деревня `, …):
  `"д. Чернещино"` → `"Чернещино"` (or the existing city its bare name folds to),
  written as `# auto — settlement prefix stripped`. Skipped when canonical vouches
  for the prefixed form or the bare name is itself a NOT-A-CITY shape. Before this,
  one Belarusian village check-in (Dec 2026) blocked every deploy until a manual rule.
  A gate failure that self-heal cannot fix pages Telegram at once from both
  workflows (dashboard: `Alert on repeated failure` short-circuits on
  `steps.city_gate`; recheck: `Alert on failure`).
  The heal lands *after* the build, so a merged spelling first shows up in the
  next hourly rebuild. Both `update-dashboard.yml` (step 7a-bis/7a-ter) and
  `recheck-enrich.yml` (7b/7b-bis) run it this way, after HTML validate, before D1
  sync. **Refresh the baseline after an intentional city-set change** and commit it:
  `python scripts/check_city_count.py --csv private-data/checkins.csv --baseline
  config/city_count_baseline.json --update-baseline`.

### Gateway check-in rule (border crossings, airports)

Border/airport check-ins are "gateways" — Foursquare often tags them with a city
or country from the *wrong* side (e.g. "Belarus-Poland Border Crossing" comes back
`city=Terespol` (PL) but `country=Belarus`). Standard rule:

- **Assign each gateway venue to the PHYSICAL side it sits on** (decide by its
  coordinates), then let the trip's own sequence of distinct posts show the
  direction. Do **not** try to attribute a crossing to "the side you enter": a
  per-venue fix is one venue_id → one fixed city/country applied to *every*
  check-in both ways, so it cannot know travel direction. Tagging by direction
  would also double up (entering Belarus you'd get the crossing *and* the first
  Belarusian post both as Brest) and would be wrong on the return trip.
- Example (Terespol↔Brest on the Bug, three venues west→east): `Terespol Border
  Crossing` (lng 23.644) → Terespol, Poland; `Belarus-Poland Border Crossing`
  (lng 23.653, mid-river/on the line) → Terespol, Poland (tie on the line, pinned
  to PL so PL↔BY reads as one clean transition in both directions and never
  doubles the real Brest post); `Пункт пропуска «Брест»` (lng 23.660) → Brest,
  Belarus.
- Implement each gateway as a **single `venue_fixes.json` entry** (by venue_id), so
  every historical and future check-in at that venue is consistent automatically —
  do **not** add per-ts entries per trip.
- Transit points *between* gateways (motorway/rest-area venues with blank city)
  would otherwise snap to the nearest big-city centroid (≤90 km in
  `transform.build_blank_city_resolver`). Pin them to the nearest real town with a
  per-ts `city_fixes.json` entry (these venues span a whole road, so a venue_id
  rule would be wrong).
- "Physical side" can come from the timestamps when Foursquare's pin is wrong:
  `Славечна (Белорусская граница)` sits 100 m from the Ukrainian Vystupovychi post
  with country Україна, but it is always 30 min after Vystupovychi towards Minsk
  and 30 min before it towards Chișinău, so it is pinned Slavechna, Belarus.
- One exception to "no per-ts entries": `Українсько-Білоруський Кордонний Пункт`
  (4ecfff65…) is checked in BETWEEN the two posts, so it takes the side you are
  leaving (user decision 2026-11-16) via per-ts `country_fixes` + `city_fixes`,
  and has no venue pin (a pin would beat both).
- Since 2026-11-16 every border post in the data has a pin (border audit). The
  Romanian side of Albița–Leușeni is Albița (it used to merge into the Moldovan
  village Leușeni).

### Blank-city recovery loop
```bash
python scripts/analyze_blanks.py > C:/tmp/blanks_output.txt
python scripts/extract_blank_fixes.py > C:/tmp/blank_fixes.txt
python scripts/apply_blank_fixes.py
python scripts/check_city_config.py
```
To accept a new raw nearest-city name, add it to `canonical_map` in
`city_canonical.yaml` — do not edit `extract_blank_fixes.py`.

## Late companion tags (`config/companion_fixes.json`)

Swarm lets a friend be tagged onto a check-in **after** we already snapshotted it,
and **no fetch path ever re-reads `with`/`shout` for a row we already hold**:

- the hourly `fetch_checkins.py` is append-only (`added = [r for r in new_rows if
  row_key(r) not in existing_keys]`) — existing rows are never refreshed;
- `--recheck-recent-hours` only runs `enrich_overlaps`, which reads the `overlaps`
  field. **A `with` tag is a different field from an `overlaps` record** — a friend
  who was *tagged* but did not check in separately produces no overlap at all, so
  no recheck window (48 h or 4 weeks) can ever recover them;
- the monthly `archive-checkins.yml` `--full` re-fetch **replaces** each existing
  row with the API version (`fetch_checkins.py:511`), carrying over only
  `overlaps_*`. So hand-editing `checkins.csv` is silently undone next month.

`config/companion_fixes.json` is the durable fix — a per-`checkin_id` override
applied in `transform.apply_transforms()`, i.e. at the chokepoint both `build.py`
and `sync_to_d1.py` run rows through. `checkins.csv` stays a faithful API mirror
with nothing to preserve across a re-fetch.

```json
{ "6a78cbfb0ed66f3afd084001": { "with_name": "Ghennadi Rips", "with_id": "1416805649" } }
```

- Recognised fields: `with_name`, `with_id`, `overlaps_name`, `overlaps_id`
  (`transform.COMPANION_FIX_FIELDS`). Comma-separate for several people, keeping
  name and id order aligned. Only **non-empty** values override, so a partial entry
  can't blank a real value. Keys starting with `_` are ignored (comments).
- **Removing a mistaken tag:** `"remove_ids": "494921984"` drops those user ids
  (comma-separated) from the row's `with_*` and `overlaps_*` lists after the
  overrides, keeping names and ids aligned (`transform.remove_companions`; a list
  whose name/id counts differ is left alone; an emptied `overlaps_id` keeps the
  `-` sentinel). `"shout": ""` hides the shout (any string replaces it; applied
  whenever the key is present, even empty — e.g. the "with X" text of a mistaken
  tag). The same D1 reconcile pushes both (it compares `shout` too).
- Applied **before** the `venue_fixes` branch in the row loop — that branch
  `continue`s once it sets a city, which would otherwise skip the companion fix on
  any venue carrying a city override.
- **D1 needs its own reconcile.** The check-in sync is append-only
  (`INSERT OR IGNORE`), so a row already in D1 keeps whatever it was first inserted
  with and `/api/feed` would never show the companion. `sync_to_d1.py` therefore
  runs an **always-on, un-windowed** companion-fixes pass (unlike the 48 h
  `--fix-overlaps-hours`): one `SELECT` over the handful of ids + targeted
  `UPDATE`s. Cheap, idempotent, self-healing — it also repairs a row reset by a
  force resync or the wrangler bulk-dump path. It deliberately does **not** set
  `changed` (checkins carry no FTS index).
- `check_city_config.py` validates the file (24-char hex keys, at least one known
  field, trimmed non-empty strings, matching `with_name`/`with_id` counts) — a
  typo'd key would otherwise silently match nothing.
- Coverage: `tests/test_transform.py::TestCompanionFixes` (incl. a test that the
  shipped config itself loads and validates).

## Rented flats group as lodging (`transform.pin_rentals`)

Foursquare files every flat as "Apartment or Condo" (Home & Office). build.py
groups one as "Vacation Rental" (Hotels & Lodging / Accommodation) only when all
three hold: it is in a country that was never home (`home_countries` over every
home era), its check-ins span two or more days, and they form ONE visit (no gap
over 14 days). A flat revisited on another trip is a friend's home; a one-day
check-in is a call or a famous building. Display keeps Foursquare's category. A
`venue_category_fixes.json` pin always wins — pin a friend's flat abroad to
"Apartment or Condo" when the rule gets one wrong.

## Pedestrian zones, monasteries, shots bars (groups)

Foursquare's "Pedestrian Plaza" covers streets, squares, promenades and small parks alike
(owner's decision, 2026-12-27): the category groups as Streets & Roads, and a real square,
a waterfront promenade or a small park gets a `venue_category_fixes.json` pin ("Plaza",
"Waterfront", "Park"). Monastery groups with Churches & Mosques. Every "Naliv" is pinned to
"Dive Bar" (the shots group); lidbeer вінны бар stays with the bars.

Same kind of place, same group (2026-12-28), each venue pinned: passport control inside an airport
is Airports ("Airport Service"), while land and rail checkpoints stay Border Crossings; monuments and
eternal flames are "Monument" even when Foursquare says Historic Site (ruins and ancient sites stay);
road interchanges are Streets & Roads, not Bridges; big wheels are Games & Entertainment; minibus and
coach lines are Public Transit, app cars and lifts are Taxis. "Bike Rental" as a category is Personal
Services. Also: working churches and mosques are Churches & Mosques even when Foursquare says Historic
Site, but madrasas and mausoleums are Historic Sites; squares, streets, fountains, embankments and
districts go to their own groups; cable cars and gondolas are Public Transit ("Cable Car"), as are
ticket offices and luggage rooms of stations; skyscrapers and power plants are Home & Office;
sanatoriums are Health; telecom operators are Electronics & Phones; printing and copying is Personal
Services. A new venue of these kinds needs its own pin.

## One number, one rule on every page

The same counter is shown on several pages; each has ONE definition (2026-12-24,
`tests/test_same_numbers.py`):

- **Date, month, year of a check-in**: local time at the place, `metrics.localtime`
  (`row_local`, `local_dt`; `wall_ts` for pages that format in the browser). Never
  `datetime.fromtimestamp(ts, utc)` for something a reader sees. Feed month index and
  route shards stay UTC: they are storage keys.
- **Days in a country / city**: the "By Days" rules below, also on country and city pages.
- **Farthest from home**: the single farthest check-in (`daily_max_km` in the stats).
- **Shout**: text left after companion tags are cut off (`metrics.shouts.shout_text`).
- **New countries**: `stats_data["new_country_by_year"]` (honours
  `new_country_year_overrides`).
- **City / country of a tip**: those of the check-ins at the venue
  (`gen_tips.place_from_checkins`).

"Days away" (days with a check-in over 50 km from home) and trip days, and the records
board (Swarm check-ins only, no reconstructed ones) measure different things on purpose;
their labels say so.

**Automatic check.** `scripts/check_consistency.py` is the last pass of `build.py`: it recounts
countries, cities, years, trips, shouts, companions, photos and the places of tips/ratings from the
check-ins, compares them with the finished pages and writes `consistency.json`. A difference is a
warning, never a failed build. In `update-dashboard.yml` the step "Report counters that differ"
compares that file with the copy online and sends only what is new or fixed to the private Telegram
chat; it watches swarm-journal's published file too. Locally:
`python scripts/check_consistency.py --site _site --data $DATA`. A page that shows a shared counter
in a new place gets a check in `CHECKS`.

## Days in a country / city (index "By Days")

A day counts for a city and its country only when a check-in that day shows you were
really there (`metrics.stats.day_anchors`). It does not count when the only check-ins
are passing through:
- airport transfers (any `*Airport*` category, baggage claim, duty free);
- border posts (`Border Crossing`, plus border venues filed under other categories in
  `config/day_skip_venues.json`, shared with swarm-journal);
- vehicles (train, bus line, ferry, plane, taxi, moving target);
- whole-area check-ins (country, state, city, town, village);
- a bridge, fuel stop, toll booth or road on its own.

A rail or bus station still counts: you got off or stood there (Terespol by train yes,
Terespol by bus no). Reconstructed rf rows keep their area-level days.

Exception, inside a stay (`metrics.stats.stay_anchors`): a road, trolleybus, taxi,
village or town check-in counts when the real check-ins before AND after it (each within
a week) are in the same country, so you were not crossing anywhere (a street in Minsk on
a quiet day, a village day trip). Borders, airports, planes and whole-country check-ins
never qualify. Audit of 2026-11-13: it brought back 4 home days, nothing else.

A whole-country check-in ("Lithuania", "Belarus") has the country's centre for coordinates,
so it is never placed by them (`transform.place_country_pins`, user rule 2026-12-25):
1. made within 6 h of entering the country → the point of entry: the first check-in on
   this side (border post, airport). Vehicles (Plane, Train, Bus Line) do not count;
2. no check-in on this side yet → the settlement across from the post you left
   (`config/border_sides.json`, by venue id or `City|Country`; shared by both sites);
3. later than that → the city you were in (previous check-in in the country, else the next).

It applies to every such check-in Foursquare gives no city for, on both sites. A ts key in
`city_fixes.json` still wins — keep those for real exceptions only.

The check-in's POINT moves together with the city (user rule 2026-12-29): to the check-in the
city came from, or to the post you left in case 2. `transform.place_area_points` does the same
for regions (`State`, `County`, `States and Municipalities`): the real check-in nearest in time
within 6 h; a region takes that check-in's CITY too ("Transilvania" in Bran is Bran) unless
`city_fixes`/`venue_fixes` name one. `[geo_pinned]` rows keep their own point. Nobody around → `no_point`. "Fix
city/country in D1" carries the moved points (`sync_to_d1.area_point_updates`).

### Kilometres (`metrics/distance.py`)

Total, per-year and per-trip km are measured between `km_rows(rows)`: every check-in except
accidental ones, `no_point` ones, and impossible jumps (a sea, a lake or a mis-pinned venue more
than 20 km from both neighbours, there and back above 250 km/h within 3 h). Only the km skip them.

**Accidental check-ins** (`config/accidental_checkins.json`, `checkin_id` → note, per site):
checked in without being there. They stay in every list, count, city and map, carry the mark
"✳ accidental check-in" (feed, trips, venue page), and only the km skip them.

It ("Russia" from the Minsk–Moscow train) never carries a city of
another country (`transform.drop_foreign_city_on_country_rows`): the city goes blank, the
country stays. "Another country" = no real check-in puts that city in this country, so a
border twin (Sculeni) keeps its name on both sides.

A vehicle without a Foursquare city = the city it left: from 2027-01-01 by itself
(`transform.board_vehicles`: the last check-in within 6 hours, same country), before that by hand
(`city_fixes.json` by ts, 2026-12-29). In `backfill.csv` write the city of departure into the row.

By hand, same idea: a sea,
river, national park or long road = the nearest check-in in time. An island, cape or bay with no
city = the nearest village (`venue_fixes.json`); an area name is never a city ("Olkhon Island",
"Krakatau", "Selat Sunda" are gone).

Two guards against a city being named from far away (review of 2026-11-13):
- **Generic merge names** (`transform.GENERIC_CITY_NAMES`: Downtown, Centre, Old Town…)
  merge only within `GENERIC_MERGE_KM` (50 km) of a real check-in of the target city;
  otherwise the row is treated as blank and inferred. `"Downtown": "Cairo"` had turned
  downtown Alexandria into Cairo.
- **Blank-city inference** still trusts the reviewed points of
  `city_merge_normalized_review.csv`. A city the review never saw (Liège, Eindhoven,
  Amsterdam) wins only where no reviewed point lies within 15 km AND a real check-in of
  that city is within 3 km (`live_city_points`). A plain nearest-real-check-in rule was
  tried and rejected: Foursquare labels many Minsk suburbs "Minsk" (Minsk Sea beaches,
  Сеница), and unreviewed suburbs pulled Minsk districts away.
- **Keeping the review table fresh**: `scripts/refresh_city_review.py --write` appends one
  point (median of the real check-ins, `review` = `AUTO_ADDED`) for every city with ≥2 real
  check-ins that the table lacks AND that has no reviewed point within 15 km. Closer ones
  are suburbs (Valeryanovo, Pryluky) and stay with the live rule above — adding them pulled
  33 Minsk rows away. First run 2026-11-14: 80 cities (all of Tajikistan, Khiva, Urgench,
  Amsterdam, Liège, Bologna…), 21 rows changed. The monthly `audit_report.py` lists cities
  that need it again.

A check-in made from across a border goes to `venue_fixes.json`, pinned to the side it
was made from: Ağrı Dağı seen from Khor Virap → Armenia. Check-ins ≠ days, so a lower
count is expected.

## Venues between two countries (`config/straddle_venues.json`): By Days only

A bridge over a border river, a point on the line or in the neutral zone has no
single physical side. Border posts do have one and stay in `venue_fixes.json`.

Such a venue lists its two sides, `{country: city}`. For the index "By Days" count
ONLY, each check-in there counts for the side you were on before it: the country
of the previous check-in within 12 h, with other straddle venues skipped.
- Romanian check-ins before the Eiffel Bridge (then Moldovan ones) → Romania.
- The other way round → Moldova.

With no earlier check-in, it counts for the side opposite the next one.

`transform.straddle_sides` returns these sides without touching the rows. The feed,
D1, the city gate and every other stat keep the venue's own (venue_fixes /
Foursquare) side.

## Places without a city of their own (2027-01-01)

A whole country, and a road / train / ferry / lake / region (`transform.WIDE_CATEGORIES`) checked in
from several towns, is one place no city owns (`transform.cityless`). Lists of places use
`transform.venue_city(r)`, never `r["city"]`; the check-ins keep their town, so the counters of cities
and countries, the km, the trips and the entries do not change. Border posts are not in the set: two
cities there are two sides. Pages show a reference city in yellow (`placeCity()` from
`closed_marks.py`, data from `near_city.py`): the capital, or the big city nearby from
`config/near_city.json` (per site), else the best-known city of its check-ins.
