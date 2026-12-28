"""离线模拟公开行情接口，不读取或修改生产缓存。"""
import gzip
import json
from concurrent.futures import CancelledError
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from app.services import overview_market as m

fetch = m._get


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(m.cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(m.cache, "ENABLE_DISK_CACHE", True)
    monkeypatch.setattr(m, "_LOCAL_LIST", tmp_path / "local.json")
    monkeypatch.setattr(m, "_get", lambda *_a, **_kw: pytest.fail("unexpected network call"))


def response(data):
    return SimpleNamespace(json=lambda: data, text="cb(" + json.dumps(data) + ");")


def stocks():
    codes = ["920000", "600001", "688001", "300001", "000001"]
    return [{"symbol": m._symbol(c), "code": c, "name": "*ST样本" + c} for c in codes]


def test_market_completeness_keeps_st_beijing_leading_zero_and_all_rows(monkeypatch):
    data = stocks() + [{"code": str(code), "name": "样本"} for code in range(601000, 606000)]

    def get(url, **params):
        assert params["node"] == "hs_a"
        if url == m._COUNT:
            return response(str(len(data)))
        assert url == m._LIST and params["sort"] == "symbol"
        assert params["page"] == 1 and params["num"] == len(data)
        return response(data)

    monkeypatch.setattr(m, "_get", get)
    universe, info = m.market_universe()
    assert not info["warning"] and "沪深京" in info["source"]
    assert len({x["symbol"] for x in universe}) == len(data)
    assert universe[4] == {"symbol": "000001", "name": "*ST样本000001"}


def test_respects_provider_page_limit_and_stops_before_next_page(monkeypatch):
    seen = []
    monkeypatch.setattr(m, "_MIN_STOCKS", 5)

    def get(url, **params):
        if url == m._COUNT:
            return response(5)
        seen.append((params["page"], params["num"]))
        index = 2 * (params["page"] - 1)
        return response(stocks()[index:index + 2])

    monkeypatch.setattr(m, "_get", get)
    assert len(m.market_universe()[0]) == 5
    assert seen == [(1, 5), (2, 2), (3, 2)]
    seen.clear()
    with pytest.raises(CancelledError):
        m.market_universe(cancelled=lambda: bool(seen))
    assert seen == [(1, 5)]


@pytest.mark.parametrize("kind", ["duplicate", "missing", "wrongPrefix", "noBJ", "timeout", "tooSmall"])
def test_incomplete_list_warns_about_static_universe_or_fails(monkeypatch, kind):
    monkeypatch.setattr(m, "_MIN_STOCKS", 4)

    def get(url, **params):
        if kind == "timeout":
            raise requests.Timeout
        if url == m._COUNT:
            return response(3 if kind == "tooSmall" else 5)
        data = stocks()
        if kind == "duplicate":
            data[1] = data[0]
        if kind == "missing":
            data = data[:3] if params["page"] == 1 else []
        if kind == "wrongPrefix":
            data[0]["symbol"] = "sh920000"
        if kind == "noBJ":
            data[0] = {"code": "600002", "name": "样本"}
        return response(data)

    monkeypatch.setattr(m, "_get", get)
    m._LOCAL_LIST.write_text(json.dumps(stocks()[1:]))
    universe, info = m.market_universe()
    assert len(universe) == 4 and "本地" in info["source"] and "未覆盖北交所" in info["warning"]
    m._LOCAL_LIST.write_text("[]")
    with pytest.raises(RuntimeError, match="完整市场名单"):
        m.market_universe()


@pytest.mark.parametrize("symbol,ticker", [
    ("000001", "sz000001"), ("600000", "sh600000"), ("513310", "sh513310"), ("159915", "sz159915")])
def test_daily_quote_and_etf_cache_refresh(monkeypatch, tmp_path, symbol, ticker):
    calls = []
    session = ["a"]

    def get(url, **params):
        calls.append(params["param"])
        assert url == m._TENCENT and params["param"].startswith(ticker + ",day,")
        return response({"code": 0, "data": {ticker: {
            "qfqday": [["2025-02-10", "10", 10 + len(calls), "14", "8", "123"],
                       ["2025-02-07", "9", "10", "11", "9", "120"]],
            "day": [["2025-02-10", "20", "21", "22", "19", "123"]]}}})

    monkeypatch.setattr(m, "_get", get)
    monkeypatch.setattr(m, "_slot", lambda _: session[0])
    original = m.load_bars(symbol, "1d", False)
    assert original.iloc[-1, :6].tolist() == [pd.Timestamp("2025-02-10"), 10, 14, 8, 11, 123]
    assert original.turnover.isna().all()
    pd.testing.assert_frame_equal(original, m.load_bars(symbol, "1d", False))
    assert m.load_bars(symbol, "1d", True).close.iloc[-1] == 12
    assert m.load_bars(symbol, "1d", False).close.iloc[-1] == 12
    session[0] = "b"
    assert m.load_bars(symbol, "1d", False).close.iloc[-1] == 13
    files = list(tmp_path.rglob("*.gz"))
    assert len(calls) == 3 and len(files) == 1
    files[0].write_bytes(b"bad")
    assert m.load_bars(symbol, "1d", False).close.iloc[-1] == 14
    monkeypatch.setattr(m, "_get", lambda *_a, **_kw: response({"code": 1}))
    assert m.load_bars(symbol, "1d", True).empty


def test_local_cache_never_crosses_open_close_or_trading_date():
    def slot(hm):
        return m._slot(datetime.fromisoformat("2026-11-13 " + hm))

    assert slot("09:29") != slot("09:30")
    assert slot("09:30") == slot("09:44") != slot("09:45")
    assert slot("14:59") != slot("15:00")
    assert slot("15:00") != m._slot(datetime(2026, 11, 14, 15, 0))


def test_beijing_adjusted_daily_and_raw_hourly_are_separate(monkeypatch):
    def get(url, **params):
        if url == m._TENCENT:
            raise requests.Timeout
        if url.endswith("/bj920000/qfq.js"):
            return SimpleNamespace(text='var bj920000qfq={"data":[{"d":"2025-02-10","f":"1"},'
                                        '{"d":"1900-01-01","f":"2"}]} /* footer */')
        assert url == m._BARS and params["symbol"] == "bj920000"
        assert params["scale"] in (60, 240)
        suffix = " 10:30:00" if params["scale"] == 60 else ""
        return response([dict(day=date + suffix, open=20, close=21, high=22, low=19, volume=312)
                         for date in ("2025-02-07", "2025-02-10")])

    monkeypatch.setattr(m, "_get", get)
    daily = m.load_bars("920000", "1d", False)
    assert daily.iloc[0, :6].tolist() == [pd.Timestamp("2025-02-07"), 10, 11, 9.5, 10.5, 312]
    assert daily.turnover.isna().all()
    assert daily.close.iloc[1] == 21
    hourly = m.load_bars("920000", "60m", False)
    assert "turnover" not in hourly
    assert hourly.close.tolist() == [21, 21] and hourly.date.iloc[0].hour == 10
    monkeypatch.setattr(m, "_get", lambda *_a, **_kw: pytest.fail("should reuse period cache"))
    pd.testing.assert_frame_equal(daily, m.load_bars("920000", "1d", False))
    pd.testing.assert_frame_equal(hourly, m.load_bars("920000", "60m", False))


def test_wrong_period_or_malformed_bars_never_published(monkeypatch, tmp_path):
    for period, stamp, price in (("60m", "2025-02-07", 10), ("1d", "2025-02-07 10:30", 10),
                                 ("1d", "2025-02-07", "NaN")):
        monkeypatch.setattr(m, "_fetch_rows", lambda *_: [[stamp, 9, 11, 8, price, 1]])
        assert m.load_bars("600000", period, False).empty
    assert not list(tmp_path.rglob("*.gz"))
    with pytest.raises(ValueError):
        m.load_bars("../sample", "1d", False)
    with pytest.raises(ValueError):
        m.load_bars("600000", "15m", False)


def test_network_requests_are_paced_and_429_slows_further_calls(monkeypatch):
    waits = []
    codes = iter([200, 429, 200])
    session = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(
        status_code=next(codes), raise_for_status=lambda: None))
    monkeypatch.setattr(m._SESSION, "client", session, raising=False)
    monkeypatch.setattr(m, "_next_request", 0)
    monkeypatch.setattr(m, "time", SimpleNamespace(monotonic=lambda: 10, sleep=waits.append))
    for _ in range(3):
        fetch(m._TENCENT)
    assert waits == pytest.approx([.2, 5])


@pytest.mark.parametrize("code,ticker,volume,percent", [
    ("002815", "sz002815", 329895, "4.24"),
    ("688981", "sh688981", 36941817, "1.85"),
    ("920000", "bj920000", 1865, "0.32"),
])
def test_dated_turnover_is_percent_once_even_on_dividend_dates(monkeypatch, tmp_path, code, ticker, volume, percent):
    calls = []

    def get(url, **params):
        calls.append(url)
        assert params["param"] == f"{ticker},day,,,640,qfq"
        return response({"data": {ticker: {"qfqday": [
            ["2026-12-28", 12, 12, 13, 11, volume, {}, percent, "99999", ""],
            ["2026-06-17", 12, 12, 13, 11, volume, {"FHcontent": "10派1.3元"}, "11.68", "99999", ""],
        ]}}})

    monkeypatch.setattr(m, "_get", get)
    # 同一时段六列老缓存不含真实换手，重新请求一次后按小数存储、读取。
    monkeypatch.setattr(m, "_slot", lambda _: "sample")
    path = tmp_path / "overview" / f"{ticker}_1d.json.gz"
    path.parent.mkdir()
    path.write_bytes(gzip.compress(json.dumps(["sample", [["2026-12-28", 10, 10, 10, 10, 1]]]).encode()))
    df = m.load_bars(code, "1d", False)
    assert df.turnover.tolist() == pytest.approx([.1168, float(percent) / 100])
    assert df.volume.tolist() == [volume, volume]
    pd.testing.assert_frame_equal(df, m.load_bars(code, "1d", False))
    assert calls == [m._TENCENT]


def test_unusable_turnover_does_not_suppress_valid_daily_quotes(monkeypatch):
    values = ["0.01", 100, "", None, True, "0", -1, "139.77", "NaN", "inf", {}, "-"]
    data = [["2026-04-%02d" % i, 3, 3, 4, 2, 123, {}, x, 1] for i, x in enumerate(values, start=1)]
    monkeypatch.setattr(m, "_get", lambda *a, **kw: response({"data": {"sh513310": {"day": data}}}))
    df = m.load_bars("513310", "1d", False)
    assert len(df) == len(values) and df.close.eq(3).all()
    assert df.turnover.iloc[:2].tolist() == pytest.approx([.0001, 1.0])
    assert df.turnover.iloc[2:].isna().all()


def test_quote_fallback_ignores_undocumented_legacy_columns(monkeypatch):
    calls = []

    def get(url, **params):
        calls.append(url)
        if url == m._TENCENT:
            return response({"code": 1})
        data = [["2026-12-28", 10, 10, 11, 9, 100, {}, 5]]
        return response({"data": {"sz000001": {"day": data}}})

    monkeypatch.setattr(m, "_get", get)
    df = m.load_bars("000001", "1d", True)
    assert len(df) == 1 and df.turnover.isna().all() and df.close.iloc[0] == 10
    assert calls == [m._TENCENT, m._TENCENT_LEGACY]
