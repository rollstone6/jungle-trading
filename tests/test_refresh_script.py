"""定时行情刷新仅写入临时 SQLite，行情由离线样本提供。"""
import asyncio
from contextlib import closing

import pytest

from app.models import database
from scripts import refresh


@pytest.fixture
def positions(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "refresh.db")
    database.init_db()
    with closing(database.get_db()) as conn, conn:
        conn.executemany("""
            INSERT INTO positions(code,name,latest_price,quote_time,quantity,cost_price)
            VALUES (?, '样本', 10, ?, 100, 9)
        """, [("600001", "20250103150000"), ("600002", "2025-01-03 15:00:00")])
    with closing(database.get_db()) as conn:
        yield conn


@pytest.mark.parametrize("quote", [None, {"latest_price": 0, "quote_time": "20250106150000"},
                                   {"latest_price": 12, "quote_time": "20250102150000"}])
def test_refresh_preserves_prices_when_quotes_missing_invalid_or_older(positions, monkeypatch, quote):
    async def market(codes):
        return {c: quote for c in codes} if quote else {}

    monkeypatch.setattr(refresh, "fetch_realtime_tencent", market)
    assert asyncio.run(refresh.refresh_all()) != 0
    assert [r[0] for r in positions.execute("SELECT latest_price FROM positions")] == [10, 10]


def test_refresh_respects_partial_quotes_and_formats_time_like_home(positions, monkeypatch):
    async def market(codes):
        return {"600001": {"latest_price": 12, "quote_time": "20250106150000"},
                "600002": {"latest_price": 0, "quote_time": "20250106150000"}}

    async def daily(items, quotes, now):
        assert list(quotes) == ["600001"]
        assert quotes["600001"]["quote_time"] == "20250106150000"

    monkeypatch.setattr(refresh, "fetch_realtime_tencent", market)
    monkeypatch.setattr(refresh, "refresh_positions", daily)
    assert asyncio.run(refresh.refresh_all()) == 0
    assert [tuple(r) for r in positions.execute(
        "SELECT latest_price,quote_time FROM positions ORDER BY code"
    )] == [(12, "2025-01-06 15:00:00"), (10, "2025-01-03 15:00:00")]
