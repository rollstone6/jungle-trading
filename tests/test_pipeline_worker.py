"""量化实验室的工作线程、重试互斥和快照离线测试。"""
import asyncio
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services import quant_pipeline as qp


class Request:
    async def json(self):
        return {"mode": "fixed", "fast": 5, "slow": 20}


def test_pipeline_yields_and_keeps_lock_until_cancelled_worker_stops(monkeypatch, tmp_path):
    monkeypatch.setenv("SITE_PASSWORD", secrets.token_hex(12))
    from app import main

    worker_threads = set()
    release = threading.Event()
    logs = []

    def record():
        worker_threads.add(threading.get_ident())

    def log(task, status, detail):
        record()
        logs.append(status)

    async def ingest(stocks):
        record()
        await asyncio.sleep(0)
        return {s["symbol"]: {"bars": 100, "source": "fixture"} for s in stocks}

    def daily(code):
        record()
        return [code]

    def persist(*args, **kwargs):
        record()
        return 42

    monkeypatch.setattr(qp, "STOCK_LIST", [{"symbol": "600001", "name": "样本"}])
    monkeypatch.setattr(qp, "RESULT_PATH", tmp_path / "lab.json")
    monkeypatch.setattr(qp, "log_job", log)
    monkeypatch.setattr(qp, "ingest", ingest)
    monkeypatch.setattr(qp, "load_kline_df", daily)
    monkeypatch.setattr(qp, "persist_run", persist)
    qp._publish_result({"run_id": 41})

    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        lock = asyncio.Lock()
        monkeypatch.setattr(main, "_lab_lock", lock)

        def compute(code, name, df, fast, slow, *, adaptive, costs):
            assert not adaptive and costs == qp.LabCosts()
            record()
            assert df == [code] and (fast, slow) == (5, 20)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(timeout=3), "主事件循环无法在回测期间处理请求"
            return {"code": code, "name": name}

        monkeypatch.setattr(qp, "run_vectorbt_backtest", compute)
        job = asyncio.create_task(main.lab_run(Request()))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            assert (await main.lab_result())["run_id"] == 41
            for _ in range(2):
                job.cancel()
                await asyncio.sleep(0)
                assert lock.locked() and not job.done()
                with pytest.raises(main.HTTPException) as error:
                    await main.lab_run(Request())
                assert error.value.status_code == 409
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert not lock.locked()
        result = await main.lab_result()
        assert result["run_id"] == 42
        assert result["stocks"][0]["ingest_bars"] == 100
        assert result["stocks"][0]["source"] == "fixture"

    asyncio.run(scenario())
    assert logs == ["start", "ok"]
    assert len(worker_threads) == 1 and threading.get_ident() not in worker_threads


def test_pipeline_publish_failure_preserves_previous_snapshot_and_logs_error(monkeypatch, tmp_path):
    logs = []

    async def ingest(stocks):
        return {s["symbol"]: {"bars": 100} for s in stocks}

    monkeypatch.setattr(qp, "RESULT_PATH", tmp_path / "lab.json")
    monkeypatch.setattr(qp, "STOCK_LIST", [{"symbol": "600001", "name": "样本"}])
    monkeypatch.setattr(qp, "load_kline_df", lambda code: None)
    monkeypatch.setattr(qp, "run_vectorbt_backtest", lambda *args, **kwargs: {"code": args[0]})
    monkeypatch.setattr(qp, "log_job", lambda task, status, detail: logs.append(status))
    monkeypatch.setattr(qp, "ingest", ingest)
    monkeypatch.setattr(qp, "persist_run", lambda *args, **kwargs: object())
    qp._publish_result({"run_id": 41})
    with pytest.raises(TypeError):
        asyncio.run(qp.run_pipeline(trigger="scheduler"))
    assert qp.load_result() == {"run_id": 41}
    assert list(tmp_path.iterdir()) == [qp.RESULT_PATH]
    assert logs == ["start", "error"]


def test_cold_database_overview_and_jobs_can_open_together(monkeypatch, tmp_path):
    pytest.importorskip("duckdb")
    monkeypatch.setattr(qp, "DB_PATH", tmp_path / "cold.duckdb")
    start = threading.Barrier(4, timeout=5)

    def open_lab(index):
        start.wait()
        if index % 2:
            qp.log_job("pipeline", "start", str(index))
        else:
            assert qp.db_overview()["kline_rows"] == 0

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(open_lab, range(4)))
    assert {row["detail"] for row in qp.db_overview()["jobs"]} == {"1", "3"}


@pytest.mark.parametrize("bars", [0, 10])
def test_empty_or_short_ingest_does_not_displace_last_good_run(monkeypatch, tmp_path, bars):
    logs = []

    async def ingest(stocks):
        return {"600001": {"bars": bars}}

    def load_cache(code):
        assert bars, "无行情时，不能用历史缓存冒充本次拉取"
        return [0] * bars

    monkeypatch.setattr(qp, "STOCK_LIST", [{"symbol": "600001", "name": "样本"}])
    monkeypatch.setattr(qp, "RESULT_PATH", tmp_path / "lab.json")
    monkeypatch.setattr(qp, "log_job", lambda task, status, detail: logs.append(status))
    monkeypatch.setattr(qp, "ingest", ingest)
    monkeypatch.setattr(qp, "load_kline_df", load_cache)
    monkeypatch.setattr(qp, "persist_run", lambda *a, **kw: pytest.fail("无结果不能写成功记录"))
    qp._publish_result({"run_id": 41})
    with pytest.raises(RuntimeError, match="无可用回测结果"):
        asyncio.run(qp.run_pipeline(trigger="scheduler", adaptive=False))
    assert qp.load_result() == {"run_id": 41}
    assert logs == ["start", "error"]


def test_partial_ingest_only_publishes_successful_codes(monkeypatch, tmp_path):
    logs = []

    async def ingest(stocks):
        return {"600001": {"bars": 100}, "600002": {"bars": 0}}

    monkeypatch.setattr(qp, "STOCK_LIST", [{"symbol": x, "name": x} for x in ("600001", "600002")])
    monkeypatch.setattr(qp, "RESULT_PATH", tmp_path / "lab.json")
    monkeypatch.setattr(qp, "log_job", lambda task, status, detail: logs.append(status))
    monkeypatch.setattr(qp, "ingest", ingest)
    monkeypatch.setattr(qp, "load_kline_df", lambda code: [0] * 100)
    monkeypatch.setattr(qp, "run_vectorbt_backtest", lambda *args, **kwargs: {"code": args[0]})
    monkeypatch.setattr(qp, "persist_run", lambda *args, **kwargs: 42)
    payload = asyncio.run(qp.run_pipeline(adaptive=False))
    assert [s["code"] for s in payload["stocks"]] == ["600001"]
    assert payload["failed"] == ["600002"] and qp.load_result() == payload
    assert logs == ["start", "partial"]


def test_pipeline_cli_respects_explicit_windows_and_rejects_invalid_input(monkeypatch):
    from scripts import quant_pipeline as cli

    calls = []

    async def run(fast, slow, trigger, adaptive, *, costs):
        assert costs == qp.LabCosts()
        calls.append((fast, slow, trigger, adaptive))
        return {"run_id": 42, "stocks": [], "failed": []}

    monkeypatch.setattr(qp, "run_pipeline", run)
    for argv in (["typo"], ["ingest", "4", "15"], ["run", "4"], ["run", "5", "5"], ["run", "2", "251"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 2
    assert cli.main([]) == 0
    assert cli.main(["run", "4", "15"]) == 0
    assert calls == [(None, None, "cli", True), (4, 15, "cli", False)]


def test_pipeline_cli_reports_empty_ingest(monkeypatch, capsys):
    from scripts import quant_pipeline as cli

    async def ingest(stocks):
        return {"600001": {"bars": 0}}

    monkeypatch.setattr(qp, "STOCK_LIST", [{"symbol": "600001"}])
    monkeypatch.setattr(qp, "ingest", ingest)
    assert cli.main(["ingest"]) != 0
    assert "600001" in capsys.readouterr().err


def test_ingest_counts_unique_days_and_overview_shows_latest_source(monkeypatch, tmp_path):
    pytest.importorskip("duckdb")
    monkeypatch.setattr(qp, "DB_PATH", tmp_path / "lab.duckdb")

    async def fetch(code):
        return [{"date": "2025-01-03", "close": 11}, {"date": "2025-01-03", "close": 12}], "baidu"

    monkeypatch.setattr(qp, "fetch_kline_cascade", fetch)
    con = qp._conn()
    try:
        con.execute("INSERT INTO kline_daily (code,date,close,source) VALUES ('600001','2025-01-02',10,'tencent')")
    finally:
        con.close()
    stats = asyncio.run(qp.ingest([{"symbol": "600001"}]))
    assert stats["600001"]["bars"] == 1
    assert qp.db_overview()["per_code"][0]["source"] == "baidu"
    assert qp.load_kline_df("600001")["close"].tolist() == [10, 12]
