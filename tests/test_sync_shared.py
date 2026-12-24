"""sync_shared.py: the other site's constants are swapped, approved differences are pinned by hash."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sync_shared as ss  # noqa: E402


@pytest.fixture
def repos(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    for r in (a, b):
        (r / "scripts").mkdir(parents=True)
    monkeypatch.setattr(ss, "ROOT", a)
    monkeypatch.setattr(ss, "SHARED_CONFIG", ())
    return a, b


KNOWN: dict = {"diffs": {}, "only_here": [], "only_there": []}


def test_site_constants_are_not_drift(repos):
    a, b = repos
    (a / "scripts/x.py").write_bytes(b'U = "https://4sq.pages.dev"\r\n')
    (b / "scripts/x.py").write_bytes(b'U = "https://swarm-journal.pages.dev"\n')
    assert ss.drift(b, KNOWN) == []


def test_one_sided_change_and_new_file_are_drift(repos):
    a, b = repos
    (a / "scripts/x.py").write_text("a = 1\n")
    (b / "scripts/x.py").write_text("a = 2\n")
    (a / "scripts/new.py").write_text("")
    assert ss.drift(b, KNOWN) == ["scripts/new.py: missing in b", "scripts/x.py: differs"]
    assert ss.drift(b, {**KNOWN, "only_here": ["scripts/new.py"]}) == ["scripts/x.py: differs"]


def test_approved_difference_survives_a_change_made_on_both_sides(repos):
    a, b = repos
    known = {**KNOWN, "diffs": {"scripts/x.py": {"sha": ss.diff_sha("one\n", "two\n")}}}
    (a / "scripts/x.py").write_text("new\none\n")
    (b / "scripts/x.py").write_text("new\ntwo\n")
    assert ss.drift(b, known) == []
    (b / "scripts/x.py").write_text("new\nthree\n")
    assert ss.drift(b, known) == ["scripts/x.py: the approved difference changed"]


def test_every_approved_difference_says_why():
    doc = json.loads((Path(__file__).resolve().parents[1] / ss.DIFFS).read_text(encoding="utf-8"))
    assert all(d["why"] and d["sha"] for d in doc["diffs"].values())
    here = ss.code_files(Path(__file__).resolve().parents[1])
    assert set(doc["only_here"]) | set(doc["diffs"]) <= here
