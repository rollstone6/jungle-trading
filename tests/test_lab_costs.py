"""逐笔复算量化实验室的成本、选参和成交日期；只用离线合成序列。"""
import asyncio
import json
from datetime import date
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from app.services import quant_pipeline as qp
from app.services.lab_costs import CashMarket, LabCosts, execution_plan
from test_invitations import site  # noqa: F401


def bars(closes, open_price=10.0):
    return pd.DataFrame(
        {"open": open_price, "high": 12., "low": 8., "close": closes, "volume": 1000.},
        index=pd.bdate_range("2025-01-06", periods=len(closes)),
    )


def test_a_share_fees_and_same_day_fund_exemption():
    day = date(2025, 1, 7)
    costs = LabCosts(initial_cash=10_100, commission_bps=3, slippage_bps=0)
    market = CashMarket("600001", costs)
    buy = market.buy(day, Decimal(10), market.initial_cash)
    sell = market.fill(day, Decimal(11), buy.quantity, sell=True)
    assert (buy.quantity, buy.commission, buy.transfer_fee, buy.stamp_tax) == (1000, 5, Decimal(".10"), 0)
    assert (sell.commission, sell.transfer_fee, sell.stamp_tax) == (5, Decimal(".11"), Decimal("5.50"))
    assert sell.amount - sell.fees - buy.amount - buy.fees == Decimal("984.29")
    for code in ("513310", "159915"):
        fund = CashMarket(code, costs)
        assert fund.fill(day, Decimal(10), 1000, sell=False).fees == 5
        assert fund.fill(day, Decimal(11), 1000, sell=True).fees == 5
    # 超过最低佣金后直接按比例，不再加五元。
    assert market.fill(day, Decimal("20.05"), 1000, sell=False).commission == Decimal("6.02")


def test_historical_switches_apply_on_execution_date_and_avoid_double_charges():
    def sell(day, included="none", code="000001"):
        market = CashMarket(code, LabCosts(slippage_bps=0, transfer_included=included))
        return market.fill(date.fromisoformat(day), Decimal(10), 1000, sell=True)

    assert sell("2022-04-28").transfer_fee == Decimal(".20")
    assert sell("2022-04-29").transfer_fee == Decimal(".10")
    assert sell("2023-08-27").stamp_tax == 10
    assert sell("2023-08-28").stamp_tax == 5
    assert sell("2024-04-10", "sz").transfer_fee == 0
    assert sell("2024-04-10", "sz", "600001").transfer_fee == Decimal(".10")
    assert sell("2024-04-10", "sh", "600001").transfer_fee == 0
    assert sell("2024-04-10", "both").fees == 10


@pytest.mark.parametrize("code,ending,tax,transfer", [
    ("600001", 9967.32, 4.50, .18),
    ("513310", 9972., 0., 0.),
])
def test_same_reference_price_round_trip_only_counts_slippage_once(code, ending, tax, transfer):
    plan = execution_plan(code, bars([10.] * 3), [1, -1, 1], ["5/15"] * 3, LabCosts(initial_cash=10_000))
    buy, sell = plan["orders"]
    assert buy["quantity"] == sell["quantity"] == 900
    assert [buy["price"], sell["price"]] == [10.01, 9.99]
    assert [buy["side"], sell["side"]] == ["buy", "sell"]
    assert buy["cash_after"] > 0
    assert plan["costs"]["slippage"] == 18
    assert plan["costs"]["commission"] == 10
    assert plan["costs"]["transfer_fee"] == transfer and plan["costs"]["stamp_tax"] == tax
    assert plan["costs"]["total"] == pytest.approx(10000 - ending)
    assert plan["ending_value"] == sell["cash_after"] == ending


def test_cash_is_checked_after_minimum_fee_and_benchmark_uses_identical_buy_costs():
    df = bars([10.] * 3)
    for cash, shares in ((1005., 0), (1005.01, 100)):
        settings = LabCosts(initial_cash=cash, slippage_bps=0)
        plan = execution_plan("600001", df, [1, 1, 1], ["10/30"] * 3, settings)
        assert sum(o["quantity"] for o in plan["orders"]) == shares
        assert plan["skipped_buys"] == (0 if shares else 2)
        assert plan["buy_hold_return"] == pytest.approx(100 * (plan["ending_value"] / cash - 1))
        if shares:
            assert plan["orders"][0]["cash_after"] == 0
            assert plan["costs"]["stamp_tax"] == 0
        else:
            assert plan["costs"]["total"] == 0


def test_rolling_parameters_do_not_rewrite_early_signals():
    prefix = 10 + np.sin(np.arange(180) / 7) * .4
    tail = np.tile([8., 12.], 80)
    a = bars(prefix)
    b = bars(np.concatenate([prefix, tail]))
    first = qp._daily_targets(a.close, 10, 30, True)
    full = qp._daily_targets(b.close, 10, 30, True)
    assert first[0] == full[0][:len(a)] and first[1] == full[1][:len(a)]
    assert len(set(full[1])) > 1
    for i in (10, 118, 119, 140, 183, 210, 310):
        f, s, _ = qp.adaptive_params(*qp._vol_er(b.iloc[:i + 1]))
        assert full[1][i] == f"{f}/{s}"


def test_bad_costs_rejected_before_scheduling_and_valid_costs_forwarded(site, monkeypatch):
    calls = []

    async def run(fast, slow, *, trigger, adaptive, costs):
        calls.append((adaptive, costs))
        return {"run_id": 7, "stocks": [], "failed": []}

    monkeypatch.setattr(qp, "run_pipeline", run)
    for bad in (None, [], {"initial_cash": True}, {"initial_cash": 0}, {"min_commission": -.01},
                {"commission_bps": 31}, {"commission_bps": "0"}, {"slippage_bps": .00001},
                {"initial_cash": 7.001}, {"slippage_bps": 101}, {"transfer_included": "all"}, {"fee": 2}):
        assert site.admin.post("/api/lab/run", json={"costs": bad}).status_code == 400
    assert not calls
    option = {"initial_cash": 20000, "commission_bps": 2.5, "min_commission": 1, "transfer_included": "sz"}
    assert site.admin.post("/api/lab/run", json={"costs": option}).status_code == 200
    assert site.admin.post("/api/lab/run", json={"mode": "fixed"}).status_code == 200
    assert calls == [(True, LabCosts(**option)), (False, LabCosts())]


def test_vectorbt_cash_and_closed_trade_metrics_reconcile():
    pytest.importorskip("vectorbt")
    costs = LabCosts(initial_cash=10_000)
    # 倒数第四个收盘后满足持有条件。下一个日期停牌，不得在停牌日或信号当日成交。
    df = bars([10.] * 40 + [11., 10., 10., 10.])
    df.iloc[-3, df.columns.get_loc("volume")] = 0.
    r = qp.run_vectorbt_backtest("600001", "测试", df, adaptive=True, costs=costs)
    assert len(r["orders"]) == 1
    assert r["orders"][0]["signal_date"] == df.index[-4].date().isoformat()
    assert r["orders"][0]["date"] == df.index[-2].date().isoformat()
    assert r["trades"][0]["status"] == "Open" and r["trades"][0]["exit_date"] is None
    assert r["metrics"]["open_count"] == 1 and r["metrics"]["closed_count"] == 0
    assert r["metrics"]["win_rate"] is None and r["costs"]["stamp_tax"] == 0
    assert r["equity"][-1]["v"] == 9985.91 and r["metrics"]["gross_return"] == 0
    assert r["metrics"]["buy_hold_return"] == r["metrics"]["total_return"]
    # 收盘跌破慢线，下一开盘卖出。
    df = bars([10.] * 40 + [11., 8., 10.])
    r = qp.run_vectorbt_backtest("600001", "测试", df, costs=costs)
    assert r["metrics"]["ending_value"] == r["equity"][-1]["v"] == 9967.32
    assert r["metrics"]["total_return"] == -.33 and r["metrics"]["gross_return"] == 0
    assert r["metrics"]["win_rate"] == 0 and r["metrics"]["closed_count"] == 1
    assert r["trades"][0]["pnl"] == -32.68
    json.dumps(r, allow_nan=False)


def test_pipeline_records_identical_settings_in_duckdb_and_json(tmp_path, monkeypatch):
    pytest.importorskip("duckdb")
    pytest.importorskip("vectorbt")
    monkeypatch.setattr(qp, "DB_PATH", tmp_path / "test.duckdb")
    monkeypatch.setattr(qp, "RESULT_PATH", tmp_path / "test.json")
    monkeypatch.setattr(qp, "STOCK_LIST", [{"symbol": "513310", "name": "样本"}])
    df = bars([10.] * 40 + [11., 8., 10.])

    async def sample(code):
        return df.rename_axis("date").reset_index().to_dict("records"), "sample"

    monkeypatch.setattr(qp, "fetch_kline_cascade", sample)
    opts = LabCosts(initial_cash=10000, commission_bps=2.5, min_commission=0)
    payload = asyncio.run(qp.run_pipeline(costs=opts))
    assert qp.load_result() == payload
    assert json.loads(qp.db_overview()["runs"][0]["params"]) == payload["params"]
    assert payload["params"]["costs"]["commission_bps"] == 2.5
    assert payload["params"]["cost_model"] == "cn_cash_v1"
    assert payload["stocks"][0]["costs"]["stamp_tax"] == 0


@pytest.mark.parametrize("price,cash,ending,fees", [
    (4., 1005, 205., 600.),        # 400 元的过户费为 0.004 元，按分舍去。
    (5., 1105, 204.99, 600.01),  # 500 元的过户费为 0.005 元，进位至 1 分。
])
def test_excessive_minimum_fee_cannot_overdraw_an_open_position(price, cash, ending, fees):
    df = bars([price, price, 2.], [price, price, 2.])
    settings = LabCosts(initial_cash=cash, min_commission=600, slippage_bps=0)
    plan = execution_plan("000001", df, [1, -1, 0], ["5/15"] * 3, settings)
    assert plan["skipped_sells"] == 1 and len(plan["orders"]) == 1
    assert plan["ending_value"] == ending
    assert plan["costs"]["stamp_tax"] == 0 and plan["costs"]["fees"] == fees


def test_cli_overrides_apply_to_one_run_only(monkeypatch):
    from scripts import quant_pipeline as cli
    seen = []

    async def run(fast, slow, *, trigger, adaptive, costs):
        seen.append(costs)
        return {"run_id": 1, "stocks": [], "failed": []}

    monkeypatch.setattr(qp, "run_pipeline", run)
    with pytest.raises(SystemExit):
        cli.main(["run", "--cash", "nan"])
    assert cli.main(["run", "--cash", "10000", "--commission-bps", "2.5", "--min-commission", "1",
                     "--slippage-bps", "0", "--transfer-included", "sz"]) == 0
    assert cli.main(["run"]) == 0
    assert seen == [LabCosts(10_000, 2.5, 1, 0, "sz"), LabCosts()]
