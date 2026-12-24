# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""fetch_lists — a short or failed answer never shrinks lists.json (no network here)."""
from __future__ import annotations

import json

import fetch_lists as fl


def _item(vid):
    return {"createdAt": 1, "venue": {"id": vid, "name": vid.upper()}}


class _Api:
    """lists: {id: (updatedAt, count Swarm reports, [venue ids it returns])}"""

    def __init__(self, lists, total=None, broken=()):
        self.lists, self.total, self.broken, self.read = lists, total, broken, []

    def __call__(self, url, params, timeout=30):
        if url.endswith("/users/self/lists"):
            items = [{"id": k, "name": k, "updatedAt": u, "listItems": {"count": n}}
                     for k, (u, n, _) in self.lists.items()][params["offset"]:]
            return {"lists": {"count": self.total or len(self.lists), "items": items}}
        lid = url.rsplit("/", 1)[1]
        self.read.append(lid)
        if lid in self.broken:
            raise RuntimeError("403 for url: https://x/?oauth_token=SECRET")
        _, n, vids = self.lists[lid]
        return {"list": {"listItems": {"count": n, "items": [_item(v) for v in vids][params["offset"]:]}}}


def _run(monkeypatch, tmp_path, api, stored, *args):
    monkeypatch.setattr(fl, "_get", api)
    monkeypatch.setattr(fl.time, "sleep", lambda s: None)
    out = tmp_path / "lists.json"
    out.write_text(json.dumps({"items": [
        {"id": k, "name": k, "updatedAt": u, "listItems": {"count": len(v), "items": [_item(x) for x in v]}}
        for k, (u, v) in stored.items()]}), encoding="utf-8")
    rc = fl.main(["--token", "SECRET", "--out", str(out), *args])
    got = {x["id"]: x for x in json.loads(out.read_text(encoding="utf-8"))["items"]}
    return rc, {k: [i["venue"]["id"] for i in x["listItems"]["items"]] for k, x in got.items()}, got


def test_reads_only_lists_whose_date_or_count_moved(monkeypatch, tmp_path, capsys):
    api = _Api({"same": (1, 1, ["a"]), "edited": (9, 2, ["a", "b"]), "shrunk": (1, 1, ["a"])})
    rc, places, _ = _run(monkeypatch, tmp_path, api,
                         {"same": (1, ["a"]), "edited": (1, ["a"]), "shrunk": (1, ["a", "gone"])})
    assert rc == 0 and api.read == ["edited", "shrunk"]
    assert places == {"same": ["a"], "edited": ["a", "b"], "shrunk": ["a"]}
    assert capsys.readouterr().out.split() == ["CHANGED=true", "FAILED=0"]


def test_failed_or_incomplete_list_keeps_its_places_and_is_retried(monkeypatch, tmp_path, capsys, caplog):
    lists = {"ok": (9, 1, ["z"]), "err": (9, 2, ["x"]), "short": (9, 3, ["x"])}
    stored = {"ok": (1, ["a"]), "err": (1, ["a", "b"]), "short": (1, ["a", "b", "c"])}
    rc, places, got = _run(monkeypatch, tmp_path, _Api(lists, broken=("err",)), stored)
    assert rc == 0 and places == {"ok": ["z"], "err": ["a", "b"], "short": ["a", "b", "c"]}
    assert got["err"]["updatedAt"] == got["short"]["updatedAt"] == 1      # still old → read again next run
    assert "FAILED=2" in capsys.readouterr().out and "SECRET" not in caplog.text


def test_incomplete_directory_or_no_answer_leaves_the_file_alone(monkeypatch, tmp_path, capsys):
    stored = {"a": (1, ["x"]), "b": (1, ["y"])}
    rc, places, _ = _run(monkeypatch, tmp_path, _Api({"a": (1, 1, ["x"])}, total=2), stored)
    assert rc == 1 and places == {"a": ["x"], "b": ["y"]}
    rc, places, _ = _run(monkeypatch, tmp_path, _Api({}), stored)
    assert rc == 1 and places == {"a": ["x"], "b": ["y"]}
    assert "CHANGED=true" not in capsys.readouterr().out


def test_list_deleted_on_foursquare_disappears(monkeypatch, tmp_path):
    rc, places, _ = _run(monkeypatch, tmp_path, _Api({"a": (1, 1, ["x"])}), {"a": (1, ["x"]), "b": (1, ["y"])})
    assert rc == 0 and places == {"a": ["x"]}
