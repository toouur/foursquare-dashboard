"""fetch_venue_scores.py: free calls only, resumable, never loses an answer."""
from __future__ import annotations

import json

import fetch_venue_scores as fvs
from conftest import make_row

DAY = 20000


class Resp:
    def __init__(self, body, status=200, remaining="400"):
        self.body, self.status_code = body, status
        self.headers = {"X-RateLimit-Limit": "500", "X-RateLimit-Remaining": remaining}

    def json(self):
        return {"response": self.body}


def _rows():
    return [make_row(100, venue_id="a", checkin_id="a1"), make_row(200, venue_id="b", checkin_id="b1"),
            make_row(300, venue_id="b", checkin_id="b2"), make_row(400, venue_id="c", checkin_id="c1"),
            make_row(500, venue_id="d", checkin_id="rf01")]


def _api(answers, max_calls=50):
    asked = []

    def get(url, params, timeout):
        path = url.removeprefix(fvs.BASE + "/")
        asked.append(path)
        a = answers[path]
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, Resp) else Resp(a)
    return fvs.Api("tok", max_calls, getter=get, sleep=0), asked


def _checkin(vid, **venue):
    return {"checkin": {"venue": {"id": vid, **venue}}}


def test_lists_first_then_the_most_visited_by_latest_checkin():
    lst = {"list": {"listItems": {"count": 2, "items": [{"venue": {"id": "a", "rating": 8.24, "ratingSignals": 7}},
                                                        {"venue": {"id": "saved", "rating": 9}}]}}}
    api, asked = _api({"lists/L": lst, "checkins/b2": _checkin("b", rating=7.8, ratingSignals=9),
                       "checkins/c1": _checkin("c")})
    scores: dict = {}
    assert fvs.update(_rows(), ["L"], scores, api, DAY) == "all places asked"
    assert asked == ["lists/L", "checkins/b2", "checkins/c1"]          # rf rows have no check-in to ask
    assert scores == {"_lists": DAY, "a": [8.2, 7, DAY], "saved": [9.0, 0, DAY], "b": [7.8, 9, DAY], "c": [0, 0, DAY]}
    assert json.loads(fvs.dump(scores)) == scores
    api, asked = _api({})
    fvs.update(_rows(), ["L"], scores, api, DAY + 1)
    assert asked == []


def test_stops_on_limit_and_keeps_what_it_has():
    for stop in (Resp({}, 429), Resp({}, 402)):
        api, _ = _api({"checkins/b2": _checkin("b", rating=7.8), "checkins/c1": stop})
        scores = {"_lists": DAY}
        assert "HTTP 4" in fvs.update(_rows(), [], scores, api, DAY)
        assert "b" in scores and "c" not in scores
    api, asked = _api({"checkins/b2": Resp(_checkin("b"), remaining="79")})
    assert fvs.update(_rows(), [], {"_lists": DAY}, api, DAY) == "call budget used" and len(asked) == 1


def test_error_is_not_an_answer_but_a_deleted_checkin_is():
    api, _ = _api({"checkins/b2": Resp({}, 500), "checkins/c1": Resp({}, 404), "checkins/a1": _checkin("a")})
    scores = {"_lists": DAY}
    fvs.update(_rows(), [], scores, api, DAY)
    assert "b" not in scores and scores["c"] == [0, 0, DAY]


def test_old_answers_are_asked_again_rated_first():
    scores = {"a": [0, 0, 1], "b": [7.0, 3, 2], "c": [6.0, 3, DAY - 1]}
    assert fvs.queue(_rows(), scores, DAY) == [("b", "b2"), ("a", "a1")]


def test_merged_venue_answers_for_both_ids():
    api, _ = _api({"checkins/b2": _checkin("b-new", rating=9.0), "checkins/c1": _checkin("c"), "checkins/a1": _checkin("a")})
    scores = {"_lists": DAY}
    fvs.update(_rows(), [], scores, api, DAY)
    assert scores["b-new"][0] == 9.0 and scores["b"] == [0, 0, DAY]


def test_main_writes_and_reports(tmp_path, monkeypatch, capsys):
    csv = tmp_path / "checkins.csv"
    csv.write_text("date,venue_id,checkin_id\n100,a,a1\n", encoding="utf-8")
    api, _ = _api({"lists/self/venuelikes": Resp({}, 404), "lists/self/todos": Resp({}, 404),
                   "checkins/a1": _checkin("a", rating=5)})
    monkeypatch.setattr(fvs, "Api", lambda *a: api)
    out = tmp_path / "venue_scores.json"
    assert fvs.main(["--token", "t", "--csv", str(csv), "--out", str(out)]) == 0
    assert capsys.readouterr().out == "CHANGED=true\nLEFT=0\n"
    assert json.loads(out.read_text(encoding="utf-8"))["a"][0] == 5.0
