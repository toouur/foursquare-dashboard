"""fetch_ratings.py: one venue carries one rating."""
import json
import sys

import fetch_ratings as fr


def _run(monkeypatch, tmp_path, capsys, fresh, existing):
    out = tmp_path / "venueRatings.json"
    out.write_text(json.dumps(existing), encoding="utf-8")
    monkeypatch.setattr(fr, "fetch_venue_list", lambda token, list_id: fresh)
    monkeypatch.setattr(fr, "fetch_likes_via_lists", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["fetch_ratings.py", "--token", "t", "--out", str(out)])
    fr.main()
    return json.loads(out.read_text(encoding="utf-8")), capsys.readouterr().out


def test_okay_changed_to_like_leaves_okays(monkeypatch, tmp_path, capsys):
    a, b = {"id": "a", "name": "A"}, {"id": "b", "name": "B"}
    data, out = _run(monkeypatch, tmp_path, capsys, [a],
                     {"venueLikes": [], "venueOkays": [a, b], "venueDislikes": [a]})
    assert [e["id"] for e in data["venueLikes"]] == ["a"]
    assert [e["id"] for e in data["venueOkays"]] == ["b"]
    assert data["venueDislikes"] == []
    assert "CHANGED=true" in out


def test_like_listed_twice_is_kept_once(monkeypatch, tmp_path, capsys):
    a = {"id": "a", "name": "A", "createdAt": 5}
    data, _ = _run(monkeypatch, tmp_path, capsys, [a, a],
                   {"venueLikes": [a, a], "venueOkays": [], "venueDislikes": []})
    assert data["venueLikes"] == [a]


def test_failed_fetch_changes_nothing(monkeypatch, tmp_path, capsys):
    old = {"venueLikes": [{"id": "a"}], "venueOkays": [{"id": "b"}], "venueDislikes": []}
    data, out = _run(monkeypatch, tmp_path, capsys, None, old)
    assert data == old
    assert "CHANGED=false" in out
