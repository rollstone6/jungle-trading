"""持仓工作台 - FastAPI 主应用"""
import os
import json
import math
import tempfile
import logging
import re
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from fastapi import FastAPI, Request, HTTPException, Depends, Body, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, StrictInt

from app.models.database import init_db, get_db
from app.services.market import (
    fetch_realtime_tencent, fetch_news_eastmoney, latest_completed_weekday,
)
from app.services import etf_flow, position_editor
from app.services.home_daily import SHANGHAI, apply_quotes, cached_day, refresh_positions
from app.services.portfolio import (
    get_account, get_all_positions, calc_position_metrics, calc_boundary_proximity,
    build_tech_pills,
    calc_risk, get_summary, calc_volatility_watch
)
from app.services.reports import get_available_dates, get_report
from app.services.regime import analyze_regime
# 量化策略统一股票池（与 app/quant 各策略共用同一份）
from app.quant.config import STOCK_LIST

# backtrader / zipline / vnpy 三个回测引擎均为重量级可选依赖，
# 改为在路由内懒加载，缺装时返回 503 而不是拖垮整个应用启动。

# --- 量化管线（DuckDB + VectorBT + APScheduler）---
from app.services import quant_pipeline as qp
from apscheduler.schedulers.asyncio import AsyncIOScheduler

_scheduler: AsyncIOScheduler | None = None
_lab_lock = asyncio.Lock()


async def _lab_pipeline_job():
    """交易日收盘后定时闭环：拉行情→DuckDB→VectorBT→落库。锁防与手动触发并发。"""
    if _lab_lock.locked():
        await asyncio.to_thread(qp.log_job, "scheduler", "skip", "pipeline already running")
        return
    async with _lab_lock:
        try:
            await qp.run_pipeline(trigger="scheduler")
        except Exception as exc:
            await asyncio.to_thread(qp.log_job, "scheduler", "error", f"{type(exc).__name__}: {exc}")


def _start_scheduler():
    global _scheduler
    if _scheduler is not None:
        return
    _scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    _scheduler.add_job(_lab_pipeline_job, "cron", day_of_week="mon-fri",
                       hour=15, minute=35, id="lab-pipeline",
                       coalesce=True, max_instances=1, misfire_grace_time=3600)
    _scheduler.add_job(_quant_warm_job, "cron", day_of_week="mon-fri",
                       hour=15, minute=45, id="quant-warm",
                       coalesce=True, max_instances=1, misfire_grace_time=3600)
    _scheduler.start()


async def _quant_warm_job():
    """交易日 15:45 预热信号中心股票池扫描：清当日K线缓存→重扫→写 ready。

    收盘定稿数据重算一次，用户之后打开信号中心直接命中缓存（秒出），
    不用在页面等几分钟冷扫。全市场模式太重，不进定时。
    """
    from app.services import quant_jobs, quant_scan as qs

    # 后台线程只做计算，缓存与手动扫描状态在同一事件循环内发布。
    loop = asyncio.get_running_loop()

    def compute_all():
        qs.invalidate_pool_cache()
        outs = []
        for strategy in ("breakout", "mean_reversion", "accumulation", "ma_cross"):
            key = f"signals_{strategy}_pool"
            p = qs.scan_signals(strategy, True, False)
            loop.call_soon_threadsafe(quant_jobs.prime, key, p)
            outs.append(f"{key}:{p.get('total')}")
        for key, fn in (("trend_strong_pool", lambda: qs.scan_trend("strong", True, False)),
                        ("box_pool", lambda: qs.scan_box(True, False)),
                        ("chip_v2_pool", lambda: qs.scan_chip(True, False))):
            p = fn()
            loop.call_soon_threadsafe(quant_jobs.prime, key, p)
            outs.append(f"{key}:{p.get('total', p.get('passedCount', len(p.get('stocks', []))))}")
        return " ".join(outs)

    try:
        summary = await asyncio.to_thread(compute_all)
        await asyncio.to_thread(qp.log_job, "quant-warm", "ok", summary)
    except Exception as exc:
        await asyncio.to_thread(qp.log_job, "quant-warm", "error", f"{type(exc).__name__}: {exc}")


def _scheduler_status() -> list[dict]:
    """APScheduler 任务状态（供实验室页 KPI 显示下次触发时间）。"""
    if _scheduler is None:
        return []
    out = []
    for j in _scheduler.get_jobs():
        nxt = j.next_run_time
        out.append({"id": j.id,
                    "next": nxt.strftime("%Y-%m-%d %H:%M") if nxt else None,
                    "trigger": str(j.trigger)})
    return out


def _load_backtest_engine(engine: str):
    """按引擎名懒加载回测模块，未安装时抛 503。"""
    try:
        if engine == "backtrader":
            from app.services.backtest import run_backtest, get_available_strategies
            return run_backtest, get_available_strategies
        if engine == "zipline":
            from app.services.zipline_backtest import run_zipline_backtest
            return run_zipline_backtest, None
        if engine == "vnpy":
            from app.services.vnpy_service import run_vnpy_backtest, get_vnpy_strategies
            return run_vnpy_backtest, get_vnpy_strategies
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"回测引擎 {engine} 未安装，请先执行: pip install -r requirements.txt ({exc.name})"
        )
    raise HTTPException(status_code=400, detail="不支持的回测引擎")

# Config
logger = logging.getLogger("app.main")

# 禁止空口令启动。
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
if not SITE_PASSWORD:
    raise RuntimeError(
        "SITE_PASSWORD 未配置：请在仓库根 .env 设置 SITE_PASSWORD 后再启动"
        "（空口令启动等于全站匿名开放）"
    )
BASE_DIR = Path(__file__).parent.parent

app = FastAPI(title="Jungle Genius Trading Desktop", openapi_url=None)
# 性能：gzip 压缩。首页 SSR ~285KB、app.js 80KB、styles.css 76KB 均为高重复
# 文本，压缩后传输量降 ~75%（弱网/手机流量收益明显）。min 1KB 以下不压。
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


class _CachedStatic(StaticFiles):
    """静态资源带内容版本戳（?v=xxx），更新=新 URL，可安全 immutable 长缓存。
    浏览器命中期内零回源（此前每次刷新都发 304 协商请求）。"""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        return resp


app.mount("/static", _CachedStatic(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
async def favicon():
    """浏览器自动请求的根路径 icon（免登录），SVG 直接回喂。"""
    data = (BASE_DIR / "static" / "favicon.svg").read_bytes()
    return Response(content=data, media_type="image/svg+xml")


from app.login import MANAGE, install_login
from app.site import install_site_routes

require_session, require_research = install_login(app, templates, lambda: SITE_PASSWORD)
install_site_routes(app, require_session)


@app.head("/", include_in_schema=False)
@app.head("/charts", include_in_schema=False)
@app.head("/backtest", include_in_schema=False)
@app.head(MANAGE, include_in_schema=False)
async def owner_page_head(request: Request, _session: None = Depends(require_session)):
    """只核验权限和参数，避免探活时刷新行情、更新持仓或读取账户数据。"""
    if request.url.path == "/charts":
        if code := request.query_params.get("code"):
            _check_chart_code(code)
        _check_chart_period(request.query_params.get("period", "1d"))
    response = Response(media_type="text/html")
    # 动态页面未渲染，不能把空响应长度声明成实际 GET 的长度。
    del response.headers["content-length"]
    return response


# --- Let's Encrypt 验证路由（无需密码） ---
from fastapi.responses import PlainTextResponse

# token 白名单正则（纵深防御，审计 P2-4）：Starlette 路由层已规范化拦截
# ../ 穿越（审计实测 404 不可利用），此处再收一层，杜绝未来改动绕过路由
# 规范化后 Path / 拼接读任意文件的可能。ACME token 字符集即 base64url。
_ACME_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")

@app.get("/.well-known/acme-challenge/{token}")
async def acme_challenge(token: str):
    if not _ACME_TOKEN_RE.match(token):
        raise HTTPException(status_code=404)
    certbot_path = Path("/var/www/certbot/.well-known/acme-challenge") / token
    if certbot_path.exists():
        return PlainTextResponse(certbot_path.read_text())
    raise HTTPException(status_code=404)


# --- Models ---
class ManualPosition(BaseModel):
    code: str
    quantity: StrictInt = 0
    cost_price: float = 0.0
    name: str = ""

class ManualAccount(BaseModel):
    principal: float
    total_asset: float


class ManualUpdate(BaseModel):
    revision: str | None = None
    account: ManualAccount | None = None
    positions: list[ManualPosition]


# --- Startup ---
@app.on_event("startup")
async def startup():
    init_db()
    # 不再自动种子旧默认持仓（2026-11-11 移除）：
    # 历史上误清空后重启会把硬编码旧持仓写回（"持仓又变回老旧内容"），
    # 现在持仓的增删改全部走首页「编辑持仓」弹窗，空表就是空仓。
    _start_scheduler()


# --- 量化实验室（DuckDB + VectorBT + APScheduler 闭环，2026-11-08 并入信号中心 tab） ---
@app.head("/lab", include_in_schema=False)
@app.get("/lab", include_in_schema=False)
async def lab_page(_session: None = Depends(require_session)):
    return RedirectResponse(url="/quant")


@app.get("/api/lab/db")
async def lab_db(_session: None = Depends(require_session)):
    info = await asyncio.to_thread(qp.db_overview)
    info["scheduler"] = _scheduler_status()
    return info


@app.get("/api/lab/result")
async def lab_result(_session: None = Depends(require_session)):
    data = await asyncio.to_thread(qp.load_result)
    if data is None:
        return {"ready": False}
    return {"ready": True, **data}


async def _json_object(request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "请提交有效的 JSON 对象。")
    if not isinstance(body, dict):
        raise HTTPException(400, "请提交有效的 JSON 对象。")
    return body


@app.post("/api/lab/run")
async def lab_run(request: Request, _session: None = Depends(require_session)):
    body = await _json_object(request)
    if body.get("mode", "adaptive") not in ("fixed", "adaptive"):
        raise HTTPException(400, "模式应为 fixed 或 adaptive。")
    adaptive = body.get("mode", "adaptive") == "adaptive"
    fast, slow = body.get("fast", qp.DEFAULT_FAST), body.get("slow", qp.DEFAULT_SLOW)
    if type(fast) is not int or type(slow) is not int or not 2 <= fast < slow <= 250:
        raise HTTPException(400, "快慢线应为整数，且满足 2 ≤ 快线 < 慢线 ≤ 250。")
    try:
        costs = qp.LabCosts.from_request(body.get("costs", {}))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if _lab_lock.locked():
        raise HTTPException(status_code=409, detail="已有管线在跑，请稍候")
    async with _lab_lock:
        try:
            payload = await qp.run_pipeline(fast, slow, trigger="manual", adaptive=adaptive, costs=costs)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"管线失败: {type(exc).__name__}: {exc}")
    return {"ok": True, "stocks": len(payload["stocks"]), "run_id": payload["run_id"],
            "failed": payload.get("failed", [])}


# --- Pages ---
def _check_chart_code(code: str) -> None:
    if not re.fullmatch(r"[0-9]{6}", code):
        raise HTTPException(status_code=400, detail="股票代码需为 6 位数字")


def _check_chart_period(period: str) -> None:
    if period not in ("1d", "60m", "120m"):
        raise HTTPException(400, "图表周期可选日 K、60 分钟或 120 分钟。")


def _position_bars(conn, code: str) -> list[dict] | None:
    row = conn.execute("SELECT kline_data FROM positions WHERE code=?", (code,)).fetchone()
    return json.loads(row["kline_data"] or "[]") if row else None


def position_kline_payload(klines: list[dict], minutes: list[dict] | None = None) -> dict:
    now = datetime.now(SHANGHAI)
    day = cached_day(klines, now)
    raw = str(klines[-1].get("date") or "") if klines else ""
    latest_date = day.isoformat() if day else raw if len(raw) == 5 else ""
    return {
        "kline": klines,
        "analysis": analyze_regime(klines, minutes),
        "latest_date": latest_date,
        "needs_refresh": day is None or day < latest_completed_weekday(now),
    }


@app.get("/charts", response_class=HTMLResponse)
async def position_charts(request: Request, code: str = "", name: str = "",
                          strategy: str = "", date: str = "", period: str = "1d",
                          _session: None = Depends(require_session)):
    _check_chart_period(period)
    if code:
        _check_chart_code(code)
    with closing(get_db()) as conn:
        positions = [dict(p) for p in conn.execute(
            "SELECT code, name FROM positions ORDER BY code").fetchall()]
        holding_codes = [p["code"] for p in positions]
        selected = next((p for p in positions if p["code"] == code), None)
        if selected is None and code:
            pool_name = next((s["name"] for s in STOCK_LIST if s["symbol"] == code), code)
            selected = {"code": code, "name": name.strip()[:40] or pool_name}
            positions.append(selected)
        elif selected is None:
            selected = positions[0] if positions else None
        bars = _position_bars(conn, selected["code"]) if selected and period == "1d" else None
    if period == "1d" and selected and bars is None:
        # 命中缓存直接出图。慢行情先发页面，后续请求复用正在进行的同一笔取数。
        try:
            bars = await asyncio.wait_for(_fetch_backtest_klines(selected["code"], "1d"), timeout=0.05)
        except asyncio.TimeoutError:
            pass
    chart_data = position_kline_payload(bars) if bars is not None else None
    eligible = strategy in {"breakout", "mean_reversion", "ma_cross"}
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "positions": positions,
            "holding_codes": holding_codes,
            "selected_position": selected,
            "chart_data": chart_data,
            "chart_period": period,
            "chart_strategy": strategy if eligible or strategy == "accumulation" else "",
            "chart_signal_date": date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else "",
            "chart_backtest_eligible": eligible,
            "charts_page": True,
        },
    )


# 分钟图只读，永不接入持仓日 K 写回或使用回测的 10 分钟缓存。
# 两个周期共用同一份小时行情。按上海整分钟切换缓存，不能将收线前的快照作为定稿。
_MINUTE_CHARTS: dict[str, tuple[datetime, dict]] = {}


async def _minute_chart(code: str, period: str, refresh: bool) -> dict:
    from app.services.chart_minutes import build_minute_chart
    from app.services.market import fetch_kline_sina_minute

    now = datetime.now(SHANGHAI)
    minute = now.replace(second=0, microsecond=0)

    async def load():
        hourly = await fetch_kline_sina_minute(code, scale=60)
        charts = {p: build_minute_chart(hourly, p, now) for p in ("60m", "120m")}
        if not charts["60m"]["kline"]:
            raise HTTPException(503, "暂未取得有效的分钟行情，请稍后重试。")
        if datetime.now(SHANGHAI).replace(second=0, microsecond=0) == minute:
            _MINUTE_CHARTS.pop(code, None)
            if len(_MINUTE_CHARTS) >= 16:
                _MINUTE_CHARTS.pop(next(iter(_MINUTE_CHARTS)))
            _MINUTE_CHARTS[code] = (minute, charts)
        return charts

    cached = _MINUTE_CHARTS.get(code)
    if not refresh and cached and cached[0] == minute:
        charts = cached[1]
    else:
        charts = await _shared_chart_request(("chart-hours", code, minute), load)
    result = charts[period]
    if not result["kline"]:
        raise HTTPException(404, "暂无可合成的 120 分钟行情，请切换到 60 分钟查看。")
    return {**result, "analysis": None}


@app.get("/api/charts/{code}/kline")
async def chart_kline(code: str, period: str = "1d", refresh: bool = False,
                      _session: None = Depends(require_session)):
    """信号或股票池带入的非持仓标的。与持仓刷新分开，绝不写入持仓。"""
    _check_chart_code(code)
    _check_chart_period(period)
    if period != "1d":
        return await _minute_chart(code, period, refresh)
    return position_kline_payload(await _fetch_backtest_klines(code, "1d"))


@app.get("/api/positions/{code}/kline")
async def position_kline(code: str, refresh: bool = False, period: str = "1d",
                         _session: None = Depends(require_session)):
    _check_chart_code(code)
    _check_chart_period(period)
    if period != "1d":
        with closing(get_db()) as conn:
            if not conn.execute("SELECT 1 FROM positions WHERE code=?", (code,)).fetchone():
                raise HTTPException(status_code=404, detail="该股票不在持仓中。")
        return await _minute_chart(code, period, refresh)
    with closing(get_db()) as conn:
        bars = _position_bars(conn, code)
    if bars is None:
        raise HTTPException(status_code=404, detail="该股票不在持仓中。")

    position = {"code": code, "kline": bars}
    payload = position_kline_payload(position["kline"])
    if not refresh or not payload["needs_refresh"]:
        return payload

    quotes = await fetch_realtime_tencent([code])
    await refresh_positions([position], quotes, datetime.now(SHANGHAI))
    updated = position_kline_payload(position["kline"])
    return updated | {"checked": updated["kline"] != payload["kline"]}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, _session: None = Depends(require_session)):
    account = get_account()
    positions = get_all_positions()

    codes = [p["code"] for p in positions]
    try:
        quotes = await fetch_realtime_tencent(codes)
    except Exception as exc:
        logger.warning("实时行情暂不可用，保留持仓快照 (%s)", type(exc).__name__)
        quotes = {}

    accepted = await asyncio.to_thread(apply_quotes, positions, quotes)
    now = datetime.now(SHANGHAI)
    # 报价可能晚到，但原始交易时间和成交量仍可用于补历史日 K。日 K 独立校验收盘日和缓存进度。
    await refresh_positions(positions, quotes, now)

    # 首次加载分批补公告。网络等待期间不持有数据库连接或写锁。
    missing = [p for p in positions if not p["news"]]
    if missing:
        slots = asyncio.Semaphore(4)

        async def get_news(p):
            async with slots:
                try:
                    p["news"] = await fetch_news_eastmoney(p["code"])
                except Exception as exc:
                    logger.warning("公告暂不可用 (%s)", type(exc).__name__)

        try:
            await asyncio.wait_for(asyncio.gather(*(get_news(p) for p in missing)), timeout=3)
        except asyncio.TimeoutError:
            logger.info("公告获取超时，先展示已有数据")
        with closing(get_db()) as conn, conn:
            conn.executemany("UPDATE positions SET news=? WHERE code=?",
                             [(json.dumps(p["news"]), p["code"]) for p in missing if p["news"]])

    # Calculate metrics
    positions = calc_position_metrics(positions, account)
    positions = calc_boundary_proximity(positions)
    positions = calc_volatility_watch(positions)
    positions = build_tech_pills(positions)
    positions = calc_risk(positions)
    summary = get_summary(positions, account)
    holdings = []
    for p in positions:
        # 行情列默认 0，正数现价表示已取得报价（含缓存价）；日涨跌 0 则是有效值。
        price = p["latest_price"] if p["latest_price"] > 0 else None
        valued = price is not None or p["quantity"] == 0
        # 总市值分母对列表所有股票相同。按未四舍五入的市值排序，避免展示精度造成假平局。
        weighted = valued and summary["total_market_value"] > 0
        holdings.append({**p,
            "list_price": price,
            "list_change": p["change_pct"] if price is not None else None,
            "list_weight": p["weight"] if weighted else None,
            "list_weight_rank": p["quantity"] * (price or 0) if weighted else None,
        })
    holdings.sort(key=lambda p: (p["list_weight_rank"] is None, -(p["list_weight_rank"] or 0), p["code"]))
    # 清单只需要排序次序，避免在 HTML 数据属性里传递持仓金额。
    ranks = {value: rank for rank, value in enumerate(sorted({
        p["list_weight_rank"] for p in holdings if p["list_weight_rank"] is not None
    }))}
    for p in holdings:
        p["list_weight_rank"] = ranks.get(p["list_weight_rank"])

    # 首屏只回答「今天有什么变化」：三组证据入口，不把缺数当 0，不直接给交易指令。
    # 缓存报价继续显示在清单里，但不能把上次的涨跌算成今天的新变化。
    today = now.strftime("%Y%m%d")
    current_codes = {code for code, quote in accepted.items()
                     if (quote.get("latest_price") or 0) > 0
                     and (quote.get("quote_time") or "").startswith(today)}
    changes = sorted(
        ({"code": p["code"], "name": p["name"], "change": p["list_change"],
          "quote_time": p.get("quote_time") or "行情时间未知"}
         for p in holdings if p["code"] in current_codes and p["quantity"] > 0
         and p["list_change"] is not None and abs(p["list_change"]) >= 3),
        key=lambda item: abs(item["change"]), reverse=True,
    )
    data_gaps = []
    for p in holdings:
        reasons = []
        if p["cost_missing"] and p["quantity"] > 0:
            reasons.append("尚未录入成本")
        if p["quantity"] > 0:
            if p["list_price"] is None:
                reasons.append("缺有效报价")
            elif p["code"] not in accepted:
                reasons.append("未取得新报价，显示上次行情")
        if p["quantity"] > 0 and not p.get("kline"):
            reasons.append("缺日 K，技术指标待补")
        if reasons:
            data_gaps.append({"code": p["code"], "name": p["name"],
                              "detail": "；".join(reasons),
                              "cost_missing": p["cost_missing"] and p["quantity"] > 0})
    risk_reviews = [
        {"code": p["code"], "name": p["name"], "detail": p["risk_summary"]}
        for p in holdings if p["risk_level"] == "高"
    ]

    # Get report info
    available_dates = get_available_dates()
    current_date = available_dates[0] if available_dates else ""

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "request": request,
            "holdings": holdings,
            "today_changes": changes,
            "data_gaps": data_gaps,
            "risk_reviews": risk_reviews,
            "available_dates": ",".join(available_dates),
            "current_date": current_date,
            "is_update_mode": request.query_params.get("update") == "1",
        }
    )


# --- API ---
@app.get("/api/etf-moneyflow")
async def api_etf_moneyflow(_session: None = Depends(require_session)):
    """ETF资金流：realtime=盘中主力净流入(新浪,3分钟缓存)，apply=当日申购净流入(交易所份额法,T+1)"""
    realtime = await etf_flow.fetch_realtime_main_flow()
    apply_data = etf_flow.get_cached()
    return {
        "items": realtime[:15],
        "apply": apply_data,
    }


@app.get("/api/positions/edit-data")
def position_edit_data(_session: None = Depends(require_session)):
    """仅在打开编辑器时读取账户、成本和股数，首页不预载这些值。"""
    return {
        **position_editor.snapshot(),
        "pool": [{"code": s["symbol"], "name": s["name"]} for s in STOCK_LIST],
    }


@app.post("/api/positions/manual")
async def update_manual(data: ManualUpdate, _session: None = Depends(require_session)):
    """手工更新持仓。版本核对和写入使用同一个事务，行情请求在事务外完成。"""
    codes = [pos.code for pos in data.positions]
    if not all(re.fullmatch(r"[0-9]{6}", code) for code in codes):
        raise HTTPException(status_code=400, detail="股票代码需为 6 位数字")
    if len(codes) != len(set(codes)):
        raise HTTPException(status_code=400, detail="持仓中有重复股票代码")
    if any(not 0 <= pos.quantity <= 2**53 - 1 or not math.isfinite(pos.cost_price)
           or pos.cost_price < 0 for pos in data.positions):
        raise HTTPException(400, "请填写有效的非负整数股数和非负成本价。")
    if data.account and not all(math.isfinite(v) for v in (data.account.principal, data.account.total_asset)):
        raise HTTPException(400, "账户数据应为有效数字。")
    if not data.revision:
        raise HTTPException(409, "编辑版本已过期，请刷新页面后重新编辑。")

    try:
        missing = await asyncio.to_thread(position_editor.names_needed, data)
        names = {}
        if missing:
            try:
                quotes = await fetch_realtime_tencent(missing)
                names = {code: q["name"] for code, q in quotes.items() if q.get("name")}
            except Exception as exc:
                logger.warning("新增标的名称查询暂不可用 (%s)", type(exc).__name__)
        added, updated, removed = await asyncio.to_thread(position_editor.save, data, names)
    except position_editor.EditConflict:
        raise HTTPException(409, "持仓或账户已在其他窗口更新。本次未保存，请重新打开编辑器核对。")

    def join(lst):
        return "、".join(lst[:5]) + (f" 等{len(lst)}只" if len(lst) > 5 else "")

    parts = []
    if added:
        parts.append(f"新增 {join(added)}")
    if updated:
        parts.append(f"修改 {join(updated)}")
    if removed:
        parts.append(f"移除 {join(removed)}")
    if not parts:
        parts.append("持仓未变化")
    return {"message": "，".join(parts) + "。正在刷新行情..."}


@app.get("/api/reports/strategies")
async def get_strategies(date: str, request: Request, _session: None = Depends(require_session)):
    """获取指定日期的AI策略报告"""
    report = get_report(date)
    if not report:
        raise HTTPException(status_code=404, detail="当天没有 AI 报告。")
    return report


# === 回测页面 ===

@app.get("/backtest", response_class=HTMLResponse)
async def backtest_page(request: Request, _session: None = Depends(require_session)):
    """回测页面"""
    # 选股器只要名称和代码，避免为每个选项解析 K 线、公告和风控记录。
    with closing(get_db()) as conn:
        positions = [dict(p) for p in conn.execute("SELECT code, name FROM positions ORDER BY code")]
    held_codes = {p["code"] for p in positions}
    # 量化股票池：与 app/quant 策略共用 STOCK_LIST，剔除已持仓的避免重复
    seen = set()
    quant_pool = []
    for s in STOCK_LIST:
        symbol = s["symbol"]
        if symbol in held_codes or symbol in seen:
            continue
        seen.add(symbol)
        quant_pool.append(s)
    pool_json = json.dumps(
        {
            "held": [{"code": p["code"], "name": p["name"]} for p in positions],
            "pool": [{"code": s["symbol"], "name": s["name"]} for s in quant_pool],
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")
    return templates.TemplateResponse(
        request,
        "backtest.html",
        {
            "request": request,
            "pool_json": pool_json,
        }
    )


# === 回测 API ===

_KLINE_CACHE: dict = {}  # (code, period) -> (ts, klines)  全量回测时同股多策略复用
_KLINE_TTL = 600  # 10 分钟
_KLINE_LIMIT = 192
_chart_requests: dict[tuple, asyncio.Task] = {}


async def _shared_chart_request(key: tuple, produce):
    """同一个进程和事件循环只执行一次相同的只读请求，不缓存错误或已完成结果。"""
    loop = asyncio.get_running_loop()
    key = (loop, *key)
    task = _chart_requests.get(key)
    if task is None:
        task = loop.create_task(produce())
        _chart_requests[key] = task

        def done(finished):
            _chart_requests.pop(key, None)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(done)
    # 页面推迟加载、切股或断开不会中止其他等待者。
    return await asyncio.shield(task)


async def _fetch_backtest_klines(code: str, period: str) -> list:
    """按周期获取回测用K线：日线约1.5年（550根）；分钟线走新浪源（60/30/15）"""
    # 统一去掉 sh/sz/bj 前缀，腾讯/新浪源均要求裸代码（如 601127）
    for p in ("sh", "sz", "bj"):
        if code.startswith(p):
            code = code[len(p):]
            break
    ck = (code, period)
    hit = _KLINE_CACHE.get(ck)
    if hit and 0 <= time.time() - hit[0] < _KLINE_TTL:
        return hit[1]
    return await _shared_chart_request(("bars", code, period), lambda: _load_bars(code, period))


async def _load_bars(code: str, period: str) -> list:
    if period == "1d":
        from app.services.market import fetch_kline_tencent, fetch_kline_sina_minute
        klines = await fetch_kline_tencent(code, days=550, full_date=True)
        if len(klines) < 30:
            # 腾讯 WAF 拦截/异常时回退新浪日线源（scale=240）
            klines = await fetch_kline_sina_minute(code, scale=240, datalen=550)
        if len(klines) < 30:
            # 两个实时源都失败时回退到持仓缓存
            with closing(get_db()) as conn:
                klines = _position_bars(conn, code) or []
    elif period in ("60m", "30m", "15m"):
        from app.services.market import fetch_kline_sina_minute
        klines = await fetch_kline_sina_minute(code, scale=int(period[:-1]))
    else:
        raise HTTPException(status_code=400, detail="不支持的周期，可选: 1d / 60m / 30m / 15m")

    if len(klines) < 30:
        raise HTTPException(status_code=404, detail="K线数据不足，至少需要30根")
    ck = (code, period)
    _KLINE_CACHE.pop(ck, None)
    if len(_KLINE_CACHE) >= _KLINE_LIMIT:
        _KLINE_CACHE.pop(next(iter(_KLINE_CACHE)))
    _KLINE_CACHE[ck] = (time.time(), klines)
    return klines


@app.get("/api/backtest/strategies")
def list_strategies(request: Request, _session: None = Depends(require_session)):
    """获取可用的回测策略"""
    # 仅列出已接入真实 K 线的策略。安装 vnpy 包并不代表已具备回测数据源。
    try:
        _, get_strategies = _load_backtest_engine("backtrader")
        strategies = get_strategies()
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        strategies = []  # 可选引擎缺失时，仍可使用不依赖它的信号同源回测。
    from app.services.signal_backtest import SUPPORTED_STRATEGIES, STRATEGY_LABELS
    strategies += [{
        "name": key,
        "display_name": STRATEGY_LABELS[key],
        "description": "复用信号中心同一策略、同一参数生成买入信号，次日开盘成交。",
        "category": "信号同源",
        "engine": "quant",
        "params": {},
    } for key in SUPPORTED_STRATEGIES]
    return strategies


def _backtest_market(data):
    code, period = data.get("code"), data.get("period", "1d")
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz|bj)?[0-9]{6}", code):
        raise HTTPException(400, "股票代码需为 6 位数字")
    if period not in ("1d", "15m", "30m", "60m"):
        raise HTTPException(400, "不支持的回测周期")
    return code, period


@app.post("/api/backtest/classify")
async def classify_api(request: Request, _session: None = Depends(require_session)):
    """走势量化分类：判断选中股票是 区间型/趋势型/挤压待变/中性，并推荐策略"""
    code, period = _backtest_market(await _json_object(request))
    klines = await _fetch_backtest_klines(code, period)
    from app.services.regime import classify_regime, REGIME_ADVICE
    info = classify_regime(klines)
    advice = REGIME_ADVICE[info["regime"]]
    info.pop("alert", None)
    return {**info, **advice}


# === 走势分类扫描页（全池共享数据） ===

REGIME_CACHE_FILE = BASE_DIR / "data" / "regime_scan.json"


@app.head("/regime", include_in_schema=False)
@app.get("/regime", response_class=HTMLResponse)
async def regime_page(request: Request, _session: None = Depends(require_session)):
    """兼容指向旧走势分类页的收藏。"""
    return RedirectResponse(url="/charts#position-regime")


async def _chart_analysis(code: str, bars: list[dict]) -> dict:
    # 不等待分钟行情即可渲染日 K，首屏后按需补齐单只标的的双周期分类。
    minutes = None
    if len(bars) >= 30:
        try:
            minutes = await _fetch_backtest_klines(code, "30m")
        except Exception as exc:
            logger.info("30 分钟行情暂不可用，保留日线分类 (%s)", type(exc).__name__)
    payload = position_kline_payload(bars, minutes)
    return {"code": code, "latest_date": payload["latest_date"], "analysis": payload["analysis"]}


@app.get("/api/charts/{code}/regime")
async def chart_regime(code: str, _session: None = Depends(require_session)):
    _check_chart_code(code)
    with closing(get_db()) as conn:
        bars = _position_bars(conn, code)
    if bars is None:
        bars = await _fetch_backtest_klines(code, "1d")
    return await _chart_analysis(code, bars)


@app.get("/api/regime/holdings")
async def holdings_regime(_session: None = Depends(require_session)):
    """首页只更新持仓徽章，避免入口页面触发全池扫描。"""
    with closing(get_db()) as conn:
        rows = conn.execute("SELECT code, kline_data FROM positions ORDER BY code").fetchall()
    slots = asyncio.Semaphore(6)

    async def badge(row):
        async with slots:
            data = await _chart_analysis(row["code"], json.loads(row["kline_data"] or "[]"))
            info = data["analysis"]
            if info:
                keys = ("regime", "label", "label_daily", "label_30m")
                return {"code": row["code"], **{key: info[key] for key in keys}}

    badges = await asyncio.gather(*(badge(row) for row in rows))
    return {"stocks": [item for item in badges if item]}


@app.get("/api/regime/latest")
async def regime_latest(request: Request, _session: None = Depends(require_session), refresh: int = 0):
    """最新全池分类扫描结果：当天已有缓存直接返回，否则现场扫描并落盘到 data/regime_scan.json"""
    now = datetime.now(SHANGHAI)

    pool, seen_symbols = [], set()
    for s in STOCK_LIST:
        if s["symbol"] in seen_symbols:
            continue  # 配置里 688017 出现两次，扫描去重
        seen_symbols.add(s["symbol"])
        pool.append(s)

    # 当前持仓并入扫描池（持仓与量化池不一致时也能展示分类）
    pconn = get_db()
    for row in pconn.execute("SELECT code, name FROM positions").fetchall():
        if row["code"] not in seen_symbols:
            seen_symbols.add(row["code"])
            pool.append({"symbol": row["code"], "name": row["name"]})
    pconn.close()

    symbols = tuple((s["symbol"], s["name"]) for s in pool)
    return await _shared_chart_request(
        ("regime", symbols, bool(refresh)), lambda: _scan_regimes(pool, seen_symbols, now, refresh))


async def _scan_regimes(pool, seen_symbols, now, refresh):
    from app.services.market import fetch_kline_tencent, fetch_kline_sina_minute

    # 对比整个扫描池，避免已清仓的池外标的遗留在旧快照中。
    cached = None
    if REGIME_CACHE_FILE.exists():
        try:
            old = json.loads(REGIME_CACHE_FILE.read_text(encoding="utf-8"))
            if (old.get("stocks") and set(old.get("poolCodes", [])) == seen_symbols
                    and all("vol" in st and st.get("code") in seen_symbols for st in old["stocks"])):
                cached = old
                stamp = datetime.strptime(old["fetchedAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SHANGHAI)
                age = (now - stamp).total_seconds()
                # 行情日期和扫描时间分开处理。周末复用收盘后结果，跨收盘必须重算。
                same_session = (stamp.date() == now.date() and (stamp.hour < 15) == (now.hour < 15))
                market_closed = now.weekday() >= 5 and stamp.date() >= latest_completed_weekday(now) and (
                    stamp.weekday() >= 5 or stamp.hour >= 15)
                intraday = now.weekday() < 5 and 9 <= now.hour < 15
                delayed = old["asOf"] < latest_completed_weekday(now).isoformat()
                retry = intraday or delayed or len(old["stocks"]) < len(pool)
                if (not refresh and age >= 0 and (same_session or market_closed)
                        and (not retry or age < 900)):
                    return cached
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            logger.warning("走势缓存不可用，重新扫描 (%s)", type(exc).__name__)

    async def scan_one(s):
        """30 分钟行情缺失时仍可按日线展示。"""
        kl_d, kl_m = await asyncio.gather(
            fetch_kline_tencent(s["symbol"], days=550, full_date=True),
            fetch_kline_sina_minute(s["symbol"], scale=30),
            return_exceptions=True,
        )
        if not isinstance(kl_d, list):
            return None
        if not isinstance(kl_m, list):
            kl_m = []
        analysis = analyze_regime(kl_d, kl_m)
        if analysis is None:
            return None
        return {
            "code": s["symbol"], "name": s["name"], "as_of": kl_d[-1]["date"],
            **analysis,
        }

    results = await asyncio.gather(*[scan_one(s) for s in pool])
    stocks, alerts, as_of = [], [], ""
    for r in results:
        if not r:
            continue
        as_of = max(as_of, r["as_of"])
        stocks.append({k: v for k, v in r.items() if k not in ("alert", "as_of")})
        if r["alert"]:
            alerts.append({
                "code": r["code"], "name": r["name"],
                "type": r["alert"][0], "text": r["alert"][1],
            })

    if pool and not stocks:
        if cached:
            return {**cached, "stale": True}
        raise HTTPException(status_code=502, detail="走势数据暂不可用，请稍后重试")

    counts = {"squeeze": 0, "trending": 0, "ranging": 0, "neutral": 0}
    for st in stocks:
        counts[st["regime"]] = counts.get(st["regime"], 0) + 1
    summary = (
        f"扫描{len(stocks)}只：挤压待变{counts['squeeze']}、趋势型{counts['trending']}、"
        f"区间型{counts['ranging']}、中性{counts['neutral']}"
        + (f"；带宽张开预警{len(alerts)}只" if alerts else "；暂无带宽张开预警")
    )
    result = {
        "asOf": as_of,
        "poolCodes": sorted(seen_symbols),
        "fetchedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
        "stale": False,
        "counts": counts,
        "stocks": stocks,
        "alerts": alerts,
        "summary": summary,
    }
    try:
        REGIME_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        REGIME_CACHE_FILE.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass  # 落盘失败不影响返回
    return result


# === 研究中心（整合 hermes-skills 的 4 个研究技能） ===
RESEARCH_CACHE_DIR = BASE_DIR / "data"
_research_inflight = {}


@app.head("/research", include_in_schema=False)
@app.get("/research", response_class=HTMLResponse)
async def research_hub(request: Request, _session: None = Depends(require_research)):
    """研究中心入口页"""
    return templates.TemplateResponse(
        request, "research_hub.html", {"request": request}
    )


@app.head("/research/funds", include_in_schema=False)
@app.get("/research/funds", response_class=HTMLResponse)
async def research_funds_page(request: Request, _session: None = Depends(require_research)):
    """基金经理跟踪页"""
    return templates.TemplateResponse(
        request, "research_funds.html", {"request": request}
    )


@app.get("/api/research/funds")
async def research_funds_api(request: Request, _session: None = Depends(require_research), refresh: int = 0):
    """长跑型基金经理核心基金净值（缓存30分钟）"""
    from app.services import research as rs

    async def produce():
        return await rs.fetch_fund_nav()

    return await _research_produce("funds", 30, refresh, produce, member=request.state.is_member)


@app.get("/api/research/funds/holdings")
async def research_fund_holdings_api(request: Request, _session: None = Depends(require_research),
                                      fund_code: str | None = None, refresh: int = 0):
    """基金经理持仓和季度变化（缓存6小时）"""
    from app.services import research as rs
    
    if not re.fullmatch(r"[0-9]{6}", fund_code or ""):
        raise HTTPException(status_code=400, detail="基金代码需为 6 位数字")
    if request.state.is_member and not any(fund_code == item["code"] for item in rs.TRACK_FUNDS):
        raise HTTPException(status_code=403, detail="成员仅能查询研究中心跟踪的基金。")

    async def produce():
        return await rs.fetch_fund_holdings(fund_code)

    return await _research_produce(f"holdings_{fund_code}", 360, refresh, produce, member=request.state.is_member)


@app.head("/research/rankings", include_in_schema=False)
@app.get("/research/rankings", response_class=HTMLResponse)
async def research_rankings_page(request: Request, _session: None = Depends(require_research)):
    """东财模拟组合排行榜页"""
    return templates.TemplateResponse(
        request, "research_rankings.html", {"request": request}
    )


@app.get("/api/research/rankings")
async def research_rankings_api(request: Request, _session: None = Depends(require_research),
                                refresh: int = 0, top: int = 30):
    """东财模拟组合排行榜五维度 + 热门股票统计（缓存30分钟）"""
    from app.services import research as rs
    top = max(10, min(top, 100))

    async def produce():
        return await rs.fetch_em_rankings(top)

    return await _research_produce("rankings", 30, refresh, produce, suffix=f"_{top}",
                                   member=request.state.is_member)


@app.head("/research/moneyflow", include_in_schema=False)
@app.get("/research/moneyflow", response_class=HTMLResponse)
async def research_moneyflow_page(request: Request, _session: None = Depends(require_research)):
    """资金流向背离监测页"""
    return templates.TemplateResponse(
        request, "research_moneyflow.html", {"request": request}
    )


@app.get("/api/research/moneyflow")
async def research_moneyflow_api(request: Request, _session: None = Depends(require_research), refresh: int = 0):
    """价资背离信号与净流入榜（东财主力净额或新浪净额，缓存 5 分钟）"""
    from app.services import research as rs

    async def produce():
        return await rs.fetch_money_flow()

    return await _research_produce("moneyflow", 5, refresh, produce, member=request.state.is_member)


@app.head("/research/pboc", include_in_schema=False)
@app.get("/research/pboc", response_class=HTMLResponse)
async def research_pboc_page(request: Request, _session: None = Depends(require_research)):
    """央行流动性仪表板页"""
    return templates.TemplateResponse(
        request, "research_pboc.html", {"request": request}
    )


@app.head("/research/valuation", include_in_schema=False)
@app.get("/research/valuation", response_class=HTMLResponse)
async def research_valuation_page(request: Request, _session: None = Depends(require_research)):
    """指数估值均值回归页"""
    return templates.TemplateResponse(
        request, "research_valuation.html", {"request": request}
    )


@app.get("/api/research/valuation")
async def research_valuation_api(request: Request, _session: None = Depends(require_research),
                                 index: str = "沪深300", exit_p: float = 50,
                                 reenter_p: float = 10, exit_ratio: float = 100, method: str = "premium"):
    """估值体检 + 均值回归纪律复刻回测（参数可调，数据 6h 缓存）"""
    from app.services import valuation as val
    if index not in val.PE_INDEXES:
        raise HTTPException(status_code=400, detail=f"不支持的指数，可选: {list(val.PE_INDEXES)}")
    if method not in val.METHODS:
        raise HTTPException(status_code=400, detail="不支持的估值策略")
    if not (0 < exit_p <= 300) or not (0 <= reenter_p < exit_p):
        raise HTTPException(status_code=400, detail="再进入溢价需低于减仓溢价，减仓溢价须大于 0% 且不超过 300%")
    if not 0 < exit_ratio <= 100:
        raise HTTPException(status_code=400, detail="减仓比例须大于 0% 且不超过 100%")
    try:
        return await val.get_valuation(
            index, exit_premium=exit_p / 100, reenter_premium=reenter_p / 100,
            exit_ratio=exit_ratio / 100, method=method)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"估值数据获取失败: {str(e)[:150]}")


# 央行统一事件账口径版本：旧 schema 缓存为历史旧口径，不再当作新数据直接展示；
# 刷新成功后才发布新版，失败时旧缓存标 legacy 降级展示（字节与 fetchedAt 保留）。
PBOC_CACHE_VERSION = 3


@app.get("/api/research/pboc")
async def research_pboc_api(request: Request, _session: None = Depends(require_research), refresh: int = 0):
    """央行公开市场操作：逆回购/买断式，投放到期净投放（缓存6小时）"""
    from app.services import research as rs

    return await _research_produce("pboc", 360, refresh, rs.fetch_pboc_liquidity,
                                   cache_version=PBOC_CACHE_VERSION, member=request.state.is_member)


async def _research_produce(name: str, ttl_minutes: int, refresh: int, produce, suffix: str = "",
                            cache_version: int | None = None, *, member: bool = False):
    """async 版通用缓存：TTL 内返回缓存，否则 await producer 并落盘。
    抓取失败时若有旧缓存则返回旧数据并标记 stale，否则抛 502。
    版本不匹配的旧口径缓存即使 TTL 内也触发重抓，
    重抓失败时旧缓存标 legacy（旧口径未核），不覆盖旧缓存文件。"""
    # 口径变更后隔离旧的资金流、榜单、净值和季度比较数据。
    if name == "moneyflow":
        cache_version = 3
    elif name in {"funds", "rankings"} or name.startswith("holdings_"):
        cache_version = 2
    cache_file = RESEARCH_CACHE_DIR / f"research_{name}{suffix}.json"
    # 普通成员主动刷新时仍复用最近 30 秒的快照，管理员继续支持强制刷新。
    reuse_seconds = (30 if member else 0) if refresh else ttl_minutes * 60
    if reuse_seconds and cache_file.exists():
        try:
            cached = _read_snapshot(cache_file)
            fetched = datetime.strptime(cached.get("fetchedAt", ""), "%Y-%m-%d %H:%M:%S")
            fresh = 0 <= (datetime.now() - fetched).total_seconds() < reuse_seconds
            if name == "pboc" and cache_version == PBOC_CACHE_VERSION:
                fresh = fresh and cached["today"]["date"] == datetime.now(SHANGHAI).date().isoformat()
            version_ok = cache_version is None or cached.get("cache_version") == cache_version
            if fresh and version_ok:
                return cached
        except Exception:
            pass
    # 同一事件循环内的请求共享上游抓取。一个客户端断开不取消其他人的请求。
    loop = asyncio.get_running_loop()
    key = (loop, cache_file, cache_version)
    task = _research_inflight.get(key)
    if task is None:
        task = loop.create_task(_fetch_research_snapshot(name, cache_file, cache_version, produce))
        _research_inflight[key] = task

        def done(finished):
            _research_inflight.pop(key, None)
            if not finished.cancelled():
                finished.exception()  # 所有等待者断开后也读取异常

        task.add_done_callback(done)
    return await asyncio.shield(task)


def _read_snapshot(path):
    # 历史文件可能含 NaN、Infinity 或超出浮点范围的指数值，均无法作为 JSON 响应。
    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("缓存包含非有限数值")
        return value

    data = json.loads(path.read_text(encoding="utf-8"), parse_float=finite, parse_constant=finite)
    if not isinstance(data, dict):
        raise ValueError("缓存格式错误")
    return data


def _replace_snapshot(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        pending = Path(directory) / path.name
        pending.write_bytes(content)
        pending.replace(path)


async def _fetch_research_snapshot(name, cache_file, cache_version, produce):
    try:
        result = await produce()
        if not isinstance(result, dict):
            raise ValueError("研究数据格式错误")
        if cache_version is not None:
            result["cache_version"] = cache_version
        if name == "moneyflow" and result.get("valid_count") == 0:
            raise RuntimeError("没有可核对的成交额和资金流记录")
        # 先验证响应可序列化，再替换上一份可用快照。
        content = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except Exception as e:
        if cache_file.exists():
            try:
                cached = _read_snapshot(cache_file)
                cached["stale"] = True
                cached["error"] = str(e)[:120]
                if cache_version is not None and cached.get("cache_version") != cache_version:
                    if name != "pboc":
                        raise ValueError("旧数据与当前字段不兼容")
                    cached["legacy"] = True
                    cached["error"] = "旧口径缓存（未经统一事件账核对，仅供参考）；" + str(e)[:90]
                return cached
            except Exception:
                pass
        raise HTTPException(status_code=502, detail=str(e)[:200])
    try:
        await asyncio.to_thread(_replace_snapshot, cache_file, content)
    except OSError as exc:
        logger.warning("研究快照未写入 (%s)", type(exc).__name__)
    return result


@app.get("/api/backtest/search")
async def search_stock(q: str, request: Request, _session: None = Depends(require_session)):
    """按 名称/代码/拼音首字母 模糊搜索全市场 A 股（新浪 suggest 接口，GBK 解码）"""
    import httpx as _httpx
    import re as _re
    from urllib.parse import quote as _urlquote
    q = q.strip()
    if len(q) < 1:
        return {"results": []}
    # P1-6（审计 t_edf48869）：URL query 值必须 percent-encoding（quote），
    # 旧代码误用 re.escape —— 给空格/& 插反斜杠（'A&B'→'A\&B'），& 还会截断参数。
    url = f"https://suggest3.sinajs.cn/suggest/type=11&key={_urlquote(q)}"
    async with _httpx.AsyncClient(timeout=6) as client:
        r = await client.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"})
        r.raise_for_status()
        text = r.content.decode("gbk", "ignore")
    m = _re.search(r'"(.*?)"', text, _re.S)
    out, seen = [], set()
    if m:
        for item in m.group(1).split(";"):
            parts = item.split(",")
            if len(parts) < 4:
                continue
            name, full = parts[0].strip(), parts[3].strip()
            code = full[-6:]
            if not _re.fullmatch(r"\d{6}", code) or not full[:2] in ("sh", "sz"):
                continue  # 只保留沪深A股（排除北交所/板块指数）
            if code.startswith("399"):
                continue  # suggest 会混入深圳指数（如399436绿色煤炭），剔除；000xxx是正股不能误杀
            if not name or name == code or name == full:
                continue  # 输入纯代码时 suggest 返回空名/代码名，交给 lookup 兜底
            if code in seen:
                continue
            seen.add(code)
            out.append({"code": code, "name": name, "pinyin": parts[5].strip() if len(parts) > 5 else ""})
            if len(out) >= 10:
                break
    # 无结果且像 6 位代码 → 腾讯行情兜底（如 000001 平安银行）
    if not out and _re.fullmatch(r"\d{6}", q):
        quotes = await fetch_realtime_tencent([q])
        info = quotes.get(q)
        if info and info.get("name"):
            out.append({"code": q, "name": info["name"], "pinyin": ""})
    return {"results": out}


@app.get("/api/backtest/lookup")
async def lookup_stock(code: str, request: Request, _session: None = Depends(require_session)):
    """按 6 位代码查询股票名称（腾讯行情），支持持仓池以外的任意 A 股"""
    import re as _re
    code = code.strip().lower()
    for p in ("sh", "sz", "bj"):
        if code.startswith(p):
            code = code[len(p):]
    if not _re.fullmatch(r"\d{6}", code):
        raise HTTPException(status_code=400, detail="请输入 6 位股票代码")
    quotes = await fetch_realtime_tencent([code])
    info = quotes.get(code)
    if not info or not info.get("name"):
        raise HTTPException(status_code=404, detail=f"未找到股票 {code}（请确认代码是否正确）")
    return {"code": code, "name": info["name"]}


@app.post("/api/backtest/run")
async def run_backtest_api(request: Request, _session: None = Depends(require_session)):
    """运行回测"""
    return await _backtest_one(await _json_object(request))


@app.post("/api/backtest/batch")
async def backtest_batch(items: list[dict] = Body(min_length=1, max_length=6),
                         _session: None = Depends(require_session)):
    """减少多策略回测的网络往返。每批顺序提交，单项失败不丢弃其他结果。"""
    results = []
    for item in items:
        try:
            results.append(await _backtest_one(item))
        except HTTPException as exc:
            results.append({"success": False, "error": exc.detail})
        except Exception:
            logger.exception("批次中单项回测失败")
            results.append({"success": False, "error": "回测失败，请核对参数和行情数据"})
    return results


async def _backtest_one(data: dict):
    code, period = _backtest_market(data)
    strategy = data.get("strategy", "ma")
    initial_cash = data.get("initial_cash", 100000)
    engine = data.get("engine", "backtrader")
    commission = data.get("commission", 0.001)  # 单边手续费率，默认千一
    params = data.get("params")  # 策略参数变体（仅 backtrader 透传）
    if params is None:
        params = {}

    if engine not in ("quant", "backtrader", "zipline", "vnpy"):
        raise HTTPException(400, "不支持的回测引擎")
    if not isinstance(strategy, str) or not strategy or not isinstance(params, dict):
        raise HTTPException(400, "请检查策略和参数格式")
    if (type(initial_cash) not in (int, float) or not 0 < initial_cash < math.inf
            or type(commission) not in (int, float) or not 0 <= commission < 1):
        raise HTTPException(400, "起始资金应大于零，手续费率应在 0 至 1 之间且小于 1。")

    klines = await _fetch_backtest_klines(code, period)

    # 回测移出事件循环，限制同时运行的引擎数，为行情和图表请求保留容量。
    return await asyncio.get_running_loop().run_in_executor(
        _backtest_workers, _run_backtest, klines, code, strategy, initial_cash, engine, commission, period, params)


_backtest_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="backtest")


def _run_backtest(klines, code, strategy, initial_cash, engine, commission, period, params):
    # 运行回测（引擎模块懒加载，缺装时返回 503；zipline 无策略参数）
    if engine == "quant":
        if period != "1d":
            raise HTTPException(status_code=400, detail="信号同源回测目前只支持日线")
        from app.services.signal_backtest import run_signal_backtest
        try:
            return run_signal_backtest(klines, code, strategy, initial_cash, commission)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if engine in ("backtrader", "zipline", "vnpy"):
        run_fn, _ = _load_backtest_engine(engine)
        if engine == "zipline":
            result = run_fn(klines, initial_cash)
        elif engine == "backtrader" and params:
            try:
                result = run_fn(klines, strategy, initial_cash, commission=commission, **params)
            except TypeError as e:
                raise HTTPException(status_code=400, detail=f"策略参数无效: {e}")
        else:
            result = run_fn(klines, strategy, initial_cash, commission=commission)
    else:
        raise HTTPException(status_code=400, detail="不支持的回测引擎")

    if result.get("success"):
        closes = [float(k["close"]) for k in klines if k.get("close") is not None]
        result["benchmark_return"] = (
            round((closes[-1] / closes[0] - 1) * 100, 2) if len(closes) > 1 and closes[0] else 0.0
        )
        result["commission_rate"] = commission
        result["fee_model"] = f"回测请求单边手续费率 {float(commission):.4%}；其他成本按所选引擎实现"
        result["out_of_sample"] = None
        result["validation_note"] = "未执行样本外验证（当前为全样本回测）"
    return result


@app.get("/api/backtest/sweep")
async def backtest_sweep_api(request: Request, _session: None = Depends(require_session),
                             scope: str = "pool", refresh: int = 0):
    """均线策略参数扫描（scope=held/pool/market，当日缓存，后台任务+轮询）

    对范围内每只股票跑 MA fast×slow 参数网格回测，聚合热力矩阵与最优参数。
    首跑返回 status=scanning，前端轮询同一 URL（剥掉 refresh）直到 ready。
    """
    from app.services import quant_jobs
    from app.services.param_sweep import compute_sweep_cached
    if scope not in ("held", "pool", "market"):
        raise HTTPException(status_code=400, detail="scope 可选: held / pool / market")
    key = f"sweep_ma_{scope}"
    return await quant_jobs.run(
        key, lambda: compute_sweep_cached(scope), force=bool(refresh))


# === 量化信号中心（app/quant 四大能力 Web 化：策略信号/趋势过滤/箱体/筹码） ===

@app.head("/quant", include_in_schema=False)
@app.get("/quant", response_class=HTMLResponse)
async def quant_hub(request: Request, _session: None = Depends(require_session)):
    """量化信号中心入口页"""
    return templates.TemplateResponse(
        request, "quant.html", {"request": request}
    )


@app.get("/api/quant/strategies")
async def quant_strategies(request: Request, _session: None = Depends(require_session)):
    """可扫描策略列表"""
    from app.services.quant_scan import list_strategies
    return {"strategies": list_strategies()}


def _overview_spec(scope, strategy, mode):
    from app.services.quant_overview import Spec
    from app.services.quant_scan import STRATEGY_REGISTRY, _TREND_MODES
    if scope not in {"market", "pool"} or strategy not in STRATEGY_REGISTRY or mode not in _TREND_MODES:
        raise HTTPException(400, "请选择有效的扫描范围、策略和趋势模式")
    return Spec(scope, strategy, mode)


@app.get("/api/quant/overview")
@app.post("/api/quant/overview")
def quant_overview_api(request: Request, _session: None = Depends(require_session),
                       scope: str = "market", strategy: str = "breakout", mode: str = "strong",
                       page: int = Query(1, ge=1), query: str = Query("", max_length=40),
                       held: bool = False, match: str = "all"):
    """GET 只查看进度和已完成的结果，POST 显式发起一轮综合扫描。"""
    from app.services import quant_overview as overview
    spec = _overview_spec(scope, strategy, mode)
    if match not in overview.FILTERS:
        raise HTTPException(400, "未知筛选方式")
    positions = overview.holdings()
    if request.method == "POST":
        try:
            overview.start(spec, positions)
        except overview.Busy:
            raise HTTPException(409, "其他组合正在扫描，请等待完成或先停止该任务")
    return overview.page(spec, positions, page_number=page, query=query, held=held, match=match)


@app.post("/api/quant/overview/stop")
def stop_quant_overview(run_id: str = Query(..., alias="runId", min_length=32, max_length=32),
                        scope: str = "market", strategy: str = "breakout", mode: str = "strong",
                        _session: None = Depends(require_session)):
    """只停止当前页面看到的任务，防止旧标签页停止新一轮扫描。"""
    from app.services import quant_overview
    quant_overview.stop(_overview_spec(scope, strategy, mode), run_id)
    return {"ok": True}


async def _mark_holdings(result):
    """旧版单项扫描的共享缓存不存放个人标记。"""
    if result.get("status") != "ready":
        return result
    from app.services.quant_overview import holdings
    codes = await asyncio.to_thread(holdings)
    visible = {item["symbol"] for item in result.get("signals", result.get("stocks", []))}
    return {**result, "holdingCodes": sorted(visible.intersection(codes))}


@app.get("/api/quant/signals")
async def quant_signals_api(request: Request, _session: None = Depends(require_session),
                             strategy: str = "breakout", refresh: int = 0,
                             full: int = 0):
    """策略信号扫描（当日缓存，refresh=1 强制重扫，full=1 全市场粗筛池）

    2026-11-10 性能改造：首跑转后台任务，立即返回 status=scanning，
    前端轮询同一 URL 直到 status=ready（singleflight，不再挂住请求/重复扫描）。
    """
    from app.quant.strategies import STRATEGY_REGISTRY
    from app.services import quant_jobs
    from app.services.quant_scan import scan_signals
    if strategy not in STRATEGY_REGISTRY:
        raise HTTPException(status_code=400, detail=f"未知策略: {strategy}")
    key = f"signals_{strategy}_{'market' if full else 'pool'}"
    result = await quant_jobs.run(
        key, lambda: scan_signals(strategy, True, bool(full)),
        force=bool(refresh))
    return await _mark_holdings(result)


@app.get("/api/quant/sentiment")
async def quant_sentiment_api(request: Request, _session: None = Depends(require_session),
                              refresh: int = 0, poll: int = 0, preview: int = 0):
    """冷启动可单独请求无信号的指数预览。轮询至多异步等待 4 秒，不阻塞其他页面。"""
    from app.services import quant_jobs
    from app.services.market_sentiment import (
        CACHE_KEY, compute_sentiment_cached, index_preview, refresh_after_seconds, snapshot_fresh,
    )
    if preview:
        return await _shared_chart_request(("sent-index",), lambda: asyncio.to_thread(index_preview))
    result = await quant_jobs.run_snapshot(
        CACHE_KEY, compute_sentiment_cached, snapshot_fresh,
        force=bool(refresh) and not poll, poll=bool(poll), wait=4.0)
    if result["status"] == "scanning":
        result["waiting"] = True
        if not poll and "preview" not in result:
            result["indexPreview"] = True
    elif result["status"] == "ready":
        result["refreshAfterSeconds"] = refresh_after_seconds(result)
    return result


@app.get("/api/quant/trend")
async def quant_trend_api(request: Request, _session: None = Depends(require_session),
                          mode: str = "strong", refresh: int = 0, full: int = 0):
    """趋势过滤（strong/oversold，full=1 全市场粗筛池）"""
    from app.services import quant_jobs
    from app.services.quant_scan import _TREND_MODES, scan_trend
    if mode not in _TREND_MODES:
        raise HTTPException(status_code=400, detail=f"未知模式: {mode}")
    key = f"trend_{mode}_{'market' if full else 'pool'}"
    result = await quant_jobs.run(
        key, lambda: scan_trend(mode, True, bool(full)), force=bool(refresh))
    return await _mark_holdings(result)


@app.get("/api/quant/box")
async def quant_box_api(request: Request, _session: None = Depends(require_session),
                        refresh: int = 0, full: int = 0):
    """箱体检测（full=1 全市场粗筛池）"""
    from app.services import quant_jobs
    from app.services.quant_scan import scan_box
    key = f"box_{'market' if full else 'pool'}"
    result = await quant_jobs.run(
        key, lambda: scan_box(True, bool(full)), force=bool(refresh))
    return await _mark_holdings(result)


@app.get("/api/quant/chip")
async def quant_chip_api(request: Request, _session: None = Depends(require_session),
                         refresh: int = 0, full: int = 0):
    """筹码集中度扫描（full=1 全市场粗筛池）"""
    from app.services import quant_jobs
    from app.services.quant_scan import scan_chip
    key = f"chip_v2_{'market' if full else 'pool'}"
    return await quant_jobs.run(
        key, lambda: scan_chip(True, bool(full)), force=bool(refresh))


@app.get("/api/quant/chip/detail")
async def quant_chip_detail_api(request: Request, _session: None = Depends(require_session),
                                symbol: str = ""):
    """单股筹码分布明细（画图用）"""
    from app.services.quant_scan import live_chip_detail
    _check_chart_code(symbol)
    try:
        return await _shared_chart_request(("chip", symbol), lambda: asyncio.to_thread(live_chip_detail, symbol))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8090)
