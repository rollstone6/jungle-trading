"""Single-account login for the shared portfolio."""
import hashlib
import hmac
import os
import secrets
import time
from collections import deque
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.models.database import get_db

COOKIE = "jungle_session"
TTL = 8 * 3600


def install_login(app, templates, get_password):
    username = os.getenv("SITE_USERNAME", "").strip() or "admin"
    failures = deque(maxlen=1024)

    @app.middleware("http")
    async def private_pages(request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "private, no-store"
            # 同站表单需要 Origin 供来源校验。携带旧口令的地址只做无来源跳转。
            response.headers.setdefault("Referrer-Policy", "no-referrer" if "pwd" in request.query_params else "same-origin")
        return response

    def matches(value, expected):
        return secrets.compare_digest(value.encode(), expected)

    def digest(token):
        return hmac.new(get_password().encode(), (username + ":" + token).encode(), hashlib.sha256).hexdigest()

    def session(action, token):
        now = int(time.time())
        with closing(get_db()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS web_sessions (id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
            sid = digest(token)
            if action == "check":
                return db.execute("SELECT 1 FROM web_sessions WHERE id=? AND expires>?",
                                  (sid, now)).fetchone() is not None
            db.execute("DELETE FROM web_sessions WHERE id=? OR expires<=?", (sid, now))
            if action == "create":
                db.execute("INSERT INTO web_sessions VALUES (?,?)", (sid, now + TTL))

    def same_site(request):
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site") == "cross-site" or (
            origin and urlsplit(origin).netloc != request.headers.get("host")
        ):
            raise HTTPException(403, "请求来源无效")

    def page(request, error="", status=200):
        return templates.TemplateResponse(request, "login.html", {"error": error},
                                          status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/login", include_in_schema=False)
    async def login_page(request: Request):
        if "pwd" in request.query_params:
            return RedirectResponse("/login", 303)
        return page(request)

    def secure_cookie(request):
        return request.url.scheme == "https" or request.url.hostname not in (
            "localhost", "127.0.0.1", "::1"
        )

    @app.post("/login", include_in_schema=False)
    async def login(request: Request):
        same_site(request)
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "请使用登录表单")
        ip = request.client.host if request.client else ""
        now = time.monotonic()
        if sum(host == ip and now - t < 60 for host, t in failures) >= 10:
            return page(request, "尝试次数过多，请稍后再试。", 429)
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > 8192:
                raise HTTPException(413)
            body.extend(part)
        form = parse_qs(body.decode(errors="replace"))
        user_ok = matches(form.get("username", [""])[0], username.encode())
        password_ok = matches(form.get("password", [""])[0], get_password().encode())
        if not user_ok or not password_ok:
            failures.append((ip, now))
            return page(request, "用户名或密码错误，请重试。", 401)
        return await start_session(request, "/")

    async def start_session(request, target):
        token = secrets.token_urlsafe(32)
        await run_in_threadpool(session, "create", token)
        response = RedirectResponse(target, 303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        response.set_cookie(COOKIE, token, max_age=TTL, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https" or request.url.hostname not in
                            ("localhost", "127.0.0.1", "::1", "testserver"))
        return response

    @app.post("/logout", include_in_schema=False)
    async def logout(request: Request):
        same_site(request)
        token = request.cookies.get(COOKIE)
        if token:
            await run_in_threadpool(session, "delete", token)
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE)
        return response

    class LegacyLink(Exception):
        pass

    @app.exception_handler(LegacyLink)
    async def clean_legacy_link(request, exc):
        # 旧书签只清理口令参数，绝不以它建立会话。
        target = request.url.remove_query_params("pwd")
        return RedirectResponse(target.path + ("?" + target.query if target.query else ""), 303)

    class LoginRequired(Exception):
        pass

    @app.exception_handler(LoginRequired)
    async def unauthorized(request, exc):
        if request.method == "GET" and not request.url.path.startswith("/api/"):
            return RedirectResponse("/login", 303, headers={"Referrer-Policy": "no-referrer"})
        return JSONResponse({"detail": "请先登录。"}, status_code=403,
                            media_type="application/json; charset=utf-8")

    def require_session(request: Request):
        token = request.cookies.get(COOKIE)
        if token and session("check", token):
            if request.method == "GET" and "pwd" in request.query_params and not request.url.path.startswith("/api/"):
                raise LegacyLink()
            if request.method not in ("GET", "HEAD"):
                same_site(request)
            return
        raise LoginRequired()

    return require_session
