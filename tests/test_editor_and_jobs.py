"""离线验证编辑并发、表单输入、回测任务和研究快照失败处理。"""
import asyncio
import json
from contextlib import closing
from datetime import datetime

import pytest

from app.models import database
from test_invitations import site  # noqa: F401


EDIT = "/api/positions/edit-data"
SAVE = "/api/positions/manual"
SAMPLE = {"code": "600001", "name": "样本", "quantity": 50, "cost_price": 1.234}


def test_editor_detects_conflicts_and_ignores_quote_updates(site):
    owner = site.admin
    old = owner.get(EDIT).json()
    assert owner.post(SAVE, json={"positions": []}).status_code == 409
    assert owner.post(SAVE, json={**old, "positions": [SAMPLE]}).status_code == 200
    assert owner.post(SAVE, json=old).status_code == 409
    current = owner.get(EDIT).json()
    assert current["positions"][0]["quantity"] == 50
    with closing(database.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET latest_price=5.678, ma20=2, updated_at=CURRENT_TIMESTAMP")
    assert owner.get(EDIT).json()["revision"] == current["revision"]
    current["positions"][0]["quantity"] = 90
    assert owner.post(SAVE, json=current).status_code == 200
    with closing(database.get_db()) as conn:
        assert tuple(conn.execute("SELECT quantity, latest_price, ma20 FROM positions").fetchone()) == (90, 5.678, 2)
    latest = owner.get(EDIT).json()
    latest["account"]["total_asset"] += 1
    assert owner.post(SAVE, json=latest).status_code == 200
    assert owner.post(SAVE, json={**latest, "positions": []}).status_code == 409
    assert len(owner.get(EDIT).json()["positions"]) == 1


def test_conflict_while_resolving_name_never_removes_new_holdings(site, monkeypatch):
    from app import main

    async def lookup(codes):
        assert codes == ["600002"]
        with closing(database.get_db()) as conn, conn:
            conn.execute("INSERT INTO positions(code,name,quantity,cost_price) VALUES('600001','样本',10,2)")
        return {"600002": {"name": "样本乙"}}

    monkeypatch.setattr(main, "fetch_realtime_tencent", lookup)
    current = site.admin.get(EDIT).json()
    attempt = dict(current, positions=[{"code": "600002"}])
    assert site.admin.post(SAVE, json=attempt).status_code == 409
    assert [p["code"] for p in site.admin.get(EDIT).json()["positions"]] == ["600001"]


def test_invalid_values_cannot_mutate_the_account(site):
    initial = site.admin.get(EDIT).json()
    for changes in ({"quantity": 1.5}, {"quantity": -1}, {"quantity": 2**63},
                    {"quantity": True}, {"cost_price": -0.25}, {"cost_price": "Infinity"}):
        invalid = dict(initial, positions=[dict(SAMPLE, **changes)])
        assert site.admin.post(SAVE, json=invalid).status_code in (400, 422)
    invalid = dict(initial, account={"principal": "NaN", "total_asset": 10})
    assert site.admin.post(SAVE, json=invalid).status_code == 400
    assert site.admin.get(EDIT).json() == initial


def test_bad_job_requests_do_not_start_work(site, monkeypatch):
    from app import main

    async def unexpected(*args, **kwargs):
        pytest.fail("Invalid input must be rejected before running jobs or loading market data")

    monkeypatch.setattr(main.qp, "run_pipeline", unexpected)
    monkeypatch.setattr(main, "_fetch_backtest_klines", unexpected)
    for path in ("/api/lab/run", "/api/backtest/run", "/api/backtest/classify"):
        for raw in ("null", "[1]", "{"):
            assert site.admin.post(path, content=raw).status_code == 400
    for body in ({"mode": "typo"}, {"fast": "x"}, {"fast": 3.2}, {"slow": 0}, {"fast": False}):
        assert site.admin.post("/api/lab/run", json=body).status_code == 400
    for body in ({"code": []}, {"code": 600001}, {"code": "600001", "period": {}}):
        assert site.admin.post("/api/backtest/classify", json=body).status_code == 400
    for body in ({"initial_cash": 0}, {"commission": -1}, {"strategy": []}, {"period": {}},
                 {"params": "abc"}, {"code": 600001}, {"engine": "other"}):
        assert site.admin.post("/api/backtest/run", json={"code": "600001", **body}).status_code == 400


def test_job_response_counts_only_successes_and_reports_partial_results(site, monkeypatch):
    from app import main

    async def run(fast, slow, *, trigger, adaptive, costs):
        assert costs == main.qp.LabCosts()
        assert (fast, slow, trigger, adaptive) == (4, 15, "manual", False)
        return {"stocks": [{}], "failed": ["600002"], "run_id": 42}

    monkeypatch.setattr(main.qp, "run_pipeline", run)
    r = site.admin.post("/api/lab/run", json={"mode": "fixed", "fast": 4, "slow": 15})
    assert r.json() == {"ok": True, "stocks": 1, "failed": ["600002"], "run_id": 42}


def test_invalid_research_values_preserve_the_last_valid_snapshot(tmp_path, monkeypatch, site):
    from app import main
    monkeypatch.setattr(main, "RESEARCH_CACHE_DIR", tmp_path)
    path = tmp_path / "research_rankings.json"

    async def load(value, refresh=1):
        async def data():
            return {"fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "value": value}

        return await main._research_produce("rankings", 30, refresh, data)

    asyncio.run(load(7))
    content = path.read_bytes()
    for invalid in (float("nan"), float("inf"), float("-inf")):
        fallback = asyncio.run(load(invalid))
        assert fallback["stale"] and fallback["value"] == 7 and path.read_bytes() == content
    for raw in ("1e500", "NaN", "-Infinity"):
        path.write_bytes(content.replace(b'"value": 7', b'"value": ' + raw.encode()))
        with pytest.raises(main.HTTPException) as failure:
            asyncio.run(load(float("nan"), 0))
        assert failure.value.status_code == 502
        assert asyncio.run(load(9, 0))["value"] == 9
        assert json.loads(path.read_bytes())["value"] == 9
    assert list(tmp_path.glob(path.name + ".*")) == []


def test_strategy_list_excludes_unconnected_engines_and_retains_quant(site, monkeypatch):
    from app import main

    def missing(name):
        assert name == "backtrader"
        raise main.HTTPException(503, "not installed")

    response = site.admin.get("/api/backtest/strategies")
    assert response.status_code == 200
    assert all(not s["name"].startswith(("vnpy", "zipline")) for s in response.json())
    monkeypatch.setattr(main, "_load_backtest_engine", missing)
    strategies = site.admin.get("/api/backtest/strategies").json()
    assert strategies and all(s["engine"] == "quant" for s in strategies)
