"""研究中心数据服务 - 整合 hermes-skills 的四个研究技能

1. 基金经理跟踪（fund-managers-tracker）：天天基金历史净值与季度持仓
2. 东方财富模拟组合排行榜（eastmoney-rankings）：simqry2 JSON API
3. 资金流向背离监测（cn-finance-data Part E）：东财 push2 主力净流入，备用新浪净流入
4. 央行流动性仪表板（pboc-liquidity-dashboard）：pbc.gov.cn 公开市场操作公告
"""
import asyncio
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta

import httpx

logger = logging.getLogger(__name__)


def _finite_number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _safe_f(v, default: float = 0.0) -> float:
    """安全转 float：None/''/'-'/非法字符串返回 default。

    东财 push2 对停牌/无数据个股返回 '-' 字符串，`float(x or 0)` 里
    '-' 为真值不兜底，直接抛 ValueError（moneyflow API 502 根因）。
    正常数字（数值类型或合法数字串）解析结果与 float() 逐值一致。
    """
    number = _finite_number(v)
    return default if number is None else number


UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}

# === 1. 核心基金跟踪。经理姓名是历史跟踪对象，净值接口不提供现任经理。 ===
TRACK_FUNDS = [
    {"code": "161005", "name": "富国天惠成长混合A", "manager": "朱少醒", "company": "富国基金"},
    {"code": "001513", "name": "易方达信息产业混合A", "manager": "郑希", "company": "易方达"},
    {"code": "010013", "name": "易方达信息行业精选股票A", "manager": "郑希", "company": "易方达"},
    {"code": "519702", "name": "交银趋势混合A", "manager": "杨金金", "company": "交银施罗德"},
    {"code": "014038", "name": "交银启诚混合A", "manager": "杨金金", "company": "交银施罗德"},
    {"code": "310328", "name": "申万菱信新动力混合A", "manager": "贾成东", "company": "申万菱信"},
]


async def fetch_fund_nav() -> dict:
    """仅在最新披露日的有效日增长率之间比较，缺失保留为空。"""
    async def one(client: httpx.AsyncClient, fund: dict) -> dict:
        url = (
            "https://api.fund.eastmoney.com/f10/lsjz"
            f"?fundCode={fund['code']}&pageIndex=1&pageSize=1"
        )
        headers = {**UA, "Referer": "https://fundf10.eastmoney.com/"}
        try:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            d = resp.json()["Data"]["LSJZList"][0]
            nav = _finite_number(d.get("DWJZ"))
            if nav is None or nav <= 0:
                raise ValueError("缺有效净值")
            return {
                **fund,
                "nav": nav,
                "acc_nav": _finite_number(d.get("LJJZ")),
                "nav_date": datetime.strptime(d["FSRQ"], "%Y-%m-%d").date().isoformat(),
                "chg": _finite_number(d.get("JZZZL")),
                "ok": True,
            }
        except (httpx.HTTPError, KeyError, IndexError, TypeError, AttributeError, ValueError):
            return {**fund, "ok": False, "error": "未取得有效净值"}

    async with httpx.AsyncClient(timeout=12) as client:
        rows = await asyncio.gather(*[one(client, f) for f in TRACK_FUNDS])

    valid = [r for r in rows if r["ok"]]
    if not valid:
        raise ValueError("未取得任何有效基金净值")
    rank_date = max(r["nav_date"] for r in valid)
    ranked = [r for r in valid if r["nav_date"] == rank_date and r["chg"] is not None]

    def extreme(select):
        value = select(r["chg"] for r in ranked)
        tied = [r for r in ranked if r["chg"] == value]
        return {"name": "、".join(r["name"] for r in tied), "chg": value,
                "manager": "、".join(dict.fromkeys(r["manager"] for r in tied))}

    distinct = len({r["chg"] for r in ranked}) >= 2
    return {
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "funds": rows, "rank_date": rank_date, "rank_count": len(ranked),
        "best": extreme(max) if distinct else None,
        "worst": extreme(min) if distinct else None,
    }


def parse_fund_holdings_html(html: str) -> list[dict]:
    """提取最近两个季度的前十披露。单行解析失败时不据此推断进出名单。"""
    sections = re.split(r'<h4[^>]*class=[\'"]t[\'"]', html)
    quarters = []
    for section in sections[1:]:
        q_match = re.search(r'(\d{4})年([1-4])季度', section)
        if not q_match:
            continue
        date_match = re.search(r'截止至：.*?<font[^>]*>(\d{4}-\d{2}-\d{2})</font>', section)
        stocks = []
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', section, re.DOTALL):
            tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.DOTALL)
            if not tds:
                continue
            if len(tds) < 7:
                raise ValueError("基金持仓列不完整")
            # 当季和历史表的行情列数不同，末三列均为权重、万股、万元。
            cells = [re.sub(r'<[^>]+>', '', cell).strip() for cell in tds]
            rank, code, name = int(cells[0]), cells[1], cells[2]
            if rank > 10:
                continue
            ratio = _finite_number(cells[-3].rstrip('%'))
            shares = _finite_number(cells[-2].replace(',', ''))
            mv = _finite_number(cells[-1].replace(',', ''))
            if (rank < 1 or not code or not name or ratio is None or not 0 <= ratio <= 100
                    or shares is None or shares < 0 or mv is None or mv < 0):
                raise ValueError("基金持仓数据无效")
            stocks.append({"rank": rank, "code": code, "name": name,
                           "ratio": ratio, "shares": shares, "market_value": mv})
        if not stocks or len({s["code"] for s in stocks}) != len(stocks):
            raise ValueError("未取得有效基金持仓")
        quarters.append({
            "quarter": q_match.group(0),
            "date": date_match.group(1) if date_match else "",
            "stocks": stocks,
        })
        if len(quarters) == 2:
            break
    return quarters


def compare_quarters(prev_stocks: list[dict], curr_stocks: list[dict]) -> dict:
    """披露权重与股数独立比较，进出前十无法证明新买入或清仓。"""
    prev_map = {s["code"]: s for s in prev_stocks}
    curr_map = {s["code"]: s for s in curr_stocks}
    changes = []
    for curr in curr_stocks:
        prev = prev_map.get(curr["code"])
        if not prev:
            continue
        ratio_diff = round(curr["ratio"] - prev["ratio"], 2)
        shares_diff = round(curr["shares"] - prev["shares"], 2)
        if ratio_diff or shares_diff:
            changes.append({
                "code": curr["code"], "name": curr["name"],
                "prev_ratio": prev["ratio"], "curr_ratio": curr["ratio"], "diff": ratio_diff,
                "prev_shares": prev["shares"], "curr_shares": curr["shares"],
                "shares_diff": shares_diff,
            })
    return {
        "added": [s for s in curr_stocks if s["code"] not in prev_map],
        "removed": [s for s in prev_stocks if s["code"] not in curr_map],
        "changed": sorted(changes, key=lambda x: abs(x["diff"]), reverse=True),
    }


async def fetch_fund_holdings(fund_code: str) -> dict:
    """无有效结果时交由通用缓存回退，避免空数据覆盖上次披露。"""
    url = f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code={fund_code}&topline=10"
    headers = {**UA, "Referer": "https://fundf10.eastmoney.com/"}
    async with httpx.AsyncClient(timeout=12) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
    content = re.search(r'content\s*:\s*"(.*?)"', resp.text, re.DOTALL)
    quarters = parse_fund_holdings_html(content.group(1)) if content else []
    if not quarters:
        raise ValueError("未取得有效基金持仓")
    curr = quarters[0]
    prev = quarters[1] if len(quarters) > 1 else None
    return {
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "holdings": curr["stocks"], "quarter": curr["quarter"], "date": curr["date"],
        "comparison": compare_quarters(prev["stocks"], curr["stocks"]) if prev else None,
        "prev_quarter": prev["quarter"] if prev else None,
    }


# === 2. 东方财富模拟组合排行榜 ===
RANK_DIMS = [
    ("10001", "日排行"), ("10005", "5日排行"), ("10020", "20日排行"),
    ("10250", "250日排行"), ("10000", "总收益排行"),
]


def _is_bj(code: str) -> bool:
    """北交所标的：代码以 4/8/9 开头"""
    return bool(code) and code[0] in "489"


async def fetch_em_rankings(top: int = 30) -> dict:
    """五个维度各取 TOP N，并统计热门股票出现频率"""
    headers = {**UA, "Referer": "https://group.eastmoney.com/"}

    async def one_dim(client: httpx.AsyncClient, syl_type: str, label: str) -> dict:
        url = (
            "https://simqry2.eastmoney.com/qry_tzzh_v2?type=spo_rank_syl&plat=2&ver=web20"
            f"&sylType={syl_type}&recIdx=1&recCnt={top}"
        )
        try:
            data = (await client.get(url, headers=headers)).json()
            rows = (data.get("data") or [])[:top]
            items = [{
                "_portfolio": r.get("zjzh"),
                "rank": r.get("rank"), "name": r.get("zuheName"),
                "ret_day": r.get("syl_dr"), "ret_5d": r.get("syl_5r"),
                "ret_20d": r.get("syl_20r"), "ret_250d": r.get("syl_250r"),
                "ret_total": r.get("zsyl"), "stock": r.get("stkName"),
                "stock_code": r.get("stkCode"), "op": r.get("mmbz"),
                "win": r.get("dealWinCnt"), "lose": r.get("dealfailCnt"),
                "win_rate": r.get("dealRate"), "op_time": r.get("cjsj"),
                "followers": r.get("concerned"),
            } for r in rows]
            return {"dim": syl_type, "label": label, "items": items}
        except Exception as e:
            return {"dim": syl_type, "label": label, "items": [], "error": str(e)[:80]}

    async with httpx.AsyncClient(timeout=15) as client:
        dims = await asyncio.gather(*[one_dim(client, t, l) for t, l in RANK_DIMS])

    available = sum(bool(d["items"]) for d in dims)
    if not available:
        raise RuntimeError("五个榜单均未返回有效记录")
    # 同一个组合可能在多个榜单上出现。分开统计榜位数与去重后的买卖组合数。
    freq, seen = {}, set()
    for d in dims:
        for it in d["items"]:
            portfolio = it.pop("_portfolio")
            code, name = str(it.get("stock_code") or ""), it.get("stock")
            if not code or not name:
                continue
            item = freq.setdefault(code, {"code": code, "name": name, "count": 0,
                                           "buy": 0, "sell": 0, "bj": _is_bj(code)})
            item["count"] += 1
            side = {"买入": "buy", "卖出": "sell"}.get(it["op"])
            key = (str(portfolio), code, side)
            if portfolio and side and key not in seen:
                item[side] += 1
                seen.add(key)
    hot = sorted(freq.values(), key=lambda x: (-x["count"], x["code"]))[:20]

    return {
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "top": top,
        "dims": dims,
        "hot_stocks": hot,
        "available": available,
    }


# === 3. 资金流向背离监测（东财 push2 实时接口，镜像轮询） ===
PUSH2_HOSTS = [
    "push2.eastmoney.com", "1.push2.eastmoney.com", "17.push2.eastmoney.com",
    "33.push2.eastmoney.com", "92.push2.eastmoney.com",
]
MONEY_FLOW_PATH = (
    "/api/qt/clist/get?pn=1&pz=100&po=1&np=1&ut=b2884a393a59ad64002292a3e90d46f5"
    "&fltt=2&invt=2&fid=f62&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    "&fields=f12,f14,f2,f3,f62,f6,f66,f72"
)


SINA_FLOW_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "MoneyFlow.ssl_bkzj_ssggzj?page={page}&num=100&sort={sort}&asc={asc}&bankuai=&shichang="
)


async def _sina_flow_fetch(client: httpx.AsyncClient) -> list[dict]:
    """新浪个股资金流排行（push2 被封锁时的替代源）。
    抓两个切片：净流入 TOP（netamount 降序 2 页）+ 跌幅榜（changeratio 升序 1 页，
    背离信号=跌但净流入为正的票多在这两头），合并去重成统一行结构。"""
    rows, seen = [], set()
    for sort in ("netamount", "changeratio"):
        pages = (1, 2) if sort == "netamount" else (1,)
        for page in pages:
            try:
                resp = await client.get(
                    SINA_FLOW_URL.format(page=page, sort=sort, asc=int(sort == "changeratio")),
                    headers={**UA, "Referer": "https://vip.stock.finance.sina.com.cn/"},
                )
                data = json.loads(resp.text)
            except Exception:
                data = None
            if not isinstance(data, list):
                continue
            for r in data:
                if not isinstance(r, dict):
                    continue
                sym = str(r.get("symbol") or "")
                if not sym or sym in seen:
                    continue
                # 只保留 A 股股票（东财原口径无 ETF/基金）：60/00/30/68 开头
                if not sym[2:4] in ("60", "00", "30", "68"):
                    continue
                amount = _finite_number(r.get("amount"))
                net = _finite_number(r.get("netamount"))
                change = _finite_number(r.get("changeratio"))
                if amount is None or amount <= 0 or net is None or change is None:
                    continue
                # 仅在取得可用记录后去重，前一切片缺字段时仍可用下一切片补齐。
                seen.add(sym)
                rows.append({
                    "f12": sym[2:], "f14": r.get("name", ""), "f2": r.get("trade"),
                    "f3": round(change * 100, 2),
                    "f62": net, "f6": amount, "f66": r.get("r0_net"),
                    "f72": None,  # 新浪未单列大单，不能把大单和中单合计当大单。
                    "_sina": True,
                })
    return rows


# 东财 push2 熔断器：连续全主机失败后冷却期内直接走新浪，避免每请求空等 5 次超时
_PUSH2_COOLDOWN = 15 * 60
_push2_breaker_until = 0.0


async def fetch_money_flow() -> dict:
    """按实际取回的标的筛选价资背离（跌>1% 且净流入额占该股当日成交额>1.5% 且成交额>5000万）。"""
    global _push2_breaker_until
    headers = {**UA, "Referer": "https://data.eastmoney.com/"}
    rows = []
    last_err = ""
    total = None
    async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
        if time.time() >= _push2_breaker_until:
            host_ok = False
            for host in PUSH2_HOSTS:
                try:
                    data = (await client.get(f"https://{host}{MONEY_FLOW_PATH}", headers=headers)).json()
                    raw = (data.get("data") or {}).get("diff") or []
                    rows = [r for r in raw if isinstance(r, dict) and r.get("f12")]
                    if rows:
                        host_ok = True
                        total = (data["data"].get("total") or 0)
                        total = int(total) if str(total).isdigit() and int(total) > 0 else None
                        break
                    last_err = f"{host} 返回空"
                except Exception as e:
                    last_err = f"{host}: {str(e)[:60]}"
            if not host_ok:
                _push2_breaker_until = time.time() + _PUSH2_COOLDOWN
            elif total and len(rows) < total:
                # 按净流入降序，只需取到非正值。受限或超时都保留实际覆盖范围。
                deadline = time.monotonic() + 6
                seen = {str(r["f12"]) for r in rows}
                for page in range(2, 61):
                    if len(rows) >= total or _safe_f(rows[-1].get("f62"), 1) <= 0:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    path = MONEY_FLOW_PATH.replace("?pn=1&", f"?pn={page}&")
                    try:
                        response = await asyncio.wait_for(
                            client.get(f"https://{host}{path}", headers=headers), remaining)
                        batch = (response.json().get("data") or {}).get("diff") or []
                        before = len(rows)
                        for row in batch:
                            if not isinstance(row, dict) or not row.get("f12"):
                                continue
                            code = str(row["f12"])
                            if code not in seen:
                                rows.append(row)
                                seen.add(code)
                        if before == len(rows):
                            break
                    except (httpx.HTTPError, asyncio.TimeoutError, ValueError, AttributeError, TypeError):
                        break
        if not rows:
            rows = await _sina_flow_fetch(client)
    if not rows:
        raise RuntimeError(f"资金流接口不可用（东财: {last_err}；新浪备选也失败），请稍后重试")
    signals, inflow_top = [], []
    valid_count = 0
    src = "新浪财经" if rows and rows[0].get("_sina") else "东方财富"
    for r in rows:
        code, name = str(r.get("f12") or ""), str(r.get("f14") or "")
        chg = _finite_number(r.get("f3"))
        inflow = _finite_number(r.get("f62"))    # 东财主力净流入或新浪 netamount（元）
        turnover = _finite_number(r.get("f6"))   # 该股当日累计成交额（元）
        if not code or chg is None or inflow is None or turnover is None or turnover <= 0:
            continue
        rate = inflow / turnover * 100
        if not math.isfinite(rate):
            continue
        valid_count += 1
        super_net = _finite_number(r.get("f66"))
        large_net = _finite_number(r.get("f72"))
        rec = {
            "code": code, "name": name, "price": _finite_number(r.get("f2")),
            "chg": chg, "main_inflow_wan": round(inflow / 10000, 1),
            "inflow_rate": round(rate, 2),
            "turnover_yi": round(turnover / 1e8, 2),
            # 保留旧版数值字段的零值兜底，页面依据有效标记区分未披露与真实零值。
            "super_inflow_known": super_net is not None,
            "large_inflow_known": large_net is not None,
            "super_inflow_wan": round((super_net or 0) / 10000, 1),
            "large_inflow_wan": None if r.get("_sina") else round((large_net or 0) / 10000, 1),
        }
        if inflow > 0:
            inflow_top.append(rec)
        # 背离信号：跌幅、净流入、占比、成交额过滤；剔除 ST / 北交所 / 新股
        if (chg < -1.0 and inflow > 0 and rate > 1.5 and turnover > 5e7
                and "ST" not in name and not _is_bj(code) and not name.startswith(("N", "C"))):
            signals.append(rec)

    signals.sort(key=lambda x: x["main_inflow_wan"], reverse=True)
    inflow_top.sort(key=lambda x: x["main_inflow_wan"], reverse=True)
    return {
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": src,
        "universe": len(rows),
        "valid_count": valid_count, "source_total": total,
        "signal_count": len(signals),
        "signals": signals[:50],
        "inflow_top": inflow_top[:20],
    }


# === 4. 央行公开市场操作流动性 ===
PBC_BASE = "http://www.pbc.gov.cn"
RR_LIST = f"{PBC_BASE}/zhengcehuobisi/125207/125213/125431/125475/index.html"   # 逆回购（每日）
# 买断式招标公告 2026 起已从 125469（只剩制度性公告）迁至 5492845 栏目
BO_LIST = f"{PBC_BASE}/zhengcehuobisi/125207/125213/125431/5492845/index.html"


def _decode(resp: httpx.Response) -> str:
    """pbc.gov.cn 新老页面编码混杂：utf-8 优先，失败回退 gbk"""
    enc = resp.encoding or ""
    if enc.lower() in ("utf-8", "utf8"):
        return resp.text
    try:
        return resp.content.decode("utf-8")
    except UnicodeDecodeError:
        return resp.content.decode("gbk", errors="replace")


def _maturity(date_str: str, days: int = 7) -> str:
    """N 个自然日后到期，遇周末顺延（简化版，节假日未剔除）"""
    d = datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=days)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _make_mat_fn(trade_days: list[str]):
    """返回到期推算函数：顺延到 >= op+Nd 的首个交易日；无日历数据时退化为周末顺延"""
    from bisect import bisect_left

    def mat(date_str: str, days: int = 7) -> str:
        target = (datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
        if not trade_days or target < trade_days[0]:
            return _maturity(date_str, days)
        i = bisect_left(trade_days, target)
        return trade_days[i] if i < len(trade_days) else _maturity(date_str, days)
    return mat


def _shift_to_trade_day(date_str: str, trade_days: list[str]) -> str:
    """名义日期顺延到 >= 自身的首个交易日；本身即交易日则原样返回（不重复顺延）。

    无交易日历时退化为周末顺延（与 _maturity 一致）。历史以可证实的交易/结算
    日历为准；未来日历缺失时只能算估算，调用方不得伪装成已核实值。
    """
    from bisect import bisect_left
    if trade_days and date_str >= trade_days[0]:
        i = bisect_left(trade_days, date_str)
        if i < len(trade_days):
            return trade_days[i]
    d = datetime.strptime(date_str, "%Y-%m-%d")
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _parse_rr_article(html: str) -> list[dict]:
    """解析逆回购公告：支持多期限（隔夜/7天/14天/28天），零操作与"同时开展隔夜"并存"""
    text = re.sub(r"<[^>]+>", "", html)
    text = re.sub(r"\s+", "", text)
    m = re.search(r"(20\d\d)年(\d{1,2})月(\d{1,2})日", text)
    if not m:
        return []
    date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    # 从公告表格按期限提取操作利率：如 "7天1.40%"、"隔夜1.25%"（隔夜键=1）
    # 2026-11-02 新规：隔夜为固定利率数量招标（1.25% 主要政策利率）；
    # 7天期改固定数量利率招标+多重价位中标 → 公告中无 7 天利率数字，属正常态。
    rates: dict[int, float] = {}
    for rm in re.finditer(r"(\d+)天(\d\.\d{2})%", text):
        rates.setdefault(int(rm.group(1)), float(rm.group(2)))
    for rm in re.finditer(r"隔夜(\d\.\d{2})%", text):
        rates.setdefault(1, float(rm.group(1)))
    ops = []
    if re.search(r"(?:7天期|七天期)逆回购操作量为零|不开展逆回购操作", text):
        ops.append({"date": date, "amount": 0.0, "rate": None, "term_days": 7, "term": "7天", "type": "逆回购"})
    for m2 in re.finditer(r"(\d+(?:\.\d+)?)亿元(?:(\d+)天期|隔夜期?)逆回购操作", text):
        td = int(m2.group(2)) if m2.group(2) else 1
        if td == 7 and any(o["term_days"] == 7 and o["amount"] == 0.0 for o in ops):
            continue
        ops.append({
            "date": date, "amount": float(m2.group(1)),
            "rate": rates.get(td),
            "term_days": td, "term": "隔夜" if td == 1 else f"{td}天", "type": "逆回购",
        })
    return ops


def _policy_rate_point(rr_ops: list[dict]):
    """政策利率要点：2026-11-02 起隔夜(1天)为锚、前值仅同期限比较；无隔夜回退 7 天。rr_ops 须按日期倒序。"""
    on_op = next((o for o in rr_ops if o.get("term_days") == 1 and o.get("rate")), None)
    rate_op = on_op or next((o for o in rr_ops if o.get("term_days") == 7 and o.get("rate")), None)
    if not rate_op:
        return None
    same_term = rate_op.get("term_days", 7)
    # 前值只与同期限序列比（隔夜1.25 vs 7天1.40 不是换锚，禁止跨期限比较）
    prev_rate = next((o["rate"] for o in rr_ops[rr_ops.index(rate_op) + 1:]
                      if o.get("rate") and o.get("term_days") == same_term), None)
    chg = "" if prev_rate in (None, rate_op["rate"]) else f"（前值 {prev_rate}%）"
    anchor = ("隔夜逆回购操作利率（主要政策利率，2026-11-02 起）" if same_term == 1
              else "7天期逆回购操作利率")
    return {"tone": "g", "title": "政策利率", "text":
            f"{anchor} {rate_op['rate']}%{chg}，"
            + ("维持不变，短期货币政策取向保持稳定。" if not chg else "出现调整，关注信号意义。")}


def _parse_bo_article(html: str) -> list[dict]:
    """解析买断式逆回购招标公告（期限/到期日在公告中明确；格式有变体，宽松匹配）。

    2026 起 5492845 栏目新格式（到期日/操作日均为**中文日期**）：
    「为保持银行体系流动性充裕，2026年11月16日，中国人民银行将以…开展2000亿元
    买断式逆回购操作，期限为6个月（180天），到期日为2027年5月15日（遇节假日顺延）」
    - 「（遇节假日顺延）」= 公告到期日已含顺延约定，直接使用，不再套 mat_fn 顺延；
    - 操作日取正文「开展」前最近的中文日期（执行日），不是「操作室」后的落款发布日；
    - 兼容旧 ISO「到期日为YYYY-MM-DD」写法（旧 fixture 护栏）；
    - 栏目混有普通逆回购招标公告（如 [2026]第23号，无到期日）→ 不含「买断式」直接
      跳过：每日实际量已由 125475 交易公告覆盖，禁止重复计入。
    """
    text = re.sub(r"<[^>]+>", "", html)
    text = re.sub(r"\s+", "", text)
    if "买断式" not in text:
        return []
    _ISO = r"(20\d\d)-(\d\d)-(\d\d)"
    _CN = r"(20\d\d)年(\d{1,2})月(\d{1,2})日"

    def _iso_from(m: re.Match, base: int) -> str:
        return f"{m.group(base)}-{int(m.group(base + 1)):02d}-{int(m.group(base + 2)):02d}"

    out = []
    # 完整格式：期限为N个月（M天）+ 到期日（中文或旧 ISO）
    pat_full = re.compile(
        r"开展(\d+(?:\.\d+)?)亿元买断式逆回购操作，期限为(\d+)个月（(\d+)天），到期日为(?:" + _ISO + "|" + _CN + ")")
    # lite 格式：明示到期日但无期限说明
    pat_lite = re.compile(
        r"开展(\d+(?:\.\d+)?)亿元买断式逆回购操作[^。；]{0,100}?到期日为(?:" + _ISO + "|" + _CN + ")")
    for m in pat_full.finditer(text):
        mat = _iso_from(m, 4) if m.group(4) else _iso_from(m, 7)
        out.append({
            "type": "买断式逆回购", "amount": float(m.group(1)),
            "term": f"{m.group(2)}个月", "days": int(m.group(3)),
            "date_maturity": mat,
        })
    for m in pat_lite.finditer(text):
        mat = _iso_from(m, 2) if m.group(2) else _iso_from(m, 5)
        if any(abs(o["amount"] - float(m.group(1))) < 1e-6 and o["date_maturity"] == mat for o in out):
            continue  # 已被完整模式捕获
        out.append({
            "type": "买断式逆回购", "amount": float(m.group(1)),
            "term": None, "days": None, "date_maturity": mat,
        })
    # 操作日 = 「开展」前最近的中文日期（执行日）；找不到则退化为首个中文日期
    idx = text.find("开展")
    cands = [m for m in re.finditer(_CN, text) if idx > 0 and m.start() < idx]
    m = cands[-1] if cands else re.search(_CN, text)
    op_date = _iso_from(m, 1) if m else None
    for o in out:
        o["date"] = op_date
    return out


def _parse_rr_tender_article(html: str) -> list[dict]:
    """解析 5492845 栏目的普通逆回购**招标公告**（预告，非 125475 交易公告）。

    格式同买断式招标：「2026年11月25日，中国人民银行将以…开展5000亿元7天期
    逆回购操作。」（〔2026〕第23号实证）。与交易公告的关系：
    - 招标公告只是预告，执行日 <= 今日才可纳入推算；未执行的一律不计；
    - 主交易公告同日同期限已有条目（含明确零、不同金额）时以交易公告为准，
      本条由调用方丢弃，绝不双计。
    操作日取「开展」前最近的中文日期（执行日），不是落款发布日。
    """
    text = re.sub(r"<[^>]+>", "", html)
    text = re.sub(r"\s+", "", text)
    if "买断式" in text:
        return []
    ops = []
    for m in re.finditer(r"开展(\d+(?:\.\d+)?)亿元(?:(\d+)天期|隔夜期?)逆回购操作", text):
        td = int(m.group(2)) if m.group(2) else 1
        ops.append({"amount": float(m.group(1)), "term_days": td,
                    "term": "隔夜" if td == 1 else f"{td}天", "rate": None})
    if not ops:
        return []
    _CN = r"(20\d\d)年(\d{1,2})月(\d{1,2})日"
    idx = text.find("开展")
    cands = [m for m in re.finditer(_CN, text) if idx > 0 and m.start() < idx]
    m = cands[-1] if cands else re.search(_CN, text)
    if not m:
        return []
    date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    for o in ops:
        o["date"] = date
    return ops


async def _article_links(client: httpx.AsyncClient, list_url: str, marker: str, limit: int) -> list[str]:
    html = _decode(await client.get(list_url, headers=UA))
    # pbc.gov.cn 页面混用单双引号
    links = re.findall(r'href=["\']([^"\']*' + re.escape(marker) + r'/[^"\']*?\.html)["\']', html)
    seen, out = set(), []
    for href in links:
        url = href if href.startswith("http") else PBC_BASE + href
        if url.rstrip("/").endswith(f"{marker}/index.html"):
            continue  # 列表页自身
        if url not in seen:
            seen.add(url)
            out.append(url)
        if len(out) >= limit:
            break
    return out


async def _fetch_bo_list(client: httpx.AsyncClient) -> list[tuple[str, str]]:
    """买断式招标公告列表（栏目 5492845）：标题无日期，从 URL 时间戳提取发布日期。

    官网时间戳从 20 位(8+12) 变为 19 位(8+11)，用宽松正则 \\d{8}\\d{9,12}。
    栏目混有普通逆回购招标公告（无到期日），解析层按「买断式」关键字过滤；
    这里保留整页（≤20 条）不做二次过滤，避免解析口径变化时静默丢数据。
    """
    html = _decode(await client.get(BO_LIST, headers=UA))
    seen, out = set(), []
    for m in re.finditer(r'href=["\']([^"\']*5492845/(\d{8})\d{9,12}/index\.html)["\']', html):
        href, ds = m.group(1), m.group(2)
        url = href if href.startswith("http") else PBC_BASE + (href if href.startswith("/") else "/" + href)
        date = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
        if url not in seen:
            seen.add(url)
            out.append((url, date))
    return out[:20]


async def _sse_index_kline(client: httpx.AsyncClient, days: int) -> dict[str, float]:
    """上证指数收盘价 {date: close}，腾讯源"""
    try:
        r = await client.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": f"sh000001,day,,,{days},qfq"})
        data = r.json()["data"]["sh000001"]
        rows = data.get("qfqday") or data.get("day") or []
        return {row[0]: float(row[2]) for row in rows}
    except Exception:
        return {}


async def fetch_pboc_liquidity() -> dict:
    """逆回购（近40条公告，支持多期限）+ 买断式逆回购 → 投放/到期/净投放/余额/未来分布"""
    from zoneinfo import ZoneInfo

    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        rr_links, bo_pairs = await asyncio.gather(
            _article_links(client, RR_LIST, "125475", 40),
            _fetch_bo_list(client),
        )
        rr_htmls, bo_htmls, sse = await asyncio.gather(
            asyncio.gather(*[client.get(u, headers=UA) for u in rr_links], return_exceptions=True),
            asyncio.gather(*[client.get(u, headers=UA) for u, _ in bo_pairs], return_exceptions=True),
            _sse_index_kline(client, 60),
        )

    rr_ops = []
    errors = int(not rr_links) + int(not bo_pairs)
    for url, resp in zip(rr_links, rr_htmls):
        try:
            resp.raise_for_status()
            parsed = _parse_rr_article(_decode(resp))
            if not parsed:
                errors += 1
            for o in parsed:
                o["url"] = url
                o["source"] = "交易公告"
                rr_ops.append(o)
        except Exception:
            errors += 1

    bo_ops, tender_ops = [], []
    for (url, list_date), resp in zip(bo_pairs, bo_htmls):
        try:
            resp.raise_for_status()
            html = _decode(resp)
            bos = _parse_bo_article(html)
            if bos:
                for o in bos:
                    o["date"] = o.get("date") or list_date  # 正文优先，列表页标题兜底
                    o["url"] = url
                    o["source"] = "招标公告"
                    bo_ops.append(o)
            else:
                # 5492845 同页混有普通逆回购招标公告（预告），不能一律排除：
                # 交易公告只写隔夜时，7 天期只有这里可溯源（11-25 7天 5,000 亿实证）
                tenders = _parse_rr_tender_article(html)
                if not tenders and "逆回购" in html:
                    errors += 1
                for o in tenders:
                    o["url"] = url
                    o["source"] = "招标公告"
                    tender_ops.append(o)
        except Exception:
            errors += 1
    bo_ops = [o for o in bo_ops if o.get("date") and o.get("date_maturity")]

    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    today_s = today.strftime("%Y-%m-%d")
    tomorrow_s = (today + timedelta(days=1)).strftime("%Y-%m-%d")
    horizon_end_s = (today + timedelta(days=95)).strftime("%Y-%m-%d")
    trade_days = sorted(sse.keys())

    # ---- 一次性逐笔统一事件账：招标预告去重/确认口径，名义→有效到期日 ----
    # 同笔公告可能有多条链接。先放交易公告，交易结果（包括明确零）优先于招标。
    rr_by_key = {}
    for o in rr_ops + tender_ops:
        rr_by_key.setdefault((o["date"], o["term_days"]), o)
    bo_by_key = {}
    for o in bo_ops:
        bo_by_key.setdefault((o["date"], o["date_maturity"]), o)
    announced, rr_ops, bo_ops = [], [], []
    for entries, executed in ((rr_by_key, rr_ops), (bo_by_key, bo_ops)):
        for o in entries.values():
            if o["date"] > today_s:
                announced.append(o)
            else:
                executed.append(o)
    announced.sort(key=lambda o: o["date"])
    confirmed_days = {o["date"] for o in rr_ops if o["source"] == "交易公告"}
    rr_ops.sort(key=lambda x: (x["date"], -x.get("term_days", 7)), reverse=True)  # 同日隔夜排前，latest_op 确定性

    events: list[dict] = []
    for o in rr_ops:
        td = o.get("term_days", 7)
        nominal = (datetime.strptime(o["date"], "%Y-%m-%d") + timedelta(days=td)).strftime("%Y-%m-%d")
        events.append({
            "kind": "rr", "type": "逆回购", "term": o.get("term") or f"{td}天",
            "term_days": td, "amount": float(o["amount"]), "rate": o.get("rate"),
            "op_date": o["date"], "nominal_maturity": nominal,
            "maturity": _shift_to_trade_day(nominal, trade_days),
            "url": o.get("url"), "source": o.get("source"),
        })
    for o in bo_ops:
        nominal = o["date_maturity"]
        events.append({
            "kind": "bo", "type": "买断式逆回购", "term": o.get("term"),
            "term_days": o.get("days"), "amount": float(o["amount"]), "rate": None,
            "op_date": o["date"], "nominal_maturity": nominal,
            # 公告名义到期日遇非交易日（周末/节假日）顺延到次一交易日；本身即交易日不再顺延
            "maturity": _shift_to_trade_day(nominal, trade_days),
            "url": o.get("url"), "source": o.get("source"),
        })
    if not events:
        # 冷启动无可靠数据时报错（由缓存层降级/502），绝不把缺失当 0 展示
        raise RuntimeError(
            f"央行公告未获取到任何可确认操作（获取/解析失败 {errors} 条），拒绝以 0 填充展示")

    # ---- 日账：投放、到期同出一本事件账；每日明细可汇总回当日读数 ----
    mat_by_date: dict[str, float] = {}
    mat_events: dict[str, list[dict]] = {}
    infl_rr: dict[str, float] = {}
    infl_bo: dict[str, float] = {}
    inf_events: dict[str, list[dict]] = {}
    for e in events:
        mat_by_date[e["maturity"]] = mat_by_date.get(e["maturity"], 0.0) + e["amount"]
        mat_events.setdefault(e["maturity"], []).append(e)
        inf_events.setdefault(e["op_date"], []).append(e)
        target = infl_rr if e["kind"] == "rr" else infl_bo
        target[e["op_date"]] = target.get(e["op_date"], 0.0) + e["amount"]

    def _event_brief(e: dict) -> dict:
        return {"type": e["type"], "term": e["term"], "term_days": e["term_days"],
                "amount": round(e["amount"], 1),
                "op_date": e["op_date"], "nominal_maturity": e["nominal_maturity"],
                "maturity": e["maturity"], "url": e["url"], "source": e["source"]}

    # ---- 近30个自然日 + 未来14天序列；历史净额/累计不含预测，未来仅预计序列 ----
    daily = []
    cum = 0.0
    future_end = today + timedelta(days=14)
    d = today - timedelta(days=29)
    while d <= future_end:
        ds = d.strftime("%Y-%m-%d")
        is_future = d > today
        covered = bool(trade_days and trade_days[0] <= ds <= trade_days[-1])
        is_td = ds in trade_days if covered and not is_future else d.weekday() < 5
        # 指数休市与央行操作日可能不同，有公告时仍须入账。
        if is_td or ds in inf_events or ds in mat_events:
            mat = mat_by_date.get(ds, 0.0)
            # 未收录交易公告时不能把缺报当成 0，单独保留已知招标明细和推算到期。
            confirmed = not is_future and ds in confirmed_days
            inf = round(infl_rr.get(ds, 0.0) + infl_bo.get(ds, 0.0), 1) if confirmed else None
            net = round(inf - mat, 1) if confirmed else None
            if confirmed:
                cum = round(cum + net, 1)
            daily.append({
                "date": ds, "inflow": inf, "maturity": round(mat, 1),
                "net": net, "cum": cum if confirmed else None, "index": sse.get(ds),
                "rr": round(infl_rr[ds], 1) if ds in infl_rr else None,
                "bo": round(infl_bo.get(ds, 0.0), 1),
                "future": is_future, "confirmed": confirmed,
                "details": {
                    "inflow": [] if is_future else [_event_brief(e) for e in inf_events.get(ds, [])],
                    "maturity": [_event_brief(e) for e in mat_events.get(ds, [])],
                },
            })
        d += timedelta(days=1)

    # ---- 存量余额：同一事件账，仍存活（有效到期日 >= 今日），未执行预告不计 ----
    rr_balance = sum(e["amount"] for e in events if e["kind"] == "rr" and e["maturity"] >= today_s)
    bo_balance = sum(e["amount"] for e in events if e["kind"] == "bo" and e["maturity"] >= today_s)

    # ---- 未来到期分布（按月 + 按类型）：与每日到期同一有效日期口径 ----
    future_month: dict[str, dict[str, float]] = {}
    for e in events:
        if today_s < e["maturity"] <= horizon_end_s:
            k = e["maturity"][:7]
            key = "逆回购" if e["kind"] == "rr" else "买断式逆回购"
            future_month.setdefault(k, {"逆回购": 0.0, "买断式逆回购": 0.0})[key] += e["amount"]
    future_dist = [{"month": k, "rr": round(v["逆回购"], 1), "bo": round(v["买断式逆回购"], 1)}
                   for k, v in sorted(future_month.items())]

    # ---- 未来两周单日到期 TOP（用于"下一个大额到期日"） ----
    upcoming_days = []
    for ds, amt in mat_by_date.items():
        if today_s < ds <= (today + timedelta(days=14)).strftime("%Y-%m-%d") and amt > 0:
            upcoming_days.append({"date": ds, "amount": round(amt, 1)})
    upcoming_days.sort(key=lambda x: (-x["amount"], x["date"]))

    latest_op = rr_ops[0] if rr_ops else None
    past_daily = [x for x in daily if not x["future"]]

    # ---- 已确认 5 日窗口：唯一定义，含确认过的 0 日，排除未来/未确认；
    #      不足 5 日明示不完整，不用更早日期悄悄补足。顶栏/图/明细共用此窗口 ----
    recent5 = past_daily[-5:]
    r5_count = sum(x["confirmed"] for x in recent5)
    r5_complete = r5_count == 5 and not errors
    r5_net = round(sum(x["net"] for x in recent5), 1) if r5_complete else None
    r5_avg = round(sum(x["inflow"] for x in recent5) / 5, 1) if r5_complete else None
    r5_range = f"{recent5[0]['date']}~{recent5[-1]['date']}" if recent5 else ""
    today_row = next((x for x in past_daily if x["date"] == today_s), {})
    today_rate = next((o["rate"] for o in rr_ops if o["date"] == today_s and o.get("rate")), None)

    # ---- 未来买断式到期明细表（名义日→有效日，附央行链接） ----
    upcoming_bo = [
        {"date": e["op_date"], "amount": round(e["amount"], 1), "term": e["term"],
         "date_maturity": e["maturity"], "date_maturity_nominal": e["nominal_maturity"],
         "url": e["url"],
         "days_to_maturity": (datetime.strptime(e["maturity"], "%Y-%m-%d").date() - today).days}
        for e in events if e["kind"] == "bo" and e["maturity"] >= today_s
    ]
    upcoming_bo.sort(key=lambda x: x["date_maturity"])

    # ---- 自动要点（当前状态/展望/资金面/风险） ----
    points = {"status": [], "outlook": [], "env": [], "risk": []}
    if latest_op:
        points["status"].append({
            "tone": "g" if latest_op["amount"] > 0 else "y",
            "title": "最新操作", "text": f"{latest_op['date']} 逆回购 {latest_op['amount']:g} 亿元"
            + (f"，利率 {latest_op['rate']}%" if latest_op.get("rate") else "") + "。"})
    if r5_complete:
        points["status"].append({"tone": "b", "title": "操作节奏", "text":
                                 f"近{r5_count}个交易日（{r5_range}）日均投放 {r5_avg:,.0f} 亿元，"
                                 f"累计净投放 {'+' if r5_net >= 0 else ''}{r5_net:,.0f} 亿元。"})
    else:
        points["status"].append({"tone": "y", "title": "操作节奏", "text":
                                 f"近 5 个交易日中有 {r5_count} 日已收录交易公告。"
                                 "公告数据不完整，暂不统计日均投放及累计净投放。"})
    points["status"].append({"tone": "g", "title": "存量余额", "text":
                             f"逆回购余额约 {rr_balance:,.0f} 亿元，买断式逆回购余额约 {bo_balance:,.0f} 亿元。"})
    if upcoming_days:
        top = upcoming_days[0]
        points["outlook"].append({"tone": "r", "title": "下一个大额到期日", "text":
                                  f"{top['date']} 预计到期 {top['amount']:,.0f} 亿元，为未来两周最大单日期量。"})
    if future_dist:
        fm = future_dist[0]
        points["outlook"].append({"tone": "y", "title": "到期压力分布", "text":
                                  f"{fm['month']} 合计到期约 {fm['rr'] + fm['bo']:,.0f} 亿元"
                                  f"（逆回购 {fm['rr']:,.0f} + 买断式 {fm['bo']:,.0f}）。"})
    points["outlook"].append({"tone": "b", "title": "关键观察点", "text":
                              "税期高峰、政府债缴款、跨季时点前后央行是否加大投放对冲。"})
    for a in announced[:3]:
        points["outlook"].append({"tone": "y", "title": "招标预告（未执行）", "text":
                                  f"{a['date']} 拟开展 {a['amount']:g} 亿元{a.get('term') or ''}{a.get('type', '逆回购')}，"
                                  "执行日未到，不纳入投放/到期/余额推算。"})
    # 政策利率锚：2026-11-02 起隔夜利率为主要政策利率，优先展示；无隔夜时回退 7 天（历史数据）
    env_pt = _policy_rate_point(rr_ops)
    if env_pt:
        points["env"].append(env_pt)
    if r5_complete:
        points["risk"].append({"tone": "r" if r5_net < 0 else "g", "title": "近期资金面", "text":
                               f"近{r5_count}个交易日（{r5_range}）净{'投放' if r5_net >= 0 else '回笼'} "
                               f"{abs(r5_net):,.0f} 亿元，"
                               + ("流动性呵护明显。" if r5_net >= 0 else "若央行不加量续作，资金面或现边际收紧。")})
    for o in upcoming_bo[:2]:
        nominal_note = (f"（名义到期日 {o['date_maturity_nominal']}，遇非交易日顺延）"
                        if o["date_maturity_nominal"] != o["date_maturity"] else "")
        points["risk"].append({"tone": "y", "title": "买断式临近到期", "text":
                               f"{o['date_maturity']} 有 {o['amount']:,.0f} 亿元"
                               f"{o.get('term') or ''}买断式逆回购到期{nominal_note}，需关注续作安排。"})
    if errors:
        points["risk"].append({"tone": "y", "title": "数据覆盖", "text":
                               f"本次 {errors} 条公告获取或解析失败，相关日期读数可能不完整；"
                               "缺失不以 0 代替，刷新失败时保留旧缓存。"})
    earliest = min(e["op_date"] for e in events)
    window_start_s = (today - timedelta(days=29)).strftime("%Y-%m-%d")
    if earliest > window_start_s:
        points["risk"].append({"tone": "y", "title": "数据覆盖", "text":
                               f"公告覆盖自 {earliest} 起，显示窗口起点 {window_start_s} 之前的日期无来源，"
                               "窗口内累计仅为已覆盖区间合计，非完整历史。"})

    return {
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": {
            "date": today_s, "inflow": today_row.get("inflow"),
            "maturity": round(mat_by_date.get(today_s, 0.0), 1),
            "rate": today_rate,
        },
        "tomorrow_maturity": round(mat_by_date.get(tomorrow_s, 0.0), 1),
        "balance": {"rr": round(rr_balance, 1), "bo": round(bo_balance, 1),
                    "total": round(rr_balance + bo_balance, 1)},
        "daily": daily,
        "recent5": {"dates": [x["date"] for x in recent5],
                    "start": recent5[0]["date"] if recent5 else None,
                    "end": recent5[-1]["date"] if recent5 else None,
                    "count": r5_count, "net": r5_net, "avg_inflow": r5_avg,
                    "complete": r5_complete},
        "future_dist": future_dist,
        "upcoming_days": upcoming_days[:6],
        "upcoming_bo": upcoming_bo[:12],  # 8→12：栏目迁 5492845 后存活买断式达 9+ 条，
        # 截 8 会丢掉最远的 2027-05（最新一次操作的到期日，用户点名观察项）
        "announced": [{"date": a["date"], "amount": a["amount"], "term": a.get("term"),
                       "type": a.get("type", "逆回购"), "term_days": a.get("term_days", a.get("days")),
                       "url": a.get("url"),
                       "source": "招标预告"} for a in announced],
        "rr_ops": rr_ops[:40],
        "points": points,
        "parse_errors": errors,
    }
