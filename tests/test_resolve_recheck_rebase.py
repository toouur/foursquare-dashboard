# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""resolve_recheck_rebase — the daily recheck meets a newer hourly commit."""
from __future__ import annotations

import csv
import io
import json
import os
import pathlib
import subprocess
import sys

import pytest

from resolve_recheck_rebase import dump_json, merge_checkins, merge_json

FIELDS = ["date", "venue", "overlaps_id", "checkin_id"]


def _csv(*rows) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(FIELDS)
    w.writerows(rows)
    return out.getvalue()


def _ids(text: str) -> list[tuple[str, str, str]]:
    return [(r["checkin_id"], r["venue"], r["overlaps_id"])
            for r in csv.DictReader(io.StringIO(text))]


def test_recheck_fields_and_new_hourly_rows_both_kept():
    base = _csv(["1", "A", "", "a"], ["2", "B", "", "b"])
    ours = _csv(["1", "A", "", "a"], ["2", "B", "f1", "b"])            # overlap found on b
    upstream = _csv(["1", "A", "", "a"], ["2", "B", "", "b"], ["3", "C", "", "c"])  # new check-in
    assert _ids(merge_checkins(base, upstream, ours)) == [
        ("a", "A", ""), ("b", "B", "f1"), ("c", "C", "")]


def test_field_the_recheck_left_alone_keeps_upstream_value():
    base = _csv(["1", "Old", "", "a"])
    ours = _csv(["1", "Old", "f1", "a"])
    upstream = _csv(["1", "New", "", "a"])
    assert _ids(merge_checkins(base, upstream, ours)) == [("a", "New", "f1")]


def test_duplicate_ids_matched_by_occurrence():
    base = _csv(["1", "X", "", "a"], ["1", "X", "", "a"])
    ours = _csv(["1", "X", "", "a"], ["1", "X", "f", "a"])
    assert _ids(merge_checkins(base, base, ours)) == [("a", "X", ""), ("a", "X", "f")]


def test_json_merge_by_key():
    base = {"a": [1], "b": [2]}
    ours = {"a": [1, 9], "b": [2]}                 # late photo on a
    upstream = {"a": [1], "b": [2], "c": [3]}      # new check-in c
    assert merge_json(base, upstream, ours) == {"a": [1, 9], "b": [2], "c": [3]}
    assert merge_json({"x": 1}, {"x": 1, "y": 2}, {}) == {"y": 2}   # recheck removed x


def test_dump_keeps_each_writers_format():
    assert dump_json("photos.json", {"a": []}) == '{"a":[]}'
    assert dump_json("venue_closed.json", {"v2": True, "v1": True}) == '{\n"v1":true,\n"v2":true\n}\n'
    assert dump_json("venue_closed.json", {}) == "{}\n"


@pytest.fixture
def repo(tmp_path):
    def git(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, check=False,
                              capture_output=True, text=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t"); git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    return tmp_path, git


def test_real_rebase_conflict_is_resolved(repo):
    path, git = repo
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "resolve_recheck_rebase.py"
    base = _csv(["1", "A", "", "a"], ["2", "B", "", "b"])
    (path / "checkins.csv").write_text(base, newline="")
    (path / "photos.json").write_text('{"a":[],"b":[]}')
    git("add", "."); git("commit", "-qm", "base")
    git("checkout", "-qb", "recheck")
    (path / "checkins.csv").write_text(_csv(["1", "A", "", "a"], ["2", "B", "f1", "b"]), newline="")
    (path / "photos.json").write_text('{"a":[],"b":["late.jpg"]}')
    git("commit", "-qam", "recheck")
    git("checkout", "-q", "main")
    (path / "checkins.csv").write_text(base + "3,C,,c\r\n", newline="")
    (path / "photos.json").write_text('{"a":[],"b":[],"c":["c.jpg"]}')
    git("commit", "-qam", "hourly")
    git("checkout", "-q", "recheck")
    assert git("rebase", "main").returncode != 0          # the collision CI hits
    res = subprocess.run([sys.executable, str(script)], cwd=path, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert subprocess.run(["git", "rebase", "--continue"], cwd=path, capture_output=True,
                          env={**os.environ, "GIT_EDITOR": "true"}).returncode == 0
    assert _ids((path / "checkins.csv").read_text()) == [
        ("a", "A", ""), ("b", "B", "f1"), ("c", "C", "")]
    assert json.loads((path / "photos.json").read_text()) == {
        "a": [], "b": ["late.jpg"], "c": ["c.jpg"]}


def test_other_conflicted_file_is_refused(repo):
    path, git = repo
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "resolve_recheck_rebase.py"
    (path / "routes_cache.json").write_text('{"r":1}')
    git("add", "."); git("commit", "-qm", "base")
    git("checkout", "-qb", "recheck")
    (path / "routes_cache.json").write_text('{"r":2}'); git("commit", "-qam", "x")
    git("checkout", "-q", "main")
    (path / "routes_cache.json").write_text('{"r":3}'); git("commit", "-qam", "y")
    git("checkout", "-q", "recheck")
    assert git("rebase", "main").returncode != 0
    res = subprocess.run([sys.executable, str(script)], cwd=path, capture_output=True, text=True)
    assert res.returncode == 1 and "routes_cache.json" in res.stdout
