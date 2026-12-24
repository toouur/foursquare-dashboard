# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""
telegram_send.py — one Telegram Bot API call with the retry every bot shares.

The visits report proved it first (2026-12-15: "Connection reset by peer" in the
TLS handshake failed the ping); the check-in echo hit the same reset on
2026-12-07 and 2026-12-22. Retried: a failed connection, 429 and 5xx — none of
them can have delivered the message. NOT retried: a read timeout (Telegram may
already have posted it, a retry would post it twice) and any other 4xx.
The error detail never carries the bot token (it is part of the request URL).

Callers: visits_report.py, telegram_on_this_day.py (+ telegram_checkin_echo.py
through its tg_send), audit_report.py, sweep_overlaps.py.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

log = logging.getLogger(__name__)

ATTEMPTS = 3
BACKOFF = (5, 20)   # seconds before the 2nd and 3rd attempt


def post(token: str, method: str, data: dict[str, Any], *, timeout: float = 30,
         session: Any = None) -> tuple[bool, str]:
    """POST `data` to bot<token>/<method>; (ok, error detail with the token masked)."""
    http = session if session is not None else requests

    def redact(s: str) -> str:
        return s.replace(token, "***") if token else s

    url = f"https://api.telegram.org/bot{token}/{method}"
    detail = ""
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(BACKOFF[min(attempt, len(BACKOFF)) - 1])
        try:
            r = http.post(url, timeout=timeout, data=data)
        except requests.ConnectionError as exc:
            detail = redact(f"connection error: {exc}")
        except requests.RequestException as exc:
            return False, redact(f"request error: {exc}")
        else:
            if r.ok:
                return True, ""
            detail = redact(f"{r.status_code} {r.text[:300]}")
            if r.status_code != 429 and r.status_code < 500:
                return False, detail
        log.warning("Telegram %s attempt %d/%d failed: %s", method, attempt + 1, ATTEMPTS, detail)
    return False, detail


def send_message(token: str, chat: str, text: str, *, html: bool = True,
                 session: Any = None) -> tuple[bool, str]:
    """sendMessage with link previews off; parse_mode HTML unless html=False."""
    data = {"chat_id": chat, "text": text, "disable_web_page_preview": "true"}
    if html:
        data["parse_mode"] = "HTML"
    return post(token, "sendMessage", data, session=session)
