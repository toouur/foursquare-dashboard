# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""fetch_checkins --full: check-ins deleted in Swarm are found safely.

A row is reported deleted only when the full fetch reached the server total,
the batch is small, and Swarm itself answers "Invalid checkin id" for it.
"""
from __future__ import annotations

import csv
import json
import sys

import pytest
import requests

import fetch_checkins as fc


def _row(cid, ts, vid="v" * 24, venue="Cafe"):
    r = {f: "" for f in fc.FIELDS}
    r.update(checkin_id=cid, date=str(ts), venue_id=vid, venue=venue, category="Café", city_inferred="0")
    return r


class _Resp:
    def __init__(self, status, detail=""):
        self.status_code = status
        self._detail = detail

    def json(self):
        return {"meta": {"code": self.status_code, "errorDetail": self._detail}}


class _Venue(_Resp):
    def __init__(self, deleted):
        super().__init__(200)
        self._deleted = deleted

    def json(self):
        return {"meta": {"code": 200}, "response": {"venue": {"id": "x", **({"deleted": True} if self._deleted else {})}}}


class TestCandidates:
    def test_matched_by_checkin_id_not_by_venue(self):
        # A venue merge keeps the id and changes venue_id: an update, not a deletion.
        existing = [_row("a", 1), _row("b", 2, vid="old" + "x" * 21), _row("c", 3)]
        fetched = [_row("a", 1), _row("b", 2, vid="new" + "x" * 21)]
        cands, skip = fc.swarm_deletion_candidates(existing, fetched, complete=True)
        assert [r["checkin_id"] for r in cands] == ["c"] and skip == ""

    def test_incomplete_fetch_is_never_acted_on(self):
        cands, skip = fc.swarm_deletion_candidates([_row("a", 1)], [], complete=False)
        assert len(cands) == 1 and "server total" in skip

    def test_mass_disappearance_is_refused(self):
        existing = [_row(str(i), i) for i in range(fc.MAX_AUTO_DELETE + 1)]
        cands, skip = fc.swarm_deletion_candidates(existing, [], complete=True)
        assert len(cands) == fc.MAX_AUTO_DELETE + 1 and "API fault" in skip

    def test_csv_duplicate_rows_are_one_candidate(self):
        cands, _ = fc.swarm_deletion_candidates([_row("a", 1), _row("a", 1)], [], complete=True)
        assert len(cands) == 1


class TestConfirm:
    def test_only_invalid_id_answers_count_as_deleted(self, monkeypatch):
        monkeypatch.setattr(fc, "SLEEP", 0)
        answers = {
            "gone": _Resp(400, "Invalid checkin id"),
            "g404": _Resp(404),
            "live": _Resp(200),
            "auth": _Resp(401, "OAuth token invalid or revoked."),
            "bad":  _Resp(400, "Must provide a valid parameter"),
        }

        def get(url, **_):
            cid = url.rsplit("/", 1)[-1]
            if cid == "net":
                raise requests.ConnectionError("boom")
            return answers[cid]

        rows = [_row(c, i) for i, c in enumerate(["gone", "g404", "live", "auth", "bad", "net"])]
        gone = fc.confirm_deleted("t", rows, getter=get)
        assert [r["checkin_id"] for r in gone] == ["gone", "g404"]


def _write_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fc.FIELDS)
        w.writeheader()
        w.writerows(rows)


@pytest.mark.parametrize("complete", [True, False])
def test_full_mode_end_to_end(tmp_path, monkeypatch, complete):
    csv_path = tmp_path / "checkins.csv"
    out = tmp_path / "deleted.txt"
    keep = _row("a", 100)
    keep["overlaps_name"], keep["overlaps_id"] = "Friend", "42"
    merged_old = _row("b", 200, vid="old" + "x" * 21, venue="Old name")
    dead = _row("c", 300)
    _write_csv(csv_path, [keep, merged_old, dead])
    (tmp_path / "checkins_anomalies.json").write_text(json.dumps(
        {"missing": [_row("stale", 5)], "duplicates": []}), encoding="utf-8")

    fetched = [_row("a", 100), _row("b", 200, vid="new" + "x" * 21, venue="New name")]
    monkeypatch.setattr(fc, "IS_CI", True)
    monkeypatch.setattr(fc, "SLEEP", 0)
    monkeypatch.setattr(fc, "fetch_full_timestamp", lambda token: (fetched, complete))
    probed = []

    def get(url, **_):
        probed.append(url)
        return _Venue(False) if "/venues/" in url else _Resp(400, "Invalid checkin id")

    monkeypatch.setattr(fc.requests, "get", get)
    monkeypatch.setattr(sys, "argv", ["fetch_checkins.py", "--token", "t", "--csv", str(csv_path),
                                      "--full", "--deleted-out", str(out)])
    fc.main()

    rows = {r["checkin_id"]: r for r in csv.DictReader(open(csv_path, encoding="utf-8"))}
    # The merge reached the CSV, the overlap survived, and the row is only
    # REPORTED — removal (CSV + D1 + photos + R2) is delete_checkin.py's job.
    assert rows["b"]["venue"] == "New name" and rows["b"]["venue_id"].startswith("new")
    assert rows["a"]["overlaps_name"] == "Friend"
    assert "c" in rows
    anomalies = json.loads((tmp_path / "checkins_anomalies.json").read_text(encoding="utf-8"))
    if complete:
        assert out.read_text(encoding="utf-8") == "c\n"
        assert anomalies["missing"] == []          # stale accumulation wiped
    else:
        assert out.read_text(encoding="utf-8") == "" and probed == []
        assert [r["checkin_id"] for r in anomalies["missing"]] == ["stale"]  # untouched


def test_full_fetch_keeps_same_second_twins_apart(tmp_path, monkeypatch):
    """Two check-ins at one venue and second keep their own ids through a merge."""
    csv_path = tmp_path / "checkins.csv"
    fetched = [_row("first", 100), _row("second", 100), _row("other", 200)]
    for r in fetched:
        r["venue"] = "Fresh"
    monkeypatch.setattr(fc, "IS_CI", True)
    monkeypatch.setattr(fc, "SLEEP", 0)
    monkeypatch.setattr(fc, "fetch_full_timestamp", lambda token: (fetched, True))
    monkeypatch.setattr(sys, "argv", ["fetch_checkins.py", "--token", "t", "--csv", str(csv_path), "--full"])
    _write_csv(csv_path, [_row("first", 100), _row("second", 100), _row("other", 200)])
    fc.main()
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8")))
    assert sorted(r["checkin_id"] for r in rows) == ["first", "other", "second"]
    assert {r["venue"] for r in rows} == {"Fresh"}
    anomalies = json.loads((tmp_path / "checkins_anomalies.json").read_text(encoding="utf-8"))
    assert anomalies["duplicates"] == [] and anomalies["_meta"]["duplicates_count"] == 0


def test_row_key_is_the_checkin_id():
    assert fc.row_key(_row("a", 1)) != fc.row_key(_row("b", 1))
    assert fc.row_key(_row("a", 1)) == fc.row_key(_row("a", 1, vid="n" * 24))
    assert fc.row_key(_row("", 1)) == ("v" * 24, "1")


class TestDeletedVenues:
    """A check-in at a place Foursquare deleted never leaves the CSV."""

    @pytest.fixture(autouse=True)
    def _clean(self, monkeypatch):
        monkeypatch.setattr(fc, "SLEEP", 0)
        for name in ("CLOSED_SEEN", "LIKES_SEEN"):
            monkeypatch.setattr(fc, name, {})
        for name in ("DELETED_SEEN", "CATEGORY_SEEN"):
            monkeypatch.setattr(fc, name, set())

    def test_a_row_goes_only_when_its_place_is_proven_alive(self):
        """Nobody but the owner may take a visit out: a place someone else deleted on
        Foursquare is missing from search, and its check-in stays."""
        shown = {"alive": ["alive"], "erased": ["namesake"], "down": None}

        def search(url, params, **_):
            assert url.endswith("/venues/search")
            ids = shown[params["query"]]
            resp = _Resp(200 if ids is not None else 402)
            resp.json = lambda: {"response": {"venues": [{"id": i} for i in ids or []]}}
            return resp

        rows = [_row(v, i, vid=v, venue=v) for i, v in enumerate(["marked", "alive", "erased", "down", "twin"])]
        for r in rows:
            r.update(lat="53.9", lng="27.5")
        nowhere = _row("nowhere", 9, vid="nowhere", venue="alive")      # no point, nothing to search by
        nowhere.update(lat="", lng="")
        out = fc.keep_deleted_venues("t", [*rows, nowhere, _row("none", 10, vid="")], {"marked"},
                                     [_row("other", 50, vid="twin")], getter=search)
        assert [r["checkin_id"] for r in out] == ["alive", "twin", "none"]
        assert fc.DELETED_SEEN == {"marked"}

    def test_both_halves_of_a_two_language_name_are_tried(self):
        asked = []

        def search(url, params, **_):
            asked.append(params["query"])
            resp = _Resp(200)
            resp.json = lambda: {"response": {"venues": [{"id": "m"}] if params["query"] == "Minsk" else []}}
            return resp

        row = _row("x", 1, vid="m", venue="Minsk (Мінск)")
        row.update(lat="53.9", lng="27.5")
        assert fc.venue_is_alive("t", row, search) and asked == ["Minsk (Мінск)", "Minsk"]

    def test_full_refetch_keeps_the_row_and_its_category(self, tmp_path, monkeypatch):
        csv_path, out = tmp_path / "checkins.csv", tmp_path / "deleted.txt"
        lost, bare = _row("lost", 100, vid="d1", venue="Border"), _row("bare", 200, vid="d2", venue="Arch")
        other = _row("other", 300, vid="v3")
        _write_csv(csv_path, [lost, bare, other])
        # Swarm drops the first check-in, returns the second with an empty venue, and puts
        # another check-in on the very second of the first
        came_back = {**bare, "category": "", "venue": "", "venue_id": ""}
        monkeypatch.setattr(fc, "IS_CI", True)
        monkeypatch.setattr(fc, "fetch_full_timestamp",
                            lambda token: ([came_back, dict(other), _row("new", 100, vid="v4")], True))
        monkeypatch.setattr(fc.requests, "get", lambda url, **_: (
            _Venue("/venues/d" in url) if "/venues/" in url else _Resp(400, "Invalid checkin id")))
        (tmp_path / "venue_closed.json").write_text('{"d1":"deleted"}', encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["fetch_checkins.py", "--token", "t", "--csv", str(csv_path),
                                          "--full", "--deleted-out", str(out)])
        fc.main()
        rows = {r["checkin_id"]: r for r in csv.DictReader(open(csv_path, encoding="utf-8"))}
        assert set(rows) == {"lost", "bare", "other", "new"}
        assert out.read_text(encoding="utf-8") == ""
        assert (rows["bare"]["venue"], rows["bare"]["venue_id"], rows["bare"]["category"]) == ("Arch", "d2", "Café")
        assert json.loads((tmp_path / "venue_closed.json").read_text(encoding="utf-8")) == {"d1": "deleted"}

    def test_full_refetch_asks_again_before_the_mark_goes(self, tmp_path, monkeypatch):
        """Some deleted places keep their category: only a clear "not deleted" removes the mark."""
        csv_path, ids = tmp_path / "checkins.csv", ("dead", "live", "err")
        rows = [_row(v, i, vid=v) for i, v in enumerate(ids)]
        _write_csv(csv_path, rows)

        def fetch(token):
            fc.CLOSED_SEEN.update(dict.fromkeys(ids, False))
            fc.CATEGORY_SEEN.update(ids)
            return [dict(r) for r in rows], True

        answers = {"dead": _Venue(True), "live": _Venue(False), "err": _Resp(500)}
        monkeypatch.setattr(fc, "IS_CI", True)
        monkeypatch.setattr(fc, "fetch_full_timestamp", fetch)
        monkeypatch.setattr(fc.requests, "get", lambda url, **_: answers[url.rsplit("/", 1)[-1]])
        marks = tmp_path / "venue_closed.json"
        marks.write_text(json.dumps(dict.fromkeys(ids, "deleted")), encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["fetch_checkins.py", "--token", "t", "--csv", str(csv_path), "--full"])
        fc.main()
        assert json.loads(marks.read_text(encoding="utf-8")) == {"dead": "deleted", "err": "deleted"}

    def test_mark_stays_until_the_venue_has_a_category_again(self, tmp_path, monkeypatch):
        f = tmp_path / "venue_closed.json"
        f.write_text(json.dumps({"gone": "deleted", "back": "deleted"}), encoding="utf-8")
        monkeypatch.setattr(fc, "CLOSED_SEEN", {"gone": False, "back": False})
        monkeypatch.setattr(fc, "CATEGORY_SEEN", {"back"})
        monkeypatch.setattr(fc, "DELETED_SEEN", {"fresh"})
        assert fc.save_closed(f)
        assert json.loads(f.read_text(encoding="utf-8")) == {"gone": "deleted", "fresh": "deleted"}
