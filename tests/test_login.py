import os
import sqlite3

from fastapi.testclient import TestClient

from app.models import database


def test_login_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_PASSWORD", "测试口令+&")
    import app.main as main
    monkeypatch.setattr(main, "SITE_PASSWORD", "测试口令+&")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()
    c = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
    assert c.get("/").headers["location"] == "/login"
    login = c.get("/login")
    assert "登录持仓工作台" in login.text
    assert login.headers["referrer-policy"] == "same-origin"
    legacy = c.get("/login?pwd=obsolete")
    assert legacy.status_code == 303 and legacy.headers["location"] == "/login"
    assert legacy.headers["referrer-policy"] == "no-referrer"
    denied = c.get("/api/lab/result")
    assert denied.status_code == 403 and "请先登录" in denied.json()["detail"]
    user = os.getenv("SITE_USERNAME", "").strip() or "admin"
    data = {"username": user, "password": main.SITE_PASSWORD}
    for wrong in ({"password": "bad"}, {"username": "bad"}):
        r = c.post("/login", data={**data, **wrong})
        assert r.status_code == 401 and "用户名或密码错误" in r.text
    assert c.post("/login", data=data, headers={"origin": "https://other.test"}).status_code == 403
    r = c.post("/login", data=data)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert all(x in r.headers["set-cookie"] for x in ("HttpOnly", "Secure", "SameSite=strict"))
    token = c.cookies["jungle_session"]
    page = c.get("/")
    assert page.status_code == 200 and "退出登录" in page.text
    assert page.headers["referrer-policy"] == "same-origin"
    assert main.SITE_PASSWORD not in page.text and token not in page.text
    assert c.get("/quant").status_code == 200
    assert "pwd=" not in page.text
    assert c.post("/logout").status_code == 303
    assert c.get("/quant", headers={"cookie": "jungle_session=" + token}).status_code == 303
    assert c.get("/quant", params={"pwd": main.SITE_PASSWORD}).status_code == 303
    c.post("/login", data=data)
    with sqlite3.connect(database.DB_PATH) as db:
        db.execute("UPDATE web_sessions SET expires=0")
    assert c.get("/quant").status_code == 303
    old = c.get("/charts", params={"pwd": main.SITE_PASSWORD, "code": "600001"},
                headers={"accept": "text/html"})
    assert old.status_code == 303 and old.headers["location"] == "/login"
    assert c.get("/quant").status_code == 303
    assert c.get("/api/lab/result", params={"pwd": main.SITE_PASSWORD}).status_code == 403
