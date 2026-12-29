"""Owner login and invitation-only access to research."""
import hashlib
import hmac
import os
import re
import secrets
from urllib.parse import parse_qs, urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app import accounts
from app.traffic import AUTH_BODY_LIMIT, TrafficGuard

COOKIE = "jungle_session"
MANAGE = "/admin/invitations"


def _matches_origin(request, origin):
    try:
        source = urlsplit(origin)
        host = urlsplit("//" + request.headers.get("host", ""))
        # 浏览器的 Origin 会省略默认端口，代理转发的 Host 可能保留它。
        default = {"https": 443, "http": 80}.get(source.scheme)
        if default is None or (request.url.scheme == "https" and source.scheme != "https"):
            return False
        if any(p.username is not None or p.path or p.query or p.fragment for p in (source, host)):
            return False
        return (
            source.hostname is not None and source.hostname == host.hostname
            and (source.port if source.port is not None else default)
            == (host.port if host.port is not None else default)
        )
    except ValueError:
        return False


def same_site(request):
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (origin and not _matches_origin(request, origin)):
        raise HTTPException(403, "请求来源无效")


async def read_form(request):
    same_site(request)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
        raise HTTPException(415, "请使用登录表单")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > AUTH_BODY_LIMIT:
            raise HTTPException(413)
        body.extend(part)
    try:
        fields = parse_qs(body.decode(), max_num_fields=8, keep_blank_values=True, errors="strict")
    except ValueError:
        raise HTTPException(400, "表单格式有误")
    if any(len(values) != 1 for values in fields.values()):
        raise HTTPException(400, "请勿重复提交字段")
    return {key: values[0] for key, values in fields.items()}


def install_login(app, templates, get_password):
    admin_name = os.getenv("SITE_USERNAME", "").strip() or "admin"

    @app.middleware("http")
    async def private_pages(request, call_next):
        response = await call_next(request)
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        if request.url.path in {"/robots.txt", "/robot.txt"}:
            response.headers["Cache-Control"] = "public, max-age=3600"
        elif not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers.setdefault("Referrer-Policy", "no-referrer" if "pwd" in request.query_params else "same-origin")
        return response

    app.add_middleware(TrafficGuard)

    def digest(value):
        return hmac.new(get_password().encode(), value.encode(), hashlib.sha256).hexdigest()

    def session_id(token):
        # Preserve the previous owner's cookie format. Member tokens use a distinct namespace.
        return digest(admin_name + ":" + token)

    def csrf(request):
        return digest("invite-csrf\0" + request.cookies[COOKIE])

    def identity(request):
        token = request.cookies.get(COOKIE, "")
        if not re.fullmatch(r"(?:m\.)?[A-Za-z0-9_-]{43}", token):
            return None
        member = token.startswith("m.")
        name = accounts.session_name(session_id(token), admin_name, member)
        if not name:
            return None
        request.state.is_member = member
        request.state.username = name
        return "/research" if member else "/"

    def page(request, template, error="", status=200, **fields):
        return templates.TemplateResponse(request, template, {"error": error, **fields}, status_code=status)

    @app.api_route("/register", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/register/", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/login", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/login/", methods=["GET", "HEAD"], include_in_schema=False)
    def entry(request: Request):
        path = request.scope["route"].path
        if request.query_params or path.endswith("/"):
            # 只返回站内路径，清除旧链接中的查询参数，不依赖代理推断的协议。
            return RedirectResponse(path.rstrip("/"), 303, headers={"Referrer-Policy": "no-referrer"})
        target = identity(request)
        if target:
            return RedirectResponse(target, 303)
        return page(request, "register.html" if path.endswith("/register") else "login.html")

    def start_session(request, token):
        response = RedirectResponse("/research" if token.startswith("m.") else "/", 303,
                                    headers={"Referrer-Policy": "no-referrer"})
        response.set_cookie(COOKIE, token, max_age=accounts.SESSION_TTL, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https" or request.url.hostname not in
                            ("localhost", "127.0.0.1", "::1", "testserver"))
        return response

    @app.exception_handler(accounts.Busy)
    async def busy(request, exc):
        return JSONResponse({"detail": "当前登录请求较多，请稍后再试。"}, status_code=429,
                            headers={"Retry-After": "2"})

    @app.post("/login/", include_in_schema=False)
    @app.post("/login", include_in_schema=False)
    async def login(request: Request):
        form = await read_form(request)
        name = form.get("username", "").strip()
        value = form.get("password", "")
        token = secrets.token_urlsafe(32)
        if hmac.compare_digest(name.encode(), admin_name.encode()):
            valid = hmac.compare_digest(value.encode(), get_password().encode())
            if valid:
                await run_in_threadpool(accounts.login_admin, session_id(token))
        else:
            token = "m." + token
            valid = await run_in_threadpool(accounts.login_member, name, value, session_id(token))
        if not valid:
            return page(request, "login.html", "用户名或密码错误，请重试。", 401, username=name)
        return start_session(request, token)

    @app.post("/register/", include_in_schema=False)
    @app.post("/register", include_in_schema=False)
    async def register(request: Request):
        form = await read_form(request)
        token = "m." + secrets.token_urlsafe(32)
        try:
            await run_in_threadpool(accounts.register, form, admin_name, session_id(token))
        except accounts.FormError as exc:
            return page(request, "register.html", str(exc), 400, username=form.get("username", "")[:32])
        return start_session(request, token)

    @app.post("/logout", include_in_schema=False)
    def logout(request: Request):
        same_site(request)
        token = request.cookies.get(COOKIE)
        if token:
            accounts.logout(session_id(token), token.startswith("m."))
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE)
        return response

    class LegacyLink(Exception):
        pass

    @app.exception_handler(LegacyLink)
    async def clean_legacy_link(request, exc):
        target = request.url.remove_query_params("pwd")
        return RedirectResponse(target.path + ("?" + target.query if target.query else ""), 303)

    class LoginRequired(Exception):
        pass

    @app.exception_handler(LoginRequired)
    async def unauthorized(request, exc):
        if (request.method in ("GET", "HEAD") and not request.url.path.startswith("/api/")
                and request.url.path != "/openapi.json"):
            return RedirectResponse("/login", 303, headers={"Referrer-Policy": "no-referrer"})
        return JSONResponse({"detail": "请先登录。"}, status_code=403,
                            media_type="application/json; charset=utf-8")

    def require_research(request: Request):
        if not identity(request):
            raise LoginRequired()
        if request.method in ("GET", "HEAD") and "pwd" in request.query_params and not request.url.path.startswith("/api/"):
            raise LegacyLink()
        if request.method not in ("GET", "HEAD"):
            same_site(request)

    class MemberPageDenied(Exception):
        pass

    @app.exception_handler(MemberPageDenied)
    async def member_denied(request, exc):
        return page(request, "access_denied.html", status=403)

    def require_owner(request: Request, _session=Depends(require_research)):
        if request.state.is_member:
            if request.method in ("GET", "HEAD") and request.url.path == "/":
                raise HTTPException(303, headers={"Location": "/research"})
            if (request.method == "GET" and "text/html" in request.headers.get("accept", "")
                    and request.url.path in {"/charts", "/quant", "/lab", "/regime", "/backtest", MANAGE}):
                raise MemberPageDenied()
            raise HTTPException(403, "仅管理员可以访问。")

    async def admin_action(request: Request, _owner=Depends(require_owner)):
        form = await read_form(request)
        if not hmac.compare_digest(form.get("csrf_token", "").encode(), csrf(request).encode()):
            raise HTTPException(403, "请重新打开邀请管理页。")

    def manage(request, code=None):
        return page(request, "invitations.html", csrf_token=csrf(request),
                    new_code=code, **accounts.dashboard())

    @app.get(MANAGE, include_in_schema=False)
    def invitations(request: Request, _owner=Depends(require_owner)):
        return manage(request)

    @app.post(MANAGE, include_in_schema=False)
    def issue(request: Request, _action=Depends(admin_action)):
        return manage(request, accounts.issue_invitation())

    @app.post(MANAGE + "/{invite_id}/revoke", include_in_schema=False)
    def revoke(invite_id: int, _action=Depends(admin_action)):
        accounts.revoke_invitation(invite_id)
        return RedirectResponse(f"{MANAGE}#invite-{invite_id}", 303)

    @app.post("/admin/members/{member_id}/{action}", include_in_schema=False)
    def set_member(member_id: int, action: str, _action=Depends(admin_action)):
        if action not in {"enable", "disable"}:
            raise HTTPException(404)
        accounts.set_disabled(member_id, action == "disable")
        return RedirectResponse(f"{MANAGE}#member-{member_id}", 303)

    return require_owner, require_research
