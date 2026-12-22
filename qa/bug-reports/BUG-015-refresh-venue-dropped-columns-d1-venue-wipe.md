# BUG-015 — refresh_venue.py dropped checkins.csv columns; the D1 sync pruned every venue

**Date:** 2026-12-22 · **Severity:** high (D1 data loss, recoverable) · **Status:** fixed + guarded

## What happened
Two `refresh-venue.yml` runs (venues 4cc2feec…, 539e8d5f…) were dispatched to pull new
Foursquare categories. `scripts/refresh_venue.py` wrote `checkins.csv` back with a hard-coded
17-column `FIELDS` list from before `created_by_*`, `overlaps_*`, `city_inferred` and
`checkin_id` existed — every row lost those columns. The workflow's D1 step then ran
`sync_to_d1.py`: `parse_checkins` skips rows without `checkin_id`, so it saw **0 check-ins**,
took the day's census, and treated every venue as an orphan:

- run 1: started deleting 34,038 venues, ~19k gone before a 401 stopped it;
- run 2: deleted the remaining 14,958 (venues 34,410 → 372), wrote 14,959 "deleted" audit rows
  to `venue_changes`, rebuilt `companions` with 0 names and `venues_fts` with 372 rows.

`checkins`, tips, ratings, lists, list_venues and trips were untouched. The broken CSV was
reverted in the data repo (two `git revert`s) before any hourly build consumed it.

## Fixes
- `refresh_venue.py` writes the CSV back with **its own header** and refuses a file without
  `checkin_id`.
- `sync_to_d1.py` aborts before any write when the CSV yields 0 check-ins, and refuses an
  orphan prune larger than `max(ORPHAN_PRUNE_MIN_CAP=200, 2 % of venues)` (exits non-zero).
- Tests: `test_csv_without_checkin_ids_aborts_before_any_write`, `test_mass_orphan_prune_is_refused`.

## Recovery
The venues table and its FTS are derived from `checkins.csv`: the next census sync (first sync
of a UTC day) re-inserts every CSV venue missing from D1 ("present in CSV but missing from D1 —
inserting"); `companions` is rebuilt on the next sync whose content hash differs. The bogus
`venue_changes` audit rows (change = 'deleted', written 2026-12-22 ~00:17 UTC) need a one-off
DELETE.
