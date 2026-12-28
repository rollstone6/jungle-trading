"""Public entry points, page probes and the admin-only API documentation."""
from test_invitations import MANAGE, invite, register, site  # noqa: F401


def test_entry_points_clean_urls_and_keep_role_redirects(site):
    guest, member = site.browser(), site.browser()
    assert register(member, invite(site.admin))[0] == 303
    for path in ("/login", "/register"):
        for method in ("GET", "HEAD"):
            page = guest.request(method, path)
            assert page.status_code == 200
            assert "no-store" in page.headers["cache-control"]
            assert page.headers["x-robots-tag"] == "noindex, nofollow"
            if method == "GET":
                assert f'action="{path}"' in page.text
            else:
                assert page.content == b""
            for url in (path + "/", path + "?from=old", path + "/?from=old"):
                redirect = guest.request(method, url)
                assert redirect.status_code == 303 and redirect.headers["location"] == path
                assert redirect.headers["referrer-policy"] == "no-referrer"
            for client, target in ((site.admin, "/"), (member, "/research")):
                response = client.request(method, path)
                assert response.status_code == 303 and response.headers["location"] == target


def test_form_alias_accepts_default_port_without_redirecting_credentials(site):
    from app import main

    form = {"username": site.admin_name, "password": main.SITE_PASSWORD}
    guest = site.browser()
    for origin in ("https://other.test", "https://testserver:8443", "https://testserver:invalid",
                   "http://testserver", "null"):
        assert guest.post("/login/", data=form, headers={"Origin": origin}).status_code == 403
    assert guest.post("/login/", data=form, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    result = guest.post("/login/", data=form, headers={"Host": "TESTSERVER:443"})
    assert result.status_code == 303 and result.headers["location"] == "/"
    assert guest.get(MANAGE).status_code == 200
    denied = site.browser().post("/register/", data={"invite_code": ""})
    assert denied.status_code in (400, 422)


def test_head_preserves_access_and_never_runs_portfolio_work(site, monkeypatch):
    from app import accounts, main

    guest, member = site.browser(), site.browser()
    assert register(member, invite(site.admin))[0] == 303

    def unexpected(*args, **kwargs):
        raise AssertionError("page probe must not read holdings or refresh prices")

    for name in ("get_account", "get_all_positions", "get_db", "fetch_realtime_tencent",
                 "refresh_positions", "_fetch_backtest_klines"):
        monkeypatch.setattr(main, name, unexpected)
    monkeypatch.setattr(accounts, "dashboard", unexpected)
    redirects = {"/lab": "/quant", "/regime": "/charts#position-regime"}
    research = ["/research", "/research/funds", "/research/rankings", "/research/moneyflow",
                "/research/pboc", "/research/valuation"]
    for path in ("/", "/?update=1", "/charts", "/backtest", MANAGE, "/quant", *redirects, *research):
        anon = guest.head(path)
        assert anon.status_code == 303 and anon.headers["location"] == "/login"
        assert anon.content == b"" and "no-store" in anon.headers["cache-control"]
        assert anon.headers["x-robots-tag"] == "noindex, nofollow"
        reader = member.head(path)
        if path in ("/", "/?update=1"):
            assert reader.status_code == 303 and reader.headers["location"] == "/research"
        else:
            assert reader.status_code == (200 if path in research else 403)
        owner = site.admin.head(path)
        assert owner.content == b""
        if path in redirects:
            assert owner.status_code == 307 and owner.headers["location"] == redirects[path]
        else:
            assert owner.status_code == 200 and owner.headers["content-type"].startswith("text/html")
    assert site.admin.head("/charts?code=bad").status_code == 400
    assert site.admin.head("/charts?code=600001").status_code == 200


def test_documentation_requires_owner_including_schema(site):
    guest, member = site.browser(), site.browser()
    assert register(member, invite(site.admin))[0] == 303
    for path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
        for method in ("GET", "HEAD"):
            anon = guest.request(method, path)
            if path == "/openapi.json":
                assert anon.status_code == 403
            else:
                assert anon.status_code == 303 and anon.headers["location"] == "/login"
            assert member.request(method, path).status_code == 403
            response = site.admin.request(method, path)
            assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
            if method == "HEAD":
                assert response.content == b""
            elif path == "/openapi.json":
                paths = response.json()["paths"]
                assert "/api/quant/strategies" in paths and "/login" not in paths
            elif path in ("/docs", "/redoc"):
                assert "/openapi.json" in response.text


def test_robots_are_public_and_private_content_is_not_cacheable(site):
    for client in (site.browser(), site.admin):
        for path in ("/robots.txt", "/robot.txt"):
            for method in ("GET", "HEAD"):
                response = client.request(method, path)
                assert response.status_code == 200 and "set-cookie" not in response.headers
                assert response.headers["content-type"] == "text/plain; charset=utf-8"
                assert response.headers["cache-control"] == "public, max-age=3600"
                assert response.text == ("User-agent: *\nDisallow: /\n" if method == "GET" else "")
    guest = site.browser()
    for path in ("/static/auth.css", "/favicon.ico", "/api/positions/edit-data", "/missing"):
        response = guest.get(path)
        assert response.headers["x-robots-tag"] == "noindex, nofollow"
        if not path.startswith("/static/"):
            assert "no-store" in response.headers["cache-control"]
