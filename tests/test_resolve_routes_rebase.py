# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""resolve_routes_rebase — warm-routes' routes_cache.json conflict (2026-11-28, 2026-12-08)."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

from resolve_routes_rebase import dump_routes

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "resolve_routes_rebase.py"


def test_dump_matches_route_cache_writer():
    assert dump_routes({"b": {"p": "_ibE", "km": 1.5}, "a": {"x": 1}}) == '{"b":{"p":"_ibE","km":1.5},"a":{"x":1}}'


@pytest.fixture
def repo(tmp_path):
    def git(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, check=False,
                              capture_output=True, text=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t"); git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    return tmp_path, git


def _run(path):
    return subprocess.run([sys.executable, str(SCRIPT)], cwd=path, capture_output=True, text=True)


def _conflict(path, git, base, warm, hourly, name="routes_cache.json"):
    (path / name).write_text(json.dumps(base, separators=(",", ":")))
    git("add", "."); git("commit", "-qm", "base")
    git("checkout", "-qb", "warm")
    (path / name).write_text(json.dumps(warm, separators=(",", ":")))
    git("commit", "-qam", "chore: drain route-geometry backlog")
    git("checkout", "-q", "main")
    (path / name).write_text(json.dumps(hourly, separators=(",", ":")))
    git("commit", "-qam", "chore: warm route-geometry cache")
    git("checkout", "-q", "warm")
    assert git("rebase", "main").returncode != 0          # the collision CI hits


def test_both_sides_routes_are_kept(repo):
    path, git = repo
    base = {"1-2": {"p": "a", "km": 1.0}}
    _conflict(path, git, base,
              warm={**base, "3-4": {"p": "w", "km": 2.0}, "5-6": {"x": 1}},
              hourly={**base, "7-8": {"p": "h", "km": 3.0}})
    res = _run(path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert subprocess.run(["git", "rebase", "--continue"], cwd=path, capture_output=True,
                          env={**os.environ, "GIT_EDITOR": "true"}).returncode == 0
    text = (path / "routes_cache.json").read_text()
    assert "\n" not in text
    assert json.loads(text) == {"1-2": {"p": "a", "km": 1.0}, "7-8": {"p": "h", "km": 3.0},
                                "3-4": {"p": "w", "km": 2.0}, "5-6": {"x": 1}}


def test_a_key_this_run_refetched_takes_this_runs_value(repo):
    path, git = repo
    _conflict(path, git, {"1-2": {"x": 1}, "k": {"p": "a", "km": 1.0}},
              warm={"1-2": {"p": "new", "km": 4.0}, "k": {"p": "a", "km": 1.0}},
              hourly={"1-2": {"x": 1}, "k": {"p": "b", "km": 1.1}})
    assert _run(path).returncode == 0
    assert json.loads((path / "routes_cache.json").read_text()) == {
        "1-2": {"p": "new", "km": 4.0}, "k": {"p": "b", "km": 1.1}}


def test_other_conflicted_file_is_refused(repo):
    path, git = repo
    _conflict(path, git, {"r": 1}, {"r": 2}, {"r": 3}, name="geo_context.json")
    res = _run(path)
    assert res.returncode == 1 and "geo_context.json" in res.stdout


def test_broken_json_is_refused(repo):
    path, git = repo
    (path / "routes_cache.json").write_text('{"a":1}')
    git("add", "."); git("commit", "-qm", "base")
    git("checkout", "-qb", "warm")
    (path / "routes_cache.json").write_text('{"a":2}'); git("commit", "-qam", "x")
    git("checkout", "-q", "main")
    (path / "routes_cache.json").write_text('{"a":'); git("commit", "-qam", "y")
    git("checkout", "-q", "warm")
    assert git("rebase", "main").returncode != 0
    res = _run(path)
    assert res.returncode == 1 and "not valid JSON" in res.stdout
