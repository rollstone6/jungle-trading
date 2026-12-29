"""大盘情绪·智能点金（2026-11-16 上线；2026-11-21 t_ba8ee005 广度阳谱改造）。

数据源（真实接口）：
- 上证指数：新浪历史日线，腾讯近 90 日补齐尾部及盘中行情，并提供只读预览
- 大盘资金流：东财大盘资金日线（约120个交易日）
- 市场广度：data/sentiment_breadth.json（沪深300成分股当日上涨家数占比日序缓存；
  种子由 scripts/build_breadth_seed.py 从研究卡历史数据生成，运行时每日增量：
  最新交易日走腾讯实时批量行情（每批60只），多日缺口走 akshare 成分股短窗口回补，
  拉取失败2次即停并沿用旧缓存——诚实降级，禁止静默冒充）

指标定义（全部公开规则，非黑盒）：
- 阳谱/阴谱：广度口径 = 沪深300成分股当日上涨家数占比×100 的 EMA5 平滑（研究卡
  t_6db7abf2 实证唯一稳定改进：5年 gold 命中率 50→57.1%、样本 n=16→49）。
  广度缓存不可用时退回「指数自身20日上涨日占比」并在面板显著标注（该口径历史
  命中率≈随机）。阴谱=100-阳谱。
- 机构力道：主力净流入净占比（超大单+大单）的3日EMA，正=吸筹红柱、负=抛压绿柱。
  东财加工口径，大单可拆小单致统计失真（东财官方投教自认），且本机覆盖仅约120日。
  柱上标记：吸=力道由负转正；减=由正转负；弹=深跌后力道连续2日回升。
- 趋势线：收盘 vs MA20，上方=红（多头）、下方=绿（空头）。
- 金手指：趋势线转红 且 阳谱阈值 且 机构力道同向（力道覆盖段=三重确认，
  覆盖前/源不可达=趋势翻转+阳谱位于50同侧 双重确认；事件去重维持现状——研究卡实证
  取消跨向去重为负收益，阈值/斜率/量能过滤无益或负，禁止改）。
  银手指：反之。银手指实证方向命中率≈随机基线，已降级为风险提示。
- 回测统计：近3年每次金/银手指后20个交易日的指数真实涨跌，且按
  双重确认段/三重确认段分段报告（研究卡疑点d实证：混段统计误导，三确认段
  样本仅1-2条），n<10 前端带 ⚠样本不足；另附同窗口随机日基准。
"""
from __future__ import annotations

import json
import logging
import math
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

logger = logging.getLogger(__name__)

SHANGHAI = ZoneInfo("Asia/Shanghai")
HORIZON = 20          # 信号后评估窗口（交易日）
SPECTRUM_WIN = 20     # 阳谱统计窗口（仅指数自身口径使用）
SMOOTH = 5            # EMA 平滑
YEARS = 3

BREADTH_CACHE_NAME = "sentiment_breadth.json"
CONS_STALE_DAYS = 183        # 成分股列表半年更新一次即可
BACKFILL_MAX_DAYS = 15       # 多日缺口回补上限（超过=手动重播种，不硬拉）
PROVISIONAL_CUTOFF_HOUR = 15 # 当日15点前的盘中快照标记 provisional，收盘后定稿重算
MIN_VALID_STOCKS = 100       # 单日有效样本数下限（低于=该日广度不可信）


def _ema(vals: list[float], span: int) -> list[float]:
    if not vals:
        return []
    k = 2 / (span + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _wilson_ci(k: int, n: int, z: float = 1.96) -> str:
    """二项比例 Wilson 95% 区间（研究卡方法），返回如 "[50,83]"。"""
    if n == 0:
        return "-"
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return f"[{max(0.0, c - h) * 100:.0f},{min(1.0, c + h) * 100:.0f}]"


# ======================================================================
# 广度数据层（缓存 + 增量 + 诚实降级）
# ======================================================================

def _breadth_path() -> Path:
    from app.services import quant_scan as qs
    return qs.DATA_DIR / BREADTH_CACHE_NAME


def _load_breadth() -> dict | None:
    p = _breadth_path()
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        daily = d.get("daily")
        if isinstance(daily, dict) and daily:
            return d
    except Exception as exc:  # noqa: BLE001
        logger.warning("广度缓存读取失败 %s: %s", p, exc)
    return None


def _save_breadth(d: dict) -> None:
    try:
        p = _breadth_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("广度缓存落盘失败: %s", exc)


def _sina_sym(code: str) -> str:
    code = str(code).zfill(6)
    return ("sh" if code.startswith(("6", "9"))
            else ("bj" if code.startswith(("4", "8")) else "sz")) + code


def _refresh_cons(d: dict) -> list[str]:
    """成分股列表（半年一次）。akshare 失败2次即停，保留旧列表。"""
    import akshare as ak
    for attempt in range(2):
        try:
            cons = [str(c).zfill(6)
                    for c in ak.index_stock_cons(symbol="000300")["品种代码"].tolist()]
            if len(cons) >= 200:
                d["cons"] = cons
                d["cons_updated_at"] = datetime.now(SHANGHAI).strftime("%Y-%m-%d")
                return cons
        except Exception as exc:  # noqa: BLE001
            logger.warning("HS300成分股列表拉取失败(%d/2): %s", attempt + 1, exc)
    return [str(c).zfill(6) for c in d.get("cons") or []]


def _ensure_cons(d: dict) -> list[str]:
    cons = [str(c).zfill(6) for c in d.get("cons") or []]
    upd = d.get("cons_updated_at")
    fresh = False
    if cons and upd:
        try:
            fresh = (datetime.now(SHANGHAI).replace(tzinfo=None)
                     - datetime.strptime(upd, "%Y-%m-%d")).days <= CONS_STALE_DAYS
        except ValueError:
            fresh = False
    return cons if fresh else _refresh_cons(d)


def _today_breadth(cons: list[str]) -> float | None:
    """当日上涨家数占比：腾讯实时批量行情（每批60只，非历史重拉）。

    口径与种子一致：未复权价，最新价>昨收 计涨；成交量0（停牌）不计入分母。
    """
    import httpx
    total, up = 0, 0
    now = datetime.now(SHANGHAI)
    today = now.strftime("%Y%m%d")

    def fetch(chunk):
        q = ",".join(_sina_sym(c) for c in chunk)
        r = httpx.get(f"https://qt.gtimg.cn/q={q}", timeout=8)
        r.encoding = "gbk"
        r.raise_for_status()
        return r.text.splitlines()

    chunks = [cons[i:i+60] for i in range(0, len(cons), 60)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        batches = list(pool.map(fetch, chunks))
    for lines in batches:
        for line in lines:
            if "=" not in line:
                continue
            fields = line.split("=", 1)[1].strip('";\n').split("~")
            if len(fields) <= 30 or len(fields[30]) != 14 or fields[30][:8] != today:
                continue
            try:
                # 15 点后的请求仍可能命中 14:59 的上游缓存，不能将其写成收盘值。
                quote = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
                if now.hour >= PROVISIONAL_CUTOFF_HOUR > quote.hour:
                    continue
                last, prev, vol = float(fields[3]), float(fields[4]), float(fields[6])
            except ValueError:
                continue
            if not all(math.isfinite(v) and v > 0 for v in (last, prev, vol)):
                continue
            total += 1
            if last > prev:
                up += 1
    if total < MIN_VALID_STOCKS:
        return None
    return round(up / total * 100, 2)


def _backfill_days(cons: list[str], need: list[str]) -> dict[str, float]:
    """多日缺口回补：akshare 成分股短窗口日线（4并发，每股失败2次即止）。"""
    import akshare as ak
    get_daily = getattr(ak, "stock_zh_a_hist_sina", None) or ak.stock_zh_a_daily
    start = (datetime.strptime(min(need), "%Y-%m-%d") - timedelta(days=10)).strftime("%Y%m%d")
    end = datetime.now(SHANGHAI).strftime("%Y%m%d")

    def fetch_one(code: str) -> pd.DataFrame | None:
        for attempt in range(2):
            try:
                df = get_daily(symbol=_sina_sym(code), start_date=start, end_date=end, adjust="")
                if df is not None and not df.empty:
                    return df[["date", "close"]].assign(code=code)
            except Exception:  # noqa: BLE001
                if attempt == 0:
                    import time
                    time.sleep(1)
        return None

    frames, fails = [], 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(fetch_one, c) for c in cons]
        for fut in as_completed(futs):
            r = fut.result()
            if r is None:
                fails += 1
            else:
                frames.append(r)
    if not frames:
        raise RuntimeError(f"广度回补全部失败（{len(cons)}只，失败{fails}）")
    allp = pd.concat(frames, ignore_index=True)
    allp["date"] = pd.to_datetime(allp["date"]).dt.strftime("%Y-%m-%d")
    allp = allp.drop_duplicates(subset=["code", "date"])
    piv = allp.pivot_table(index="date", columns="code", values="close", aggfunc="last")
    # ffill 与研究卡种子口径一致（停牌缺价沿用前收，恢复日计真实跳变）
    ret = piv.ffill().pct_change(fill_method=None).where(piv.notna())
    out = {}
    for dstr in need:
        if dstr not in ret.index:
            continue
        row = ret.loc[dstr]
        tot = int(row.notna().sum())
        if tot < MIN_VALID_STOCKS:
            continue
        out[dstr] = round(float((row > 0).sum()) / tot * 100, 2)
    return out


def _valid_ratio(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100


class BreadthUpdateFailed(RuntimeError):
    pass


def update_breadth(idx_dates: list[str]) -> dict:
    """增量维护广度缓存，返回 {"status","asOf","daily","error"?}，永不抛异常。

    status: ok=已覆盖 | stale=刷新失败或历史有缺口 | unavailable=无缓存。
    """
    now = datetime.now(SHANGHAI)
    try:
        d = _load_breadth()
        if d is None:
            return {"status": "unavailable", "asOf": None, "daily": {},
                    "error": "广度缓存缺失（首次部署请跑 scripts/build_breadth_seed.py）"}
        daily = d["daily"]
        idx_last = idx_dates[-1]
        today = now.strftime("%Y-%m-%d")
        changed = False
        # 盘中 provisional 定稿删除（P1修复 t_73d0235d）：按日期比较，不按三者相等。
        # 旧条件 provisional_date == idx_last == today 在 T 日盘中写入、T 日收盘后无人
        # 访问的场景下，T+1 起 idx_last 永不再等于 provisional_date → T 日盘中值永久
        # 冻结冒充定稿（跨日/周末同样中招）。新条件：该日已收盘即删除待回补定稿——
        # prov < today ⇒ 必已收盘（跨日/周末场景）；prov == today ⇒ 需过收盘时刻。
        # prov > idx_last 属数据异常，保留原值不盲删（回补范围外，删了也补不回）。
        prov = d.get("provisional_date")
        if prov and prov <= idx_last and (prov < today or now.hour >= PROVISIONAL_CUTOFF_HOUR):
            daily.pop(prov, None)
            d.pop("provisional_date", None)
            d["updated_at"] = today
            _save_breadth(d)  # 落盘删除：盘中快照不可当定稿数据用，交给下方缺口回补定稿
        # 不把种子之前的历史误当待抓取缺口。盘中再次刷新应覆盖暂定值。
        seed = min((k for k, v in daily.items() if _valid_ratio(v)), default=idx_last)
        tail = [x for x in idx_dates if x >= seed and
                (not _valid_ratio(daily.get(x)) or x == d.get("provisional_date"))]
        hist = [t for t in tail if t != today]
        over_limit = len(hist) > BACKFILL_MAX_DAYS
        need_today = idx_last == today and today in tail
        errors = []
        cons = []
        if over_limit:
            errors.append(f"广度缺口{len(hist)}日超回补上限{BACKFILL_MAX_DAYS}，需手动重播种")
            # 无种子成分股时不为超限缺口重拉列表；有缓存列表则仍可取当日行情。
            if need_today:
                cons = [str(c).zfill(6) for c in d.get("cons") or []]
        elif tail:
            try:
                cons = _ensure_cons(d)
                if not cons:
                    raise BreadthUpdateFailed("成分股列表不可用")
            except Exception as exc:
                errors.append(str(exc))
        # 两个来源分别处理。历史缺报不挡今日更新，今日缺报也不丢弃成功的历史回补。
        if cons and need_today:
            try:
                r = _today_breadth(cons)
                if not _valid_ratio(r):
                    raise BreadthUpdateFailed("当日实时批量行情不可用")
                daily[today] = r
                changed = True
                if now.hour < PROVISIONAL_CUTOFF_HOUR:
                    d["provisional_date"] = today
            except Exception as exc:
                errors.append(str(exc))
        # 逐股补历史代价高。失败或只补到一部分时，在重启、手动刷新和盘中轮询之间
        # 共用 30 分钟冷却期。实时广度不受此限制。
        try:
            last_attempt = datetime.fromisoformat(d["backfill_attempt_at"])
            cooling = timedelta(0) <= now - last_attempt < timedelta(minutes=30)
        except (KeyError, TypeError, ValueError):
            cooling = False
        if cons and hist and not over_limit and not cooling:
            try:
                filled = _backfill_days(cons, hist)
                for day in hist:
                    if _valid_ratio(filled.get(day)):
                        daily[day] = filled[day]
            except Exception as exc:
                errors.append(str(exc))
            # 冷却与已有成分股列表一并保存，无可复用列表时让下次重新获取。
            if d.get("cons") and any(not _valid_ratio(daily.get(day)) for day in hist):
                d["backfill_attempt_at"] = datetime.now(SHANGHAI).isoformat()
            else:
                d.pop("backfill_attempt_at", None)
            changed = True
        if changed:
            d["updated_at"] = today
            _save_breadth(d)
        covered = {k: v for k, v in daily.items() if _valid_ratio(v)}
        gap = sum(t not in covered for t in hist)
        if gap and not over_limit:
            errors.append(f"广度历史仍缺{gap}日")
        as_of = max(covered, default=None)
        result = {"status": "ok" if idx_last in covered and not errors else "stale",
                  "asOf": as_of, "daily": covered, "historyGapDays": gap,
                  "provisionalDate": d.get("provisional_date")}
        if errors:
            result["error"] = "；".join(errors)
            logger.warning("广度增量更新异常: %s", result["error"])
        return result
    except Exception as exc:  # noqa: BLE001  广度层任何异常不许炸掉整个面板
        logger.exception("广度数据层异常")
        return {"status": "unavailable", "asOf": None, "daily": {}, "error": str(exc)}


# ======================================================================
# 核心计算（纯函数：注入指数 df + 广度 + 力道，测试可离线复算）
# ======================================================================

def _compute_core(df: pd.DataFrame, breadth: dict | None,
                  force_map: dict[str, float] | None,
                  now: datetime | None = None,
                  force_pre_smoothed: bool = False,
                  years: int = YEARS,
                  include_long: bool = False, pending_close: bool = False) -> dict:
    """force_pre_smoothed=True：force_map 已是力道值（跳过3日EMA）。仅供离线
    复算/测试与研究卡同口径比对；生产走原始净占比→EMA3。
    years=窗口年数（3=面板主窗口；5=长窗口统计）。
    include_long=True 时在同一条信号序列上追加长窗口统计。"""
    now = now or datetime.now(SHANGHAI)
    if now.tzinfo:
        now = now.astimezone(SHANGHAI)
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df[df["date"] <= pd.Timestamp(now.date())].sort_values(
        "date", kind="stable").drop_duplicates("date", keep="last")
    # 只使用当日及此前收盘。两种规则在同一批日期上对照，均线先预热。
    closes = df["close"].astype(float)
    if not (closes.gt(0) & closes.map(math.isfinite)).all():
        raise ValueError("指数收盘价缺失或无效")
    df["ma120"] = closes.rolling(120).mean()
    df["lag5"] = closes.shift(5)
    if len(df) < 120:
        raise RuntimeError("上证指数日线数据不足")

    close = df["close"].astype(float).tolist()
    opens = df["open"].astype(float).tolist()
    highs = df["high"].astype(float).tolist()
    lows = df["low"].astype(float).tolist()
    dates = df["date"].dt.strftime("%Y-%m-%d").tolist()
    n = len(close)

    # 跨日不能代替收盘确认。过夜的盘中报价仍只能展示，不能进入信号或回测。
    live = pending_close or (
        dates[-1] == now.date().isoformat() and now.hour < PROVISIONAL_CUTOFF_HOUR)
    finished = n - int(live)
    sample_from = (pd.Timestamp(now.date()) - pd.DateOffset(years=years)).date().isoformat()
    # 趋势线 MA20
    ma20 = [None] * n
    for i in range(19, n):
        ma20[i] = sum(close[i - 19:i + 1]) / 20
    trend_red = [ma20[i] is not None and close[i] >= ma20[i] for i in range(n)]

    # 阳谱：优先广度口径（HS300上涨家数占比→EMA5，缺失日 warm-up 50，与研究卡同口径）
    daily = (breadth or {}).get("daily") or {}
    breadth_status = (breadth or {}).get("status", "unavailable")
    gap_days = (breadth or {}).get("historyGapDays", 0)
    seed_start = next((i for i, d in enumerate(dates) if _valid_ratio(daily.get(d))), n) if gap_days else 0

    def breadth_ready(i):
        if not daily:
            return True
        if not _valid_ratio(daily.get(dates[i])):
            return False
        # 历史回补未完成时，缺口后先等满一个平滑窗口。种子前的预热日不算缺报。
        start = max(seed_start, i + 1 - SMOOTH)
        return not gap_days or all(_valid_ratio(daily.get(d)) for d in dates[start:i])

    if daily:
        raw_spec = [float(v) if _valid_ratio(v := daily.get(d)) else 50.0
                    for d in dates]
        yang_src = "hs300_breadth"
    else:
        raw_spec = [50.0] * n
        ups = 0
        for i in range(1, n):
            lo = max(1, i - SPECTRUM_WIN + 1)
            ups += close[i] > close[i - 1]
            if i > SPECTRUM_WIN:
                ups -= close[i - SPECTRUM_WIN] > close[i - SPECTRUM_WIN - 1]
            raw_spec[i] = ups / (i - lo + 1) * 100
        yang_src = "index_self"
    yang = [round(v, 2) for v in _ema(raw_spec, SMOOTH)]
    yin = [round(100 - v, 2) for v in yang]

    # 机构力道：主力净占比 3日EMA（覆盖约120日；源不可达=全 None → 双确认降级）
    fmap = force_map or {}
    force: list[float | None] = [None] * n
    force_source = "none"
    vals, indices = [], []
    for i, d in enumerate(dates):
        value = fmap.get(d)
        if value is not None and math.isfinite(value):
            vals.append(value)
            indices.append(i)
    if vals:
        sm = vals if force_pre_smoothed else _ema(vals, 3)
        for i, value in zip(indices, sm):
            force[i] = round(value, 2)
        force_source = "eastmoney"

    # 柱标记：吸/减/弹
    marks = [None] * n
    for i in range(1, finished):
        f0, f1 = force[i - 1], force[i]
        if f0 is None or f1 is None:
            continue
        if f0 <= 0 < f1:
            marks[i] = "吸"
        elif f0 >= 0 > f1:
            marks[i] = "减"
        elif i >= 2 and force[i - 2] is not None and f1 < 0 and f1 > f0 > force[i - 2] and f0 < -2:
            marks[i] = "弹"

    # 保留广度策略，同时独立记录指数趋势确认实验，不能按未来收益挑选当日规则。
    fingers = [None] * n
    confirmed = [None] * n
    ma120, lag5 = df["ma120"].tolist(), df["lag5"].tolist()
    # 有力道历史时只允许覆盖前的双确认，防止迟到的资金流使收盘信号消失。
    first_force = indices[0] if indices else n
    last_fire = None
    for i in range(20, finished):
        if trend_red[i] == trend_red[i - 1]:
            continue
        gold = trend_red[i]
        kind = "gold" if gold else "silver"
        if ((gold and close[i] < ma120[i] and close[i] > lag5[i]) or
                (not gold and close[i] > ma120[i] and close[i] < lag5[i])):
            confirmed[i] = kind
        # 缺失广度的中性占位值不能通过 50 阈值，力道缺报不能沿用前日值。
        if not breadth_ready(i):
            continue
        if force[i] is None:
            if i >= first_force:
                continue
            passes = yang[i] >= 50 if gold else yang[i] <= 50
        else:
            passes = ((yang[i] >= 45 and force[i] > 0) if gold
                      else (yang[i] <= 55 and force[i] < 0))
        if passes and kind != last_fire:
            fingers[i] = last_fire = kind

    # 去重和指标预热只做一次，统计窗口的边界不能改变历史信号。
    def eval_window(start):
        eligible = [i for i in range(20, finished - HORIZON) if dates[i] >= start]
        returns = {i: (close[i + HORIZON] - close[i]) / close[i] * 100 for i in eligible}

        def eval_finger(kind: str, seg: str | None = None, *, events=fingers) -> dict:
            rets = []
            for i in eligible:
                if events[i] != kind:
                    continue
                if seg == "double" and force[i] is not None:
                    continue
                if seg == "triple" and force[i] is None:
                    continue
                rets.append(returns[i])
            if not rets:
                return {"count": 0, "hits": 0}
            ups = [r for r in rets if r > 0]
            downs = [r for r in rets if r < 0]
            hit = len(ups) if kind == "gold" else len(downs)
            return {
                "count": len(rets), "hits": hit,
                "up_prob": round(len(ups) / len(rets) * 100, 2),
                "down_prob": round(len(downs) / len(rets) * 100, 2),
                "hit_prob": round(hit / len(rets) * 100, 1),
                "ci": _wilson_ci(hit, len(rets)),
                "avg": round(sum(rets) / len(rets), 2),
                "avg_up": round(sum(ups) / len(ups), 2) if ups else 0,
                "avg_down": round(sum(downs) / len(downs), 2) if downs else 0,
                "max_up": round(max(rets), 2), "min_up": round(min(rets), 2),
                "max_down": round(min(rets), 2), "min_down": round(max(rets), 2),
            }

        def eval_with_segments(kind: str) -> dict:
            full = eval_finger(kind)
            full["segments"] = {"double": eval_finger(kind, "double"),
                                "triple": eval_finger(kind, "triple")}
            return full

        bt_gold = eval_with_segments("gold")
        bt_silver = eval_with_segments("silver")

        # 随机日基准（同窗口全部可评估交易日）：银手指降级语境 + 面板对照用
        baseline = {"days": len(eligible)}
        for key, direction in (("up_prob", 1), ("down_prob", -1)):
            hits = sum(r * direction > 0 for r in returns.values())
            baseline[key] = round(hits / len(eligible) * 100, 1) if eligible else None

        experimental = {kind: eval_finger(kind, events=confirmed) for kind in ("gold", "silver")}
        return bt_gold, bt_silver, baseline, experimental

    bt_gold, bt_silver, baseline, experimental = eval_window(sample_from)
    long_ctx = None
    if include_long:
        start = (pd.Timestamp(now.date()) - pd.DateOffset(years=LONG_YEARS)).date().isoformat()
        gold, silver, base, experimental["long"] = eval_window(start)
        long_ctx = {
            "years": LONG_YEARS, "gold": gold, "silver": silver, "baseline": base,
            "silver_hit": silver.get("hit_prob"), "silver_count": silver["count"],
            "gold_hit": gold.get("hit_prob"), "gold_count": gold["count"],
            "baseline_up": base["up_prob"], "baseline_down": base["down_prob"],
            "sample_start": next((d for d in dates[20:] if d >= start), dates[-1]),
        }

    experimental["signals"] = [
        {"date": dates[i], "type": "opportunity" if kind == "gold" else "risk",
         "tag": "趋势确认", "finger": "金手指" if kind == "gold" else "银手指",
         "text": ("收盘上穿 MA20，仍低于 MA120，较 5 日前上涨。" if kind == "gold"
                  else "收盘跌破 MA20，仍高于 MA120，较 5 日前下跌。")}
        for i in reversed(range(finished)) if (kind := confirmed[i]) and dates[i] >= sample_from
    ][:60]

    # 信号日志（文案引用与信号同口径段的统计；count=0 退化为无统计句）
    dual_reason = "力道源暂不可达" if force_source == "none" else "资金流覆盖前"
    signals = []
    last_rebound = -10
    for i in range(1, finished):
        if dates[i] < sample_from:
            continue
        if fingers[i] == "gold":
            seg = "triple" if force[i] is not None else "double"
            signals.append({"date": dates[i], "type": "opportunity", "tag": "低吸",
                            "finger": "金手指", "seg": seg,
                            "text": _signal_text("gold", bt_gold["segments"][seg], seg,
                                                 dual=None if force[i] is not None else dual_reason,
                                                 baseline=baseline)})
        elif fingers[i] == "silver":
            seg = "triple" if force[i] is not None else "double"
            signals.append({"date": dates[i], "type": "risk", "tag": "风险",
                            "finger": "银手指", "seg": seg,
                            "text": _signal_text("silver", bt_silver["segments"][seg], seg,
                                                 dual=None if force[i] is not None else dual_reason,
                                                 baseline=baseline, long_ctx=long_ctx)})
        elif (trend_red[i] and force[i] is not None and force[i] > 0
              and breadth_ready(i)
              and yang[i] < 50 and i - last_rebound >= 5 and ma20[i] is not None):
            signals.append({"date": dates[i], "type": "opportunity", "tag": "反弹",
                            "finger": None, "seg": None,
                            "text": "趋势线在红区、机构力道吸筹，但阳谱仍低于50，赚钱效应未确认，反弹信号仅供参考，宜待阳谱站上50再评估。"})
            last_rebound = i
    signals.reverse()  # 新→旧

    # 图表窗口：最近约120个交易日（与资金流覆盖对齐）
    win_start = max(0, n - 120)
    series = []
    for i in range(win_start, n):
        series.append({
            "date": dates[i],
            "open": round(opens[i], 2), "high": round(highs[i], 2),
            "low": round(lows[i], 2), "close": round(close[i], 2),
            "ma20": round(ma20[i], 2) if ma20[i] is not None else None,
            "trendRed": trend_red[i],
            "yang": yang[i], "yin": yin[i],
            "force": force[i], "mark": marks[i],
            "finger": fingers[i],
        })

    experimental["markers"] = confirmed[win_start:]
    latest = series[-1]
    b_asof = (breadth or {}).get("asOf")
    b_prov = (breadth or {}).get("provisionalDate")
    return {
        "asOf": dates[-1],
        "index": "上证指数",
        "horizon": HORIZON,
        "latest": latest,
        "intraday": live,
        "experimental": experimental,
        "series": series,
        "table": series[-14:],   # 智能点金表：最近14日
        "signals": signals[:60],
        "forceSource": force_source,
        "forceAsOf": dates[indices[-1]] if indices else None,
        "forcePending": bool(indices and force[-1] is None),
        "yangSource": yang_src,
        "breadth": {"status": breadth_status, "asOf": b_asof,
                    "historyGapDays": gap_days,
                    "provisionalDate": b_prov,
                    "error": (breadth or {}).get("error")},
        "randomBaseline": baseline,
        "backtest": {"gold": bt_gold, "silver": bt_silver,
                     "years": years,
                     "long": long_ctx,
                     "sample_start": next((d for d in dates[20:] if d >= sample_from), dates[-1]), "sample_end": dates[finished - 1]},
        "note": _build_note(breadth_status, b_asof, force_source, yang_src, long_ctx,
                            b_prov),
    }


def _build_note(breadth_status: str, b_asof: str | None,
                force_source: str, yang_src: str,
                long_ctx: dict | None = None,
                b_prov: str | None = None) -> str:
    # 盘中暂定值披露（诚实性红线 t_73d0235d：盘中值不得无标注冒充收盘定稿）
    prov_desc = (f"⚠{b_prov} 广度为盘中暂定值，收盘后刷新重算。" if b_prov else "")
    if yang_src == "hs300_breadth":
        if breadth_status == "ok":
            bdesc = f"阳谱=沪深300成分股当日上涨家数占比·EMA5（广度口径，数据截至{b_asof}）"
        elif breadth_status == "stale":
            bdesc = f"阳谱=广度口径，增量更新失败沿用旧缓存（广度数据截至{b_asof}）"
        else:
            bdesc = f"阳谱=广度口径（广度数据截至{b_asof}）"
    else:
        bdesc = ("⚠广度源不可用，当前为指数自身口径（近20日上涨日占比，"
                 "历史命中率≈随机），仅供占位参考")
    fdesc = ("机构力道源当前不可达，金/银手指按「趋势翻转+阳谱位于50同侧」双重确认（全历史口径）"
             if force_source == "none"
             else "机构力道=东财主力净占比3日EMA，为交易所Level-2加工口径，大单可拆小单存在统计失真；"
                  "力道仅覆盖约半年，回测按双重确认段（力道覆盖前）/三重确认段（力道覆盖期，缺报日暂停确认）分段呈现，分段 n<10 为小样本")
    silver_desc = "银手指仅作风险提示，样本不足时不推断预测力。"
    if long_ctx and long_ctx.get("silver", {}).get("count"):
        ls = long_ctx["silver"]
        lb = long_ctx.get("baseline") or {}
        silver_desc = (f"银手指历史方向命中率对照"
                       f"（近{long_ctx.get('years', 5)}年{ls['hit_prob']:g}%"
                       f" vs 随机{lb.get('down_prob', '?')}%，n={ls['count']}），仅作风险提醒参考。")
    return (f"规则透明：{bdesc}。{prov_desc}{fdesc}。{silver_desc}"
            "信号描述中的历史统计=同窗口同类信号后20个交易日真实涨跌，非预测，不构成投资建议。")


def _signal_text(kind: str, stats: dict, seg: str, dual: str | None = None,
                 baseline: dict | None = None, long_ctx: dict | None = None) -> str:
    """金/银手指信号文案：触发规则（透明口径）+ 同口径段真实回测统计 + 温和参考。

    stats 为信号所在确认段（double/triple）的 eval_finger 结果，与面板回测表
    分段行逐字同源；count=0（样本不足）退化为不含统计句，绝不渲染 0%/NaN。
    银手指为风险提示语境：明示与随机基线对比（优先5年长窗口证据=研究卡主证据，
    long_ctx 缺失时退3年窗口 baseline；数字全部动态注入，禁硬编码）。
    """
    gold = kind == "gold"
    seg_label = {"double": "双重确认", "triple": "三重确认"}[seg]
    if dual is not None:
        rule = (f"趋势线转{'红' if gold else '绿'}且阳谱{'≥50' if gold else '≤50'}，"
                f"双重确认触发（{dual}）。")
    elif gold:
        rule = "趋势线转红、阳谱≥45、机构力道为正，三重确认触发。"
    else:
        rule = "趋势线转绿、阳谱≤55、机构力道为负，三重确认触发。"
    side = "上涨" if gold else "下跌"
    stat = ""
    if stats.get("count"):
        n = stats["count"]
        warn = f"（样本仅{n}次，n<10不作依据）" if n < 10 else ""
        if gold:
            stat = (f"近{YEARS}年{seg_label}同类信号后{HORIZON}个交易日{side}概率"
                    f"{stats['hit_prob']:g}%（95%CI {stats['ci']}，{n}次样本）。")
        else:
            rand = ""
            ls, lb = (long_ctx or {}).get("silver"), (long_ctx or {}).get("baseline")
            if ls and lb and ls.get("count") and lb.get("down_prob") is not None:
                _lctx = long_ctx or {}
                rand = (f"；更长样本（近{_lctx.get('years', 5)}年）方向命中率{ls['hit_prob']:g}%"
                        f"（n={ls['count']}）vs 随机日下跌基线{lb['down_prob']:g}%")
            elif baseline and baseline.get("down_prob") is not None:
                rand = f"，同窗口随机日下跌基线{baseline['down_prob']:g}%"
            stat = (f"近{YEARS}年{seg_label}同类信号后{HORIZON}个交易日{side}概率"
                    f"{stats['hit_prob']:g}%（{n}次样本，95%CI {stats['ci']}）{rand}。")
    if gold:
        ref = "历史表现不代表未来结果。"
    else:
        ref = "仅作风险提醒参考，请结合广度与自身仓位判断，不宜单独据此行动。"
    return rule + stat + (warn if stats.get("count") else "") + ref


# ======================================================================
# 编排入口
# ======================================================================

LONG_YEARS = 5  # 长窗口：银手指降级句与随机基线对比的主证据窗（研究卡实证窗）


def _index_tail() -> tuple[list[dict], datetime | None]:
    """腾讯日线带独立的实时行情时间。只把能跟末根 K 线对上的时刻用于收盘确认。"""
    try:
        response = requests.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": "sh000001,day,,,90,qfq"}, timeout=(2, 4))
        response.raise_for_status()
        source = response.json()["data"]["sh000001"]
        now = datetime.now(SHANGHAI)
        rows = {}
        for item in source.get("day") or source.get("qfqday") or []:
            try:
                day = datetime.strptime(item[0], "%Y-%m-%d").date()
                op, close, high, low = map(float, item[1:5])
            except (TypeError, ValueError, IndexError):
                continue
            if (day > now.date() or day.weekday() >= 5
                    or day == now.date() and (now.hour, now.minute) < (9, 30)):
                continue
            if not (0 < low <= min(op, close) <= max(op, close) <= high < math.inf):
                continue
            rows[day] = dict(date=day.isoformat(), open=op, close=close, low=low, high=high)
        series = [rows[d] for d in sorted(rows)[-90:]]
    except (requests.RequestException, ValueError, TypeError, IndexError, KeyError, AttributeError):
        logger.warning("腾讯上证指数行情不可用", exc_info=True)
        return [], None
    try:
        quote = source["qt"]["sh000001"]
        stamp = datetime.strptime(quote[30], "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
        if (quote[2] == "000001" and len(quote[30]) == 14 and stamp.date() == max(rows)
                and (stamp.hour, stamp.minute) >= (9, 30)
                and stamp <= now + timedelta(seconds=5)
                and math.isclose(float(quote[3]), series[-1]["close"], abs_tol=.01)):
            return series, stamp
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    return series, None


def index_preview() -> dict:
    """独立的只读预览，不生成信号和统计。"""
    series, stamp = _index_tail()
    if len(series) < 2:
        return {"status": "unavailable"}
    now = datetime.now(SHANGHAI)
    last = series[-1]["date"]
    live = not stamp or stamp.hour < PROVISIONAL_CUTOFF_HOUR or (
        last == now.date().isoformat() and now.hour < PROVISIONAL_CUTOFF_HOUR)
    return {"status": "index", "asOf": last, "intraday": live, "series": series}


def _extend_index(df, tail, now):
    """只拼接与新浪历史相交、前收一致的增量，保留历史精度及原有回测窗口。"""
    series, stamp = tail
    today = now.date().isoformat()
    if df.empty or not series or series[-1]["date"] > today:
        return df, None, False
    anchor = df.iloc[-1]
    last = anchor.date.date().isoformat()
    if series[-1]["date"] <= last:
        return df, None, False
    overlap = next((r for r in series if r["date"] == last), None)
    if not overlap or not math.isclose(float(anchor.close), overlap["close"], abs_tol=.02):
        logger.warning("腾讯上证指数与历史末日 %s 不匹配，保留原日线", last)
        return df, None, False
    extra = pd.DataFrame([r for r in series if r["date"] > last])
    extra["date"] = pd.to_datetime(extra["date"])
    return pd.concat([df, extra], ignore_index=True), stamp, True


def _load_force() -> dict[str, float]:
    """直接读取 AKShare 原大盘接口的 f57，兼容不再导出 stock_market_fund_flow 的版本。"""
    force_map: dict[str, float] = {}
    try:
        response = requests.get(
            "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get",
            params={"lmt": 0, "klt": 101, "secid": "1.000001", "secid2": "0.399001",
                    "fields1": "f1,f2,f3,f7", "fields2": ",".join(f"f{i}" for i in range(51, 66))},
            headers={"Referer": "https://data.eastmoney.com/zjlx/dpzjlx.html", "User-Agent": "Mozilla/5.0"},
            timeout=(2, 6))
        response.raise_for_status()
        for line in response.json()["data"]["klines"]:
            fields = str(line).split(",")
            if len(fields) != 15:
                continue
            try:
                day = datetime.strptime(fields[0], "%Y-%m-%d").date().isoformat()
                ratio = float(fields[6])
                if -100 <= ratio <= 100:
                    force_map[day] = ratio
            except ValueError:
                continue
        if not force_map:
            logger.warning("东财大盘资金流未返回有效净占比，机构力道留空")
    except Exception as exc:  # noqa: BLE001  资金流失败不阻塞（降级双确认）
        logger.warning("东财大盘资金流拉取失败，机构力道留空(前端降级): %s", exc)

    return force_map


_HISTORY = None


def _index_history(started):
    """复用进程内已收盘的长历史，盘中仍每次独立取腾讯报价。"""
    import akshare as ak

    global _HISTORY
    get_index = getattr(ak, "index_zh_daily_sina", None) or ak.stock_zh_index_daily
    cached = _HISTORY
    if cached and cached[0] is get_index:
        _, fetched, frame = cached
        # 15:00 后未取到当日日线时要继续检查新浪，不能让盘中缓存掩盖新收盘价。
        current = started.hour < PROVISIONAL_CUTOFF_HOUR or frame.iloc[-1].date.date() == started.date()
        if current and fetched.date() == started.date() and timedelta(0) <= started - fetched < timedelta(minutes=30):
            return frame
    try:
        history = get_index(symbol="sh000001")
    except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
        # 网络瞬断时，优先沿用最近一次完整历史，首次加载仅重试一次。
        if cached and cached[0] is get_index and timedelta(0) <= started - cached[1] < timedelta(days=1):
            return cached[2]
        history = get_index(symbol="sh000001")
    df = history[["date", "open", "close", "high", "low"]].copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df[df.date <= pd.Timestamp(started.date())].sort_values(
        "date", kind="stable").drop_duplicates("date", keep="last")
    # 不能复用今天盘中尚会变化的行，或长时间缺报的数据。
    if len(df) >= 120:
        age = (started.date() - df.iloc[-1].date.date()).days
        settled = 0 < age <= 3 or (age == 0 and started.hour >= PROVISIONAL_CUTOFF_HOUR)
        closes = df["close"].astype(float)
        if settled and closes.gt(0).all() and closes.map(math.isfinite).all():
            _HISTORY = (get_index, started, df)
    return df


def compute_sentiment() -> dict:
    started = datetime.now(SHANGHAI)
    with ThreadPoolExecutor(max_workers=2) as pool:
        # 新浪长历史通常盘后才有当天这根。并行请求短日线和资金流。
        future = pool.submit(_load_force)
        tail = pool.submit(_index_tail)
        df = _index_history(started)
        df, tick, extended = _extend_index(df, tail.result(), started)
        dates = df["date"].dt.strftime("%Y-%m-%d").tolist()
        breadth = update_breadth(dates)
        force_map = future.result()

    # 15:00 后如果只拿到了盘中报价，仍画出最新价，但不让它进入回测或发出信号。
    pending_close = extended and (not tick or tick.hour < PROVISIONAL_CUTOFF_HOUR)
    payload = _compute_core(df, breadth, force_map, now=started, include_long=True,
                            pending_close=pending_close)
    payload["indexSource"] = "tencent" if extended else "sina"
    payload["indexTime"] = tick.isoformat() if tick else None
    earlier_day = payload["asOf"] != started.date().isoformat()
    awaiting_close = payload["intraday"] and (earlier_day or started.hour >= PROVISIONAL_CUTOFF_HOUR)
    payload["indexPending"] = awaiting_close or (
        earlier_day and started.weekday() < 5 and (started.hour, started.minute) >= (9, 30))
    # 数据覆盖统计使用已收盘的整个窗口（包括尚未满 20 天的交易日），只说明数据来源。
    bt = payload["backtest"]
    daily = breadth.get("daily", {})
    for window in (bt, bt["long"]):
        closed = [d for d in dates if window["sample_start"] <= d <= bt["sample_end"]]
        window["coverage"] = {
            "days": len(closed),
            "breadthDays": sum(_valid_ratio(daily.get(d)) for d in closed),
            "forceDays": sum(d in force_map and math.isfinite(force_map[d]) for d in closed),
        }
    payload["generatedAt"] = started.isoformat()
    return payload


def refresh_after_seconds(payload, now=None) -> int:
    """同一上海时间到期点供服务端缓存和浏览器使用，避免命中旧缓存后再等一整轮。"""
    now = now or datetime.now(SHANGHAI)
    now = now.astimezone(SHANGHAI) if now.tzinfo else now.replace(tzinfo=SHANGHAI)
    try:
        stamp = datetime.fromisoformat(payload["generatedAt"]).astimezone(SHANGHAI)
    except (KeyError, TypeError, ValueError):
        return 0
    if stamp.date() != now.date() or stamp > now:
        return 0
    if "backtest" in payload and (not (payload.get("backtest") or {}).get("coverage")
                                  or "indexSource" not in payload):
        return 0  # 旧版本磁盘快照只可作预览。
    midnight = stamp.replace(hour=0, minute=0, second=0, microsecond=0)
    expiry = midnight + timedelta(days=1)
    if stamp.weekday() < 5:
        opening = midnight.replace(hour=9, minute=30)
        afternoon = midnight.replace(hour=13)
        close = midnight.replace(hour=PROVISIONAL_CUTOFF_HOUR)
        if stamp < opening:
            expiry = opening
        elif stamp < midnight.replace(hour=11, minute=31):
            expiry = stamp + timedelta(seconds=60)
        elif stamp < afternoon:
            expiry = min(afternoon, stamp + timedelta(minutes=5)) if payload.get("indexPending") else afternoon
        elif stamp < close:
            expiry = min(stamp + timedelta(seconds=60), close)
        # 收盘刚过，资金流可能继续修订。腾讯补点也要等长历史追上后再缓存到次日。
        elif (stamp.hour == PROVISIONAL_CUTOFF_HOUR
              or payload.get("asOf") != stamp.date().isoformat() or payload.get("intraday")
              or payload.get("breadth", {}).get("status") in ("stale", "unavailable")
              or payload.get("forcePending") or payload.get("forceSource") == "none"):
            expiry = min(stamp + timedelta(minutes=5), expiry)
        elif payload.get("indexSource") == "tencent":
            expiry = min(stamp + timedelta(minutes=30), expiry)
    if payload.get("intraday") and payload.get("indexPending"):
        expiry = min(expiry, stamp + timedelta(minutes=5))
    return max(0, math.ceil((expiry - now).total_seconds()))


def snapshot_fresh(payload, now=None):
    return refresh_after_seconds(payload, now) > 0


CACHE_KEY = "market_sentiment_v2"


def compute_sentiment_cached() -> dict:
    from app.services import quant_scan as qs
    payload = compute_sentiment()
    # 上游偶发超时或旧报价不能把进程和磁盘上较新的行情覆盖掉。
    path = qs.DATA_DIR / f"quant_scan_{CACHE_KEY}.json"
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    if isinstance(previous, dict) and previous.get("indexSource") and previous.get("series"):
        last = previous.get("asOf")
        older_day = isinstance(last, str) and payload["asOf"] < last
        older_tick = (last == payload["asOf"] and payload["intraday"] and (
            not previous.get("intraday") or (previous.get("indexTime") or "") > (payload["indexTime"] or "")))
        if older_day or older_tick:
            raise RuntimeError("本次指数报价早于已保存的行情，保留上次数据，稍后重试")
    qs._save_cache(CACHE_KEY, payload)
    return payload
