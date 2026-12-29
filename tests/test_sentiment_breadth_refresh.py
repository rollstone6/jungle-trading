"""Independent freshness of the HS300 live batch and historical backfill."""
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from app.services import market_sentiment as ms


DAYS = ["2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]


@pytest.fixture
def clock(tmp_path, monkeypatch):
    class Clock(datetime):
        hour_now = 14
        minute_now = 0

        @classmethod
        def now(cls, tz=None):
            return cls(2024, 1, 8, cls.hour_now, cls.minute_now, tzinfo=tz)

    monkeypatch.setattr(ms, "datetime", Clock)
    monkeypatch.setattr(ms, "_breadth_path", lambda: tmp_path / "seed.json")
    monkeypatch.setattr(ms, "_refresh_cons", lambda _: pytest.fail("unexpected constituent fetch"))
    ms._save_breadth({"daily": {DAYS[0]: 48}, "cons": ["600000"], "cons_updated_at": DAYS[0]})
    return Clock


def test_large_history_gap_keeps_current_breadth_separate(clock, monkeypatch):
    monkeypatch.setattr(ms, "BACKFILL_MAX_DAYS", 1)
    monkeypatch.setattr(ms, "_backfill_days", lambda *_: pytest.fail("oversize backfill"))
    monkeypatch.setattr(ms, "_today_breadth", lambda cons: 0)
    snapshot = ms.update_breadth(DAYS)
    assert snapshot["historyGapDays"] == 2 and snapshot["status"] == "stale"
    assert snapshot["asOf"] == snapshot["provisionalDate"] == DAYS[-1]
    assert snapshot["daily"] == {DAYS[0]: 48, DAYS[-1]: 0}
    assert ms._load_breadth()["daily"] == snapshot["daily"]


@pytest.mark.parametrize("partial", [False, True])
def test_history_failures_are_rate_limited_but_today_refreshes(clock, monkeypatch, partial):
    calls = []

    def fill(cons, need):
        calls.append(need)
        if len(calls) == 1:
            if partial:
                return {DAYS[1]: 63, DAYS[2]: float("nan")}
            raise RuntimeError("history unavailable")
        return dict.fromkeys(need, 55)

    monkeypatch.setattr(ms, "_backfill_days", fill)
    monkeypatch.setattr(ms, "_today_breadth", lambda _: 45 + clock.minute_now)
    for minute in (0, 29):
        clock.minute_now = minute
        snap = ms.update_breadth(DAYS)
        assert snap["daily"][DAYS[-1]] == 45 + minute
        assert snap["historyGapDays"] == (1 if partial else 2)
        assert DAYS[2] not in snap["daily"] and snap["status"] == "stale"
        assert calls == [DAYS[1:3]]
    clock.minute_now = 30
    recovered = ms.update_breadth(DAYS)
    assert calls[-1] == ([DAYS[2]] if partial else DAYS[1:3])
    assert recovered["status"] == "ok" and recovered["historyGapDays"] == 0
    assert recovered["daily"][DAYS[1]] == (63 if partial else 55)
    assert "backfill_attempt_at" not in ms._load_breadth()


def test_close_waits_for_dated_final_quotes_without_losing_history(clock, monkeypatch):
    monkeypatch.setattr(ms, "MIN_VALID_STOCKS", 1)
    monkeypatch.setattr(ms, "_backfill_days", lambda _, need: dict.fromkeys(need, 60))

    def quote(stamp, last):
        fields = [""] * 31
        fields[3], fields[4], fields[6], fields[30] = last, "10", "300", stamp
        return 'v_sh600000="' + "~".join(fields) + '";'

    rows = [quote("20240108140000", "12"), quote("20240105151000", "9")]
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: SimpleNamespace(
        text="\n".join(rows), raise_for_status=lambda: None))
    assert ms.update_breadth(DAYS)["daily"][DAYS[-1]] == 100
    clock.hour_now = 15
    rows.append(quote("2024010815xxxx", "12"))
    waiting = ms.update_breadth(DAYS)
    assert waiting["status"] == "stale" and waiting["asOf"] == DAYS[-2]
    assert waiting["daily"][DAYS[-2]] == 60 and DAYS[-1] not in ms._load_breadth()["daily"]
    rows.append(quote("20240108150000", "9"))
    closed = ms.update_breadth(DAYS)
    assert closed["status"] == "ok" and closed["provisionalDate"] is None
    assert ms._load_breadth()["daily"][DAYS[-1]] == 0
