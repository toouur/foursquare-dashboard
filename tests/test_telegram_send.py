# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""telegram_send — the shared Telegram call: which failures are retried, and the token never leaks."""
from __future__ import annotations

import pytest
import requests

import telegram_send as ts


class Resp:
    def __init__(self, status=200, text=""):
        self.status_code, self.text, self.ok = status, text, status < 400


class Session:
    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        r = self.outcomes.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def slept(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(ts.time, "sleep", waits.append)
    return waits


def test_ok_first_try(slept):
    s = Session(Resp())
    assert ts.send_message("T0K", "42", "hi", session=s) == (True, "")
    url, kw = s.calls[0]
    assert url == "https://api.telegram.org/botT0K/sendMessage"
    assert kw["data"] == {"chat_id": "42", "text": "hi", "disable_web_page_preview": "true", "parse_mode": "HTML"}
    assert slept == []


def test_plain_text_has_no_parse_mode(slept):
    s = Session(Resp())
    assert ts.send_message("t", "c", "a < b", html=False, session=s)[0]
    assert "parse_mode" not in s.calls[0][1]["data"]


def test_connection_reset_is_retried(slept):
    s = Session(requests.ConnectionError("Connection reset by peer"), Resp())
    assert ts.send_message("t", "c", "hi", session=s) == (True, "")
    assert len(s.calls) == 2 and slept == [5]


@pytest.mark.parametrize("status", [429, 500, 502])
def test_rate_limit_and_server_errors_are_retried(slept, status):
    s = Session(Resp(status), Resp(status), Resp())
    assert ts.send_message("t", "c", "hi", session=s)[0]
    assert len(s.calls) == 3 and slept == [5, 20]


def test_gives_up_after_three_attempts(slept):
    s = Session(*(requests.ConnectionError("down") for _ in range(3)))
    ok, detail = ts.send_message("1:AAA", "c", "hi", session=s)
    assert not ok and "connection error" in detail
    assert len(s.calls) == ts.ATTEMPTS and slept == [5, 20]


def test_client_error_is_not_retried(slept):
    s = Session(Resp(400, "Bad Request: can't parse entities"))
    ok, detail = ts.send_message("1:AAA", "c", "<b", session=s)
    assert not ok and detail.startswith("400 ") and len(s.calls) == 1 and slept == []


def test_read_timeout_is_not_retried(slept):
    # the message may already be delivered — a retry could post it twice
    s = Session(requests.ReadTimeout("read timed out"))
    ok, detail = ts.send_message("1:AAA", "c", "hi", session=s)
    assert not ok and "request error" in detail and len(s.calls) == 1 and slept == []


def test_token_never_in_detail(slept):
    tok = "123:SECRET"
    s = Session(*(requests.ConnectionError(f"https://api.telegram.org/bot{tok}/sendMessage reset")
                  for _ in range(3)))
    ok, detail = ts.send_message(tok, "c", "hi", session=s)
    assert not ok and tok not in detail and "***" in detail
    s = Session(Resp(401, f"bad token {tok}"))
    assert tok not in ts.send_message(tok, "c", "hi", session=s)[1]


def test_defaults_to_requests_module(monkeypatch, slept):
    seen = []
    monkeypatch.setattr(requests, "post", lambda url, **kw: seen.append(url) or Resp())
    assert ts.post("t", "getMe", {})[0] and seen == ["https://api.telegram.org/bott/getMe"]
