# Data pipelines and bots

Detailed notes for the fetchers, Telegram bots, pre-2012 backfill, travel atlas and photo tools. Moved out of CLAUDE.md to keep it short; CLAUDE.md keeps the one-line summaries and commands.

## Fetch flights (FlightRadar24 diary)
No FR24 API. `fetch_flights.py` logs in with `FR24_LOGIN=email:password` (plain
JSON login, no CAPTCHA), does the `my.flightradar24.com` SSO handshake, and
downloads the diary CSV from `/public-scripts/export`. Login mints a fresh
session each run — nothing to expire. `FR24_COOKIE` (full `Cookie:` header) is a
fallback used only when `FR24_LOGIN` is unset. Exit 0 valid / 2 auth-invalid /
1 transient; prints `COOKIE_VALID=` / `CHANGED=`. Runs weekly in CI
(`fr24-flights.yml`, Sun 05:00 UTC) and commits `flights.csv` to the data repo.
```bash
export FR24_LOGIN='email@example.com:password'
python scripts/fetch_flights.py --out C:/Users/toouur/Documents/GitHub/foursquare-data/flights.csv
python scripts/fetch_flights.py --check   # probe auth, no write
```

## Fetch Vivino ratings (no login)
`fetch_vivino.py` mirrors the PUBLIC profile (user id 39350853, `visibility: all`) from
`api.vivino.com/users/<id>/activities` (`limit=50`, `start_from=<last activity id>`; ~17
requests for ~800 ratings) into `vivino_ratings.json` in the data repo, one rating per line.
Each "reviewed user-vintage" is one rating, with BOTH `scanned_at` and `rated_at` (the CSV
export has the scan date only, and none for 62 wines). The same wine rated on several days is
several ratings — what looked like duplicates in the CSV. The whole feed is re-walked weekly
(`vivino.yml`, Sun 07:15 UTC, 8th data-repo writer); a walk >10 % smaller than the file is an
API failure (exit 1, nothing written). `culture_sources.load_vivino_any` prefers the JSON over
`full_wine_list.csv`.

## Fetch IMDb ratings (session cookie)
IMDb has no public API, its pages sit behind AWS WAF and login is Amazon (CAPTCHA/OTP), so a
password login from CI is not attempted. `fetch_imdb.py` reads the user's own ratings list
(`/user/p.yx6kaorazm2bqhp4nwbhqrqsni/ratings/?sort=date_added,desc`) with the browser session
cookie — secret `IMDB_COOKIE`, the whole `Cookie:` header of a logged-in imdb.com request. The
page is Next.js; items are found inside `__NEXT_DATA__` by content (a `tt…` id + a 1..10 user
rating), since the shape is undocumented. Newest first, so the first page catches what is new;
`imdb_ratings.json` (one rating per line) is merged over the one-off `imdb_export.csv` by
`culture_sources.load_imdb_any` (the page wins per title). `imdb.yml`: weekly Sun 07:30 UTC, 9th
data-repo writer; a manual dispatch defaults to `probe` — page SHAPE only (key paths, counts, no
titles) as `::notice` annotations, readable without run logs. Exit 2 = cookie refused / WAF
challenge → the job fails so the secret gets refreshed.
```bash
IMDB_COOKIE='…' python scripts/fetch_imdb.py --out $DATA/imdb_ratings.json --probe
```
```bash
python scripts/fetch_vivino.py --out $DATA/vivino_ratings.json
```

## Fetch Foursquare lists
`fetch_lists.py` → `lists.json` (`fetch-lists.yml`, weekly Sun 08:20 UTC, then D1 and a
deploy). It reads the directory of lists and re-reads only those whose `updatedAt` or place
count moved (a place can vanish without `updatedAt` moving); the `full` input reads them all
(~330 calls). A short answer never shrinks the file: an incomplete directory stops the run,
a list that did not load keeps its places and its old marks, is read again next time, and
the run ends red. What left a list: diff `lists.json` between two data-repo commits.

## Fetch Last.fm scrobbles (per-year "year in sound")
**Not updating since 2026-12-01**: Last.fm closed the read API to free keys and
`user.getRecentTracks` answers error 33 "Pro Required". The last scrobbles are from
2026-11-29. Error 33 exits 2, so the weekly run is red until a new source is chosen.

No CSV export — pulls `user.getRecentTracks` with `LASTFM_API_KEY`. Two-file model:
`lastfm_state.json` (full per-year artist→plays counters + month histogram + `last_ts`
watermark, ~700KB incremental cache) and `lastfm_years.json` (compact derived per-year
`{scrobbles, top_artist:{name,plays}, months:[12]}`, ~3KB, the build input). Each run
fetches only scrobbles after `last_ts` and folds them in. Exit 0 ok / 2 key-invalid /
1 transient; prints `KEY_VALID=` / `CHANGED=`. Runs weekly in CI (`lastfm.yml`, Sun
06:00 UTC, honors `UPDATES_PAUSED`, 5th data-repo writer with the BUG-014 rebase loop)
and commits both files to the data repo. `build.py` auto-discovers `lastfm_years.json`
next to `checkins.csv` and threads it to `gen_year_pages.build_page(music_by_year=...)`.

**Raw layer** (`--scrobbles-dir lastfm/`, for the cultural chronicle): every scrobble as
a TSV line `ts artist track album` (UTC seconds) in `lastfm/scrobbles_<YYYY>.tsv`, sorted;
only `\t \r \n` inside a field become spaces — names are otherwise byte-exact, files are
written with `\n` even on Windows. **Repeats are kept**: Last.fm does store the same track
twice in the same second and counts both (deduping on `(ts, artist, track)` lost 4 such
plays in 2018/2020 on the first seed). **Every run re-reads the last 14 days** before the
newest scrobble on disk and replaces that window (multiset) with the API's answer:
devices sync offline plays late with their ORIGINAL timestamp, which a "newer than the
watermark" fetch never sees — the first seed (2026-10-24) found 5 such 2026 plays the
weekly runs had missed. `LATE_SCROBBLES=` counts them; a window reply more than 10 %
smaller than what is on disk is a transient failure (`WINDOW_SHRANK`, exit 1, nothing
written). Once the raw layer exists the year state + `lastfm_years.json` are **rebuilt from
it** every run, so they cannot drift. An empty dir, or the workflow's `reseed` input
(`--reseed-raw`), walks the whole history (~1400 pages, 15-25 min; `timeout-minutes: 90`).
`to` is pinned at walk start — without it a scrobble arriving mid-walk shifts every later
page by a row. `FETCH_TOTAL_MISMATCH` compares rows with the API's `total`.
```bash
export LASTFM_API_KEY=...
# One-off bootstrap from a full local export (no key needed):
python scripts/fetch_lastfm.py --bootstrap path/to/all_scrobbles_api.json \
  --out   C:/Users/toouur/Documents/GitHub/foursquare-data/lastfm_years.json \
  --state C:/Users/toouur/Documents/GitHub/foursquare-data/lastfm_state.json
# Weekly incremental:
python scripts/fetch_lastfm.py --user TOOUUR \
  --out   C:/Users/toouur/Documents/GitHub/foursquare-data/lastfm_years.json \
  --state C:/Users/toouur/Documents/GitHub/foursquare-data/lastfm_state.json
python scripts/fetch_lastfm.py --user TOOUUR --check   # probe key, no write
```

## Telegram "on this day" story (daily)
`telegram_on_this_day.py` posts every earlier year that has check-ins on today's date
(local date per check-in; "today" in `Europe/Chisinau`). Each year is headed 🏠 home or
✈️ travel (era-aware `_home_at`) with its weather from the Open-Meteo archive (no key),
then lists EVERY check-in with its local time; companions and shout sit inline on the
check-in they belong to. Venue names are shown exactly as checked in, "Home
(private)" venues included. On top sits a narrative: Claude
writes it via the API when `ANTHROPIC_API_KEY` (repo secret) is set; else via the Claude Code CLI
(`claude -p`, prompt over stdin) when `CLAUDE_CODE_OAUTH_TOKEN` is set — a Pro/Max
subscription token from `claude setup-token`, no API billing; the workflow installs
`@anthropic-ai/claude-code` only when that secret exists. Models climb a ladder
(`scripts/llm_ladder.py`, idea from HookahSwarm's threads-auto.yml): the story starts on
Sonnet, the echo and digest on Haiku; a failed call (overload, quota, CLI error) or a text
that fails `llm_ladder.check` (length far off the asked range, too many emoji, markdown,
refusal/meta talk, leaked JSON) goes to the next model up, the rejection reasons appended to
the prompt — Sonnet, then Opus. Override per task with repo variables
`ANTHROPIC_MODELS_STORY` / `_ECHO` / `_DIGEST` (comma list; `ANTHROPIC_MODEL` puts one
model first). The stored story's `source` names the model (`claude-cli:claude-opus-5-5`).
Only when every rung fails does a template write the text. Text splits into several
messages under Telegram's 4096-char limit (a long year continues with a "(cont.)"
head); then one photo album per year (≤10, `sendMediaGroup`) from photos.json.
Weather, Claude and photos fail soft; only a failed `sendMessage` exits 1. Runs daily
in CI (`telegram-on-this-day.yml`, 06:00 UTC, honours `UPDATES_PAUSED`),
using the existing `TELEGRAM_BOT_TOKEN`; it posts to `TELEGRAM_OTD_CHAT_ID` when set (e.g. a
channel with the bot as admin), else to the alerts chat `TELEGRAM_CHAT_ID`.
**Stories are drafts kept forever** in `otd_stories.json` in the data repo
(`--stories`; `{"YYYY-MM-DD": {story, source, created}}`, never pruned): after a
successful send a Claude story is stored under its date, and any rerun for that date
reuses the stored text instead of writing a new one — edit an entry's `story` by hand to
change what a rerun posts. `--regenerate` (workflow input `regenerate`) writes and stores
a fresh one. Template stories, dry runs and failed sends are never stored. The check-in
list, weather and photos are always rebuilt. The workflow commits the file, which makes it
the 6th data-repo writer (BUG-014 rebase loop).
Tests: `tests/test_telegram_on_this_day.py`.
```bash
python scripts/telegram_on_this_day.py --csv C:/Users/toouur/Documents/GitHub/foursquare-data/checkins.csv \
  --photos C:/Users/toouur/Documents/GitHub/foursquare-data/photos.json \
  --pix-url "https://pub-5514667a5da04a75986022e39efc7118.r2.dev/pix" --dry-run [--date 2026-10-18]
```

## Telegram check-in echo (instant + morning digest)
`telegram_checkin_echo.py` tells EVERY new real check-in's story against all history before
it (checkins.csv + backfill.csv, same transforms): a repeat gets `visit` (visit number, first
visit, `recent_visits`, days since last, who you were here with before), a new place gets
`new_venue` (its rank in the category, the previous place of that kind, same-name chain
count). There is **no threshold**: labels — `new_country`, `new_city`, `city_back` (≥1 year
away from the city), `comeback`/`comeback_long` (≥1/≥5 years since the venue),
`milestone`/`milestone_big` (10/25 · 50/100/250/500/1000th visit), `total` (every 1000th) —
only colour the text and decide what the digest lists. Home (private) and reconstructed rows
are never told; `PASS_THROUGH` categories (Road, Bus Line, Taxi, …) never get the `_long`/
`_big` labels and sort last in the digest. **Trigger:** `update-dashboard.yml` step 6b
dispatches `telegram-checkin-echo.yml -f mode=instant` right after it commits new
check-ins (`continue-on-error`, needs `actions: write`), so a story lands about a minute after
the poller sees the check-in; the echo workflow has its own `concurrency` group, so two
polls never double-post. Instant posts ≤10 per run, only for check-ins newer than the
watermark and ≤36 h old. `--mode digest` (05:45 UTC, YESTERDAY's local date) lists that
day's labelled check-ins (plain repeat visits excluded), ≤15 lines strongest-first, the rest
summarised. Claude writes the text (API, else CLI), else a template. State
`checkin_echo_state.json` in the data repo (`last_ts` watermark, told ids, sent digest
dates): the first instant run without it only records the watermark — enabling the bot never
replays history — and the watermark moves only past messages that actually went out. Posts
to `TELEGRAM_OTD_CHAT_ID` (else `TELEGRAM_CHAT_ID`). 7th data-repo writer (BUG-014 rebase
loop). Manual dispatch defaults to `mode=digest`, `dry_run`. Tests:
`tests/test_telegram_checkin_echo.py`.
```bash
python scripts/telegram_checkin_echo.py --mode digest --csv C:/Users/toouur/Documents/GitHub/foursquare-data/checkins.csv \
  --state C:/Users/toouur/Documents/GitHub/foursquare-data/checkin_echo_state.json --date 2026-10-18 --dry-run --no-llm
```

## Build pre-2012 travel backfill ("refurbished" check-ins)
The Foursquare dataset starts in 2012; earlier travel (~2008+) is reconstructed at
country/city/day granularity from a hand-editable `backfill.yaml` (next to
`checkins.csv` in the data repo). `build_backfill.py` converts it to `backfill.csv`
in the exact 23-column check-in schema; `build.py` auto-discovers that sibling CSV and
merges its rows into `rows` (re-sorted by `date`), so every stat/KPI/map/trip/feed
shifts. Reconstructed rows carry `source_app="refurbished"` (the discriminator — real
rows are only Swarm/Foursquare/Pebble) and `checkin_id="rf<seq>"` (e.g. `rf0001`,
never collides with 24-char hex). Coords resolve explicit→existing-city-centroid (from
checkins.csv)→gazetteer→unresolved; coarse dates fill to noon UTC (month→1st,
year→Jul 1). Each reconstructed check-in renders with a `↺ reconstructed` badge (feed,
trips modal, index recent); a fully-reconstructed year page gets a hero-eyebrow badge.
`sync_to_d1.py --backfill backfill.csv` also ingests them so `/api/feed` + `/api/search`
return them (blank venue_id → no venue/FTS row; feed.js emits `source_app` as a 13th
tuple field, `_v=refurb` cache tag). **D1 reconcile is by CONTENT, not id-presence:**
the normal checkin sync is append-only (`INSERT OR IGNORE` — inserts a missing id but
never UPDATEs one already in D1), so a row re-edited behind a reused `rf` id served
stale in `/api/feed` (which reads venue/city/category denormalized off the checkins
row). `sync_to_d1.py` therefore holds `rf*` out of the append-only path and reconciles
them by content: it reads the `rf` range and deletes + reinserts **only the rows that differ**
(`backfill_diff`, since 2027-01-02; the whole range before, ~9k rows written per edit, and ten edits in
one night spent the daily cap) — idempotent, self-healing, and it
does NOT set `changed` (checkins carry no FTS index). Two D1-budget details:
the reconcile is **hash-gated through the `sync_state` table** (key `backfill`, the same
mechanism tips/ratings/trips/lists use) and only runs when the content hash moved OR D1's
`rf*` count disagrees with the source — an unchanged backfill wrote ~1383 rows × 5
(4 indexes + the row) × 2 (delete + insert) ≈ **13.8k rows written per sync, ~125k/day,
i.e. over the whole free-tier daily write cap by itself**; and the range predicate is
`id >= 'rf' AND id < 'rg'`, **not `LIKE 'rf%'`** — SQLite's case-insensitive LIKE cannot
use the BINARY-collated `idx_checkins_id`, so the LIKE form scanned all 70k rows. Real
check-in ids are 24-char hex, so nothing real can start with `r`.
**Same venue + same day = one check-in:** the day-granularity model treats a
reconstructed day as a *presence*, not a per-post log, so multiple diary posts at one
venue on one day collapse to the **earliest** (mirrors the Polarsteps adapter's
same-day-repeat collapse). E.g. two 2-Aug-2008 posts at Str. Alecu Russo, 55 (20:00 +
22:00) → keep 20:00, drop 22:00. Sources funnel through `backfill.yaml`:
`import_polarsteps.py` (Polarsteps export ZIP → appends entries; PENDING user export),
LiveInternet diary, and manual entry.
```bash
python scripts/build_backfill.py \
  --yaml      C:/Users/toouur/Documents/GitHub/foursquare-data/backfill.yaml \
  --checkins  C:/Users/toouur/Documents/GitHub/foursquare-data/checkins.csv \
  --out       C:/Users/toouur/Documents/GitHub/foursquare-data/backfill.csv
# then a normal build auto-merges the sibling backfill.csv; sync to D1 with:
python scripts/sync_to_d1.py --csv .../checkins.csv --backfill .../backfill.csv [other --* flags]
```

## Travel atlas journal (standalone page, opt-in from build.py)
One self-contained HTML (data + JS + CSS inlined, ~5 MB) that reads like a magazine:
cover, world atlas (`#world-atlas`), a spread per country, a spread per trip, year
chronicle, paged photo archive with lightbox, place explorer, next-trip ideas.
**Its numbers ARE the dashboard's**: `build.py --travel-atlas-out PATH` hands
`gen_travel_atlas.write_page` the same `rows` / `stats` / `trips` objects the site renders
from — headline KPIs, countries, cities, years and trips come straight from
`metrics.process()`, the photo total uses build.py's `total_photos` formula (photos.json
files + tip photos), each country spread repeats `gen_country_pages` formulas, and the
place explorer keys places exactly like `unique_places_count` (venue_id, else coords
rounded to 3 dp — `build_payload` asserts the counts agree). Nothing is filtered: home
check-ins are included, like everywhere on the site. Written after the PWA/placeholder
passes, so the file stays clean; failure only logs a warning. No workflow passes the flag.
Hand-curated bits live in `config/travel_atlas.json` (ISO-numeric ids for the world-atlas
topojson, the 58 "Избранное" check-ins, one checked landmark per country — keys are the
CANONICAL English country names, e.g. `North Macedonia`, or the entry silently never
shows). Tests: `tests/test_travel_atlas.py`.
```bash
python scripts/build.py \
  --input C:/Users/toouur/Documents/GitHub/foursquare-data/checkins.csv \
  --config-dir config --output-dir _site \
  --photos C:/Users/toouur/Documents/GitHub/foursquare-data/photos.json \
  --pix-url "https://pub-5514667a5da04a75986022e39efc7118.r2.dev/pix" \
  --travel-atlas-out _site/travel-atlas.html
```

## Photo thumbs (pix/t/)
Every original in R2 `pix/<name>` has a small copy at `pix/t/<name>` (640 px long
edge, JPEG q72, ~50–100 KB instead of 0.5–2.4 MB) made by `scripts/make_thumbs.py`.
Grids, tiles, covers and the dimmed year-page section backgrounds load the thumb
(`pixT()` in page JS, `make_thumbs.thumb_url()` in generators); lightboxes and the
year-page hero keep the original. build.py injects a `<script data-thumbs>` into every
page: an `<img>` whose thumb 404s swaps back to the original, and an inline
`background-image` thumb is probed and swapped the same way — so a thumb may lag
behind its upload without breaking anything.

Where thumbs come from: `update-dashboard.yml` and `add-checkin-photos.yml` make them
for the photos they fetch (`--src-dir private-data/pix --out-dir private-data/pix/t`,
uploaded by the same `aws s3 sync`); the nightly `thumbs.yml` (02:30 UTC, dispatch
input `max`, default 8000) diffs the R2 listings of `pix/` and `pix/t/` and fills the
rest — the historic backlog, `add_backfill_photo.py` uploads, anything a failed run
skipped. It never writes the data repo. `delete-checkin.yml` / `archive-checkins.yml`
remove `pix/t/<name>` next to the original.

## Photos of reconstructed check-ins without local R2 keys
`add_backfill_photo.py` needs the R2 keys. Without them, CI uploads: make the file with
`process()` + `filename_for()` from that script, put it in a DRAFT release of the data repo
(`gh release create pix-<date> --draft`), run `upload-pix.yml` with that tag, check the public
`pix/<name>` URL, add the name to `photos.json`, delete the draft release. The image never
becomes a git object.

## Fetch photos from export
```bash
/c/Users/toouur/AppData/Local/Programs/Python/Python314/python.exe scripts/fetch_photos.py \
  --token "$FOURSQUARE_TOKEN" \
  --export path/to/export/photos/ \
  --csv C:/Users/toouur/Documents/GitHub/foursquare-data/checkins.csv \
  --photos C:/Users/toouur/Documents/GitHub/foursquare-data/photos.json \
  --pix-dir C:/Users/toouur/Documents/GitHub/foursquare-data/pix/
```

## Back-fill photos onto old check-ins
Use to add a photo to a historical check-in (e.g. so the year-page month
timeline shows its own picture instead of borrowing from a neighbour).
```bash
# Single
python scripts/add_photo.py \
  --token "$FOURSQUARE_TOKEN" \
  --checkin-id 5f8a... \
  --photo path/to/image.jpg \
  --photos C:/Users/toouur/Documents/GitHub/foursquare-data/photos.json \
  --pix-dir C:/Users/toouur/Documents/GitHub/foursquare-data/pix/

# Batch (CSV with header: checkin_id,photo_path)
python scripts/add_photo.py --token "$FOURSQUARE_TOKEN" --batch backfill.csv \
  --photos C:/Users/toouur/Documents/GitHub/foursquare-data/photos.json \
  --pix-dir C:/Users/toouur/Documents/GitHub/foursquare-data/pix/
```
