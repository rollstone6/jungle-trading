"""Exercise the real invitation forms, session cookies and access boundaries offline."""
import os
import re
import secrets
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.models import database

MANAGE = "/admin/invitations"
COOKIE = "jungle_session"


@pytest.fixture
def site(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(24)
    monkeypatch.setenv("SITE_PASSWORD", key)
    from app import main
    monkeypatch.setattr(main, "SITE_PASSWORD", key)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "temporary.db")
    database.init_db()

    def browser():
        return TestClient(main.app, base_url="https://testserver", follow_redirects=False,
                          headers={"Origin": "https://testserver"})

    admin = browser()
    name = os.getenv("SITE_USERNAME", "").strip() or "admin"
    response = admin.post("/login", data={"username": name, "password": key})
    assert response.status_code == 303 and response.headers["location"] == "/"
    return SimpleNamespace(admin=admin, admin_name=name, browser=browser)


def management(admin):
    page = admin.get(MANAGE)
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    return page.text, {"csrf_token": match[1]}


def invite(admin):
    _, fields = management(admin)
    created = admin.post(MANAGE, data=fields)
    assert created.status_code == 200 and "no-store" in created.headers["cache-control"]
    issued = re.search(r'<code id="issued-code">([^<]+)</code>', created.text)
    assert issued and created.text.count(issued[1]) == 1
    assert issued[1] not in management(admin)[0]
    return issued[1]


def action(admin, pattern):
    html, fields = management(admin)
    path = re.search(r'action="(' + pattern + r')"', html)
    assert path
    assert admin.post(path[1], data=fields).status_code in (200, 303)


def register(client, code, name="研究员甲", **overrides):
    key = secrets.token_urlsafe(24)
    form = {"username": name, "password": key, "confirm_password": key, "invite_code": code}
    response = client.post("/register", data={**form, **overrides})
    assert key not in response.text and key not in str(response.headers)
    if code:
        assert code not in response.text and code not in str(response.headers)
    if response.status_code == 303:
        assert response.headers["location"] == "/research" and COOKIE in client.cookies
    else:
        assert response.status_code in (400, 403, 409, 422) and COOKIE not in client.cookies
    return response.status_code, {"username": name, "password": key}


def test_registration_requires_an_unused_invitation(site):
    visitor = site.browser()
    assert 'href="/register"' in visitor.get("/login").text
    assert 'name="invite_code"' in visitor.get("/register").text
    assert register(visitor, "")[0] != 303
    assert register(visitor, secrets.token_urlsafe(24))[0] != 303
    code = invite(site.admin)
    action(site.admin, r"/admin/invitations/\d+/revoke")
    assert register(visitor, code)[0] != 303
    code = invite(site.admin)
    assert register(visitor, code)[0] == 303
    assert register(site.browser(), code, "研究员乙")[0] != 303
    records, _ = management(site.admin)
    assert "研究员甲" in records and "研究员乙" not in records


def test_reserved_or_taken_name_does_not_spend_the_code(site):
    code = invite(site.admin)
    first = site.browser()
    assert register(first, code, site.admin_name)[0] != 303
    assert register(first, code, "reader_01", confirm_password=secrets.token_urlsafe(24))[0] != 303
    assert register(first, code, "reader_01")[0] == 303
    code = invite(site.admin)
    second = site.browser()
    assert register(second, code, "reader_01")[0] != 303
    assert register(second, code, "reader_02")[0] == 303


def test_member_session_only_allows_research(site, monkeypatch):
    from app import main

    async def offline(name, *args, **kwargs):
        return {"source": name}

    monkeypatch.setattr(main, "_research_produce", offline)
    member = site.browser()
    assert register(member, invite(site.admin))[0] == 303
    home = member.get("/")
    assert home.status_code == 303 and home.headers["location"] == "/research"
    assert member.get("/research").status_code == 200
    assert member.get("/research/funds").status_code == 200
    assert member.get("/api/research/funds").json() == {"source": "funds"}
    assert member.get("/api/positions/edit-data").status_code == 403
    assert member.post("/api/positions/manual", json={"positions": []}).status_code == 403
    assert member.get(MANAGE).status_code == 403
    for path in (MANAGE, "/charts", "/backtest", "/quant", "/lab", "/regime"):
        denied = member.get(path, headers={"Accept": "text/html"})
        assert denied.status_code == 403 and "no-store" in denied.headers["cache-control"]
        assert 'href="/research"' in denied.text and "csrf_token" not in denied.text
    api = member.get("/api/positions/edit-data", headers={"Accept": "text/html"})
    assert api.status_code == 403 and api.json()["detail"] == "仅管理员可以访问。"
    assert member.post(MANAGE, data=management(site.admin)[1]).status_code == 403
    assert site.admin.get("/api/positions/edit-data").status_code == 200


def test_admin_can_disable_and_reenable_without_reviving_old_sessions(site):
    member = site.browser()
    status, credentials = register(member, invite(site.admin))
    assert status == 303
    action(site.admin, r"/admin/members/\d+/disable")
    assert member.get("/research").status_code in (303, 403)
    other = site.browser()
    assert other.post("/login", data=credentials).status_code in (401, 403)
    assert COOKIE not in other.cookies
    action(site.admin, r"/admin/members/\d+/enable")
    assert member.get("/research").status_code != 200
    signed_in = other.post("/login", data=credentials)
    assert signed_in.status_code == 303 and signed_in.headers["location"] == "/research"
    assert other.get("/research").status_code == 200
    assert other.post("/logout").status_code == 303
    assert other.get("/research").status_code != 200


def test_management_requires_admin_and_csrf(site):
    anon = site.browser()
    page = anon.get(MANAGE)
    assert page.status_code == 303 and page.headers["location"] == "/login"
    assert anon.post(MANAGE, data=management(site.admin)[1]).status_code == 403
    assert site.admin.post(MANAGE, data={"other": "missing"}).status_code == 403
    assert site.admin.post(MANAGE, data={"csrf_token": secrets.token_urlsafe(24)}).status_code == 403
    assert site.admin.post(MANAGE, data=management(site.admin)[1],
                           headers={"Origin": "https://another.invalid"}).status_code == 403
    assert "/revoke" not in management(site.admin)[0]


def test_shared_research_refresh_does_not_duplicate_upstream_calls(site, tmp_path, monkeypatch):
    import asyncio
    from datetime import datetime
    from app import main

    monkeypatch.setattr(main, "RESEARCH_CACHE_DIR", tmp_path)

    async def run():
        calls = []
        gate = asyncio.Event()

        async def producer():
            calls.append(1)
            await gate.wait()
            return {"fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "number": len(calls)}

        async def load(member=True):
            return await main._research_produce("funds", 30, 1, producer, member=member)

        waiting = [asyncio.create_task(load()) for _ in range(3)]
        await asyncio.sleep(0)
        waiting[0].cancel()
        gate.set()
        results = await asyncio.gather(*waiting, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        assert results[1]["number"] == results[2]["number"] == 1
        assert (await load())["number"] == 1
        assert (await load(False))["number"] == 2
        assert not main._research_inflight

    asyncio.run(run())
