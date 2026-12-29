"""持仓图分钟线的边界与缺报处理，不依赖网络。"""
import json
from datetime import datetime, timezone

import pytest

from app.services.chart_minutes import build_minute_chart, minute_chart_stale


def bar(stamp, op=10, high=12, low=9, close=11, volume=100):
    return dict(date=stamp, open=op, high=high, low=low, close=close, volume=volume)


FRIDAY = [
    bar("2026-12-25 14:00:00"),
    bar("2026-12-25 15:00:00"),
]
MONDAY = [
    bar("2026-12-28 10:30:00", 10, 11, 9, 10.5, 100),
    bar("2026-12-28 11:30:00", 10.5, 13, 10, 12, 200),
    bar("2026-12-28 14:00:00", 12, 14, 11, 13, 500),
    bar("2026-12-28 15:00:00", 13, 13, 10, 11, 300),
]


def monday(hhmm):
    return datetime.fromisoformat(f"2026-12-28 {hhmm}")


def test_sorted_normalized_and_deduplicated_before_half_day_aggregation():
    rows = [bar("2026-12-28 10:30", volume=40), *reversed(MONDAY), bar("2026-12-28 11:30", low=20)]
    original = json.dumps(rows)
    hourly = build_minute_chart(rows, "60m", monday("15:01"))
    assert hourly["kline"] == [{**r, "date": r["date"][:16]} for r in MONDAY]
    assert not hourly["intraday"] and not hourly["needs_refresh"]
    assert build_minute_chart(rows, "120m", monday("15:01")) == {
        "period": "120m", "latest_date": "2026-12-28 15:00", "intraday": False, "needs_refresh": False,
        "kline": [bar("2026-12-28 11:30", 10, 13, 9, 12, 300),
                  bar("2026-12-28 15:00", 12, 14, 10, 11, 800)],
    }
    assert json.dumps(rows) == original


def test_truncated_first_day_and_missing_slots_never_pair_across_sessions_or_overnight():
    rows = FRIDAY[1:] + MONDAY[1:] + [bar("2026-12-29 10:30")]
    payload = build_minute_chart(rows, "120m", datetime(2026, 12, 29, 12))
    assert payload["kline"] == [bar("2026-12-28 15:00", 12, 14, 10, 11, 800)]
    assert payload["needs_refresh"] and not payload["intraday"]
    assert build_minute_chart(MONDAY[1:2], "120m", monday("11:09"))["kline"] == []


@pytest.mark.parametrize(("when", "hourly", "half_day", "forming"), [
    ("09:29", 0, 0, False),
    ("09:45", 1, 1, True),
    ("10:30", 1, 1, False),
    ("10:31", 2, 1, True),
    ("11:30", 2, 1, False),
    ("12:57", 2, 1, False),
    ("13:05", 3, 2, True),
    ("14:01", 4, 2, True),
    ("15:00", 4, 2, False),
])
def test_market_boundaries_do_not_reveal_unstarted_bars(when, hourly, half_day, forming):
    rows = FRIDAY + MONDAY + [bar("2026-12-29 10:30")]
    for period, count in (("60m", hourly + 2), ("120m", half_day + 1)):
        data = build_minute_chart(rows, period, monday(when))
        assert len(data["kline"]) == count
        assert data["intraday"] is (forming or (period == "120m" and when == "10:30"))
        assert not data["needs_refresh"]
        if period == "120m" and when in ("09:45", "10:30"):
            assert data["kline"][-1] == {**MONDAY[0], "date": "2026-12-28 11:30"}


def test_timezone_aware_caller_and_cached_incomplete_bar_cannot_become_final():
    now = datetime(2026, 12, 28, 6, 25, tzinfo=timezone.utc)
    data = build_minute_chart(FRIDAY + MONDAY[:3], "120m", now)
    assert data["latest_date"] == "2026-12-28 15:00"
    assert data["intraday"] and not data["needs_refresh"]
    assert minute_chart_stale(data, monday("15:00"))
    after = build_minute_chart(FRIDAY + MONDAY[:3], "120m", monday("15:01"))
    assert after["latest_date"] == "2026-12-28 11:30"
    assert after["needs_refresh"] and not after["intraday"]


@pytest.mark.parametrize("period", ["60m", "120m"])
def test_weekend_previous_close_and_missing_preceding_period(period):
    for day in (26, 27, 28):
        now = datetime(2026, 12, day, 8)
        assert not build_minute_chart(FRIDAY, period, now)["needs_refresh"]
        assert build_minute_chart(FRIDAY[:1], period, now)["needs_refresh"]
    data = build_minute_chart(FRIDAY + MONDAY[2:], period, monday("13:32"))
    assert data["intraday"] and data["needs_refresh"]


def test_invalid_ohlcv_or_timestamp_are_discarded():
    stamp = "2026-12-28 10:30"
    bad = [None, [], {}, bar("2026-12-28"), bar("2026-12-26 10:30"), bar("2026-12-28 11:00"),
           bar("2026-12-28 10:30:01"), bar(stamp, close=0), bar(stamp, volume=-1),
           bar(stamp, low=0), bar(stamp, high=float("inf")), bar(stamp, op=True),
           bar(stamp, close=float("nan")), bar(stamp, volume=None)]
    empty = build_minute_chart(bad, "60m", monday("16:00"))
    assert empty == dict(kline=[], period="60m", latest_date="", intraday=False, needs_refresh=True)
    with pytest.raises(ValueError):
        build_minute_chart(MONDAY, "30m", monday("15:00"))
