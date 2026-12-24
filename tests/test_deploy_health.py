"""Probe real HTTP responses on loopback, without an account or site password."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from scripts.deploy_guard import Blocked, health


LOGIN = (Path(__file__).resolve().parents[1] / "templates" / "login.html").read_bytes()


@pytest.mark.parametrize("status, location, login_code, page, ok", [
    (303, "/login", 200, LOGIN, True),
    (303, "/login", 404, LOGIN, False),
    (303, "/login", 200, b"maintenance", False),
    (303, "/login", 303, LOGIN, False),
    (303, "/unexpected", 200, LOGIN, False),
    (302, "/login", 200, LOGIN, False),
    (403, None, 200, LOGIN, False),
    (200, None, 200, LOGIN, False),
])
def test_anonymous_health_check(status, location, login_code, page, ok):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Cookie"), self.headers.get("Authorization")))
            self.send_response(status if self.path == "/" else login_code)
            if self.path == "/" and location:
                self.send_header("Location", location)
            self.end_headers()
            if self.path == "/login":
                self.wfile.write(page)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            if ok:
                health(url)
            else:
                with pytest.raises(Blocked):
                    health(url)
        finally:
            server.shutdown()
            thread.join()
    expected = [("/", None, None)]
    if status == 303 and location == "/login":
        expected.append(("/login", None, None))
    assert seen == expected


@pytest.mark.parametrize("url", ["https://localhost/?pwd=obsolete", "http://user:pass@localhost/"])
def test_reject_credential_links_before_network(url):
    with pytest.raises(Blocked):
        health(url)
