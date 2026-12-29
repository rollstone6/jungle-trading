"""Offline Chromium check: python tests/check_pboc_refresh_layout.py --output /path/to/evidence

Requires Jinja2, Playwright and Chromium. Use --chromium to select an installed
browser; otherwise Playwright uses its bundled Chromium. All requests are
fulfilled or blocked by Playwright; no HTTP server, credentials or cache needed.
"""

import argparse
import mimetypes
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://127.0.0.1:18091"
PAGE = "/research/pboc"
PAYLOAD = {
    "fetchedAt": "2026-12-01 00:29:54",
    "today": {"date": "2026-12-01", "inflow": 432, "maturity": 100},
    "balance": {"total": 2405},
    "tomorrow_maturity": 200,
    "daily": [dict(date="2026-11-30", inflow=432, maturity=100, net=332,
                   rr=432, bo=0, index=3800, cum=332)],
    "rr_ops": [dict(date="2026-11-30", term_days=1, amount=432, rate=1.25)],
    "future_dist": [dict(month="2026-12", rr=200, bo=2100)],
    "points": {"status": [dict(tone="b", title="近期投放", text="测试数据")]},
    "parse_errors": 2,
}
ASSETS = {f"/static/{name}": ROOT / "static" / name for name in (
    "styles.css", "favicon.svg", "echarts.min.js", "theme.js",
    "research-ui.css", "interaction.css", "interaction.js",
)}


def exercise(browser, html, width, theme, output):
    with browser.new_context(viewport={"width": width, "height": 760},
                             timezone_id="America/Los_Angeles", service_workers="block") as ctx:
        requests, unexpected, page_errors = [], [], []

        def route_request(route):
            url = urlsplit(route.request.url)
            if f"{url.scheme}://{url.netloc}" != ORIGIN:
                unexpected.append(url.path)
                route.abort()
            elif url.path == PAGE:
                route.fulfill(body=html, content_type="text/html; charset=utf-8")
            elif url.path in ASSETS:
                path = ASSETS[url.path]
                route.fulfill(path=path, content_type=mimetypes.guess_type(path)[0])
            elif url.path == "/api/research/pboc":
                requests.append(route)  # Deterministically hold the response across assertions.
            else:
                unexpected.append(url.path)
                route.abort()

        ctx.route("**/*", route_request)
        ctx.add_init_script(f"localStorage.setItem('jt-theme', '{theme}');")
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.clock.set_fixed_time("2026-11-30T16:30:00Z")
        page.goto(ORIGIN + PAGE, wait_until="load")
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        status = page.get_by_role("status")
        button = page.locator("#refresh")
        expect(status).to_have_attribute("aria-live", "polite")
        expect(status).to_have_attribute("aria-atomic", "true")

        def check_layout(state, capture=True):
            expect(status).to_be_visible()
            expect(status).to_have_attribute("data-state", state)
            nav, btn, msg, source = (
                page.locator(selector).bounding_box()
                for selector in (".mobile-quicknav", "#refresh", "#refresh-status", ".src-bar")
            )
            separate = nav["x"] + nav["width"] <= btn["x"] or nav["y"] + nav["height"] <= btn["y"]
            assert separate, (width, theme, state, nav, btn)
            assert 0 <= nav["x"] and nav["x"] + nav["width"] <= width
            assert page.locator(".mobile-quicknav").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            expect(button).to_be_in_viewport()
            assert max(nav["y"] + nav["height"], btn["y"] + btn["height"]) <= msg["y"]
            assert msg["y"] + msg["height"] <= source["y"]
            assert msg["x"] >= 0 and msg["x"] + msg["width"] <= width
            assert btn["x"] + btn["width"] <= width and btn["height"] >= 24
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            assert status.evaluate("el => el.scrollWidth === el.clientWidth")
            assert button.evaluate("el => el.scrollWidth === el.clientWidth")
            if capture:
                file = output / f"pboc-{width}-{theme}-{state}.png"
                page.screenshot(path=file, clip={"x": 0, "y": 0, "width": width, "height": 425},
                                animations="disabled", timeout=10000)
                print(f"  {state}: status={msg['height']:.0f}px button={btn['width']:.0f}px {file}", flush=True)
            return nav["width"], btn["width"]

        expect(button).to_be_disabled()
        expect(button).to_have_text("刷新中…")
        expect(status).to_contain_text("正在加载")
        initial_widths = check_layout("loading", capture=False)
        assert len(requests) == 1 and "refresh" not in parse_qs(urlsplit(requests[0].request.url).query)
        requests[0].fulfill(json=PAYLOAD)
        expect(button).to_be_enabled()
        expect(status).to_contain_text("未收录今日公告")
        expect(status).to_contain_text(PAYLOAD["fetchedAt"])
        expect(status).to_contain_text("最近逆回购公告：2026-11-30")
        expect(page.locator("#meta")).to_contain_text("2 条解析失败")
        assert check_layout("success") == initial_widths
        before = [page.locator(s).inner_html() for s in ("#kpi", "#rr", "#bo", "#meta")]

        btn = button.bounding_box()
        page.mouse.dblclick(btn["x"] + btn["width"] / 2, btn["y"] + btn["height"] / 2)
        page.evaluate("() => { void load(true); void load(true); }")
        expect(button).to_be_disabled()
        expect(button).to_have_text("刷新中…")
        expect(status).to_contain_text("正在刷新")
        assert check_layout("loading") == initial_widths
        assert len(requests) == 2 and parse_qs(urlsplit(requests[1].request.url).query)["refresh"] == ["1"]
        requests[1].fulfill(json={**PAYLOAD, "stale": True, "today": {"inflow": 111}})
        expect(status).to_have_text(re.compile(r"刷新失败.*旧缓存.*保留"))
        expect(button).to_be_enabled()
        expect(button).to_contain_text("立即刷新")
        assert check_layout("error") == initial_widths
        assert [page.locator(s).inner_html() for s in ("#kpi", "#rr", "#bo", "#meta")] == before

        with page.expect_request("**/api/research/pboc?*"):
            button.click()
        expect(button).to_be_disabled()
        assert len(requests) == 3
        requests[2].fulfill(json={**PAYLOAD, "rr_ops": [dict(date="2026-12-01")]})
        expect(status).to_contain_text("已收录今日公告")
        expect(button).to_be_enabled()
        assert not unexpected, unexpected
        assert not page_errors, page_errors
        print(f"PASS {width}px {theme}: loading, quicknav, success, stale, retry, no uncaught JS errors", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chromium", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=select_autoescape())
    html = env.get_template("research_pboc.html").render()
    with sync_playwright() as playwright:
        with playwright.chromium.launch(executable_path=args.chromium) as browser:
            for width in (1280, 390, 320):
                for theme in ("light", "dark"):
                    exercise(browser, html, width, theme, args.output)


if __name__ == "__main__":
    main()
