"""量化信号中心服务。

把 app/quant 模块的四大能力包装成 Web 可直接消费的 JSON 扫描结果：

- 策略信号扫描：突破回踩 / 均值回归 / 主力吸筹（引擎来自 STRATEGY_REGISTRY）
- 趋势过滤：强趋势 / 超卖 两种模式（TrendFilter；宽松模式 2026-11-17 应用户要求从扫描入口移除，引擎内部 filter_mode_* 仍用 loose 作策略预筛默认）
- 箱体检测：箱体参数、价格位置、质量评分（BoxDetector）
- 筹码分布：池扫描评分排名 + 单股分布明细（ChipDistributionAnalyzer）

缓存策略：当日有效，落盘 data/quant_scan_*.json；refresh=True 强制重扫。
与网站共用同一份 STOCK 股票池（去重后约 30 只），行情走 load_real_data
的内存 + 磁盘双级缓存，重复扫描很快。
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from app.quant.config import STOCK_LIST, StrategyConfig
from app.quant.data import load_real_data
from app.quant.strategies import STRATEGY_REGISTRY
from app.quant.utils import BoxDetector, ChipDistributionAnalyzer, TrendFilter
from app.services import overview_market
from app.services.chip_shift import compare_chips, unavailable

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

#: 吸筹策略引擎需要 60 分钟K线，其余策略用日线（与 CLI / 回测入口一致）
_TIMEFRAME_BY_STRATEGY = {"accumulation": "60m"}

#: 信号只保留最近 N 个自然日（全历史信号对网页没有意义）
SIGNAL_LOOKBACK_DAYS = 30

#: 3.4G 小内存主机安全线：workers≤4（原 8 线程×2 并发扫描曾把磁盘 IO 打满，
#: 叠加每连接 WAL PRAGMA 抢锁导致 2026-11-13 全站超时）。网络取数为主，4 足够。
MAX_WORKERS = 4

#: 全市场模式：新浪全A快照按成交额粗筛的候选数量上限（3.4G 主机安全线）
FULL_MARKET_LIMIT = 300


# ----------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------

def _pool() -> list[dict]:
    """统一股票池（去重，配置里 688017 出现两次）。"""
    seen, pool = set(), []
    for s in STOCK_LIST:
        if s["symbol"] in seen:
            continue
        seen.add(s["symbol"])
        pool.append(s)
    return pool


def _market_candidates(limit: int | None = None) -> list[dict]:
    """全市场粗筛候选池：新浪全A实时快照按成交额降序取前 N。

    过滤：剔 ST/退市（名称含 ST 或 退）、只留 60/00/30/68 前缀（排除北交所）。
    端点已在服务器实测可达（须带 Referer）。失败时返回空列表由调用方降级。
    """
    import requests

    limit = limit or FULL_MARKET_LIMIT

    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/"
           "json_v2.php/Market_Center.getHQNodeData")
    out: list[dict] = []
    seen: set[str] = set()
    page = 1
    try:
        while len(out) < limit:
            resp = requests.get(url, params={
                "page": page, "num": 100, "sort": "amount", "asc": 0,
                "node": "hs_a", "symbol": "", "_s": "r_ma",
            }, headers={"Referer": "https://finance.sina.com.cn"}, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            if not data:
                break
            for it in data:
                code = str(it.get("code", ""))
                name = str(it.get("name", ""))
                if not code.startswith(("60", "00", "30", "68")):
                    continue
                if "ST" in name.upper() or "退" in name:
                    continue
                if code in seen:
                    continue
                seen.add(code)
                out.append({"symbol": code, "name": name})
                if len(out) >= limit:
                    break
            page += 1
            if page > 60:
                break
    except Exception:
        return out  # 部分成功也返回已有候选
    return out


def _resolve_pool(full: bool) -> tuple[list[dict], str]:
    """按开关选择扫描池。全市场粗筛失败时降级回 30 只池（scope 如实返回）。"""
    if not full:
        return _pool(), "pool"
    cands = _market_candidates()
    if not cands:
        return _pool(), "pool"
    return cands, "market"


def _free_mem_cache(symbol: str, timeframe: str = "1d",
                    start_date: str = "20240101") -> None:
    """全市场扫描时逐票释放内存缓存（磁盘缓存保留），防止 3.4G 主机被打爆。"""
    from app.quant.data.cache import _DATA_CACHE
    _DATA_CACHE.pop(f"stock_{symbol}_{timeframe}_{start_date}", None)


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _native(obj):
    """递归把 numpy 类型转成 Python 原生类型（FastAPI/JSON 序列化要求）。"""
    if isinstance(obj, dict):
        return {k: _native(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_native(v) for v in obj]
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        return float(obj) if np.isfinite(obj) else None
    if isinstance(obj, np.ndarray):
        return _native(obj.tolist())
    return obj


def _load_cache(key: str) -> dict | None:
    file = DATA_DIR / f"quant_scan_{key}.json"
    if not file.exists():
        return None
    try:
        cached = json.loads(file.read_text(encoding="utf-8"))
        if cached.get("asOf") == _today():
            return cached
    except Exception as exc:
        # 扫描结果缓存损坏静默 → 结果缺票不可见（审计 P2-5）
        logger.warning("quant_scan 缓存读取失败 %s: %s", key, exc)
    return None


def today_cache(key: str) -> dict | None:
    """公开的当日磁盘缓存读取（供 quant_jobs 任务层复用）。"""
    return _load_cache(key)


def invalidate_pool_cache() -> None:
    """清除股票池标的的当日 K 线内存+磁盘缓存（1d 与 60m）。

    磁盘缓存按日期目录组织，只删当天目录 → 收盘后预热任务借此强制
    重新拉取定稿数据，避免吃盘中快照。全市场候选不清（太重，按需手动刷）。
    """
    import os

    from app.quant.data.cache import CACHE_DIR, _DATA_CACHE

    today = datetime.now().strftime("%Y%m%d")
    for s in _pool():
        sym = s["symbol"]
        for tf in ("1d", "60m"):
            key = f"stock_{sym}_{tf}_20240101"
            _DATA_CACHE.pop(key, None)
            try:
                os.remove(os.path.join(CACHE_DIR, today, f"{key}.pkl"))
            except OSError as exc:
                # 删除失败=盘中快照缓存未清干净，预热结果可能吃旧数据
                logger.warning("失效缓存删除失败 %s: %s", key, exc)


def _save_cache(key: str, payload: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / f"quant_scan_{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as exc:
        logger.warning("quant_scan 结果落盘失败 %s: %s", key, exc)  # 落盘失败不影响返回


def _fetch_daily(symbol: str) -> pd.DataFrame:
    return load_real_data(symbol=symbol, start_date="20240101", verbose=False)


# ----------------------------------------------------------------------
# 1. 策略信号扫描
# ----------------------------------------------------------------------

def _signal_evidence(strategy: str, row: dict, close: float,
                     cfg: StrategyConfig) -> list[dict]:
    """把本次触发值与实际规则阈值并排返回，不在前端另造一套口径。"""
    if strategy == "breakout":
        return [
            {"label": "收盘价", "value": close, "rule": "突破后回踩箱顶附近"},
            {"label": "箱顶 / 箱底", "value": f"{row.get('box_high', '—')} / {row.get('box_low', '—')}",
             "rule": f"{cfg.box_bars} 根箱体；突破阈值 {cfg.breakout_pct:.1%}"},
            {"label": "箱体宽度", "value": row.get("box_width"),
             "rule": f"不超过 {cfg.max_box_width:.1f}%"},
            {"label": "回踩允许区间", "value": "-5% ~ 突破波幅的 50%",
             "rule": f"pullback_limit={cfg.pullback_limit:.2f}"},
            {"label": "放量阈值", "value": f"突破日 ≥ {cfg.vol_ma_window} 日均量 × {cfg.vol_ratio}",
             "rule": "OBV 创新高，且 OBV > MA10 / MA30"},
        ]
    if strategy == "mean_reversion":
        return [
            {"label": "RSI", "value": row.get("rsi"), "rule": f"< {cfg.rsi_oversold}"},
            {"label": "均线支撑", "value": row.get("ma_support"),
             "rule": f"价格距 MA120 或 MA250 不超过 {cfg.ma_deviation:.0%}"},
            {"label": "MACD", "value": row.get("macd"),
             "rule": f"{cfg.macd_divergence_days} 日窗口价格新低、MACD 未新低"},
        ]
    if strategy == "accumulation":
        return [
            {"label": "吸筹评分", "value": row.get("score"), "rule": f"≥ {cfg.acc_min_score}"},
            {"label": "收盘 / MA20", "value": f"{close} / {row.get('ma20', '—')}",
             "rule": "60 分钟收盘价 > MA20"},
            {"label": "量比", "value": row.get("vol_ratio"),
             "rule": f"60 分钟成交量 > MA20 量 × {cfg.acc_volume_ratio}"},
            {"label": "筹码校验", "value": "数据异常，未通过筹码门控" if row.get("data_error") else "已执行",
             "rule": "异常不作为正常通过"},
        ]
    if strategy == "ma_cross":
        def metric(key):
            return row[key] if row.get(key) is not None else "—"

        return [
            {"label": "快线 / 慢线", "value": row.get("ma"),
             "rule": f"vol60={metric('vol60')}，ER120={metric('er120')} 自适应分档"},
            {"label": "本次均线值", "value": f"{row.get('fast_value', '—')} / {row.get('slow_value', '—')}",
             "rule": "金叉：快线上穿慢线；死叉：快线下穿慢线"},
            {"label": "前一根均线值", "value": f"{metric('prev_fast')} / {metric('prev_slow')}",
             "rule": "同一标的使用固定分档参数，不逐日换线"},
        ]
    return []


def _historical_samples(frame: pd.DataFrame, current_date, side) -> dict:
    """同一标的、同一规则、同一方向的历史信号样本，不含本次。"""
    history = frame[frame["date"] < current_date]
    if side and "side" in history.columns:
        history = history[history["side"] == side]
    dates = pd.to_datetime(history["date"]) if not history.empty else []
    return {
        "count": int(len(history)),
        "start": str(min(dates))[:10] if len(history) else None,
        "end": str(max(dates))[:10] if len(history) else None,
        "note": "同一标的、同一规则的历史触发次数，不代表收益统计；少于 10 次仅供方向参考",
    }


def _signal_row(stock: dict, strategy: str, cfg: StrategyConfig,
                history: pd.DataFrame, row: pd.Series) -> dict:
    """单项扫描与综合扫描共用触发值、历史方向样本和同规则回测入口。"""
    meta = {
        k: (None if pd.isna(v) else v)
        for k, v in row.to_dict().items()
        if k not in ("date", "symbol", "close", "strategy")
    }
    close = round(float(row["close"]), 2)
    return {
        "date": str(row["date"])[:10],
        "symbol": stock["symbol"],
        "name": stock["name"],
        "close": close,
        "metadata": meta,
        "evidence": _signal_evidence(strategy, meta, close, cfg),
        "historicalSamples": _historical_samples(history, row["date"], meta.get("side")),
        "backtestEligible": strategy in {"breakout", "mean_reversion", "ma_cross"},
    }


def scan_signals(strategy: str, refresh: bool = False, full: bool = False) -> dict:
    """扫描指定策略在池/全市场的近期信号。

    返回:
        dict: asOf / strategy / strategyName / signals[] / failures[] / total / scope / poolSize
    """
    engine_cls = STRATEGY_REGISTRY.get(strategy)
    if engine_cls is None:
        raise ValueError(
            f"未知策略: {strategy}，可选: {list(STRATEGY_REGISTRY.keys())}"
        )

    scope = "market" if full else "pool"
    cache_key = f"signals_{strategy}_{scope}"
    if not refresh:
        cached = _load_cache(cache_key)
        if cached:
            return cached

    cfg = StrategyConfig(signal_timeframe="1d")
    engine = engine_cls(cfg)
    timeframe = _TIMEFRAME_BY_STRATEGY.get(strategy, "1d")
    pool, scope = _resolve_pool(full)
    cutoff = pd.Timestamp.now() - pd.Timedelta(days=SIGNAL_LOOKBACK_DAYS)

    rows: list[dict] = []
    failures: list[dict] = []

    def work(stock: dict):
        symbol = stock["symbol"]
        df = load_real_data(
            symbol=symbol, start_date="20240101",
            timeframe=timeframe, verbose=False,
        )
        if df is None or df.empty:
            return symbol, None
        return symbol, engine.scan_signals(df.copy(), symbol=symbol, debug=False)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(work, s): s for s in pool}
        for future in as_completed(futures):
            stock = futures[future]
            symbol = stock["symbol"]
            try:
                _, frame = future.result()
            except Exception as exc:
                failures.append({"symbol": symbol, "reason": str(exc)})
                continue
            if frame is not None and not frame.is_empty():
                recent = frame.df[frame.df["date"] >= cutoff]
                # 同一标的只采纳最新时间的信号，历史信号不再重复刷屏
                if not recent.empty:
                    recent = recent[recent["date"] == recent["date"].max()]
                for _, row in recent.iterrows():
                    rows.append(_signal_row(stock, strategy, cfg, frame.df, row))
            if scope == "market":
                _free_mem_cache(symbol, timeframe)

    rows.sort(key=lambda r: (r["date"], r["metadata"].get("score") or 0),
              reverse=True)
    if scope == "market":
        rows = rows[:200]  # 全市场结果截断，页面展示 top
    # 筹码数据异常透传（审计 t_edf48869 P0-3）：行级标记在
    # signals[].metadata.data_error（True=该信号未经筹码门控校验），
    # 此处汇总计数供前端展示"数据异常"数量，与正常"通过"区分。
    data_error_count = sum(1 for r in rows if r["metadata"].get("data_error"))
    payload = _native({
        "asOf": _today(),
        "fetchedAt": _now(),
        "strategy": strategy,
        "strategyName": engine.name,
        "lookbackDays": SIGNAL_LOOKBACK_DAYS,
        "scope": scope,
        "poolSize": len(pool),
        "signals": rows,
        "failures": failures,
        "dataErrors": data_error_count,
        "total": len(rows),
    })
    _save_cache(cache_key, payload)
    return payload


def list_strategies() -> list[dict]:
    """列出 Web 端可扫描的策略（含中文名）。"""
    cfg = StrategyConfig()
    result = []
    for key, cls in STRATEGY_REGISTRY.items():
        result.append({
            "key": key,
            "name": cls(cfg).name,
            "timeframe": _TIMEFRAME_BY_STRATEGY.get(key, "1d"),
        })
    return result


# ----------------------------------------------------------------------
# 2. 趋势过滤
# ----------------------------------------------------------------------

_TREND_MODES = {"strong", "oversold"}


def scan_trend(mode: str = "strong", refresh: bool = False, full: bool = False) -> dict:
    """池/全市场趋势过滤，返回每只股票的逐项判定。"""
    if mode not in _TREND_MODES:
        raise ValueError(f"未知模式: {mode}，可选: {sorted(_TREND_MODES)}")

    scope = "market" if full else "pool"
    cache_key = f"trend_{mode}_{scope}"
    if not refresh:
        cached = _load_cache(cache_key)
        if cached:
            return cached

    tf = TrendFilter(StrategyConfig())
    pool, scope = _resolve_pool(full)

    def work(stock: dict):
        df = _fetch_daily(stock["symbol"])
        if df is None or df.empty:
            return stock, None
        return stock, tf.filter_stock(df, mode=mode)

    rows: list[dict] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(work, s): s for s in pool}
        for future in as_completed(futures):
            stock, result = future.result()
            if result is None:
                failures.append(stock["symbol"])
            else:
                rows.append({
                    "symbol": stock["symbol"],
                    "name": stock["name"],
                    "pass": result["pass"],
                    "ma_bullish": result["ma_bullish"],
                    "ma20_up": result["ma20_up"],
                    "near_high": result["near_high"],
                    "vol_ok": result["vol_ok"],
                    "detail": result["detail"],
                    "reasons": result["reasons"],
                })
            if scope == "market":
                _free_mem_cache(stock["symbol"])

    rows.sort(key=lambda r: (not r["pass"], r["symbol"]))
    passed = [r for r in rows if r["pass"]]
    if scope == "market":
        rows = rows[:200]      # 通过项排前面后截断，保留可读的 top
        passed = [r for r in passed[:200]]
    payload = _native({
        "asOf": _today(),
        "fetchedAt": _now(),
        "mode": mode,
        "scope": scope,
        "poolSize": len(pool),
        "stocks": rows,
        "passed": [{"symbol": r["symbol"], "name": r["name"]} for r in passed],
        "passedCount": len(passed),
        "failures": failures,
    })
    _save_cache(cache_key, payload)
    return payload


# ----------------------------------------------------------------------
# 3. 箱体检测
# ----------------------------------------------------------------------

def scan_box(refresh: bool = False, full: bool = False) -> dict:
    """池/全市场箱体检测，返回处于箱体的股票及箱体参数。"""
    scope = "market" if full else "pool"
    cache_key = f"box_{scope}"
    if not refresh:
        cached = _load_cache(cache_key)
        if cached:
            return cached

    detector = BoxDetector(StrategyConfig(signal_timeframe="1d"))
    pool, scope = _resolve_pool(full)

    def work(stock: dict):
        df = _fetch_daily(stock["symbol"])
        if df is None or df.empty:
            return None
        info = detector.detect_box(df)
        if not info.get("has_box"):
            return None
        info["symbol"] = stock["symbol"]
        info["name"] = stock["name"]
        return info

    box_stocks: list[dict] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(work, s): s for s in pool}
        for future in as_completed(futures):
            stock = futures[future]
            try:
                info = future.result()
            except Exception:
                failures.append(stock["symbol"])
                info = None
            if info:
                box_stocks.append(info)
            if scope == "market":
                _free_mem_cache(stock["symbol"])

    box_stocks.sort(key=lambda r: (r.get("aspect_ratio", 0), r["quality_score"]), reverse=True)
    if scope == "market":
        box_stocks = box_stocks[:200]
    payload = _native({
        "asOf": _today(),
        "fetchedAt": _now(),
        "boxBars": detector.box_bars,
        "scope": scope,
        "poolSize": len(pool),
        "stocks": box_stocks,
        "total": len(box_stocks),
        "failures": failures,
    })
    _save_cache(cache_key, payload)
    return payload


# ----------------------------------------------------------------------
# 综合扫描。每只标的共享一份日线，不做二次行情请求。
# ----------------------------------------------------------------------

def _overview_bars(raw: pd.DataFrame | None, end: pd.Timestamp, *, intraday: bool = False):
    """校正交易日顺序、重复时间和时区，保留行情缓存原样。"""
    kind = "60 分钟" if intraday else "日线"
    if raw is None or raw.empty:
        return None, f"缺少{kind}行情"
    try:
        dates = raw["date"]
        if not pd.api.types.is_datetime64_any_dtype(dates):
            dates = pd.to_datetime(dates)
        if dates.dt.tz is not None:
            dates = dates.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
        days = dates.dt.normalize()
        if intraday and dates.eq(days).all():
            return None, "缺少 60 分钟时间戳"
        if not intraday:
            dates = days
        frame = raw.assign(date=dates)
        if dates.isna().any():
            return None, f"{kind}行情日期异常"
        if not dates.is_monotonic_increasing or not dates.is_unique:
            frame = frame.sort_values("date", kind="stable").drop_duplicates("date", keep="last")
        if frame["date"].iat[-1] >= end:
            frame = frame.loc[frame["date"] < end].copy()
            if frame.empty:
                return None, f"缺少{kind}行情"
        fields = ["open", "high", "low", "close", "volume"]
        for key in fields:
            if not pd.api.types.is_numeric_dtype(frame[key]):
                frame[key] = pd.to_numeric(frame[key])
        quotes = frame[fields].to_numpy(dtype=float)
        if not np.isfinite(quotes).all() or (quotes[:, :4] <= 0).any() or (quotes[:, 4] < 0).any():
            return None, f"{kind}行情异常"
        return frame, None
    except (KeyError, TypeError, ValueError):
        return None, f"{kind}行情格式错误"


class OverviewEvaluator:
    """一行同时保留三个独立判断。缺数或计算失败与正常未命中分开返回。"""

    def __init__(self, strategy: str, mode: str):
        if strategy not in STRATEGY_REGISTRY or mode not in _TREND_MODES:
            raise ValueError("未知策略或趋势模式")
        self.strategy, self.mode = strategy, mode
        self.cfg = StrategyConfig(signal_timeframe="1d")
        self.trend = TrendFilter(StrategyConfig())
        self.box = BoxDetector(self.cfg)
        self.chips = ChipDistributionAnalyzer(self.cfg)
        self.intraday = _TIMEFRAME_BY_STRATEGY.get(strategy) == "60m"
        self.min_bars = {
            "breakout": self.cfg.box_bars + 11,
            "mean_reversion": max(self.cfg.ma_year_days, 250) + 1,
            "ma_cross": 40,
            "accumulation": max(50, self.cfg.acc_low_period + 10) + 1,
        }[strategy]
        # 一轮全市场任务可能跨过午夜，所有标的按同一上海自然日取近 30 日。
        self.end = pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None).normalize() + pd.Timedelta(days=1)
        self.cutoff = self.end - pd.Timedelta(days=SIGNAL_LOOKBACK_DAYS)

    def _signal(self, stock, frame):
        # 吸筹引擎含按票、日期缓存的筹码结果；逐票创建，使并发隔离且不累积全市场缓存。
        engine = STRATEGY_REGISTRY[self.strategy](self.cfg)
        # _overview_bars 已生成独立副本，且此时趋势和箱体计算已完成。
        signals = engine.scan_signals(frame, symbol=stock["symbol"], debug=False)
        if signals.is_empty():
            return None
        history = signals.df
        dates = history["date"]
        recent = history[(dates >= self.cutoff) & (dates < self.end)]
        if recent.empty:
            return None
        latest = recent.loc[recent["date"].idxmax()]
        row = _signal_row(stock, self.strategy, self.cfg, history, latest)
        if self.intraday:
            row["time"] = latest["date"].strftime("%H:%M")
        return row

    def evaluate(self, stock: dict, daily: pd.DataFrame | None,
                 intraday: pd.DataFrame | None = None) -> dict:
        identity = {"symbol": stock["symbol"], "name": stock["name"]}
        errors = {}
        row = dict(identity, date=None, price=None, signal=None, trend=None, box=None, errors=errors)
        bars, missing = _overview_bars(daily, self.end)
        if bars is None:
            errors.update(trend=missing, box=missing)
            row["chipShift"] = unavailable(missing)
        else:
            row["price"] = float(bars["close"].iat[-1])
            row["date"] = str(bars["date"].iat[-1])[:10]
            try:
                row["chipShift"] = compare_chips(bars, self.chips)[0]
            except Exception:
                logger.debug("综合扫描筹码比较异常 %s", stock["symbol"], exc_info=True)
                row["chipShift"] = unavailable("筹码比较失败")
            try:
                trend = self.trend.filter_stock(bars, mode=self.mode)
                if not trend["detail"]:
                    errors["trend"] = "趋势数据不足"
                else:
                    row["trend"] = {**identity, **trend}
            except Exception:
                logger.debug("综合扫描趋势计算异常 %s", stock["symbol"], exc_info=True)
                errors["trend"] = "趋势计算失败"
            try:
                if len(bars) < self.box.min_box_bars + 1:
                    errors["box"] = "箱体数据不足"
                else:
                    box = self.box.detect_box(bars)
                    if box["has_box"]:
                        row["box"] = {**identity, **box}
            except Exception:
                logger.debug("综合扫描箱体计算异常 %s", stock["symbol"], exc_info=True)
                errors["box"] = "箱体计算失败"
        if self.intraday:
            bars, missing = _overview_bars(intraday, self.end, intraday=True)
        if bars is None:
            errors["signal"] = missing
        elif len(bars) < self.min_bars:
            errors["signal"] = f"策略数据不足，至少需要 {self.min_bars} 根"
        else:
            try:
                row["signal"] = self._signal(identity, bars)
                if row["signal"] and row["signal"]["metadata"].get("data_error"):
                    errors["signal"] = "筹码数据异常，信号未通过校验"
            except Exception:
                logger.debug("综合扫描信号计算异常 %s", stock["symbol"], exc_info=True)
                errors["signal"] = "信号计算失败"
        return _native(row)


# ----------------------------------------------------------------------
# 4. 筹码分布
# ----------------------------------------------------------------------

def _chip_snapshot(df, analyzer):
    shift, pair = compare_chips(df, analyzer)
    # 缺换手时允许画原有的近似分布，但不生成迁移信号。
    if pair is None:
        prices, dist = analyzer.calc_chip_distribution(df)
        previous = None
    else:
        prices, previous, dist = pair
    if prices is None:
        raise ValueError("筹码分布计算失败（数据不足）")
    metrics = analyzer.calc_concentration(prices, dist)
    metrics["pass"] = analyzer._check_filter(metrics)
    return metrics, shift, prices, dist, previous


def _chip_daily(symbol, refresh=False):
    df = overview_market.load_bars(symbol, "1d", refresh)
    return _fetch_daily(symbol) if df.empty else df


def scan_chip(refresh: bool = False, full: bool = False) -> dict:
    """池/全市场筹码集中度扫描，按评分降序。"""
    scope = "market" if full else "pool"
    cache_key = f"chip_v2_{scope}"
    if not refresh:
        cached = _load_cache(cache_key)
        if cached:
            return cached

    pool, scope = _resolve_pool(full)
    analyzer = ChipDistributionAnalyzer(StrategyConfig())
    def work(stock):
        try:
            df = _chip_daily(stock["symbol"], refresh)
            if df is None or df.empty:
                return None
            metrics, shift, *_ = _chip_snapshot(df, analyzer)
            return {"symbol": stock["symbol"], "name": stock["name"], "close": df["close"].iat[-1],
                    "date": str(df["date"].iat[-1])[:10], "metrics": metrics, "chipShift": shift}
        except Exception:
            logger.debug("筹码分布计算失败 %s", stock["symbol"], exc_info=True)
            return None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        results = [r for r in executor.map(work, pool) if r is not None]
    results.sort(key=lambda r: (-r["metrics"]["score"], r["symbol"]))
    if scope == "market":
        # 全市场扫描后清掉本次加载的日线内存缓存（磁盘缓存保留）
        for s in pool:
            _free_mem_cache(s["symbol"])
        results = results[:200]
    payload = _native({
        "asOf": _today(),
        "fetchedAt": _now(),
        "scope": scope,
        "poolSize": len(pool),
        "stocks": results,
        "passedCount": sum(1 for r in results if r["metrics"]["pass"]),
    })
    _save_cache(cache_key, payload)
    return payload


def live_chip_detail(symbol: str) -> dict:
    return chip_detail(symbol, _chip_daily(symbol))


def chip_detail(symbol: str, df=None) -> dict:
    """单股筹码分布明细（用于网页画图）：分布曲线 + 指标 + 近期收盘。"""
    if df is None:
        df = _fetch_daily(symbol)
    if df is None or df.empty:
        raise ValueError(f"无法获取 {symbol} 的行情数据")

    analyzer = ChipDistributionAnalyzer(StrategyConfig())
    metrics, shift, prices, dist, prior_dist = _chip_snapshot(df, analyzer)

    # 同一价格坐标比较相邻两个交易日：价格走近旧峰不等于形成新峰。
    previous = None
    series = [(prices, dist)]
    if len(df) > 30:
        prior_df = df.iloc[:-1].copy()
        prior_prices = prices
        if prior_dist is None:
            prior_prices, prior_dist = analyzer.calc_chip_distribution(prior_df)
        if prior_prices is not None:
            prior_metrics = analyzer.calc_concentration(prior_prices, prior_dist) or {}
            previous = {
                "date": str(prior_df.iloc[-1]["date"])[:10],
                "close": round(float(prior_df.iloc[-1]["close"]), 2),
                "metrics": prior_metrics,
            }
            series.append((prior_prices, prior_dist))

    # 仅在绘图时合并相邻档，完整分布仍用于指标计算。两天共用价格网格，
    # 每个原始价位的权重均计入最近档，避免跳点采样漏掉峰值或损失筹码。
    grid = None
    if max(len(p) for p, _ in series) > 120:
        grid = np.linspace(min(p[0] for p, _ in series), max(p[-1] for p, _ in series), 120)
        boundaries = (grid[1:] + grid[:-1]) / 2

    def sample_distribution(price_values, dist_values):
        if grid is not None:
            indices = np.searchsorted(boundaries, price_values)
            dist_values = np.bincount(indices, weights=dist_values, minlength=len(grid))
            price_values = grid
        return [
            {"price": round(float(price), 6), "ratio": round(float(ratio) * 100, 6)}
            for price, ratio in zip(price_values, dist_values)
        ]

    sampled = sample_distribution(*series[0])
    if previous is not None:
        previous["distribution"] = sample_distribution(*series[1])

    recent = df.tail(60)[["date", "close"]]
    kline = [
        {"date": str(r["date"])[:10], "close": round(float(r["close"]), 2)}
        for _, r in recent.iterrows()
    ]

    return _native({
        "asOf": str(df.iloc[-1]["date"])[:10],
        "symbol": symbol,
        "close": round(float(df.iloc[-1]["close"]), 2),
        "metrics": metrics,
        "chipShift": shift,
        "distribution": sampled,
        "previous": previous,
        "recentClose": kline,
    })
