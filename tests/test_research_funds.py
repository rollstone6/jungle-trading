"""Offline NAV and quarterly disclosure checks for the research dashboard."""
import asyncio
import json
from datetime import datetime

import httpx
import pytest

from app.services import research


def transport(monkeypatch, responder):
    client = httpx.AsyncClient
    monkeypatch.setattr(research.httpx, "AsyncClient",
                        lambda **kwargs: client(transport=httpx.MockTransport(responder), **kwargs))


def nav_rows(monkeypatch, cases):
    by_code = dict(zip((f["code"] for f in research.TRACK_FUNDS), cases))

    def reply(req):
        row = by_code.get(req.url.params["fundCode"])
        if not row:
            return httpx.Response(503)
        day, growth, unit = row
        return httpx.Response(200, json={"Data": {"LSJZList": [
            {"FSRQ": day, "DWJZ": unit, "JZZZL": growth, "LJJZ": None}
        ]}})

    transport(monkeypatch, reply)
    return asyncio.run(research.fetch_fund_nav())


def test_rank_only_latest_same_day_ignore_missing_and_keep_zero(monkeypatch):
    day = "2025-04-23"
    data = nav_rows(monkeypatch, [
        ("2025-04-22", "12", "1"), (day, "0", "1"), (day, "-1.6", "1.1"),
        (day, None, "1"), (day, "NaN", "1"), (day, "16", "-"),
    ])
    assert data["rank_date"] == day
    assert data["rank_count"] == 2
    assert data["best"]["chg"] == 0
    assert data["worst"]["chg"] == -1.6
    assert data["funds"][3]["chg"] is data["funds"][4]["chg"] is None
    assert data["funds"][5]["ok"] is False
    json.dumps(data, allow_nan=False)


def test_single_latest_observation_or_equal_values_dont_claim_winners(monkeypatch):
    day = "2025-04-23"
    data = nav_rows(monkeypatch, [(day, "-1.2", 1), ("2025-04-22", 2, 1), (day, "", 1)])
    assert data["rank_count"] == 1
    assert data["best"] is data["worst"] is None


def test_all_failed_nav_raises_for_cache_fallback(monkeypatch):
    with pytest.raises(ValueError, match="净值"):
        nav_rows(monkeypatch, [("bad date", 3, 1), ("2025-01-01", 2, None)])


def stock(code, ratio, shares):
    return {"code": code, "name": code, "ratio": ratio, "shares": shares}


def test_weight_and_shares_are_independent_and_not_trading_actions():
    before = [stock("002142", 7.58, 5000), stock("601939", 1, 208.16),
              stock("002353", 7, 1100), stock("600001", 2, 200)]
    after = [stock("002142", 9.92, 4700), stock("601939", 1.33, 208.16),
             stock("002353", 7, 1180), stock("00700", 3, 150)]
    diff = research.compare_quarters(before, after)
    assert diff["added"] == after[-1:]
    assert diff["removed"] == before[-1:]
    assert [(s["diff"], s["shares_diff"]) for s in diff["changed"]] == [
        (2.34, -300), (0.33, 0), (0, 80)]
    assert all("action" not in s for s in diff["changed"])


def disclosure(quarter, ratio, shares):
    return (f"<h4 class='t'>2025年{quarter}季度股票明细"
            f"截止至：<font>2025-0{quarter * 3}-30</font></h4>"
            "<table><tr><td>1</td><td>00700</td><td>样本</td><td></td>"
            f"<td>{ratio}%</td><td>{shares}</td><td>12,345.00</td></tr></table>")


@pytest.mark.parametrize("two", [True, False])
def test_holdings_cache_timestamp_even_for_one_quarter(monkeypatch, two):
    body = disclosure(3, 9.92, "4,700") + (disclosure(2, 7.58, "5,000") if two else "")
    transport(monkeypatch, lambda _: httpx.Response(200, text='var data={content:"' + body + '"};'))
    data = asyncio.run(research.fetch_fund_holdings("161005"))
    datetime.strptime(data["fetchedAt"], "%Y-%m-%d %H:%M:%S")
    assert data["date"] == "2025-09-30"
    assert data["holdings"][0]["code"] == "00700"
    if two:
        assert data["comparison"]["changed"][0]["shares_diff"] == -300
    else:
        assert data["comparison"] is None


@pytest.mark.parametrize("body", ["", "invalid", disclosure(3, 2, "NaN") + disclosure(2, 2, 50)])
def test_invalid_holdings_cannot_replace_valid_cache(monkeypatch, body):
    transport(monkeypatch, lambda _: httpx.Response(200, text='var data={content:"' + body + '"};'))
    with pytest.raises(ValueError):
        asyncio.run(research.fetch_fund_holdings("161005"))
