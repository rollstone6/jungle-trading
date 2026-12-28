"""综合扫描后台任务。所有行情均为合成值，使用隔离的账户与扫描库。"""
import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from app.models import database
from app.services import quant_jobs
from app.services import quant_overview as ov
from test_invitations import invite, register, site  # noqa: F401
from test_overview_evaluator import bars


URL = "/api/quant/overview"


def positions(*codes):
    with closing(database.get_db()) as db, db:
        db.execute("DELETE FROM positions")
        db.executemany("INSERT INTO positions(code,name,quantity,cost_price) VALUES(?,?,?,?)",
                       [(code, "自定义名称" + code, 0 if code == "513310" else 100, 123.9876) for code in codes])


def finish():
    # 与实际 worker 同列，提交哨兵可避免基于时间猜测测试何时完成。
    ov._COORDINATOR.submit(lambda: None).result(timeout=12)


@pytest.fixture
def market(site, monkeypatch):
    calls = []
    sample = bars(120)

    def load(symbol, timeframe, refresh):
        calls.append((symbol, timeframe, refresh))
        return sample if symbol != "600008" else None

    def pool(n=6):
        return [{"symbol": str(600001 + i), "name": f"样本{i}"} for i in range(n)]

    monkeypatch.setattr(ov.overview_market, "load_bars", load)
    monkeypatch.setattr(ov.overview_market, "market_universe",
                        lambda cancelled: (pool(), {"source": "模拟", "warning": "演示提示"}))
    monkeypatch.setattr(ov.quant_scan, "_pool", lambda: pool(2))
    positions("600002", "513310")
    yield site.admin, calls, pool
    finish()


def test_idle_and_live_holdings_badges_do_not_require_rescan(market):
    client, calls, pool = market
    r = client.get(URL)
    assert r.json()["status"] == "idle" and "no-store" in r.headers["cache-control"]
    assert not calls
    start = client.post(URL).json()
    assert start["status"] in ("scanning", "ready")
    finish()
    d = client.get(URL).json()
    assert d["status"] == "ready" and d["source"] == "模拟" and d["warning"] == "演示提示"
    assert d["total"] == d["matched"] == d["processed"] == len(calls) == 7
    assert {r["symbol"] for r in d["rows"][:2]} == {"600002", "513310"}
    assert d["counts"]["held"] == 2 and all(r["held"] for r in d["rows"][:2])
    assert all(not r["held"] for r in d["rows"][2:])
    assert all(period == "1d" and not force for _, period, force in calls)
    assert len({s for s, _, _ in calls}) == 7 and len(calls) == 7
    assert "123.9876" not in json.dumps(d) and "quantity" not in json.dumps(d)
    assert "自定义名称600002" not in str(d)
    assert client.get(URL, params={"query": "样本1", "held": 1}).json()["matched"] == 1
    positions("600003", "000001")
    d = client.get(URL, params={"held": 1}).json()
    assert [r["symbol"] for r in d["rows"]] == ["600003"]
    assert "重新扫描" in d["warning"] and d["runId"] == start["runId"]
    assert len(calls) == 7
    client.post(URL)
    finish()
    assert len(calls) == 14 and all(f for _, _, f in calls[7:])
    assert client.get(URL, params={"held": 1}).json()["matched"] == 2


def test_filter_before_pagination_and_count_unverified_trigger_separately(market, monkeypatch):
    client, calls, pool = market
    positions("600001", "600502", "513310")
    monkeypatch.setattr(ov.overview_market, "market_universe", lambda cancelled: (pool(600), {"source": "全部"}))

    class Synthetic:
        intraday = False

        def __init__(self, strategy, mode):
            pass

        def evaluate(self, stock, daily, intraday):
            code = stock["symbol"]
            if code == "600008":
                raise ValueError("这条内部信息不应透传")
            return dict(**stock, signal={"date": "2026-12-01"} if code.endswith("2") else None,
                        trend={"pass": code.endswith(("2", "4"))}, box={"has_box": True} if code.endswith("2") else None,
                        errors={"signal": "未经核验"} if code == "600502" else {})

    monkeypatch.setattr(ov.quant_scan, "OverviewEvaluator", Synthetic)
    client.post(URL)
    finish()
    d = client.get(URL).json()
    assert d["counts"] == dict(signal=59, box=60, trend=120, triple=59, any=120, error=2, held=3)
    assert d["processed"] == d["matched"] == d["total"] == 601
    assert len(calls) == len(set(calls)) == 601 and len(d["rows"]) == 50
    assert client.get(URL, params={"match": "triple", "held": 1}).json()["matched"] == 0
    last = client.get(URL, params={"match": "triple", "page": 200}).json()
    assert last["page"] == 2 and last["matched"] == 59 and len(last["rows"]) == 9
    assert client.get(URL, params={"query": "600592", "match": "signal"}).json()["matched"] == 1
    bad = client.get(URL, params={"match": "error"}).json()
    assert "内部信息" not in str(bad)
    assert {r["symbol"] for r in bad["rows"]} == {"600008", "600502"}
    for key in ("signal", "box", "trend", "any", "triple", "error"):
        assert client.get(URL, params={"match": key}).json()["matched"] == d["counts"][key]
    assert client.get(URL, params={"query": "%"}).json()["matched"] == 0


def test_shift_filter_uses_confirmed_rows_and_sorts_before_pagination(market, monkeypatch):
    client, calls, pool = market
    positions("600001", "600004")
    monkeypatch.setattr(ov.overview_market, "market_universe", lambda cancelled: (pool(60), {"source": "全部"}))

    def evaluate(self, stock, daily, intraday):
        n = int(stock["symbol"][-2:])
        shift = dict(available=n != 3, confirmed=n != 2, triggered=n != 5, strengthPp=n / 10)
        return dict(**stock, signal=None, trend=None, box=None, errors={}, chipShift=shift)

    monkeypatch.setattr(ov.quant_scan.OverviewEvaluator, "evaluate", evaluate)
    client.post(URL)
    finish()
    data = client.get(URL, params={"match": "shift"}).json()
    assert data["shiftCount"] == data["matched"] == 57 and data["shiftEligible"] == 58
    assert data["counts"] == dict(signal=0, trend=0, box=0, any=0, triple=0, held=2, error=0)
    assert [r["symbol"] for r in data["rows"][:4]] == ["600004", "600001", "600060", "600059"]
    assert len(data["rows"]) == 50 and data["rows"][0]["chipShift"]["strengthPp"] == 0.4
    last = client.get(URL, params={"match": "shift", "page": 2}).json()
    assert [r["symbol"] for r in last["rows"]] == [str(600000 + i) for i in range(12, 5, -1)]
    positions("600002", "600012")
    held = client.get(URL, params={"match": "shift", "held": 1, "query": "样本"}).json()
    assert held["matched"] == 1 and held["rows"][0]["symbol"] == "600012"
    assert held["shiftCount"] == 57 and held["shiftEligible"] == 58 and len(calls) == 60
    assert client.get(URL, params={"match": "any"}).json()["matched"] == 0


def test_legacy_scan_survives_concurrent_reads_and_can_be_refreshed(market):
    client, calls, _ = market
    spec = ov.Spec("market", "breakout", "strong")
    with ov._connection() as db, db:
        db.execute("DROP TABLE chip_shifts")
        db.execute("""INSERT INTO runs(key,token,status,heartbeat,started,total)
                   VALUES(?,'old','ready',?,?,1)""", (spec.key, time.time(), ov._now()))
        db.execute("INSERT INTO results VALUES(?,?,?,?,?,?,?,?,?)",
                   (spec.key, "600001", "旧样本", 1, 0, 0, 0, "", json.dumps({"symbol": "600001"})))

    def read(match):
        return ov.page(spec, {}, page_number=1, query="", held=False, match=match)

    with ThreadPoolExecutor(max_workers=4) as executor:
        snapshots = list(executor.map(read, ["signal", "shift", "all", "shift"]))
    for data in snapshots:
        assert data["counts"]["signal"] == 1 and data["shiftCount"] == data["shiftEligible"] == 0
        assert "旧版" in data["warning"] and "重新扫描" in data["warning"]
    assert [d["matched"] for d in snapshots] == [1, 0, 1, 0] and not calls
    assert snapshots[0]["rows"][0]["symbol"] == "600001"
    client.post(URL)
    finish()
    refreshed = client.get(URL).json()
    assert refreshed["status"] == "ready" and refreshed["warning"] == "演示提示"


def test_repeat_start_stop_and_late_result_cannot_replace_a_new_run(market, monkeypatch):
    client, calls, pool = market
    entered, release = threading.Event(), threading.Event()
    original = ov.overview_market.load_bars

    def delayed(*args):
        entered.set()
        assert release.wait(timeout=8)
        return original(*args)

    monkeypatch.setattr(ov.overview_market, "load_bars", delayed)
    start = client.post(URL).json()
    try:
        assert entered.wait(3) and start["status"] == "scanning"
        run_id = start["runId"]
        assert client.post(URL).json()["runId"] == run_id
        busy = client.get(URL, params={"scope": "pool"}).json()
        assert busy["busy"] and busy["active"]["scope"] == "market"
        assert client.post(URL, params={"mode": "oversold"}).status_code == 409
        assert client.post(URL + "/stop", params={"runId": run_id}).status_code == 200
        assert client.get(URL).json()["status"] == "stopped"
        new = client.post(URL).json()
        assert new["runId"] != run_id
        client.post(URL + "/stop", params={"runId": run_id})
        assert client.get(URL).json()["status"] == "scanning"
    finally:
        release.set()
    finish()
    data = client.get(URL).json()
    assert data["status"] == "ready" and data["processed"] == 7 and data["runId"] == new["runId"]
    assert 7 < len(calls) <= 7 + ov.quant_scan.MAX_WORKERS


def test_scope_and_mode_cache_keys_and_separate_intraday(market):
    client, calls, pool = market
    args = dict(scope="pool", strategy="accumulation", mode="oversold")
    client.post(URL, params=args)
    finish()
    d = client.get(URL, params=args).json()
    assert d["processed"] == d["counts"]["error"] == 3
    assert Counter(period for _, period, _ in calls) == {"1d": 3, "60m": 3}
    assert all(list(s["errors"]) == ["signal"] and s["trend"] for s in d["rows"])
    for key, value in (("scope", "market"), ("strategy", "breakout"), ("mode", "strong")):
        assert client.get(URL, params={**args, key: value}).json()["status"] == "idle"


def test_published_batch_remains_readable_after_stop_and_no_more_rows_arrive(market, monkeypatch):
    client, calls, pool = market
    positions("600101")
    monkeypatch.setattr(ov.overview_market, "market_universe", lambda cancelled: (pool(100), {"source": "样本"}))
    original = ov.overview_market.load_bars
    blocked, release = threading.Event(), threading.Event()

    def load(symbol, period, refresh):
        if 600025 <= int(symbol) <= 600100:
            blocked.set()
            release.wait(timeout=8)
        return original(symbol, period, refresh)

    monkeypatch.setattr(ov.overview_market, "load_bars", load)
    try:
        run_id = client.post(URL).json()["runId"]
        assert blocked.wait(timeout=5)
        d = client.get(URL).json()
        assert d["status"] == "scanning" and 16 <= d["processed"] < d["total"]
        assert d["rows"][0]["symbol"] == "600101" and d["rows"][0]["held"]
        client.post(URL + "/stop", params={"runId": run_id})
        stopped = client.get(URL).json()
    finally:
        release.set()
    finish()
    assert stopped["status"] == "stopped" and stopped["processed"] >= d["processed"]
    assert client.get(URL).json() == stopped


def test_abandoned_task_expires_and_source_failure_does_not_silently_use_pool(market, monkeypatch):
    client, calls, pool = market
    with ov._connection() as db, db:
        db.execute("""INSERT INTO runs(key,token,status,heartbeat,started)
                   VALUES('market:breakout:strong','stale','scanning',?,?)""",
                   (time.time() - ov.LEASE_SECONDS - 1, "2001-01-01"))
    state = client.get(URL).json()
    assert state["status"] == "stopped" and "中断" in state["warning"]
    monkeypatch.setattr(ov.overview_market, "market_universe", lambda cancelled: ([], {}))
    client.post(URL)
    finish()
    data = client.get(URL).json()
    assert data["status"] == "error" and not data["processed"] and not calls
    assert client.post(URL, params={"scope": "pool"}).status_code == 200
    finish()
    assert client.get(URL, params={"scope": "pool"}).json()["status"] == "ready"


def test_owner_only_validation_and_badges_never_mutate_shared_results(site, monkeypatch):
    member, guest = site.browser(), site.browser()
    assert register(member, invite(site.admin))[0] == 303
    for person in (member, guest):
        assert person.get(URL).status_code == 403
        assert person.post(URL).status_code == 403
        assert person.post(URL + "/stop", params={"runId": "0" * 32}).status_code == 403
    assert site.admin.post(URL, headers={"Origin": "https://example.invalid"}).status_code == 403
    for key in ("scope", "strategy", "mode", "match", "page", "held"):
        assert site.admin.post(URL, params={key: "invalid"}).status_code in (400, 422)
    assert site.admin.post(URL, params={"query": "A" * 41}).status_code == 422
    assert not database.DB_PATH.with_name("quant_overview.sqlite3").exists()
    common = {"status": "ready", "stocks": [{"symbol": "600002"}, {"symbol": "600001"}]}
    common["signals"] = common["stocks"]

    async def ready(*args, **kwargs):
        return common

    monkeypatch.setattr(quant_jobs, "run", ready)
    for endpoint in ("signals", "trend", "box"):
        path = "/api/quant/" + endpoint
        positions("600001", "000001")
        assert site.admin.get(path).json()["holdingCodes"] == ["600001"]
        positions("600002")
        assert site.admin.get(path).json()["holdingCodes"] == ["600002"]
        assert "holdingCodes" not in common and member.get(path).status_code == 403
