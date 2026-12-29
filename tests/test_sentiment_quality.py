"""Offline checks for close-only signals, comparable outcomes and chart refresh."""
import asyncio
import json
from datetime import datetime, timedelta

import pandas as pd
import pytest

from app.services import market_sentiment as ms, quant_jobs as jobs


def prices(values):
    dates = pd.bdate_range("2024-01-01", periods=len(values))
    return pd.DataFrame(dict(date=dates, open=values, close=values, low=values, high=values))


def at(frame, hour=16):
    return frame.date.iloc[-1].to_pydatetime().replace(hour=hour)


@pytest.mark.parametrize("kind,direction", [("gold", 1), ("silver", -1)])
def test_trend_signal_immutable_and_matched_after_twenty_closes(kind, direction):
    values = [120] * 100 + [100] * 19 + [99, 103]
    if direction < 0:
        values = [220 - v for v in values]
    df = prices(values)
    extended = prices(values + [values[-1]] * 19 + [values[-1] + direction * .001])
    intraday = ms._compute_core(df, None, {}, now=at(df, 14))
    assert intraday["intraday"]
    assert intraday["experimental"]["markers"][-1] is None
    closed = ms._compute_core(df, None, {}, now=at(df))
    assert closed["experimental"]["markers"][-1] == kind
    assert closed["experimental"]["signals"][0]["date"] == closed["asOf"]
    assert closed == ms._compute_core(extended, None, {}, now=at(df))
    pending = ms._compute_core(extended, None, {}, now=at(extended, 14))
    assert pending["experimental"][kind]["count"] == 0
    final = ms._compute_core(extended, None, {}, now=at(extended))
    assert final["experimental"]["markers"][-21] == kind
    assert final["experimental"][kind]["count"] == final["experimental"][kind]["hits"] == 1
    # The nonzero return rounds to 0.00%, but direction is assessed before rounding.
    assert final["experimental"][kind]["avg"] == 0


def test_flat_sessions_never_count_as_down_and_duplicate_rows_are_not_sessions():
    df = prices([100] * 140)
    expected = ms._compute_core(df, None, {}, now=at(df))
    assert expected["randomBaseline"] == {"days": 100, "up_prob": 0, "down_prob": 0}
    mixed = pd.concat([df.iloc[::-1], df.iloc[[81]]], ignore_index=True)
    assert ms._compute_core(mixed, None, {}, now=at(df)) == expected


@pytest.mark.parametrize("missing", [None, float("nan"), 101, -1])
def test_missing_breadth_does_not_validate_a_cross_or_reuse_yesterdays_flow(missing):
    df = prices([120] * 100 + [100] * 19 + [99, 103])
    dates = df.date.dt.strftime("%Y-%m-%d").tolist()
    daily = dict.fromkeys(dates, 75)
    daily[dates[-1]] = missing
    flow = {dates[-2]: 2}
    data = ms._compute_core(df, {"daily": daily}, flow, now=at(df))
    assert data["latest"]["force"] is None
    assert data["latest"]["finger"] is None
    json.dumps(data, allow_nan=False)
    daily[dates[-1]] = 75
    # A gap after the first flow record is pending, not a pre-coverage double signal.
    pending = ms._compute_core(df, {"daily": daily}, flow, now=at(df))
    assert pending["latest"]["finger"] is None and pending["forcePending"]
    flow[dates[-1]] = 2
    closed = ms._compute_core(df, {"daily": daily}, flow, now=at(df))
    assert closed["latest"]["finger"] == "gold"
    assert ms._compute_core(df, {"daily": daily}, flow, now=at(df, 14))["latest"]["finger"] is None


def test_seed_warmup_and_provisional_refresh(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2024, 1, 8, 14, tzinfo=tz)

    monkeypatch.setattr(ms, "datetime", Clock)
    today = "2024-01-08"
    daily = {"2024-01-04": None, "2024-01-05": 35, today: 40}
    monkeypatch.setattr(ms, "_load_breadth", lambda: {"daily": daily, "provisional_date": today})
    monkeypatch.setattr(ms, "_save_breadth", lambda d: None)
    monkeypatch.setattr(ms, "_ensure_cons", lambda d: ["000001"])
    monkeypatch.setattr(ms, "_backfill_days", lambda *_: pytest.fail("pre-seed backfill"))
    monkeypatch.setattr(ms, "_today_breadth", lambda *_: 59)
    updated = ms.update_breadth(["2024-01-03", *daily])
    assert updated["daily"][today] == 59
    assert updated["provisionalDate"] == today


def test_snapshot_expiry_and_close_in_shanghai():
    stamp = datetime(2024, 1, 8, 14, 58, tzinfo=ms.SHANGHAI)
    snap = dict(generatedAt=stamp.isoformat(), asOf="2024-01-08")
    assert ms.snapshot_fresh(snap, stamp + timedelta(seconds=59))
    assert not ms.snapshot_fresh(snap, stamp + timedelta(minutes=1))
    assert not ms.snapshot_fresh(snap, stamp + timedelta(minutes=2))
    stamp = stamp.replace(hour=15)
    snap["generatedAt"] = stamp.isoformat()
    assert ms.snapshot_fresh(snap, stamp + timedelta(hours=1))
    snap["asOf"] = "2024-01-05"
    assert not ms.snapshot_fresh(snap, stamp + timedelta(minutes=5))
    assert not ms.snapshot_fresh({}, stamp)


def test_cache_preview_never_finishes_a_forced_refresh(monkeypatch, tmp_path):
    for name, value in [("_JOBS", {}), ("_RESULTS", {}), ("_TASKS", set()), ("_GATE", None)]:
        monkeypatch.setattr(jobs, name, value)
    monkeypatch.setattr(jobs.qs, "DATA_DIR", tmp_path)
    old = {"series": [1], "experimental": {"markers": [None]}, "asOf": "2024-01-05"}
    new = {**old, "asOf": "2024-01-08"}
    (tmp_path / "quant_scan_example.json").write_text(json.dumps(old))
    calls = []

    def compute():
        calls.append(1)
        return new

    def fail():
        raise RuntimeError("provider unavailable")

    async def check():
        async def fetch(fn=compute, **kwargs):
            return await jobs.run_snapshot("example", fn, lambda _: True, **kwargs)

        assert await fetch() == dict(old, status="ready")
        submitting = await fetch(force=True)
        assert submitting["status"] == "scanning" and submitting["preview"] == old
        polling = await fetch(poll=True)
        assert polling["status"] == "scanning" and "preview" not in polling
        await asyncio.gather(*jobs._TASKS)
        assert await fetch(poll=True) == dict(new, status="ready")
        expired = await jobs.run_snapshot("example", compute, lambda _: False, poll=True)
        assert expired["status"] == "ready" and expired["expired"]
        assert calls == [1]
        await fetch(fail, force=True)
        await asyncio.gather(*jobs._TASKS)
        assert (await fetch(poll=True))["status"] == "error"
        cooldown = await fetch()
        assert cooldown["status"] == "error" and cooldown["preview"] == new

    asyncio.run(check())


def test_rebound_and_flow_marks_wait_for_real_data_and_close():
    df = prices([100] * 120 + [105])
    prev, last = df.date.dt.strftime("%Y-%m-%d").tolist()[-2:]
    daily = dict.fromkeys(df.date.dt.strftime("%Y-%m-%d"), 10)
    daily.pop(last)
    for hour in (14, 16):
        snap = ms._compute_core(df, {"daily": daily}, {prev: -2, last: 4}, now=at(df, hour))
        assert not any(s["date"] == last for s in snap["signals"])
        assert snap["latest"]["mark"] == (None if hour == 14 else "吸")


def test_same_events_for_overlapping_windows():
    import math

    df = prices([100 + 12 * math.sin(i / 12) + 2 * math.cos(i / 3) for i in range(1600)])
    data = ms._compute_core(df, None, {}, now=at(df), include_long=True)
    five = ms._compute_core(df, None, {}, now=at(df), years=5)
    assert data["series"] == five["series"]
    assert data["backtest"]["long"]["baseline"] == five["randomBaseline"]
    for kind in ("gold", "silver"):
        for rule in ("backtest", "experimental"):
            assert data[rule]["long"][kind] == five[rule][kind]
            assert data[rule][kind]["count"] <= five[rule][kind]["count"]
    assert data["experimental"]["markers"] == five["experimental"]["markers"]


def test_authenticated_api_preview_and_refresh(monkeypatch, tmp_path):
    import httpx
    from app.models import database
    from session_helper import sign_in

    monkeypatch.setenv("SITE_PASSWORD", "offline-sentiment-test")
    import app.main as main
    monkeypatch.setattr(main, "SITE_PASSWORD", "offline-sentiment-test")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()
    monkeypatch.setattr(jobs.qs, "DATA_DIR", tmp_path)
    for name, value in [("_JOBS", {}), ("_RESULTS", {}), ("_TASKS", set()), ("_GATE", None)]:
        monkeypatch.setattr(jobs, name, value)
    df = prices([100, 101, 99] * 60)
    snap = ms._compute_core(df, None, {}, now=at(df), include_long=True)
    prev = {**snap, "asOf": "2023-12-29"}
    jobs.prime(ms.CACHE_KEY, prev)

    def compute():
        return {**snap, "generatedAt": datetime.now(ms.SHANGHAI).isoformat()}

    monkeypatch.setattr(ms, "compute_sentiment_cached", compute)
    sketch = {"status": "index", "series": [], "asOf": "2023-12-31"}
    monkeypatch.setattr(ms, "index_preview", lambda: sketch)

    async def check():
        path = "/api/quant/sentiment"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="https://testserver") as client:
            assert (await client.get(path)).status_code == 403
            assert (await client.get(path + "?preview=1")).status_code == 403
            await sign_in(client, main)
            assert (await client.get(path + "?preview=1")).json() == sketch
            first = (await client.get(path + "?refresh=1")).json()
            assert first["status"] == "scanning" and first["preview"] == prev
            assert first["waiting"] and "indexPreview" not in first
            await asyncio.gather(*jobs._TASKS)
            ready = (await client.get(path + "?refresh=1&poll=1")).json()
            assert ready["status"] == "ready" and ready["asOf"] == snap["asOf"]
            assert ready["expired"] and ready["refreshAfterSeconds"] == 0
            assert ready["experimental"]["long"] == snap["experimental"]["long"]
            jobs._RESULTS.clear()
            cold = (await client.get(path)).json()
            assert cold["status"] == "scanning" and cold["indexPreview"] and "preview" not in cold
            await asyncio.gather(*jobs._TASKS)

    asyncio.run(check())
