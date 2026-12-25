"""Per-worker limits for dynamic HTTP traffic and authentication submissions."""
import asyncio
from collections import OrderedDict
from math import ceil
from threading import Lock
from time import monotonic

from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

AUTH_BODY_LIMIT = 8192


class _Buckets:
    """Token buckets with bounded source tracking. Called under the guard's lock."""

    def __init__(self, burst: int, per_second: float, capacity: int = 4096):
        self.burst = burst
        self.rate = per_second
        self.capacity = capacity
        self.sources: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def take(self, source: str, now: float) -> int:
        available, last = self.sources.get(source, (self.burst, now))
        available = min(self.burst, available + (now - last) * self.rate)
        if available < 1:
            return max(1, ceil((1 - available) / self.rate))
        self.sources[source] = (available - 1, now)
        self.sources.move_to_end(source)
        if len(self.sources) > self.capacity:
            self.sources.popitem(last=False)
        return 0


class TrafficGuard:
    """Install last, outside the request/session middleware. Limits are per worker."""

    def __init__(self, app: ASGIApp, *, clock=monotonic, body_timeout: float = 8):
        self.app = app
        self.clock = clock
        self.body_timeout = body_timeout
        self._lock = Lock()
        self._dynamic = _Buckets(180, 20)
        self._dynamic_total = _Buckets(600, 120)
        self._forms = {"/login": _Buckets(10, 10 / 60), "/register": _Buckets(5, 5 / 60)}
        self._auth_total = _Buckets(30, 5)
        self._active: dict[str, int] = {}
        self._inflight = 0

    def _admit(self, ip: str, form: _Buckets | None) -> int:
        with self._lock:
            now = self.clock()
            if form is None:
                return self._dynamic.take(ip, now) or self._dynamic_total.take("*", now)
            count = self._active.get(ip, 0)
            if self._inflight >= 12 or count >= 3:
                return 1
            retry = form.take(ip, now) or self._auth_total.take("*", now)
            if not retry:
                self._active[ip] = count + 1
                self._inflight += 1
            return retry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        root = scope.get("root_path", "")
        if root and path.startswith(root + "/"):
            path = path[len(root):]
        if path.startswith("/static/"):
            return await self.app(scope, receive, send)
        # 只使用 ASGI 服务器解析的来源。可信代理及转发头的处理由部署层配置。
        ip = (scope.get("client") or ("unknown", 0))[0]
        form = self._forms.get(path.rstrip("/")) if scope["method"] == "POST" else None
        retry = self._admit(ip, form)
        if retry:
            text = f"请求过于频繁，请在 {retry} 秒后重试。"
            headers = {"Retry-After": str(retry), "Cache-Control": "no-store"}
            response = (JSONResponse({"detail": text}, status_code=429, headers=headers)
                        if path.startswith("/api/") else PlainTextResponse(text, 429, headers))
            return await response(scope, receive, send)
        if form is None:
            return await self.app(scope, receive, send)
        try:
            await self._submit(scope, receive, send)
        finally:
            with self._lock:
                self._inflight -= 1
                self._active[ip] -= 1
                if not self._active[ip]:
                    del self._active[ip]

    async def _submit(self, scope: Scope, receive: Receive, send: Send) -> None:
        # 仅限制接收请求体的总时长，不中断已经开始的注册事务。
        body = bytearray()
        headers = {"Cache-Control": "no-store"}
        try:
            async with asyncio.timeout(self.body_timeout):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    oversized = len(body) + len(chunk) > AUTH_BODY_LIMIT
                    if oversized:
                        break
                    body.extend(chunk)
                    if not message.get("more_body"):
                        break
        except TimeoutError:
            return await PlainTextResponse("提交超时，请重新提交。", 408, headers)(scope, receive, send)

        if oversized:
            return await PlainTextResponse("提交内容过大。", 413, headers)(scope, receive, send)

        first = True

        async def replay() -> Message:
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
