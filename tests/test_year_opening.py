# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""What the year summary says while that year is still running."""
import datetime as dt
import re

import pytest

import metrics
from conftest import make_row
from metrics import stats

UTC = dt.timezone.utc


def _summary(monkeypatch, now: dt.datetime, year: int) -> str:
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(stats, "datetime", Clock)
    rows = [make_row(int(dt.datetime(y, m, 5, 6 + k, tzinfo=UTC).timestamp()), city="Minsk", country="Belarus",
                     category="Park", venue=f"V{k}", venue_id=f"v{k}", lat="53.9", lng="27.56", checkin_id=f"{y}-{m}-{k}")
            for y, months in ((2025, range(1, 13)), (2026, range(1, 13)), (2027, (1,))) for m in months for k in range(9)]
    out, _ = metrics.process(rows, {})
    return re.sub("<[^>]+>", "", next(y["vivid"] for y in out["year_summaries"] if y["year"] == year))


@pytest.mark.parametrize("now", [dt.datetime(2027, 1, 13, 20, tzinfo=UTC),
                                 dt.datetime(2026, 12, 31, 22, 30, tzinfo=UTC)])  # already 2027 at home
def test_a_year_that_just_began_gets_no_verdict(monkeypatch, now):
    text = _summary(monkeypatch, now, 2027)
    assert text.startswith("The year has only just begun")
    assert "in January, and for now it stands at V8" in text or "in January; the latest is V8" in text
    assert "January the fullest" not in text and "January that burned" not in text and "peaking" not in text


def test_a_finished_year_keeps_its_ending(monkeypatch):
    now = dt.datetime(2027, 1, 13, 20, tzinfo=UTC)
    text = _summary(monkeypatch, now, 2026)
    assert "latest" not in text and "for now" not in text and "V8" in text
