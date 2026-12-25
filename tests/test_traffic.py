"""Offline ASGI checks for per-worker and per-source request limits."""
import asyncio

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.responses import Response

from app.traffic import AUTH_BODY_LIMIT, TrafficGuard, _Buckets


async def ok(scope, receive, send):
    await Response(status_code=200)(scope, receive, send)


async def request(guard, path="/login", ip="10.0.0.1", *, method="POST", receive=None, root=""):
    scope = {"type": "http", "method": method, "client": (ip, 8000), "path": root + path,
             "root_path": root}
    messages = []

    async def empty_body():
        return {"type": "http.request", "body": b""}

    async def send(message):
        messages.append(message)

    await guard(scope, receive or empty_body, send)
    return messages[0]["status"] if messages else None


def test_auth_under_fastapi_with_forwarded_headers_and_refill():
    now = [0]
    app = FastAPI()

    @app.middleware("http")
    async def forward(request, call_next):
        return await call_next(request)

    @app.post("/login")
    @app.post("/register")
    async def echo_body(request: Request):
        return Response(await request.body())

    app.add_middleware(TrafficGuard, clock=lambda: now[0])
    with TestClient(app) as client:
        for path, burst, delay in [("/login", 10, 6), ("/register", 5, 12)]:
            for i in range(burst):
                response = client.post(path, content=b"example", headers={"X-Forwarded-For": f"10.0.0.{i}"})
                assert response.content == b"example"
            blocked = client.post(path)
            assert blocked.status_code == 429 and "请" in blocked.text
            assert blocked.headers["Retry-After"] == str(delay)
            now[0] += delay
            assert client.post(path).status_code == 200


def test_distributed_auth_limit_is_shared_but_does_not_block_reading():
    async def run():
        guard = TrafficGuard(ok, clock=lambda: 0)
        for i in range(30):
            path = "/register" if i % 2 else "/login"
            assert await request(guard, path, f"10.0.0.{i}", root="/desk") == 200
        assert await request(guard, "/login", "10.0.0.31") == 429
        assert await request(guard, "/register", "10.0.0.32") == 429
        assert await request(guard, "/login", method="GET") == 200

    asyncio.run(run())


def test_dynamic_bursts_static_assets_and_bounded_memory():
    async def run():
        guard = TrafficGuard(ok, clock=lambda: 0)
        for _ in range(180):
            assert await request(guard, "/api/market", method="GET") == 200
        assert await request(guard, "/research", method="GET") == 429
        for i in range(420):
            assert await request(guard, "/", f"10.0.0.{i % 10 + 2}", method="GET") == 200
        assert await request(guard, "/", "10.0.0.20", method="GET") == 429
        assert await request(guard, "/static/app.js", method="GET") == 200

    asyncio.run(run())
    buckets = _Buckets(2, 1, capacity=3)
    for index in range(50):
        buckets.take(str(index), 0)
    assert len(buckets.sources) == 3


def test_auth_concurrency_is_shared_across_routes_and_released_on_cancellation():
    async def run():
        guard = TrafficGuard(ok, clock=lambda: 0)
        waiting = asyncio.Event()
        started = asyncio.Event()
        arrivals = 0

        async def hold():
            nonlocal arrivals
            arrivals += 1
            if arrivals == 12:
                started.set()
            await waiting.wait()
            return {"type": "http.disconnect"}

        tasks = [asyncio.create_task(request(guard, ip=f"10.0.0.{i // 3}", receive=hold))
                 for i in range(12)]
        await asyncio.wait_for(started.wait(), 1)
        assert await request(guard, "/register", "10.0.0.99") == 429
        tasks[0].cancel()
        await asyncio.gather(tasks[0], return_exceptions=True)
        assert await request(guard, "/register", "10.0.0.99") == 200
        assert await request(guard, "/register", "10.0.0.2") == 429
        waiting.set()
        await asyncio.gather(*tasks[1:])
        assert await request(guard, "/register", "10.0.0.2") == 200
        assert not guard._active and guard._inflight == 0

    asyncio.run(run())


def test_chunked_auth_submission_limits_are_checked_before_handler():
    async def run():
        accepted = []

        async def handler(scope, receive, send):
            accepted.append((await receive())["body"])
            await ok(scope, receive, send)

        guard = TrafficGuard(handler, clock=lambda: 0, body_timeout=0.03)

        async def upload(total):
            chunks = [b"a", b"b" * (total - 1)]

            async def receive():
                return {"type": "http.request", "body": chunks.pop(0), "more_body": bool(chunks)}

            return await request(guard, receive=receive)

        async def stall():
            await asyncio.Event().wait()

        assert await upload(AUTH_BODY_LIMIT + 1) == 413
        assert await request(guard, receive=stall) == 408
        assert await upload(AUTH_BODY_LIMIT) == 200
        assert accepted == [b"a" + b"b" * (AUTH_BODY_LIMIT - 1)]
        assert not guard._active

    asyncio.run(run())
