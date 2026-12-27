"""Offline homepage ASGI regression tests (actual SQLite and SSR, no lifespan)."""
import asyncio
import importlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from session_helper import sign_in
import httpx
import pytest


STOCK = "300251"
ETF = "513310"
OLD = date(2026, 11, 13)
LATEST = date(2026, 12, 3)
DAILY_FIELDS = {
    "kline_data", "ma3", "ma8", "ma20", "ma60", "ma120", "ma250",
    "boll_upper", "boll_lower", "kdj_k", "kdj_d", "kdj_j", "macd_dif",
    "macd_dea", "macd_hist", "regime_label", "volume_ratio",
}


def bars_ending(end, count=251, price=10):
    bars = []
    while len(bars) < count:
        if end.weekday() < 5:
            px = round(price + (count - len(bars)) / 100, 2)
            bars.append(dict(date=end.isoformat(), open=px, close=px,
                             low=px-1, high=px+1, volume=1000-len(bars)))
        end -= timedelta(days=1)
    return bars[::-1]


class ChartLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.codes = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("class") == "position-chart-link":
            url = urlsplit(attrs["href"])
            assert url.path == "/charts"
            self.codes.append(parse_qs(url.query)["code"][0])


class Home:
    def __init__(self, main, db):
        self.main = main
        self.db = db
        self.now = datetime(2026, 12, 3, 8, tzinfo=timezone.utc)
        self.quotes = {}
        self.quote_volumes = {}
        self.upstream = {}
        self.daily_calls = Counter()
        self.delay = 0
        self.active = self.peak = 0
        self.on_fetch = None

    def seed(self, code=STOCK, last=OLD, *, short=True, zeros=False):
        bars = bars_ending(last) if last else []
        if short:
            for bar in bars:
                bar["date"] = bar["date"][5:]
        with closing(self.db.get_db()) as conn, conn:
            conn.execute("""INSERT INTO positions
                (code, name, sector, quantity, cost_price, latest_price, change_pct,
                 high, low, open_price, volume, news, quote_time, kline_data)
                VALUES (?, '样本', '测试板块', 250, 12.5, 23, 1, 24, 22, 22.5, 500,
                        ?, '2026-12-03 15:00:00', ?)""",
                (code, '[{"title":"fixture"}]', json.dumps(bars)))
            conn.execute("""UPDATE positions SET ma3=99, ma8=99, ma20=99, ma60=99,
                         ma120=99, ma250=99, boll_upper=99, boll_lower=99,
                         kdj_k=99, kdj_d=99, kdj_j=99, macd_dif=99, macd_dea=99,
                         macd_hist=?, regime_label='旧分类', volume_ratio=99 WHERE code=?""",
                         (0 if zeros else 99, code))
            conn.executescript("""CREATE TABLE IF NOT EXISTS daily_writes (code TEXT);
                CREATE TRIGGER IF NOT EXISTS watch_daily AFTER UPDATE OF kline_data ON positions
                BEGIN INSERT INTO daily_writes VALUES (NEW.code); END;""")

    def row(self, code=STOCK):
        with closing(self.db.get_db()) as conn:
            return dict(conn.execute("SELECT * FROM positions WHERE code=?", (code,)).fetchone())

    def writes(self):
        with closing(self.db.get_db()) as conn:
            return [r[0] for r in conn.execute("SELECT code FROM daily_writes ORDER BY rowid")]

    async def transport(self, request):
        if request.url.host == "qt.gtimg.cn":
            lines = []
            for code, stamp in self.quotes.items():
                fields = [""] * 45
                for i, val in {1: "样本", 3: "23", 5: "22.5", 6: self.quote_volumes.get(code, "500"), 30: stamp,
                               32: "1", 33: "24", 34: "22"}.items():
                    fields[i] = val
                prefix = "sh" if code.startswith(("5", "6", "9")) else "sz"
                lines.append(f'v_{prefix}{code}="' + "~".join(fields) + '";')
            return httpx.Response(200, text="\n".join(lines))
        if request.url.host == "finance.pae.baidu.com":
            return httpx.Response(403, json={})
        if request.url.host != "web.ifzq.gtimg.cn":
            pytest.fail(f"unexpected outbound HTTP host: {request.url.host}")
        symbol, period, _, _, count, adjust = request.url.params["param"].split(",")
        assert period == "day" and int(count) >= 250 and adjust == "qfq"
        code = symbol[2:]
        self.daily_calls[code] += 1
        if self.on_fetch:
            self.on_fetch(code)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        items = self.upstream[code]
        if isinstance(items, Exception):
            raise items
        raw = [[b[k] for k in ("date", "open", "close", "high", "low", "volume")] for b in items]
        return httpx.Response(200, json={"code": 0, "data": {symbol: {"day" if code == ETF else "qfqday": raw}}})

    async def request(self, client):
        response = await client.get("/")
        assert response.status_code == 200
        parser = ChartLinkParser()
        parser.feed(response.text)
        charts = {}
        for code in parser.codes:
            cached = await client.get(f"/api/positions/{code}/kline")
            assert cached.status_code == 200
            if bars := cached.json()["kline"]:
                charts[code] = bars
        return response.text, charts

    def visit(self, count=1):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.main.app),
                                         base_url="http://127.0.0.1", trust_env=False) as client:
                await sign_in(client, self.main)
                return [await self.request(client) for _ in range(count)]
        return asyncio.run(run())


@pytest.fixture
def home(monkeypatch, tmp_path):
    path = tmp_path / "fixture.sqlite"
    decoy = tmp_path / "wrong.sqlite"
    real_connect = sqlite3.connect
    with closing(real_connect(decoy)) as conn, conn:
        conn.execute("CREATE TABLE sentinel (value TEXT)")
        conn.execute("INSERT INTO sentinel VALUES ('untouched')")
    decoy_before = decoy.read_bytes()
    opened = []

    def guarded_connect(name, *args, **kwargs):
        assert str(name) == str(path), "test SQLite connection escaped fixture path"
        opened.append(name)
        conn = real_connect(name, *args, **kwargs)
        assert conn.execute("PRAGMA database_list").fetchone()[2] == str(path)
        return conn

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    with pytest.raises(AssertionError, match="escaped fixture path"):
        sqlite3.connect(decoy)
    monkeypatch.setenv("SITE_" + "PASSWORD", "fixture")
    db = importlib.import_module("app.models.database")
    monkeypatch.setattr(db, "DB_PATH", path)
    main = importlib.import_module("app.main")
    if hasattr(main, "refresh_positions"):
        daily = importlib.import_module("app.services.home_daily")
        monkeypatch.setattr(daily, "_slots", asyncio.Semaphore(4))
        monkeypatch.setattr(daily, "_retry_after", {})
        monkeypatch.setattr(daily, "_pending", {})
    monkeypatch.setattr(main, "_start_scheduler", lambda: pytest.fail("scheduler must not run"))
    assert main._scheduler is None
    db.init_db()
    fixture = Home(main, db)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixture.now.astimezone(tz) if tz else fixture.now.replace(tzinfo=None)

    async def offline_transport(_transport, request):
        return await fixture.transport(request)

    monkeypatch.setattr(main, "datetime", Clock)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", offline_transport)
    yield fixture
    assert opened and path.is_file()
    assert main._scheduler is None
    assert decoy.read_bytes() == decoy_before


def test_closed_quote_refreshes_full_cache_and_ssr(home):
    home.seed()
    before = home.row()
    assert len(json.loads(before["kline_data"])) == 251
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = bars_ending(LATEST, price=20)
    (text, charts), = home.visit()
    after = home.row()
    bars = json.loads(after["kline_data"])
    assert bars[-1]["date"].endswith("12-03"), "首页未写回该标的已收盘日K"
    assert charts[STOCK] == bars
    assert "截至 2026-12-03" in text
    assert {k: v for k, v in before.items() if k not in DAILY_FIELDS | {"updated_at"}} == {
        k: v for k, v in after.items() if k not in DAILY_FIELDS | {"updated_at"}}
    from app.services.market import calc_ma, calc_boll, calc_kdj, calc_macd, calc_volume_ratio
    from app.services.regime import classify_regime
    for n in (3, 8, 20, 60, 120, 250):
        assert after[f"ma{n}"] == calc_ma(bars, n)
    assert (after["boll_upper"], after["boll_lower"]) == calc_boll(bars)[::2]
    assert tuple(after[f"kdj_{k}"] for k in ("k", "d", "j")) == calc_kdj(bars)
    assert tuple(after[f"macd_{k}"] for k in ("dif", "dea", "hist")) == calc_macd(bars)
    assert after["volume_ratio"] == calc_volume_ratio(bars)
    assert after["regime_label"] == classify_regime(bars)["label"]
    assert home.writes() == [STOCK]


@pytest.mark.parametrize("kind", ["empty", "stale", "short", "exception", "bad-date", "nan", "reversed"])
def test_bad_upstream_keeps_cache_and_indicators(home, kind):
    home.seed()
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    fresh = bars_ending(LATEST)
    if kind == "bad-date":
        fresh[-1]["date"] = "bad-date"
    if kind == "nan":
        # Tencent numeric values are ordinarily JSON strings.
        fresh[-1]["close"] = "NaN"
    home.upstream[STOCK] = {
        "empty": [], "stale": bars_ending(OLD), "short": fresh[-249:],
        "exception": httpx.ConnectError("fixture outage"),
        "bad-date": fresh, "nan": fresh, "reversed": fresh[::-1],
    }[kind]
    (text, charts), = home.visit()
    assert home.daily_calls == {STOCK: 1}
    assert home.writes() == []
    assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}
    assert charts[STOCK] == json.loads(before["kline_data"])
    assert "截至 11-13" in text


def test_revisit_keeps_legal_zero_indicators(home):
    home.seed(last=LATEST, short=False, zeros=True)
    home.quotes[STOCK] = "20261203150000"
    home.visit(count=2)
    assert home.daily_calls == {}
    assert home.writes() == []
    assert home.row()["macd_hist"] == 0


@pytest.mark.parametrize("status, code", [(302, 0), (503, 0), (200, 1)],
                         ids=["redirect", "unavailable", "business-error"])
def test_tencent_failure_with_valid_bars_keeps_snapshot(home, monkeypatch, status, code):
    home.seed()
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = bars_ending(LATEST)
    original = home.transport

    async def transport(request):
        response = await original(request)
        if request.url.host == "web.ifzq.gtimg.cn":
            return httpx.Response(status, json={**response.json(), "code": code})
        return response

    monkeypatch.setattr(home, "transport", transport)
    (_, charts), = home.visit()
    assert home.daily_calls == {STOCK: 1}
    assert home.writes() == []
    assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}
    assert charts[STOCK] == json.loads(before["kline_data"])


def test_shanghai_new_year_weekend_preserves_confirmed_cache(home):
    home.now = datetime(2027, 1, 1, 16, 30, tzinfo=timezone.utc)  # 上海 1 月 2 日
    home.seed(last=date(2026, 12, 31), short=False)
    home.quotes[STOCK] = "20261231150000"
    (text, _), = home.visit()
    assert "截至 2026-12-31" in text
    assert home.daily_calls == {}
    assert home.writes() == []


def test_older_quote_does_not_regress_legacy_cache(home):
    home.seed(last=LATEST)
    home.quotes[STOCK] = "20261202150000"
    home.upstream[STOCK] = bars_ending(date(2026, 12, 2))
    (_, charts), = home.visit()
    assert charts[STOCK][-1]["date"] == "12-03"
    assert home.writes() == []


def test_legacy_same_day_keeps_complete_snapshot(home):
    home.seed(last=LATEST)
    old = json.loads(home.row()["kline_data"])
    old[-1]["volume"] = 1600
    with closing(home.db.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET kline_data=? WHERE code=?", (json.dumps(old), STOCK))
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    home.quote_volumes[STOCK] = "1000"
    home.upstream[STOCK] = bars_ending(LATEST, price=20)
    (_, charts), = home.visit()
    assert home.daily_calls == {STOCK: 1}
    assert home.writes() == [STOCK]  # Only the fixture's write above.
    assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}
    assert charts[STOCK] == old


def test_legacy_without_matching_date_sequence_keeps_snapshot(home):
    home.seed()
    # Same terminal month/day in the new series, but not the same trading-day sequence.
    fresh = [b for b in bars_ending(LATEST, count=260) if b["date"] != "2026-11-12"]
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = fresh
    (_, charts), = home.visit()
    assert home.daily_calls == {STOCK: 1}
    assert home.writes() == []
    assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}
    assert charts[STOCK] == json.loads(before["kline_data"])


@pytest.mark.parametrize("case", ["advances", "duplicate", "no-match", "partial", "same-day"])
def test_short_legacy_cache_requires_unique_full_ohlcv_alignment(home, case):
    home.seed()
    old = json.loads(home.row()["kline_data"])[-9:]
    with closing(home.db.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET kline_data=? WHERE code=?", (json.dumps(old), STOCK))
    before = home.row()
    history = bars_ending(OLD, count=11)
    aligned = history[-len(old):]
    for cached, actual in zip(old, aligned):
        assert cached["date"] == actual["date"][5:]
        actual.update({k: v for k, v in cached.items() if k != "date"})
    new_days = [b for b in bars_ending(LATEST) if b["date"] > OLD.isoformat()]
    if case == "duplicate":
        history = [{**b, "date": "2020" + b["date"][4:]} for b in aligned] + history
    elif case == "no-match":
        aligned[0]["volume"] += 1
    elif case == "partial":
        history = aligned[1:]
    elif case == "same-day":
        new_days = []
    home.quotes[STOCK] = "20261113150000" if case == "same-day" else "20261203150000"
    home.upstream[STOCK] = history + new_days

    (text, charts), = home.visit()
    assert home.daily_calls == {STOCK: 1}
    if case == "advances":
        assert home.writes() == [STOCK, STOCK]  # Fixture write, then refresh write.
        assert charts[STOCK] == json.loads(home.row()["kline_data"])
        assert charts[STOCK][-1]["date"] == LATEST.isoformat()
        assert f"截至 {LATEST}" in text
    else:
        assert home.writes() == [STOCK]
        assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}
        assert charts[STOCK] == old


@pytest.mark.parametrize("stamp,volume", [(None, "500"), ("20261203150000", "0"),
                                         ("202612031501xx", "500"), ("20261204150000", "500")])
def test_each_ticker_needs_its_own_valid_quote(home, stamp, volume):
    home.seed(STOCK)
    home.seed(ETF)
    home.quotes[ETF] = "20261203150000"
    home.upstream[ETF] = bars_ending(LATEST)
    if stamp is not None:
        home.quotes[STOCK] = stamp
        home.quote_volumes[STOCK] = volume
    home.visit()
    assert home.daily_calls == {ETF: 1}
    assert home.writes() == [ETF]
    assert json.loads(home.row()["kline_data"])[-1]["date"] == "11-13"


def test_open_market_does_not_refresh_a_warm_cache(home):
    home.now = datetime(2026, 12, 3, 6, 59, tzinfo=timezone.utc)
    home.seed()
    home.quotes[STOCK] = "20261203145900"
    home.upstream[STOCK] = bars_ending(LATEST)
    (text, _), = home.visit()
    assert "截至 11-13" in text
    assert home.daily_calls == {}
    assert home.writes() == []


def test_intraday_cold_cache_bootstraps_without_provisional_bar(home):
    home.now = datetime(2026, 12, 3, 6, 59, tzinfo=timezone.utc)
    home.seed(last=None)
    home.quotes[STOCK] = "20261203145900"
    home.upstream[STOCK] = bars_ending(LATEST)
    (text, charts), = home.visit()
    bars = json.loads(home.row()["kline_data"])
    assert bars and bars[-1]["date"] == "2026-12-02"
    assert len(bars) == 250
    assert "截至 2026-12-02" in text
    assert charts[STOCK] == bars
    assert home.writes() == [STOCK]


def test_closed_quote_does_not_bootstrap_with_stale_bars(home):
    home.seed(last=None)
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = bars_ending(OLD)
    home.visit(count=2)
    assert home.writes() == []
    assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}
    assert home.daily_calls == {STOCK: 1}


def test_parallel_requests_share_fetches_with_four_slot_limit(home):
    codes = [f"6000{i:02d}" for i in range(8)]
    home.delay = 0.03
    for code in codes:
        home.seed(code)
        home.quotes[code] = "20261203150000"
        home.upstream[code] = bars_ending(LATEST)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=home.main.app),
                                     base_url="http://127.0.0.1", trust_env=False) as client:
            await sign_in(client, home.main)
            await asyncio.gather(*(home.request(client) for _ in range(6)))

    asyncio.run(run())
    assert home.daily_calls == dict.fromkeys(codes, 1)
    assert Counter(home.writes()) == dict.fromkeys(codes, 1)
    assert home.peak == 4


def test_stale_response_is_not_retried_until_cooldown_expires(home, monkeypatch):
    daily = importlib.import_module("app.services.home_daily")
    clock = [100.0]
    monkeypatch.setattr(daily, "monotonic", lambda: clock[0])
    home.seed()
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = bars_ending(date(2026, 12, 2))
    (_, first), (_, second) = home.visit(count=2)
    assert first[STOCK] == second[STOCK] == json.loads(home.row()["kline_data"])
    assert first[STOCK][-1]["date"] == "11-13"
    assert home.writes() == []
    assert home.daily_calls == {STOCK: 1}
    clock[0] += 61
    home.upstream[STOCK] = bars_ending(LATEST)
    (_, final), = home.visit()
    assert final[STOCK][-1]["date"] == "2026-12-03"
    assert home.writes() == [STOCK]
    assert home.daily_calls == {STOCK: 2}


def test_same_day_bar_with_lagging_volume_is_not_final(home):
    home.seed()
    home.quotes[STOCK] = "20261203160000"
    home.upstream[STOCK] = bars_ending(LATEST)
    home.quote_volumes[STOCK] = "1200"  # Last upstream bar has only 1000 lots.
    (_, charts), = home.visit()
    assert charts[STOCK][-1]["date"] == "11-13"
    assert home.writes() == []


def test_closing_last_lot_must_arrive_before_daily_cache_is_written(home, monkeypatch):
    daily = importlib.import_module("app.services.home_daily")
    clock = [100.0]
    monkeypatch.setattr(daily, "monotonic", lambda: clock[0])
    home.seed(short=False)
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    home.quote_volumes[STOCK] = "1001"
    home.upstream[STOCK] = bars_ending(LATEST, price=20)

    (_, charts), = home.visit()
    assert charts[STOCK] == json.loads(before["kline_data"])
    # The existing realtime path can update quote volume and its row timestamp.
    comparable = before.keys() - {"updated_at"}
    quoted = {**before, "volume": 1001}
    current = home.row()
    assert {k: current[k] for k in comparable} == {k: quoted[k] for k in comparable}
    assert home.writes() == []
    assert home.daily_calls == {STOCK: 1}

    home.upstream[STOCK][-1]["volume"] = 1001
    home.visit()  # Still in cooldown.
    assert home.daily_calls == {STOCK: 1}
    clock[0] += 61
    (_, recovered), (_, repeated) = home.visit(count=2)
    after = home.row()
    assert recovered[STOCK] == repeated[STOCK] == json.loads(after["kline_data"])
    assert recovered[STOCK][-1]["date"] == LATEST.isoformat()
    assert recovered[STOCK][-1]["volume"] == 1001
    assert after["ma3"] != before["ma3"]
    unrelated = comparable - DAILY_FIELDS
    assert {k: after[k] for k in unrelated} == {k: quoted[k] for k in unrelated}
    assert home.writes() == [STOCK]
    assert home.daily_calls == {STOCK: 2}


@pytest.mark.parametrize("missing_index", [-20, -1], ids=["inside-window", "old-tail"])
def test_overlap_gap_preserves_cache_until_complete_response(home, monkeypatch, missing_index):
    daily = importlib.import_module("app.services.home_daily")
    clock = [100.0]
    monkeypatch.setattr(daily, "monotonic", lambda: clock[0])
    home.seed(short=False)
    before = home.row()
    cached = json.loads(before["kline_data"])
    missing = cached[missing_index]["date"]
    complete = bars_ending(LATEST, count=251, price=20)
    assert cached[0]["date"] < complete[0]["date"] < missing
    assert any(bar["date"] == missing for bar in complete)
    # Request a longer window so merely counting rows cannot detect the gap.
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = [b for b in bars_ending(LATEST, count=275, price=20) if b["date"] != missing]

    (_, first), (_, repeated) = home.visit(count=2)
    assert home.writes() == []
    assert home.daily_calls == {STOCK: 1}
    # The existing realtime update may touch the row timestamp independently.
    assert {k: v for k, v in home.row().items() if k != "updated_at"} == {
        k: v for k, v in before.items() if k != "updated_at"}
    assert first[STOCK] == repeated[STOCK] == cached

    home.upstream[STOCK] = complete
    clock[0] += 61
    (_, recovered), (_, repeated) = home.visit(count=2)
    after = home.row()
    assert home.daily_calls == {STOCK: 2}
    assert home.writes() == [STOCK]
    assert recovered[STOCK] == repeated[STOCK] == json.loads(after["kline_data"]) == complete
    assert after["ma3"] == round(sum(b["close"] for b in complete[-3:]) / 3, 2)
    unrelated = before.keys() - DAILY_FIELDS - {"updated_at"}
    assert {k: after[k] for k in unrelated} == {k: before[k] for k in unrelated}


def test_missing_volume_never_replaces_snapshot_but_explicit_zero_can(home, monkeypatch):
    daily = importlib.import_module("app.services.home_daily")
    clock = [100.0]
    monkeypatch.setattr(daily, "monotonic", lambda: clock[0])
    home.seed(short=False)
    before = home.row()
    home.quotes[STOCK] = "20261203150000"
    complete = bars_ending(LATEST, price=20)
    complete[-2]["volume"] = 0
    home.upstream[STOCK] = complete
    original = home.transport
    omit_volume = True

    async def transport(request):
        response = await original(request)
        if not omit_volume or request.url.host != "web.ifzq.gtimg.cn":
            return response
        data = response.json()
        data["data"]["sz" + STOCK]["qfqday"][-2].pop()
        return httpx.Response(200, json=data)

    monkeypatch.setattr(home, "transport", transport)
    (_, stale), = home.visit()
    assert home.writes() == []
    assert home.daily_calls == {STOCK: 1}
    assert stale[STOCK] == json.loads(before["kline_data"])
    assert {k: home.row()[k] for k in DAILY_FIELDS} == {k: before[k] for k in DAILY_FIELDS}

    omit_volume = False
    home.visit()
    assert home.daily_calls == {STOCK: 1}
    clock[0] += 61
    (_, fresh), (_, repeated) = home.visit(count=2)
    assert home.writes() == [STOCK]
    assert home.daily_calls == {STOCK: 2}
    assert fresh[STOCK] == repeated[STOCK] == json.loads(home.row()["kline_data"]) == complete


def test_tencent_default_parser_still_accepts_missing_volume(home, monkeypatch):
    from app.services.market import fetch_kline_tencent

    async def transport(request):
        assert request.url.host == "web.ifzq.gtimg.cn"
        return httpx.Response(200, json={"data": {"sz" + STOCK: {"qfqday": [
            [LATEST.isoformat(), "10", "10", "11", "9"],
        ]}}})

    monkeypatch.setattr(home, "transport", transport)
    assert asyncio.run(fetch_kline_tencent(STOCK)) == [
        dict(date="12-03", open=10, close=10, high=11, low=9, volume=0),
    ]


def test_parallel_writer_cache_wins_over_pending_refresh(home):
    home.seed()
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = bars_ending(LATEST)
    other_bars = [{**b, "date": b["date"][5:]} for b in bars_ending(LATEST, price=77)]

    def competing_write(code):
        with closing(home.db.get_db()) as conn, conn:
            conn.execute("UPDATE positions SET kline_data=?, ma3=77 WHERE code=?", (json.dumps(other_bars), code))

    home.on_fetch = competing_write
    (_, charts), = home.visit()
    assert charts[STOCK] == other_bars == json.loads(home.row()["kline_data"])
    assert home.row()["ma3"] == 77
    assert home.writes() == [STOCK]


@pytest.mark.parametrize("old_day,resumed_day,visit_day", [(7, 5, 5), (9, 8, 11)])
def test_cross_year_long_halt_preserves_verified_year(home, old_day, resumed_day, visit_day):
    old, resumed = date(2026, 1, old_day), date(2027, 1, resumed_day)
    home.seed(last=old)
    home.now = datetime(2027, 1, visit_day, 8, tzinfo=timezone.utc)
    home.quotes[STOCK] = f"{resumed:%Y%m%d}150001"
    home.upstream[STOCK] = bars_ending(old)[1:] + bars_ending(resumed, count=1)
    results = home.visit(count=2)
    assert all(f"截至 {resumed}" in text for text, _ in results)
    assert all(c[STOCK][-1]["date"] == resumed.isoformat() for _, c in results)
    assert json.loads(home.row()["kline_data"])[-1]["date"] == resumed.isoformat()
    assert home.daily_calls == {STOCK: 1}
    assert home.writes() == [STOCK]


def test_undated_legacy_cache_never_displays_future_year(home):
    home.seed(last=date(2026, 1, 7))
    home.now = datetime(2027, 1, 5, 8, tzinfo=timezone.utc)
    (text, charts), = home.visit()
    assert "截至 01-07" in text and "截至 2027-01-07" not in text
    assert charts[STOCK][-1]["date"] == "01-07"
    assert home.daily_calls == {} and home.writes() == []


def test_chart_page_loads_cache_then_refreshes_selected_holding(home):
    home.seed()
    home.seed(ETF)
    home.quotes[STOCK] = "20261203150000"
    home.upstream[STOCK] = bars_ending(LATEST)

    async def run():
        params = {"code": STOCK}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=home.main.app),
            base_url="http://127.0.0.1",
            trust_env=False,
        ) as client:
            await sign_in(client, home.main)
            page = await client.get("/charts", params=params)
            assert page.status_code == 200
            assert f'value="{STOCK}" selected' in page.text
            assert "最新交易日 11-13" in page.text
            assert home.daily_calls == {}
            result = await client.get(
                f"/api/positions/{STOCK}/kline",
                params={"refresh": "1"},
            )
            assert result.status_code == 200
            assert result.json()["latest_date"] == LATEST.isoformat()
            assert result.json()["kline"] == home.upstream[STOCK]

    asyncio.run(run())
    assert home.daily_calls == {STOCK: 1}
    assert home.writes() == [STOCK]


def test_chart_regime_uses_displayed_bars_and_shares_minutes_with_badges(home, monkeypatch, tmp_path):
    from app.services import market
    from app.services.regime import classify_regime
    from app.services.volatility import calc_volatility

    home.seed(last=LATEST, short=False)
    home.upstream[STOCK] = bars_ending(LATEST)
    minutes = bars_ending(LATEST, count=160, price=33)
    calls = []

    async def minute(code, scale):
        calls.append((code, scale))
        return minutes

    monkeypatch.setattr(market, "fetch_kline_sina_minute", minute)
    monkeypatch.setattr(home.main, "_KLINE_CACHE", {})
    monkeypatch.setattr(home.main, "REGIME_CACHE_FILE", tmp_path / "scan.json")
    monkeypatch.setattr(home.main, "STOCK_LIST", [])

    async def run():
        path = f"/api/charts/{STOCK}/regime"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=home.main.app),
                                     base_url="http://127.0.0.1", trust_env=False) as client:
            assert (await client.get(path)).status_code == 403
            assert (await client.get("/api/regime/holdings")).status_code == 403
            await sign_in(client, home.main)
            assert (await client.get("/api/charts/123/regime")).status_code == 400
            assert (await client.get("/regime")).headers["location"] == "/charts#position-regime"
            page = await client.get("/charts")
            assert page.text.count('id="chart-regime-heading"') == 1
            assert 'id="position-regime">' in page.text
            home_page = await client.get("/")
            assert home_page.status_code == 200
            assert 'id="position-regime"' not in home_page.text
            assert 'id="chart-regime-heading"' not in home_page.text
            assert f'data-held value="{STOCK}" selected' in page.text
            initial = await client.get(f"/api/positions/{STOCK}/kline")
            daily = initial.json()["analysis"]
            assert daily["vol"] == calc_volatility(home.upstream[STOCK])
            assert daily["label"] == classify_regime(home.upstream[STOCK])["label"]
            assert daily["regime_30m"] == "unknown"
            assert not calls and not home.daily_calls

            result = (await client.get(path)).json()
            assert set(result) == {"code", "latest_date", "analysis"}
            assert (result["code"], result["latest_date"]) == (STOCK, LATEST.isoformat())
            info = result["analysis"]
            assert info["vol"] == daily["vol"]
            assert info["regime_30m"] == classify_regime(minutes)["regime"]
            badges = (await client.get("/api/regime/holdings")).json()
            fields = ("regime", "label", "label_daily", "label_30m")
            assert badges == {"stocks": [{"code": STOCK, **{k: info[k] for k in fields}}]}
            assert calls == [(STOCK, 30)] and not home.daily_calls

            pool = (await client.get("/api/regime/latest")).json()
            stock, = pool["stocks"]
            assert stock == {"code": STOCK, "name": "样本",
                             **{k: v for k, v in info.items() if k != "alert"}}

    asyncio.run(run())
    assert not home.writes()


def test_nonholding_chart_reuses_daily_and_handles_missing_minutes(home, monkeypatch):
    from app.services import market
    from app.services.volatility import calc_volatility

    home.upstream[ETF] = bars_ending(LATEST)
    calls = []

    async def missing(code, scale):
        calls.append((code, scale))
        raise httpx.ReadTimeout("offline")

    monkeypatch.setattr(market, "fetch_kline_sina_minute", missing)
    monkeypatch.setattr(home.main, "_KLINE_CACHE", {})

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=home.main.app),
                                     base_url="http://127.0.0.1", trust_env=False) as client:
            await sign_in(client, home.main)
            empty = await client.get("/charts")
            assert 'id="position-regime" open' in empty.text
            assert 'id="regime-pool" hidden' not in empty.text
            assert (await client.get("/api/regime/holdings")).json() == {"stocks": []}
            home.seed(last=None)
            assert (await client.get("/api/regime/holdings")).json() == {"stocks": []}
            assert (await client.get(f"/api/charts/{STOCK}/regime")).json()["analysis"] is None
            assert (await client.get(f"/api/positions/{ETF}/kline")).status_code == 404
            page = await client.get("/charts", params={"code": ETF})
            assert f'data-held value="{STOCK}"' in page.text
            assert f'data-held value="{ETF}"' not in page.text
            assert not calls
            result = (await client.get(f"/api/charts/{ETF}/regime")).json()
            assert result["code"] == ETF
            info = result["analysis"]
            assert info["vol"] == calc_volatility(home.upstream[ETF])
            assert info["label"] == info["label_daily"] and info["label_30m"] == "无数据"

    asyncio.run(run())
    assert calls == [(ETF, 30)] and home.daily_calls == {ETF: 1}
    assert not home.writes()


def test_chart_preserves_short_and_incomplete_daily_history(home):
    bars = bars_ending(LATEST, count=30)
    assert home.main.position_kline_payload(bars)["analysis"]
    assert home.main.position_kline_payload(bars[:-1])["analysis"] is None
    bars[4].pop("low")
    data = home.main.position_kline_payload(bars)
    assert data["kline"] == bars and data["analysis"] is None
