# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""Offline tests for scripts/sync_to_d1.py (no network, no secrets).

The real sync talks to Cloudflare D1 over HTTP via the `d1_client` module. Here
we swap that module out for an in-memory **sqlite3** backend (`FakeD1`) — sqlite
speaks the same `?`-placeholder dialect and the same `INSERT OR REPLACE` /
`INSERT OR IGNORE` grammar the sync emits, so `main()` runs verbatim against a
real (tiny, local) database. That lets us assert on actual table state after a
sync instead of mocking call arguments.

The high-value coverage is the reconciliation logic behind BUG-013
(`qa/bug-reports/BUG-013-d1-watermark-sync-drift.md`):
  * the MAX(date) watermark fast path inserts strictly-newer rows;
  * a backdated row (ts <= watermark, new checkin_id) is still inserted via the
    count-mismatch checkin_id set-difference fallback — the defect that silently
    dropped backdated check-ins forever;
  * venues reconcile in BOTH directions — a CSV venue missing from D1 is
    inserted, an orphan venue absent from the CSV is deleted with an audit row;
  * the --force-* flags DELETE and fully reinsert.

Plus straight unit tests for the parse_* loaders (row shape + venue aggregation).

Runtime: well under a second. Unmarked, so it runs in `pytest -m "not live"`.
"""
import csv
import json
import re
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import d1_client
import sync_to_d1

SCHEMA = Path(__file__).resolve().parents[1] / "scripts" / "d1_schema.sql"


# ── in-memory fake for the d1_client module ─────────────────────────────────

class FakeD1:
    """sqlite3-backed stand-in exposing the subset of d1_client that
    sync_to_d1 calls. One shared :memory: connection per instance."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    def configure(self, token):  # noqa: ARG002 — signature parity only
        pass

    def apply_schema(self, path):
        sql = Path(path).read_text(encoding="utf-8")
        # Mirror d1_client.apply_schema: strip -- comment lines BEFORE splitting
        # on ';' (a trailing comment would otherwise leak into the next fragment),
        # and swallow duplicate-column errors from the idempotent ALTER migrations.
        clean = "\n".join(ln for ln in sql.splitlines()
                          if not ln.strip().startswith("--"))
        for stmt in clean.split(";"):
            s = stmt.strip()
            if not s:
                continue
            try:
                self.conn.execute(s)
            except sqlite3.OperationalError as e:
                if s.upper().startswith("ALTER TABLE") and \
                        "duplicate column" in str(e).lower():
                    continue
                raise
        self.conn.commit()

    # D1 refuses a statement carrying more than ~100 bound parameters with
    # error 7500 "too many SQL variables". sqlite3's own cap is ~999, so without
    # this the fake happily runs a query production rejects — which is exactly
    # how four `WHERE id IN (...)` call sites sat at a chunk size of 200 until a
    # 128-check-in backlog finally reached them (2026-10-02). Enforcing D1's cap
    # here makes that class of regression fail in the offline suite instead.
    D1_MAX_BOUND_PARAMS = 100

    def query(self, sql, params=None, silent=False):  # noqa: ARG002
        if params is not None and len(params) > self.D1_MAX_BOUND_PARAMS:
            raise RuntimeError(
                f"D1 would reject this statement: {len(params)} bound parameters > "
                f"{self.D1_MAX_BOUND_PARAMS} (error 7500 'too many SQL variables'). "
                f"Chunk the id list with D1_BIND_CHUNK. SQL: {sql[:80]}...")
        cur = self.conn.execute(sql, params or [])
        if cur.description is None:      # non-SELECT (INSERT/UPDATE/DELETE/DDL)
            self.conn.commit()
            return []
        return [dict(r) for r in cur.fetchall()]

    def batch_upsert(self, sql, rows, chunk=0, label=""):  # noqa: ARG002
        if not rows:
            return 0
        self.conn.executemany(sql, rows)
        self.conn.commit()
        return len(rows)

    def raw_upsert(self, base_sql, rows, label=""):  # noqa: ARG002
        if not rows:
            return 0
        ncols = len(rows[0])
        ph = "(" + ",".join("?" * ncols) + ")"
        values = ",".join([ph] * len(rows))
        flat = [v for row in rows for v in row]
        self.conn.execute(f"{base_sql} {values}", flat)
        self.conn.commit()
        return len(rows)

    def _raw_with_retry(self, sql, retries=5):  # noqa: ARG002
        # sync emits ';'-joined literalized statements for this path.
        self.conn.executescript(sql)
        self.conn.commit()
        return []

    # -- test-side conveniences (not part of the d1_client interface) --------
    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]

    def ids(self, table, col="id"):
        return {r[col] for r in self.conn.execute(f"SELECT {col} FROM {table}").fetchall()}


def _install_fake(monkeypatch):
    fake = FakeD1()
    for name in ("configure", "apply_schema", "query",
                 "batch_upsert", "raw_upsert", "_raw_with_retry"):
        monkeypatch.setattr(d1_client, name, getattr(fake, name))
    # _sql_val stays the real (pure) implementation.
    return fake


# ── CSV / tips fixtures ─────────────────────────────────────────────────────

CSV_COLS = [
    "checkin_id", "date", "venue_id", "venue", "venue_url", "city", "state",
    "country", "neighborhood", "lat", "lng", "address", "category", "shout",
    "source_app", "source_url", "with_name", "with_id", "created_by_name",
    "created_by_id", "overlaps_name", "overlaps_id", "city_inferred",
]


def _crow(cid, ts, vid, venue="Venue", city="Minsk", country="Belarus",
          lat="53.9", lng="27.5", category="Café"):
    r = {c: "" for c in CSV_COLS}
    r.update(checkin_id=cid, date=str(ts), venue_id=vid, venue=venue, city=city,
             country=country, lat=lat, lng=lng, category=category,
             city_inferred="0")
    return r


def _write_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLS)
        w.writeheader()
        w.writerows(rows)


# A 5-row baseline across 3 venues: vA×2, vB×1, vC×2. max_date = 5000.
BASE_ROWS = [
    _crow("c1", 1000, "vA"),
    _crow("c2", 2000, "vA"),
    _crow("c3", 3000, "vB"),
    _crow("c4", 4000, "vC"),
    _crow("c5", 5000, "vC"),
]


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Installed fake D1 + a tmp dir + a tips.json (default path never parses it
    unless --tips-changed/--force-tips, but the arg is required)."""
    fake = _install_fake(monkeypatch)
    tips = tmp_path / "tips.json"
    tips.write_text("[]", encoding="utf-8")
    return SimpleNamespace(fake=fake, monkeypatch=monkeypatch,
                           tmp_path=tmp_path, tips=tips)


def _run(env, csv_path, *extra):
    argv = ["sync_to_d1.py", "--csv", str(csv_path), "--tips", str(env.tips),
            "--config-dir", "", "--token", "test", *extra]
    env.monkeypatch.setattr(sys, "argv", argv)
    sync_to_d1.main()


def _sync_base(env):
    csv_path = env.tmp_path / "checkins.csv"
    _write_csv(csv_path, BASE_ROWS)
    _run(env, csv_path)
    return csv_path


# ── end-to-end sync behaviour ───────────────────────────────────────────────

def test_initial_sync_inserts_all_checkins_and_aggregates_venues(env):
    _sync_base(env)
    assert env.fake.count("checkins") == 5
    assert env.fake.ids("venues") == {"vA", "vB", "vC"}
    # vC aggregation: 2 check-ins, first 4000, last 5000.
    vc = env.fake.conn.execute(
        "SELECT checkin_count, first_checkin_at, last_checkin_at "
        "FROM venues WHERE id='vC'").fetchone()
    assert vc["checkin_count"] == 2
    assert vc["first_checkin_at"] == 4000
    assert vc["last_checkin_at"] == 5000


def test_watermark_fast_path_inserts_strictly_newer_row(env):
    csv_path = _sync_base(env)
    _write_csv(csv_path, BASE_ROWS + [_crow("c6", 6000, "vB")])
    _run(env, csv_path)
    assert env.fake.count("checkins") == 6
    assert "c6" in env.fake.ids("checkins")


def test_backdated_row_inserted_via_set_difference(env):
    """BUG-013 #1: a check-in with ts <= the D1 watermark but a new checkin_id
    must still be inserted — the watermark alone would drop it forever."""
    csv_path = _sync_base(env)
    # ts 1500 <= max_date 5000, so the fast path finds it 'not newer'.
    _write_csv(csv_path, BASE_ROWS + [_crow("c0", 1500, "vB")])
    _run(env, csv_path)
    assert env.fake.count("checkins") == 6
    assert "c0" in env.fake.ids("checkins")


def test_orphan_venue_pruned_with_audit_row(env):
    """BUG-013 #2: a venue present in D1 but absent from the CSV aggregation is
    deleted, and an audit row lands in venue_changes."""
    csv_path = _sync_base(env)
    env.fake.conn.execute(
        "INSERT INTO venues (id, name) VALUES ('orphanX', 'Ghost Venue')")
    env.fake.conn.commit()
    assert "orphanX" in env.fake.ids("venues")

    # A second sync in the same UTC day is deliberately NON-census: _sync_base()
    # already cached daily_counts in sync_state, and the full venues reconcile
    # (a whole-table scan, ~20k rows read on real data) is contracted to run once
    # per day, not on every sync. So the orphan survives this run untouched.
    _run(env, csv_path)
    assert "orphanX" in env.fake.ids("venues")

    # Dropping the cached census row is what the next UTC day does; the reconcile
    # then runs and prunes the orphan.
    env.fake.conn.execute("DELETE FROM sync_state WHERE key='daily_counts'")
    env.fake.conn.commit()

    _run(env, csv_path)   # same CSV → orphanX is not in venue_meta
    assert env.fake.ids("venues") == {"vA", "vB", "vC"}
    audit = env.fake.conn.execute(
        "SELECT field, action FROM venue_changes WHERE venue_id='orphanX'"
    ).fetchone()
    assert audit is not None
    assert audit["field"] == "venue" and audit["action"] == "deleted"


def test_backfill_only_venue_survives_sync_without_backfill(env):
    """A run without --backfill (fix-city-country, tips, …) must not prune the
    venues only reconstructed rows use: the sibling backfill.csv protects them."""
    csv_path = _sync_base(env)
    env.fake.conn.execute("INSERT INTO venues (id, name) VALUES ('rfVenue', 'Old Post')")
    env.fake.conn.execute("INSERT INTO venues (id, name) VALUES ('orphanY', 'Ghost')")
    env.fake.conn.execute("DELETE FROM sync_state WHERE key='daily_counts'")
    env.fake.conn.commit()
    (csv_path.parent / "backfill.csv").write_text("id,date,venue_id\nrf1,100,rfVenue\n", encoding="utf-8")

    _run(env, csv_path)
    ids = env.fake.ids("venues")
    assert "rfVenue" in ids and "orphanY" not in ids


def test_backfill_edit_writes_only_the_changed_rows(env):
    """One edited, one removed and one added reconstructed row: the others keep their D1
    row (same seq), so an edit no longer costs a rewrite of the whole rf* set."""
    csv_path = _sync_base(env)
    bf = env.tmp_path / "backfill.csv"
    _write_csv(bf, [_crow(f"rf{i}", 100 + i, "vR") for i in range(200)])
    _run(env, csv_path, "--backfill", str(bf))
    rf = "SELECT id, seq, date FROM checkins WHERE id LIKE 'rf%'"
    before = {r["id"]: r["seq"] for r in env.fake.conn.execute(rf)}
    assert len(before) == 200

    rows = [_crow(f"rf{i}", 100 + i, "vR") for i in range(1, 201)]     # rf0 out, rf200 in
    rows[6]["date"] = "999"                                            # rf7 moved
    _write_csv(bf, rows)
    n0 = env.fake.conn.total_changes
    _run(env, csv_path, "--backfill", str(bf))
    after = {r["id"]: (r["seq"], r["date"]) for r in env.fake.conn.execute(rf)}
    assert len(after) == 200 and "rf0" not in after and after["rf7"][1] == 999
    assert {i for i, (q, _) in after.items() if before.get(i) != q} <= {"rf7", "rf200"}
    assert env.fake.conn.total_changes - n0 < 60
    assert env.fake.count("checkins") == 205


def test_backfill_diff_repairs_a_doubled_row():
    row = ["rf1", 5, None, "V"] + [None] * 18 + [0]
    d1_row = dict(zip(sync_to_d1.CHECKIN_COLS.split(","), row))
    assert sync_to_d1.backfill_diff([row], [d1_row]) == ([], [])
    assert sync_to_d1.backfill_diff([row], [d1_row, d1_row]) == (["rf1"], [row])
    assert sync_to_d1.backfill_diff([], [d1_row]) == (["rf1"], [])


def test_missing_venue_reinserted(env):
    """A venue whose check-ins are in the CSV but whose venues row is missing
    from D1 (e.g. surfaced via a backdated sync) is inserted on reconcile."""
    csv_path = _sync_base(env)
    env.fake.conn.execute("DELETE FROM venues WHERE id='vB'")
    env.fake.conn.commit()
    assert "vB" not in env.fake.ids("venues")

    # Same contract as the orphan prune: the missing-from-D1 arm needs the FULL
    # venue id set, so it only runs on the daily census. A second sync in the
    # same UTC day reuses the cached counts and probes only the venues its own
    # new check-ins touched — vB is not among them, so it stays missing.
    _run(env, csv_path)
    assert "vB" not in env.fake.ids("venues")

    # Next UTC day (cached census dropped) → full reconcile → vB comes back.
    env.fake.conn.execute("DELETE FROM sync_state WHERE key='daily_counts'")
    env.fake.conn.commit()

    _run(env, csv_path)
    assert "vB" in env.fake.ids("venues")
    assert env.fake.conn.execute(
        "SELECT checkin_count FROM venues WHERE id='vB'").fetchone()[0] == 1


def test_force_checkins_wipes_and_reinserts(env):
    csv_path = _sync_base(env)
    # Pollute D1 with a phantom row the CSV doesn't contain.
    env.fake.conn.execute(
        "INSERT INTO checkins (id, date, venue_id) VALUES ('zzz', 9999, 'vZ')")
    env.fake.conn.commit()
    assert env.fake.count("checkins") == 6

    _run(env, csv_path, "--force-checkins")
    assert env.fake.count("checkins") == 5
    assert "zzz" not in env.fake.ids("checkins")
    assert env.fake.ids("venues") == {"vA", "vB", "vC"}


def test_force_tips_reinserts_and_records_sync_hash(env):
    csv_path = _sync_base(env)
    tips = [
        {"id": "t1", "ts": 1000, "text": "Great coffee.",
         "venue": "Café", "venue_id": "vA", "city": "Minsk", "country": "Belarus"},
        {"id": "t2", "ts": 2000, "text": "Nice park.",
         "venue": "Park", "venue_id": "vB", "city": "Minsk", "country": "Belarus"},
    ]
    env.tips.write_text(json.dumps(tips, ensure_ascii=False), encoding="utf-8")

    _run(env, csv_path, "--force-tips")
    assert env.fake.count("tips") == 2
    # Content-hash gate recorded so the next unchanged run can skip.
    hashed = env.fake.conn.execute(
        "SELECT hash FROM sync_state WHERE key='tips'").fetchone()
    assert hashed is not None and hashed["hash"]


# ── parse_* loader unit tests (no D1) ───────────────────────────────────────

def test_parse_checkins_row_shape_and_aggregation(tmp_path):
    csv_path = tmp_path / "c.csv"
    _write_csv(csv_path, BASE_ROWS)
    rows, venue_meta = sync_to_d1.parse_checkins(str(csv_path))
    assert len(rows) == 5
    assert all(len(r) == 23 for r in rows)           # column contract
    assert rows[0][0] == "c1" and rows[0][1] == 1000  # cid, ts
    assert rows[0][2] == "vA"                          # venue_id
    assert set(venue_meta) == {"vA", "vB", "vC"}
    assert venue_meta["vA"]["count"] == 2
    assert venue_meta["vA"]["first_ts"] == 1000
    assert venue_meta["vA"]["last_ts"] == 2000


def test_parse_checkins_skips_rows_without_checkin_id(tmp_path):
    csv_path = tmp_path / "c.csv"
    rows_in = [_crow("c1", 1000, "vA"), _crow("", 2000, "vB")]
    _write_csv(csv_path, rows_in)
    rows, venue_meta = sync_to_d1.parse_checkins(str(csv_path))
    assert len(rows) == 1
    assert "vB" not in venue_meta


def test_parse_tips_shape(tmp_path):
    p = tmp_path / "tips.json"
    p.write_text(json.dumps([
        {"id": "t1", "ts": 1000, "text": "hi", "venue": "V", "venue_id": "vA",
         "city": "Minsk", "country": "Belarus", "agree_count": 3, "closed": True},
    ]), encoding="utf-8")
    rows = sync_to_d1.parse_tips(str(p))
    assert len(rows) == 1
    row = rows[0]
    assert row[0] == "t1" and row[1] == 1000
    assert row[10] == 3        # agree_count
    assert row[12] == 1        # closed → 1


def test_parse_ratings_maps_labels(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({
        "venueLikes": [{"id": "vA", "name": "A", "url": "u", "createdAt": 111}],
        "venueDislikes": [{"id": "vB", "name": "B", "url": "u2", "createdAt": 222}],
    }), encoding="utf-8")
    rows = sync_to_d1.parse_ratings(str(p))
    by_vid = {r[0]: r for r in rows}
    assert by_vid["vA"][3] == "like"
    assert by_vid["vB"][3] == "dislike"


def test_parse_trips_shape(tmp_path):
    p = tmp_path / "trips.json"
    p.write_text(json.dumps([
        {"id": 1, "name": "Warsaw", "start_date": "2019-07-10",
         "end_date": "2019-07-15", "start_ts": 100, "start_year": 2019,
         "duration": 5, "checkin_count": 6, "unique_places": 6,
         "countries": ["Poland"], "cities": ["Warsaw"], "tags": ["train"],
         "top_cats": [["Park", 2]]},
    ]), encoding="utf-8")
    rows = sync_to_d1.parse_trips(str(p))
    assert len(rows) == 1
    row = rows[0]
    assert row[0] == 1 and row[1] == "Warsaw"
    assert json.loads(row[9]) == ["Poland"]    # countries serialized as JSON
    assert json.loads(row[12]) == [["Park", 2]]  # top_cats


# ── --schema-only ───────────────────────────────────────────────────────────
# The deploy step in update-dashboard.yml calls this before uploading, so a
# Pages Function never reaches production ahead of a table it queries (the full
# sync is gated by RUN_D1 and skipped entirely on a photos-only run). It must
# create the schema, touch no data, and not demand the source files.

def test_schema_only_creates_tables_without_syncing_data(env):
    env.monkeypatch.setattr(
        sys, "argv", ["sync_to_d1.py", "--token", "test", "--schema-only"])
    sync_to_d1.main()

    tables = {r["name"] for r in env.fake.query(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    # `companions` is the table whose absence used to take out all of /api/search.
    assert {"checkins", "venues", "companions"} <= tables
    assert env.fake.query("SELECT COUNT(*) AS n FROM checkins")[0]["n"] == 0


def test_csv_and_tips_still_required_without_schema_only(env):
    env.monkeypatch.setattr(sys, "argv", ["sync_to_d1.py", "--token", "test"])
    with pytest.raises(SystemExit) as exc:
        sync_to_d1.main()
    assert exc.value.code == 2   # argparse usage error, as before the flag existed


# ── D1 bound-parameter cap ──────────────────────────────────────────────────

def test_backlog_larger_than_one_chunk_still_syncs(env):
    """A batch bigger than one chunk must not exceed D1's bound-parameter cap.

    Reproduces the 2026-10-02 production failure. The city-count gate had been
    blocking the deploy for two days, so 128 unsynced check-ins piled up; the
    dedupe guard then asked `SELECT id, COUNT(*) FROM checkins WHERE id IN (...)`
    with every candidate id in one statement. At the chunk size of 200 that site
    used, D1 answered 400 / error 7500 and the whole sync died — the bug was
    latent for months because an ordinary hourly run carries only a few new rows.
    """
    csv_path = _sync_base(env)
    backlog = [_crow(f"{i:024x}", 6000 + i, f"vbig{i}") for i in range(150)]
    _write_csv(csv_path, list(BASE_ROWS) + backlog)
    _run(env, csv_path)

    assert env.fake.count("checkins") == len(BASE_ROWS) + len(backlog)


def test_bind_chunk_is_under_the_d1_cap():
    """The constant every id-list call site shares must stay below D1's limit."""
    assert sync_to_d1.D1_BIND_CHUNK <= FakeD1.D1_MAX_BOUND_PARAMS - 1, (
        "D1_BIND_CHUNK must leave room for the extra bindings some statements "
        "carry (e.g. `WHERE list_id = ? AND venue_id IN (...)`)")


# ── config-driven venue drift ───────────────────────────────────────────────

def test_census_reupserts_venue_whose_indexed_text_drifted(env):
    """A rename that comes from CONFIG must still reach the venues table.

    `checkins` always carries the normalized value — build.py and sync_to_d1 both
    push rows through apply_transforms — but a venue already in D1 that gets no
    new check-in is neither "new" nor "missing from D1", so the upsert used to
    skip it forever. A city_merge rule added after the venue was first inserted
    therefore never landed, and /api/search kept offering the pre-merge spelling
    as a city while the feed showed the merged one (seen in production on
    2026-10-02 with 'Seville Province' and '北京市朝陽區').
    """
    csv_path = _sync_base(env)
    assert env.fake.query("SELECT city FROM venues WHERE id='vA'")[0]["city"] == "Minsk"

    # Same check-ins, same venue — only the normalized city changes.
    renamed = [dict(r, city="Minsk City") if r["venue_id"] == "vA" else r
               for r in BASE_ROWS]
    _write_csv(csv_path, renamed)
    # Drop the cached daily counts → next run takes a fresh census, as it would
    # on the next UTC day.
    env.fake.conn.execute("DELETE FROM sync_state WHERE key = 'daily_counts'")
    env.fake.conn.commit()
    _run(env, csv_path)

    assert env.fake.query("SELECT city FROM venues WHERE id='vA'")[0]["city"] == "Minsk City"
    # Untouched venues must not be rewritten along the way.
    assert env.fake.query("SELECT city FROM venues WHERE id='vB'")[0]["city"] == "Minsk"


def test_d1_usage_tally_sums_every_result_meta(monkeypatch):
    """d1_client.USAGE adds up rows_read/rows_written across a response's results."""
    import importlib
    real = importlib.reload(d1_client)   # undo any fake installed by other tests
    monkeypatch.setattr(real, "USAGE", {"requests": 0, "rows_read": 0, "rows_written": 0})
    real._tally({"success": True, "result": [
        {"results": [], "meta": {"rows_read": 70000, "rows_written": 0}},
        {"results": [], "meta": {"rows_read": 5, "rows_written": 12}},
    ]})
    real._tally({"success": True, "result": [{"results": []}]})   # no meta: counted, no rows
    real._tally({"success": True})                                # malformed: must not raise
    assert real.USAGE == {"requests": 3, "rows_read": 70005, "rows_written": 12}
    assert "70,005 rows read" in real.usage_summary()


def _write_trips(path, names):
    path.write_text(json.dumps([
        {"id": i + 1, "name": n, "start_date": "2019-07-10", "end_date": "2019-07-11",
         "start_ts": 100 + i, "start_year": 2019, "duration": 2, "checkin_count": 5,
         "unique_places": 5, "countries": ["Poland"], "cities": ["Warsaw"],
         "tags": [], "top_cats": []}
        for i, n in enumerate(names)
    ]), encoding="utf-8")


def test_trips_rename_reaches_d1_and_vanished_tail_is_dropped(env):
    """A config-only rename must land in D1, and a trip that disappeared must
    not linger as a stale tail row (ids are 1..N, upserted in place)."""
    csv_path = _sync_base(env)
    trips = env.tmp_path / "trips_meta.json"
    _write_trips(trips, ["A", "B", "C"])
    _run(env, csv_path, "--trips", str(trips), "--trips-changed", "true")
    _write_trips(trips, ["A renamed", "B"])
    _run(env, csv_path, "--trips", str(trips), "--trips-changed", "true")
    got = [tuple(r) for r in env.fake.conn.execute("SELECT id, name FROM trips ORDER BY id")]
    assert got == [(1, "A renamed"), (2, "B")]


def test_unchanged_trips_write_nothing(env):
    csv_path = _sync_base(env)
    trips = env.tmp_path / "trips_meta.json"
    _write_trips(trips, ["A"])
    _run(env, csv_path, "--trips", str(trips), "--trips-changed", "true")
    env.fake.conn.execute("UPDATE trips SET name='sentinel'")
    _run(env, csv_path, "--trips", str(trips), "--trips-changed", "true")
    assert env.fake.conn.execute("SELECT name FROM trips").fetchone()[0] == "sentinel", (
        "hash-gated: the same trips_meta must not be re-written")


def _count_queries(env):
    """Record every SELECT COUNT(*) the sync issues, by table."""
    seen: list[str] = []
    real = env.fake.query

    def spy(sql, params=None, silent=False):
        m = re.match(r"\s*SELECT COUNT\(\*\) AS n FROM (\w+)\s*$", sql)
        if m:
            seen.append(m.group(1))
        return real(sql, params, silent)
    env.monkeypatch.setattr(d1_client, "query", spy)
    return seen


def test_non_census_sync_does_not_recount_untouched_tables(env):
    """The day's census caches every table's count; a later sync re-counts only
    what it wrote. list_venues/venue_changes/ratings/tips/... used to cost ~62k
    rows read per sync for numbers that had not moved."""
    csv_path = _sync_base(env)                       # census run: caches counts
    trips = env.tmp_path / "trips_meta.json"
    _write_trips(trips, ["A"])
    seen = _count_queries(env)
    # (FTS verification may count tips/trips and their *_fts indexes — the
    # fixture's tips table is empty, so its index self-heals every run.)
    untouched = ("venues", "ratings", "lists", "list_venues", "venue_changes")
    _run(env, csv_path, "--trips", str(trips), "--trips-changed", "true")
    assert "trips" in seen, "a written table must be re-counted"
    assert not [t for t in seen if t in untouched], seen
    seen.clear()
    _run(env, csv_path, "--trips", str(trips), "--trips-changed", "true")
    assert not [t for t in seen if t in untouched + ("trips",)], (
        f"nothing written -> nothing re-counted, got {seen}")


def test_fix_overlaps_ids_reconciles_old_checkins_by_id(env):
    """fix-overlaps.yml re-fetches overlaps of years-old check-ins (e.g. ones a
    friend created, whose companions live only in `overlaps`); D1 is append-only,
    so --fix-overlaps-ids must UPDATE exactly those rows whatever their age."""
    old, other = "6547f3a87103cb5fd70b33b0", "6547f3a87103cb5fd70b33b1"
    rows = [_crow(old, 1000, "vA"), _crow(other, 1100, "vA")]
    csv_path = env.tmp_path / "checkins.csv"
    _write_csv(csv_path, rows)
    _run(env, csv_path)
    for r in rows:
        r.update(overlaps_name="NIkita Boyko", overlaps_id="50740862")
    _write_csv(csv_path, rows)

    def ov(cid):
        return env.fake.conn.execute("SELECT overlaps_name, overlaps_id FROM checkins WHERE id=?", (cid,)).fetchone()

    _run(env, csv_path, "--fix-overlaps-hours", "1")          # ts 1000 is far outside any window
    assert ov(old)["overlaps_name"] in ("", None)
    _run(env, csv_path, "--fix-overlaps-ids", f"https://swarmapp.com/user/1/checkin/{old}?s=x")
    assert (ov(old)["overlaps_name"], ov(old)["overlaps_id"]) == ("NIkita Boyko", "50740862")
    assert ov(other)["overlaps_name"] in ("", None)              # not named: untouched


def test_surplus_copies_counts_only_listed_ids():
    src = [["a"], ["a"], ["b"], ["c"]]
    d1 = {"a": 2, "b": 3, "c": 1, "gone": 4}
    # b: one CSV row, three D1 copies; gone: not in the CSV -> deletion, not ours
    assert sync_to_d1.surplus_copies(src, d1) == {"b": 2}


def test_category_filled_from_config_reaches_old_d1_rows(env):
    """A venue Foursquare deleted leaves its check-ins with NO category; its
    venue_category_fixes pin fills the shown category (transform), and because
    the check-in sync is append-only, a row already in D1 is reconciled by id."""
    rows = [dict(r, category="") if r["checkin_id"] == "c3" else r for r in BASE_ROWS]
    csv_path = env.tmp_path / "checkins.csv"
    _write_csv(csv_path, rows)
    _run(env, csv_path)                                   # no config: D1 gets the empty category
    assert env.fake.query("SELECT category FROM checkins WHERE id='c3'")[0]["category"] in ("", None)

    cfg = env.tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "venue_category_fixes.json").write_text(
        json.dumps({"vB": {"category": "Border Crossing"}}), encoding="utf-8")
    env.monkeypatch.setattr(sync_to_d1, "_CATFILL_IDS", set())
    argv = ["sync_to_d1.py", "--csv", str(csv_path), "--tips", str(env.tips),
            "--config-dir", str(cfg), "--token", "test"]
    env.monkeypatch.setattr(sys, "argv", argv)
    sync_to_d1.main()
    assert env.fake.query("SELECT category FROM checkins WHERE id='c3'")[0]["category"] == "Border Crossing"
    # a check-in that HAD a category keeps it (the pin only fills an empty one)
    assert env.fake.query("SELECT category FROM checkins WHERE id='c1'")[0]["category"] == "Café"


def test_csv_without_checkin_ids_aborts_before_any_write(env):
    """2026-12-22: refresh_venue.py wrote checkins.csv back with 17 columns and no
    checkin_id; every row parsed as invalid and the census pruned 34,038 venues."""
    _sync_base(env)
    broken = env.tmp_path / "broken.csv"
    with open(broken, "w", encoding="utf-8", newline="") as fh:
        cols = [c for c in CSV_COLS if c != "checkin_id"]
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(BASE_ROWS)
    env.fake.conn.execute("DELETE FROM sync_state WHERE key = 'daily_counts'")   # force a census
    env.fake.conn.commit()
    with pytest.raises(SystemExit):
        _run(env, broken)
    assert env.fake.ids("venues") == {"vA", "vB", "vC"}


def test_mass_orphan_prune_is_refused(env, monkeypatch):
    """Thousands of 'orphans' at once mean the input is incomplete — keep the venues."""
    csv_path = _sync_base(env)
    monkeypatch.setattr(sync_to_d1, "ORPHAN_PRUNE_MIN_CAP", 1)
    _write_csv(csv_path, [r for r in BASE_ROWS if r["venue_id"] == "vA"])    # vB, vC vanish
    env.fake.conn.execute("DELETE FROM sync_state WHERE key = 'daily_counts'")
    env.fake.conn.commit()
    with pytest.raises(SystemExit):
        _run(env, csv_path)
    assert env.fake.ids("venues") == {"vA", "vB", "vC"}


def test_tip_and_venue_diff_take_the_place_the_site_shows():
    from d1_normalize import normalize_place
    seen = {"v1": {"city": "Minsk", "country": "Belarus"}}
    assert normalize_place("v1", "Минск", "Беларусь", seen) == ("Minsk", "Belarus")
    assert normalize_place("v2", "Минск", "Беларусь", seen) == ("Minsk", "Belarus")   # string rules
    assert normalize_place("v3", None, None, seen) == (None, None)
