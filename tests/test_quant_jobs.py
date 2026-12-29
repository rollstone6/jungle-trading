"""后台扫描在手动刷新、失败和预热交错时只能发布正确一轮的结果。"""
import asyncio
import json
import secrets
import threading

import pytest

from app.services import quant_jobs as jobs


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs.qs, "DATA_DIR", tmp_path)
    for name, value in [("_JOBS", {}), ("_RESULTS", {}), ("_TASKS", set()), ("_GATE", None)]:
        monkeypatch.setattr(jobs, name, value)


def test_warm_job_publishes_on_event_loop_without_replacing_active_scan(monkeypatch):
    monkeypatch.setenv("SITE_PASSWORD", secrets.token_urlsafe(24))
    from app import main
    event_thread = threading.get_ident()
    published = []
    prime = jobs.prime

    def record(key, payload):
        published.append((key, threading.get_ident()))
        prime(key, payload)

    def scan(*args):
        assert threading.get_ident() != event_thread
        return {"total": 1}

    monkeypatch.setattr(jobs, "prime", record)
    monkeypatch.setattr(jobs.qs, "invalidate_pool_cache", lambda: None)
    for name in ("scan_signals", "scan_trend", "scan_box", "scan_chip"):
        monkeypatch.setattr(jobs.qs, name, scan)
    monkeypatch.setattr(main.qp, "log_job", lambda *args: None)
    active = jobs._JOBS["chip_v2_pool"] = {"status": "running"}
    asyncio.run(main._quant_warm_job())
    assert len(published) == 7 and all(t == event_thread for _, t in published)
    assert jobs._JOBS["chip_v2_pool"] is active
    assert "chip_v2_pool" not in jobs._RESULTS
    assert jobs._RESULTS["box_pool"][1]["total"] == 1


@pytest.mark.parametrize("cache", ["memory", "disk"])
def test_refresh_poll_waits_for_new_scan_despite_previous_result(cache, tmp_path):
    key = "chip_v2_pool"
    old = {"asOf": jobs.qs._today(), "fetchedAt": "09:30"}
    new = {**old, "fetchedAt": "14:05"}
    if cache == "memory":
        jobs.prime(key, old)
    else:
        (tmp_path / f"quant_scan_{key}.json").write_text(json.dumps(old))
    calls = []

    def compute():
        calls.append(1)
        return new

    async def check():
        first = await jobs.run(key, compute, force=True)
        assert first["status"] == "scanning"
        assert await jobs.run(key, compute) == first
        assert await jobs.run(key, compute, force=True) == first
        # 定时预热即便恰好在此时完成，也不能提前结束这次轮询。
        jobs.prime(key, old)
        assert await jobs.run(key, compute) == first
        await asyncio.gather(*jobs._TASKS)
        assert await jobs.run(key, compute) == dict(new, status="ready")
        assert calls == [1]

    asyncio.run(check())


@pytest.mark.parametrize("late_failure", [False, True])
def test_timed_out_scan_cannot_overwrite_replacement(late_failure):
    key = "trend_strong_pool"
    jobs.prime(key, {"version": 1})

    async def check():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()

        def slow():
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            if late_failure:
                raise RuntimeError("late failure")
            return {"version": 2}

        def replacement():
            return {"version": 3}

        try:
            await jobs.run(key, slow, force=True)
            await asyncio.wait_for(started.wait(), 3)
            first = jobs._TASKS.copy()
            jobs._JOBS[key]["startedAt"] -= jobs.RUNNING_TIMEOUT_SECONDS + 1
            assert (await jobs.run(key, replacement))["status"] == "error"
            assert (await jobs.run(key, replacement, force=True))["status"] == "scanning"
            await asyncio.gather(*(jobs._TASKS - first))
        finally:
            release.set()
            await asyncio.gather(*jobs._TASKS)
        assert await jobs.run(key, replacement) == {"status": "ready", "version": 3}

    asyncio.run(check())


@pytest.mark.parametrize("snapshot", [False, True])
@pytest.mark.parametrize("force_retry", [False, True])
def test_failed_refresh_reports_error_then_retries_instead_of_reusing_old_data(snapshot, force_retry):
    key = "snapshot" if snapshot else "box_pool"
    old = {"asOf": jobs._today(), "fetchedAt": "09:30"}
    jobs.prime(key, old)

    def fail():
        raise RuntimeError("provider unavailable")

    def success():
        return {"fetchedAt": "14:05"}

    async def fetch(compute=success, *, force=False, poll=False):
        if snapshot:
            return await jobs.run_snapshot(key, compute, lambda _: True, force=force, poll=poll)
        return await jobs.run(key, compute, force=force)

    async def check():
        assert await fetch() == dict(old, status="ready")
        assert (await fetch(fail, force=True))["status"] == "scanning"
        await asyncio.gather(*jobs._TASKS)
        error = await fetch(poll=True)
        assert error["status"] == "error" and "provider unavailable" in error["error"]
        assert "preview" not in error
        assert await fetch() == (dict(error, preview=old) if snapshot else error)
        assert not jobs._TASKS
        if not force_retry:
            jobs._JOBS[key]["ts"] -= jobs.ERROR_COOLDOWN + 1
        retry = await fetch(force=force_retry)
        assert retry["status"] == "scanning"
        if snapshot:
            assert retry["preview"] == old
        assert (await fetch(poll=True))["status"] == "scanning"
        await asyncio.gather(*jobs._TASKS)
        assert await fetch(poll=True) == dict(success(), status="ready")

    asyncio.run(check())
