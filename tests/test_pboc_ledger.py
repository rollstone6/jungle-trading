#!/usr/bin/env python3
"""P0 央行流动性对账：统一事件账离线 MockTransport 重放（无真实网络）。

实证锚点（2026，北京时间）：
- 12-02：投放 7,060；到期 = 隔夜 13,970（12-01 操作）+ 7天 5,000（11-25 操作，
  仅 5492845 招标公告可溯源，125475 交易公告只写隔夜 6,170）= 18,970；净 -11,910。
- 12-07：投放 3,045；到期 = 隔夜 2,230（12-04 操作）+ 买断式 5,000（09-07 操作，
  名义到期 12-05 周六 → 有效 12-07）= 7,230；净 -4,185。
- 11-25 投放重算为 11,170（隔夜 6,170 + 7天 5,000），不是只减 5,000 的两日特判。

覆盖：去重（同/不同金额、明确零）、名义日即交易日不重复顺延、节假日顺延、
未来预告不纳入推算、历史累计不含未来、recent5 单一口径（含 0 日）、
冷启动无可靠数据报错不报 0、缓存版本旧口径降级。

运行: .venv/Scripts/python -m pytest tests/test_pboc_ledger.py -q
"""
import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import research as rs  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
TODAY = datetime(2026, 12, 9, 10, 0, 0)

RR = {
    "2026112512000000000": "rr_20261125_overnight.html",   # 隔夜 6,170
    "2026120112000000000": "rr_20261201_overnight.html",   # 隔夜 13,970
    "2026120212000000000": "rr_20261202_overnight.html",   # 隔夜 7,060
    "2026120412000000000": "rr_20261204_overnight.html",   # 隔夜 2,230
    "2026120712000000000": "rr_20261207_overnight.html",   # 隔夜 3,045
}
BO = {
    "2026112412000000000": "bo_20261124_plain_rr_skip.html",  # 7天 5,000 招标（11-25 执行）
    "2026090412000000000": "bo_20260904_3m_dec05.html",       # 买断式 5,000，名义 12-05
}
RR_DIR = "/zhengcehuobisi/125207/125213/125431/125475"
BO_DIR = "/zhengcehuobisi/125207/125213/125431/5492845"


def _rr_html(date_cn: str, amount: int) -> str:
    return (f'<div id="zoom"><p>{date_cn}中国人民银行以固定利率、数量招标方式开展了'
            f'{amount}亿元隔夜逆回购操作。具体情况如下：期限操作利率投标量中标量'
            f'隔夜1.25%{amount}亿元{amount}亿元</p></div>')


# 合成公告直接通过 MockTransport 返回，测试不写仓库中的 fixtures。
GENERATED = {
    f"rr_202612{day:02d}_overnight.html": _rr_html(f"2026年12月{day}日", amount)
    for day, amount in [(1, 13970), (2, 7060), (4, 2230), (7, 3045)]
}


def _trade_days():
    """2026-09-01 ~ 2026-12-31 全部工作日（12-05 为周六自然排除）。"""
    days, d = [], datetime(2026, 9, 1).date()
    while d <= datetime(2026, 12, 31).date():
        if d.weekday() < 5:
            days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return days


def make_transport(rr_articles=None, bo_articles=None, fail_lists=False, trade_days=None):
    rr_articles = dict(RR if rr_articles is None else rr_articles)
    bo_articles = dict(BO if bo_articles is None else bo_articles)
    days = trade_days if trade_days is not None else _trade_days()

    rr_list = "".join(f'<a href="{RR_DIR}/{ts}/index.html">公告</a>' for ts in rr_articles)
    bo_list = "".join(f'<a href="{BO_DIR}/{ts}/index.html">公告</a>' for ts in bo_articles)
    kline = {"data": {"sh000001": {"day": [[d, "0", "3200.0"] for d in days]}}}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if fail_lists and ("125475/index.html" in url or "5492845/index.html" in url):
            return httpx.Response(404, text="not found")
        if "web.ifzq.gtimg.cn" in url:
            return httpx.Response(200, text=json.dumps(kline))
        if url.endswith("125475/index.html"):
            return httpx.Response(200, text=rr_list)
        if url.endswith("5492845/index.html"):
            return httpx.Response(200, text=bo_list)
        for ts, name in {**rr_articles, **bo_articles}.items():
            if ts in url:
                html = GENERATED.get(name, name)
                if not html.startswith("<"):
                    html = (FIX / name).read_text(encoding="utf-8")
                return httpx.Response(200, text=html)
        return httpx.Response(404, text="not found")

    return httpx.MockTransport(handler)


@pytest.fixture
def replay(monkeypatch):
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 9, 10, 0, 0)

    monkeypatch.setattr(rs, "datetime", _FixedDatetime)
    real_client = httpx.AsyncClient

    def install(**kwargs):
        transport = make_transport(**kwargs)
        monkeypatch.setattr(rs.httpx, "AsyncClient",
                            lambda *a, **kw: real_client(*a, transport=transport, **kw))
        return asyncio.run(rs.fetch_pboc_liquidity())

    return install


def _day(data, ds):
    return next(x for x in data["daily"] if x["date"] == ds)


# ---------- 验收 1：两日精准对账 + 来源明细 ----------

def test_dec02_reconciliation(replay):
    data = replay()
    row = _day(data, "2026-12-02")
    assert row["inflow"] == 7060.0
    assert row["maturity"] == 18970.0
    assert row["net"] == -11910.0
    srcs = {e["source"] for e in row["details"]["maturity"]}
    assert "招标公告" in srcs and "交易公告" in srcs
    d7 = next(e for e in row["details"]["maturity"] if e["term_days"] == 7)
    assert d7["op_date"] == "2026-11-25" and d7["amount"] == 5000.0
    assert "5492845" in d7["url"], "7 天到期必须可溯源到 5492845 招标公告"


def test_dec07_reconciliation(replay):
    data = replay()
    row = _day(data, "2026-12-07")
    assert row["inflow"] == 3045.0
    assert row["maturity"] == 7230.0
    assert row["net"] == -4185.0
    bo = next(e for e in row["details"]["maturity"] if e["type"] == "买断式逆回购")
    assert bo["op_date"] == "2026-09-07" and bo["amount"] == 5000.0
    assert bo["nominal_maturity"] == "2026-12-05", "名义到期日为公告值 12-05（周六）"
    assert bo["maturity"] == "2026-12-07", "有效到期日顺延到 12-07"
    assert "5492845" in bo["url"]


def test_nov25_inflow_recomputed(replay):
    """账重算同步修正 11-25 的 7 天投放历史，不是只在两日减 5,000。"""
    data = replay()
    row = _day(data, "2026-11-25")
    assert row["inflow"] == 11170.0
    assert row["rr"] == 11170.0


def test_details_sum_back_to_daily(replay):
    data = replay()
    for row in data["daily"]:
        if row["future"]:
            continue
        if row["confirmed"]:
            assert abs(sum(e["amount"] for e in row["details"]["inflow"]) - row["inflow"]) < 0.05
        else:
            assert row["inflow"] is None and row["net"] is None
        assert abs(sum(e["amount"] for e in row["details"]["maturity"]) - row["maturity"]) < 0.05


# ---------- 去重：主公告同日同期限优先（同/不同金额、明确零） ----------

def _rr_1125_with_7d(base: str, extra: str) -> str:
    return base.replace("全额满足了一级交易商需求。", f"全额满足了一级交易商需求。{extra}")


@pytest.mark.parametrize("extra,expect_inflow", [
    ("同时，开展了5000亿元7天期逆回购操作。", 11170.0),   # 同金额：不得双计
    ("同时，开展了4800亿元7天期逆回购操作。", 10970.0),   # 不同金额：以交易公告为准
    ("同时，7天期逆回购操作量为零。", 6170.0),            # 明确零：招标条丢弃
])
def test_dedup_authoritative_trade_announcement(monkeypatch, extra, expect_inflow):
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 9, 10, 0, 0)

    monkeypatch.setattr(rs, "datetime", _FixedDatetime)
    orig_read_text = Path.read_text
    base_html = orig_read_text(FIX / "rr_20261125_overnight.html", encoding="utf-8")
    modified_html = _rr_1125_with_7d(base_html, extra)

    def fake_read_text(self, **kwargs):
        if self.name == "rr_20261125_overnight.html":
            return modified_html
        return orig_read_text(self, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    transport = make_transport()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(rs.httpx, "AsyncClient",
                        lambda *a, **kw: real_client(*a, transport=transport, **kw))
    data = asyncio.run(rs.fetch_pboc_liquidity())
    row = _day(data, "2026-11-25")
    assert row["inflow"] == expect_inflow
    d7 = [e for e in row["details"]["inflow"] if e["term_days"] == 7]
    if expect_inflow == 6170.0:
        assert d7 and d7[0]["amount"] == 0.0 and d7[0]["source"] == "交易公告"
    else:
        assert len(d7) == 1 and d7[0]["source"] == "交易公告"


# ---------- 有效到期日：不重复顺延 / 节假日 / 无日历退化 ----------

def test_shift_no_double_when_nominal_is_trade_day():
    days = _trade_days()
    assert rs._shift_to_trade_day("2026-12-07", days) == "2026-12-07"
    assert rs._shift_to_trade_day("2026-12-05", days) == "2026-12-07"  # 周六→周一


def test_shift_holiday_and_empty_calendar():
    days = [d for d in _trade_days() if d not in ("2026-12-07", "2026-12-08")]
    assert rs._shift_to_trade_day("2026-12-05", days) == "2026-12-09"  # 节假日连续顺延
    assert rs._shift_to_trade_day("2026-12-05", []) == "2026-12-07"    # 无日历退化周末顺延


# ---------- 未来预告 / 未来序列不影响历史 ----------

def test_future_tender_not_executed(replay):
    future_tender = (
        '<div id="zoom"><p>为保持银行体系流动性充裕，2026年12月10日，中国人民银行将以'
        '固定数量、利率招标、多重价位中标方式开展3000亿元7天期逆回购操作。</p>'
        '<p>中国人民银行公开市场业务操作室</p><p>2026年12月9日</p></div>'
    )
    data = replay(bo_articles={**BO, "2026120912000000000": future_tender})
    assert any(a["date"] == "2026-12-10" and a["amount"] == 3000.0 for a in data["announced"])
    assert _day(data, "2026-12-10")["inflow"] is None
    assert not any(x["date"] == "2026-12-17" and x["maturity"] > 0 for x in data["daily"])
    # 未执行预告不进入余额
    assert data["balance"]["rr"] == sum(
        e["amount"] for row in data["daily"] for e in row["details"]["inflow"]
        if e["type"] == "逆回购" and e["maturity"] >= "2026-12-09" and e["op_date"] != "2026-12-10")


def test_future_days_not_in_cum(replay):
    data = replay()
    past = [x for x in data["daily"] if x["confirmed"]]
    future = [x for x in data["daily"] if x["future"]]
    assert future, "应存在未来推算序列"
    for row in future:
        assert row["net"] is None and row["cum"] is None
    assert past[-1]["cum"] == round(sum(x["net"] for x in past), 1)
    # 末个已确认日累计不被未来到期预扣
    assert past[-1]["cum"] == past[-1]["net"] + (past[-2]["cum"] if len(past) > 1 else 0)


# ---------- 验收 2：recent5 单一口径（含 0 日，两文案同值） ----------

def test_recent5_single_definition(replay):
    # 只有公告原文明确 0 操作才是已确认的零值。
    explicit_zeros = {f"202612{day:02d}12000000000": f"<p>2026年12月{day}日不开展逆回购操作。</p>"
                      for day in (3, 8, 9)}
    data = replay(rr_articles={**RR, **explicit_zeros})
    assert data["today"]["inflow"] == 0
    assert data["today"]["date"] == "2026-12-09"
    r5 = data["recent5"]
    assert r5["complete"] is True and r5["count"] == 5
    assert r5["dates"] == ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    # 12-08/12-09 为已确认 0 日，必须保留在窗口内
    window = [_day(data, ds) for ds in r5["dates"]]
    assert r5["net"] == round(sum(x["net"] for x in window), 1)
    status = next(p for p in data["points"]["status"] if p["title"] == "操作节奏")
    risk = next(p for p in data["points"]["risk"] if p["title"] == "近期资金面")
    for text in (status["text"], risk["text"]):
        assert f"{abs(r5['net']):,.0f}" in text and r5["start"] in text and r5["end"] in text
    assert "整段累计" not in status["text"]


def test_future_buyout_is_announced_not_booked(replay):
    future = ("<p>2026年12月10日，中国人民银行将开展3000亿元买断式逆回购操作，"
              "期限为3个月（90天），到期日为2027年3月10日。</p>")
    base = replay()
    data = replay(bo_articles={**BO, "2026120912000000000": future,
                               "2026120912000000001": future})
    assert len(data["announced"]) == 1
    announcement = data["announced"][0]
    assert announcement["date"] == "2026-12-10" and announcement["amount"] == 3000
    assert announcement["type"] == "买断式逆回购" and announcement["term_days"] == 90
    for name in ["daily", "balance", "upcoming_bo", "future_dist", "upcoming_days"]:
        assert data[name] == base[name]


def test_duplicate_links_do_not_duplicate_transactions(replay):
    data = replay(rr_articles={**RR, "2026120112000000001": RR["2026120112000000000"]},
                  bo_articles={**BO, "2026112412000000001": BO["2026112412000000000"],
                               "2026090412000000001": BO["2026090412000000000"]})
    assert _day(data, "2026-11-25")["inflow"] == 11170
    assert _day(data, "2026-12-02")["maturity"] == 18970
    assert _day(data, "2026-12-07")["maturity"] == 7230
    assert data["daily"] == replay()["daily"]


@pytest.mark.parametrize("articles,count", [
    (RR, 2),
    ({}, 0),
    ({**RR, "2026120712000000000": "missing.html"}, 1),
    ({**RR, "2026120712000000000": "<p>公告正文暂无</p>"}, 1),
])
def test_unconfirmed_days_do_not_fill_recent5_or_link_to_last_announcement(replay, articles, count):
    data = replay(rr_articles=articles)
    r5 = data["recent5"]
    assert r5["dates"] == ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    assert r5["complete"] is False and r5["count"] == count
    assert r5["net"] is None and r5["avg_inflow"] is None
    assert not any(p["title"] == "近期资金面" for p in data["points"]["risk"])
    assert data["today"]["date"] == "2026-12-09" and data["today"]["rate"] is None
    today = _day(data, data["today"]["date"])
    assert data["today"]["inflow"] is today["inflow"] is None
    assert data["today"]["maturity"] == today["maturity"]
    assert today["net"] is today["cum"] is None and not today["confirmed"]
    if count < 2:
        assert data["parse_errors"] > 0
    if not articles:
        assert _day(data, "2026-11-25")["inflow"] is None


def test_maturity_outside_calendar_does_not_jump_to_first_quote():
    dates = ["2026-10-01", "2026-10-02"]
    assert rs._shift_to_trade_day("2026-01-14", dates) == "2026-01-14"
    assert rs._make_mat_fn(dates)("2026-01-07", 7) == "2026-01-14"


# ---------- 验收 3：语义门禁（冷无数据不报 0；指数缺失独立） ----------

def test_cold_no_data_raises_not_zero(replay):
    with pytest.raises(RuntimeError, match="拒绝以 0 填充"):
        replay(fail_lists=True)


def test_index_missing_does_not_zero_pboc(replay):
    data = replay(trade_days=[])
    # 无交易日历：退化为工作日/周末口径，但资金读数照常
    assert _day(data, "2026-12-02")["net"] == -11910.0
    assert _day(data, "2026-12-07")["net"] == -4185.0
    assert all(x["index"] is None for x in data["daily"])


# ---------- 缓存版本：旧口径降级、保旧字节、刷新成功才发布新版 ----------

class TestCacheVersion:
    @pytest.fixture
    def main_module(self, monkeypatch, tmp_path):
        import os
        import types
        os.environ.setdefault("SITE_PASSWORD", "test-dummy-not-real")
        # 重量级可选依赖离线桩（不参与缓存逻辑）
        for name in ("duckdb", "vectorbt"):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        import app.main as m
        monkeypatch.setattr(m, "RESEARCH_CACHE_DIR", tmp_path)
        return m, tmp_path

    def _write_old_cache(self, tmp_path):
        payload = {"fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "today": {"inflow": 815}, "old": True}
        path = tmp_path / "research_pboc.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_legacy_cache_triggers_produce_and_marks_legacy_on_failure(self, main_module):
        m, tmp = main_module
        path = self._write_old_cache(tmp)
        old_bytes = path.read_bytes()

        async def failing():
            raise RuntimeError("network down")

        result = asyncio.run(m._research_produce("pboc", 360, 0, failing, cache_version=2))
        assert result["stale"] is True and result["legacy"] is True
        assert "旧口径" in result["error"]
        assert path.read_bytes() == old_bytes, "失败不得覆盖旧缓存字节"

    def test_legacy_cache_within_ttl_still_refreshes(self, main_module):
        m, tmp = main_module
        self._write_old_cache(tmp)
        calls = {"n": 0}

        async def produce():
            calls["n"] += 1
            return {"fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "cache_version": 2, "today": {"inflow": 3045}}

        result = asyncio.run(m._research_produce("pboc", 360, 0, produce, cache_version=2))
        assert calls["n"] == 1, "TTL 内旧口径缓存也必须重抓"
        assert result["cache_version"] == 2 and result["today"]["inflow"] == 3045
        on_disk = json.loads((tmp / "research_pboc.json").read_text(encoding="utf-8"))
        assert on_disk["cache_version"] == 2
        # 新版 TTL 内命中，不再重抓
        result2 = asyncio.run(m._research_produce("pboc", 360, 0, produce, cache_version=2))
        assert calls["n"] == 1 and result2["today"]["inflow"] == 3045

    def test_other_research_interfaces_unaffected(self, main_module):
        m, tmp = main_module
        self._write_old_cache(tmp)

        async def produce():
            raise AssertionError("无 cache_version 时 TTL 内不得重抓")

        result = asyncio.run(m._research_produce("pboc", 360, 0, produce))
        assert result["old"] is True and "stale" not in result


if __name__ == "__main__":
    import subprocess
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", __file__, "-q"]))
