-- BUG-015 cleanup: drop the false "venue deleted" audit rows.
--
-- On 2026-12-22 a refresh-venue run synced a checkins.csv that had lost its
-- checkin_id column, the census saw 0 check-ins and pruned 14,958 venues as
-- orphans, logging one venue_changes row each (field='venue', action='deleted').
-- Those venues were never deleted on Foursquare and are re-inserted by the next
-- census, so the audit rows are false. They were all written by that one run,
-- between 00:13 and 00:25 UTC (detected_at 1797898380..1797899100).
--   Actions -> "D1: inspect / repair" -> run-sql, sql_file = bug015_drop_false_venue_deletions.sql

-- 1. Before — expect ~14,959.
SELECT COUNT(*) AS false_deletions
FROM   venue_changes
WHERE  action = 'deleted' AND field = 'venue'
  AND  detected_at BETWEEN 1797898380 AND 1797899100;

-- 2. Drop them.
DELETE FROM venue_changes
WHERE  action = 'deleted' AND field = 'venue'
  AND  detected_at BETWEEN 1797898380 AND 1797899100;

-- 3. After — expect 0.
SELECT COUNT(*) AS false_deletions_left
FROM   venue_changes
WHERE  action = 'deleted' AND field = 'venue'
  AND  detected_at BETWEEN 1797898380 AND 1797899100;
