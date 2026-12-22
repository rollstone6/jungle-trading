"""持仓工作台 - FastAPI 主应用"""
import os
import json
import logging
import re
import asyncio
from contextlib import closing
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.models.database import init_db, get_db
from app.services.market import (
    fetch_realtime_tencent, fetch_news_eastmoney, latest_completed_weekday,
)
from app.services import etf_flow
from app.services.home_daily import SHANGHAI, cached_day, refresh_positions
from app.services.portfolio import (
    get_account, get_all_positions, calc_position_metrics, calc_boundary_proximity,
    build_tech_pills,
    calc_risk, get_summary, calc_volatility_watch
)
from app.services.reports import get_available_dates, get_report
from app.services.volatility import calc_volatility, combined_read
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
        qp.log_job("scheduler", "skip", "pipeline already running")
        return
    async with _lab_lock:
        try:
            await qp.run_pipeline(trigger="scheduler")
        except Exception as exc:
            qp.log_job("scheduler", "error", f"{type(exc).__name__}: {exc}")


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

    def compute_all():
        qs.invalidate_pool_cache()
        outs = []
        for strategy in ("breakout", "mean_reversion", "accumulation", "ma_cross"):
            key = f"signals_{strategy}_pool"
            p = qs.scan_signals(strategy, True, False)
            quant_jobs.prime(key, p)
            outs.append(f"{key}:{p.get('total')}")
        for key, fn in (("trend_strong_pool", lambda: qs.scan_trend("strong", True, False)),
                        ("box_pool", lambda: qs.scan_box(True, False)),
                        ("chip_pool", lambda: qs.scan_chip(True, False))):
            p = fn()
            quant_jobs.prime(key, p)
            outs.append(f"{key}:{p.get('total', p.get('passedCount', len(p.get('stocks', []))))}")
        return " ".join(outs)

    try:
        summary = await asyncio.to_thread(compute_all)
        qp.log_job("quant-warm", "ok", summary)
    except Exception as exc:
        qp.log_job("quant-warm", "error", f"{type(exc).__name__}: {exc}")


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

# SITE_PASSWORD 缺失/空串时 fail-fast（审计 P2-3）：空口令会让
# check_password 里 `pwd != ""` 对任意 pwd 值都成立、唯独空 pwd 放行，
# 生产全站数据匿名可读且无任何告警 —— 宁可在启动阶段立即崩溃暴露
# 漏配（uvicorn 起不来，进程级信号，比每请求 403+ERROR log 刷屏更
# 早发现且零性能损耗），也不带着敞口跑。生产 .env 已配，不受影响。
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
if not SITE_PASSWORD:
    raise RuntimeError(
        "SITE_PASSWORD 未配置：请在仓库根 .env 设置 SITE_PASSWORD 后再启动"
        "（空口令启动等于全站匿名开放）"
    )
BASE_DIR = Path(__file__).parent.parent

app = FastAPI(title="Jungle Genius Trading Desktop")
# 性能：gzip 压缩。首页 SSR ~285KB、app.js 80KB、styles.css 76KB 均为高重复
# 文本，压缩后传输量降 ~75%（弱网/手机流量收益明显）。min 1KB 以下不压。
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=1024)


class _CachedStatic(StaticFiles):
    """静态资源带内容版本戳（?v=xxx），更新=新 URL，可安全 immutable 长缓存。
    浏览器命中期内零回源（此前每次刷新都发 304 协商请求）。"""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        return resp


app.mount("/static", _CachedStatic(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """浏览器自动请求的根路径 icon（免登录），SVG 直接回喂。"""
    from fastapi.responses import Response
    data = (BASE_DIR / "static" / "favicon.svg").read_bytes()
    return Response(content=data, media_type="image/svg+xml")


# --- Auth middleware ---
def check_password(request: Request):
    pwd = request.query_params.get("pwd", "")
    if pwd != SITE_PASSWORD:
        raise HTTPException(status_code=403, detail="访问链接缺少有效 pwd 参数。")
    return pwd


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
    quantity: int = 0
    cost_price: float = 0.0
    name: str = ""

class ManualUpdate(BaseModel):
    account: dict | None = None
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
@app.get("/lab", include_in_schema=False)
async def lab_page(pwd: str = Depends(check_password)):
    return RedirectResponse(url=f"/quant?pwd={pwd}")


@app.get("/api/lab/db")
async def lab_db(pwd: str = Depends(check_password)):
    info = qp.db_overview()
    info["scheduler"] = _scheduler_status()
    return info


@app.get("/api/lab/result")
async def lab_result(pwd: str = Depends(check_password)):
    data = qp.load_result()
    if data is None:
        return {"ready": False}
    return {"ready": True, **data}


@app.post("/api/lab/run")
async def lab_run(request: Request, pwd: str = Depends(check_password)):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    mode = body.get("mode", "adaptive")
    adaptive = mode != "fixed"
    fast = int(body.get("fast", qp.DEFAULT_FAST))
    slow = int(body.get("slow", qp.DEFAULT_SLOW))
    if not (2 <= fast < slow <= 250):
        raise HTTPException(status_code=400, detail="参数需满足 2 ≤ fast < slow ≤ 250")
    if _lab_lock.locked():
        raise HTTPException(status_code=409, detail="已有管线在跑，请稍候")
    async with _lab_lock:
        try:
            payload = await qp.run_pipeline(fast, slow, trigger="manual", adaptive=adaptive)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"管线失败: {type(exc).__name__}: {exc}")
    return {"ok": True, "stocks": len(payload["stocks"]), "run_id": payload["run_id"]}


# --- Pages ---
def position_kline_payload(klines: list[dict]) -> dict:
    now = datetime.now(SHANGHAI)
    day = cached_day(klines, now)
    raw = str(klines[-1].get("date") or "") if klines else ""
    latest_date = day.isoformat() if day else raw if len(raw) == 5 else ""
    return {
        "kline": klines,
        "latest_date": latest_date,
        "needs_refresh": day is None or day < latest_completed_weekday(now),
    }


@app.get("/charts", response_class=HTMLResponse)
async def position_charts(request: Request, code: str = "", name: str = "",
                          strategy: str = "", date: str = "",
                          pwd: str = Depends(check_password)):
    import re as _re
    if code and not _re.fullmatch(r"\d{6}", code):
        raise HTTPException(status_code=400, detail="股票代码需为 6 位数字")
    with closing(get_db()) as conn:
        positions = [dict(p) for p in conn.execute(
            "SELECT code, name FROM positions ORDER BY code").fetchall()]
        selected = next((p for p in positions if p["code"] == code), None)
        if selected is None and code:
            pool_name = next((s["name"] for s in STOCK_LIST if s["symbol"] == code), code)
            selected = {"code": code, "name": name.strip()[:40] or pool_name}
            positions.append(selected)
        elif selected is None:
            selected = positions[0] if positions else None
        row = conn.execute(
            "SELECT kline_data FROM positions WHERE code=?", (selected["code"],),
        ).fetchone() if selected else None
    if selected and row:
        chart_data = position_kline_payload(json.loads(row["kline_data"] or "[]"))
    elif selected:
        # 信号中心可带池外标的进入日 K，绝不静默回退到第一只持仓。
        chart_data = position_kline_payload(await _fetch_backtest_klines(selected["code"], "1d"))
    else:
        chart_data = None
    eligible = strategy in {"breakout", "mean_reversion", "ma_cross"}
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "positions": positions,
            "selected_position": selected,
            "chart_data": chart_data,
            "chart_strategy": strategy if eligible or strategy == "accumulation" else "",
            "chart_signal_date": date if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else "",
            "chart_backtest_eligible": eligible,
            "pwd": pwd,
            "charts_page": True,
        },
    )


@app.get("/api/positions/{code}/kline")
async def position_kline(code: str, refresh: bool = False, pwd: str = Depends(check_password)):
    with closing(get_db()) as conn:
        row = conn.execute("SELECT kline_data FROM positions WHERE code=?", (code,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="该股票不在持仓中。")

    position = {"code": code, "kline": json.loads(row["kline_data"] or "[]")}
    payload = position_kline_payload(position["kline"])
    if not refresh or not payload["needs_refresh"]:
        return payload

    quotes = await fetch_realtime_tencent([code])
    await refresh_positions([position], quotes, datetime.now(SHANGHAI))
    updated = position_kline_payload(position["kline"])
    return updated | {"checked": updated["kline"] != payload["kline"]}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, pwd: str = Depends(check_password)):
    account = get_account()
    positions = get_all_positions()

    # Fetch realtime quotes
    codes = [p["code"] for p in positions]
    quotes = await fetch_realtime_tencent(codes)

    # Update positions with latest data
    conn = get_db()
    page_quote_time = ""  # 页面级展示用：各标的中最新一个有效行情时间戳
    for p in positions:
        code = p["code"]
        q = quotes.get(code, {})
        if q:
            p["latest_price"] = q.get("latest_price", p["latest_price"])
            p["change_pct"] = q.get("change_pct", 0)
            p["high"] = q.get("high", p["high"])
            p["low"] = q.get("low", p["low"])
            p["open_price"] = q.get("open_price", p["open_price"])
            p["volume"] = q.get("volume", p["volume"])
            # P1-1 修复：时间戳为每标的局部变量；自身取不到就保持原值，
            # 绝不继承上一只股票的行情时间（停牌/无报价票曾显示别家时间戳）
            qt = q.get("quote_time", "")
            if qt and len(qt) >= 14:
                qt_fmt = f"{qt[:4]}-{qt[4:6]}-{qt[6:8]} {qt[8:10]}:{qt[10:12]}:{qt[12:14]}"
                p["quote_time"] = qt_fmt
                if qt_fmt > page_quote_time:
                    page_quote_time = qt_fmt

            # Update DB
            conn.execute("""
                UPDATE positions SET latest_price=?, change_pct=?, high=?, low=?,
                open_price=?, volume=?, quote_time=?, updated_at=CURRENT_TIMESTAMP
                WHERE code=?
            """, (p["latest_price"], p["change_pct"], p["high"], p["low"],
                  p["open_price"], p["volume"], p["quote_time"], code))
    conn.commit()
    conn.close()

    await refresh_positions(positions, quotes, datetime.now(SHANGHAI))

    # Fetch news if not cached
    conn = get_db()
    for p in positions:
        if not p["news"]:
            news = await fetch_news_eastmoney(p["code"])
            if news:
                p["news"] = news
                conn.execute("UPDATE positions SET news=? WHERE code=?", (json.dumps(news), p["code"]))
                conn.commit()  # 即写即提交：不跨后续网络 await 持有写锁
    conn.commit()
    conn.close()

    # Calculate metrics
    positions = calc_position_metrics(positions, account)
    positions = calc_boundary_proximity(positions)
    positions = calc_volatility_watch(positions)
    positions = build_tech_pills(positions)
    positions = calc_risk(positions)
    # 编辑弹窗与独立风险条保留原顺序；清单使用自己的一组展示字段。
    _lv = {"高": 0, "中": 1, "低": 2}
    positions.sort(key=lambda p: (_lv.get(p.get("risk_level", "低"), 3), -p.get("weight", 0)))
    summary = get_summary(positions, account)
    holdings = []
    for p in positions:
        # 行情列默认 0，正数现价表示已取得报价（含缓存价）；日涨跌 0 则是有效值。
        price = p["latest_price"] if p["latest_price"] > 0 else None
        valued = price is not None or p["quantity"] == 0
        comparable = price is not None and p["quantity"] > 0 and not p["cost_missing"]
        # 总市值分母对列表所有股票相同。按未四舍五入的市值排序，避免展示精度造成假平局。
        weighted = valued and summary["total_market_value"] > 0
        holdings.append({**p,
            "list_price": price,
            "list_change": p["change_pct"] if price is not None else None,
            "list_market_value": p["market_value"] if valued else None,
            "list_weight": p["weight"] if weighted else None,
            "list_weight_rank": p["quantity"] * (price or 0) if weighted else None,
            "list_pnl": p["pnl"] if comparable else None,
            "list_pnl_pct": p["pnl_pct"] if comparable else None,
        })
    holdings.sort(key=lambda p: (p["list_weight_rank"] is None, -(p["list_weight_rank"] or 0), p["code"]))
    alerts = [
        {"code": p["code"], "name": p["name"], "text": p["badge"],
         "detail": p["risk_notes"][0]["text"] if p.get("risk_notes") else ""}
        for p in positions if p.get("risk_level") == "高"
    ]

    # 首屏只回答「今天有什么变化」：三组证据入口，不把缺数当 0，不直接给交易指令。
    changes = sorted(
        ({"code": p["code"], "name": p["name"], "change": p["list_change"],
          "quote_time": p.get("quote_time") or "行情时间未知"}
         for p in holdings if p["list_change"] is not None and abs(p["list_change"]) >= 3),
        key=lambda item: abs(item["change"]), reverse=True,
    )
    data_gaps = []
    for p in holdings:
        reasons = []
        if p["cost_missing"] and p["quantity"] > 0:
            reasons.append("缺成本，盈亏不可比")
        if p["list_price"] is None and p["quantity"] > 0:
            reasons.append("缺有效报价")
        if p["quantity"] > 0 and not p.get("kline"):
            reasons.append("缺日 K，技术指标待补")
        if reasons:
            data_gaps.append({"code": p["code"], "name": p["name"],
                              "detail": "；".join(reasons),
                              "cost_missing": p["cost_missing"] and p["quantity"] > 0})
    risk_reviews = [
        {"code": p["code"], "name": p["name"],
         "detail": p["risk_notes"][0]["text"] if p.get("risk_notes") else p["badge"]}
        for p in positions if p.get("risk_level") == "高"
    ]

    # Get report info
    available_dates = get_available_dates()
    current_date = available_dates[0] if available_dates else ""
    report_time = ""

    # 持仓编辑弹窗数据（预填当前持仓 + 账户 + 股票池快捷选）
    edit_data = {
        "account": {"principal": account["principal"], "total_asset": account["total_asset"]},
        "positions": [
            {"code": p["code"], "name": p["name"], "sector": p.get("sector") or "",
             "quantity": p["quantity"], "cost_price": p["cost_price"],
             "latest_price": p.get("latest_price") or 0}
            for p in positions
        ],
        "pool": [{"code": s["symbol"], "name": s["name"]} for s in STOCK_LIST],
    }
    edit_json = json.dumps(edit_data, ensure_ascii=False).replace("</", "<\\/")

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "request": request,
            "summary": summary,
            "holdings": holdings,
            "risk_alerts": alerts,
            "today_changes": changes,
            "data_gaps": data_gaps,
            "risk_reviews": risk_reviews,
            "quote_time": page_quote_time or "暂无",
            "available_dates": ",".join(available_dates),
            "current_date": current_date,
            "report_time": report_time,
            "pwd": pwd,
            "edit_json": edit_json,
            "is_update_mode": request.query_params.get("update") == "1",
        }
    )


# --- API ---
@app.get("/api/etf-moneyflow")
async def api_etf_moneyflow(pwd: str = Depends(check_password)):
    """ETF资金流：realtime=盘中主力净流入(新浪,3分钟缓存)，apply=当日申购净流入(交易所份额法,T+1)"""
    realtime = await etf_flow.fetch_realtime_main_flow()
    apply_data = etf_flow.get_cached()
    return {
        "items": realtime[:15],
        "apply": apply_data,
    }


@app.post("/api/positions/manual")
async def update_manual(data: ManualUpdate, request: Request, pwd: str = Depends(check_password)):
    """手工更新持仓（增/改/删一体，返回变更摘要）"""
    import re as _re
    conn = get_db()

    old = {r["code"]: dict(r) for r in conn.execute("SELECT * FROM positions").fetchall()}
    new_codes = set()

    # 名称解析：持仓里已有的沿用旧名（保留用户自定义简称），新增代码查腾讯行情
    need_names = [p.code for p in data.positions if p.code not in old]
    resolved: dict[str, str] = {}
    if need_names:
        try:
            quotes = await fetch_realtime_tencent(need_names)
            for c in need_names:
                info = quotes.get(c) or {}
                if info.get("name"):
                    resolved[c] = info["name"]
        except Exception:
            pass

    added, updated, removed = [], [], []
    for pos in data.positions:
        if not _re.fullmatch(r"\d{6}", pos.code):
            conn.close()
            raise HTTPException(status_code=400, detail=f"股票代码格式错误：{pos.code}")
        new_codes.add(pos.code)
        existing = old.get(pos.code)
        if existing:
            name = existing["name"] or pos.name or pos.code
            sector = existing["sector"]
        else:
            name = pos.name or resolved.get(pos.code) or pos.code
            sector = ""
        qty = max(int(pos.quantity or 0), 0)
        cost = max(float(pos.cost_price or 0), 0)
        # P1-2 修复：原 INSERT OR REPLACE 是"先删后插"，未列出的 13 个
        # 指标/行情列（latest_price/change_pct/ma*/kdj_*/macd_*/regime_label/
        # volume_ratio/quote_time 等）全部回落 DEFAULT 被清零。
        # 改为：已存在 → UPDATE 仅改用户可编辑字段；不存在 → INSERT 新行。
        if existing:
            conn.execute("""
                UPDATE positions SET name=?, sector=?, quantity=?, cost_price=?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE code=?
            """, (name, sector, qty, cost, pos.code))
        else:
            conn.execute("""
                INSERT INTO positions (code, name, sector, quantity, cost_price, updated_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (pos.code, name, sector, qty, cost))
        if not existing:
            added.append(name)
        elif existing["quantity"] != qty or abs(float(existing["cost_price"] or 0) - cost) > 1e-6:
            updated.append(name)

    for c, row in old.items():
        if c not in new_codes:
            conn.execute("DELETE FROM positions WHERE code=?", (c,))
            removed.append(row["name"] or c)

    # Update account
    if data.account:
        principal = data.account.get("principal")
        total_asset = data.account.get("total_asset")
        if principal is not None and total_asset is not None:
            conn.execute("UPDATE account SET principal=?, total_asset=? WHERE id=1",
                         (principal, total_asset))

    conn.commit()
    conn.close()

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
async def get_strategies(date: str, request: Request, pwd: str = Depends(check_password)):
    """获取指定日期的AI策略报告"""
    report = get_report(date)
    if not report:
        raise HTTPException(status_code=404, detail="当天没有 AI 报告。")
    return report


# === 回测页面 ===

@app.get("/backtest", response_class=HTMLResponse)
async def backtest_page(request: Request, pwd: str = Depends(check_password)):
    """回测页面"""
    positions = get_all_positions()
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
            "positions": positions,
            "quant_pool": quant_pool,
            "pool_json": pool_json,
            "pwd": pwd,
        }
    )


# === 回测 API ===

_KLINE_CACHE: dict = {}  # (code, period) -> (ts, klines)  全量回测时同股多策略复用
_KLINE_TTL = 600  # 10 分钟


async def _fetch_backtest_klines(code: str, period: str) -> list:
    """按周期获取回测用K线：日线约1.5年（550根）；分钟线走新浪源（60/30/15）"""
    # 统一去掉 sh/sz/bj 前缀，腾讯/新浪源均要求裸代码（如 601127）
    for p in ("sh", "sz", "bj"):
        if code.startswith(p):
            code = code[len(p):]
            break
    import time as _t
    ck = (code, period)
    hit = _KLINE_CACHE.get(ck)
    if hit and _t.time() - hit[0] < _KLINE_TTL:
        return hit[1]
    conn = get_db()
    row = conn.execute("SELECT kline_data FROM positions WHERE code=?", (code,)).fetchone()
    conn.close()

    if period == "1d":
        from app.services.market import fetch_kline_tencent, fetch_kline_sina_minute
        klines = await fetch_kline_tencent(code, days=550, full_date=True)
        if len(klines) < 30:
            # 腾讯 WAF 拦截/异常时回退新浪日线源（scale=240）
            klines = await fetch_kline_sina_minute(code, scale=240, datalen=550)
        if len(klines) < 30 and row and row["kline_data"]:
            # 两个实时源都失败时回退到持仓缓存
            klines = json.loads(row["kline_data"])
    elif period in ("60m", "30m", "15m"):
        from app.services.market import fetch_kline_sina_minute
        klines = await fetch_kline_sina_minute(code, scale=int(period[:-1]))
    else:
        raise HTTPException(status_code=400, detail="不支持的周期，可选: 1d / 60m / 30m / 15m")

    if len(klines) < 30:
        raise HTTPException(status_code=404, detail="K线数据不足，至少需要30根")
    _KLINE_CACHE[ck] = (_t.time(), klines)
    return klines


@app.get("/api/backtest/strategies")
async def list_strategies(request: Request, pwd: str = Depends(check_password)):
    """获取可用的回测策略"""
    _, get_strategies = _load_backtest_engine("backtrader")
    strategies = get_strategies()
    _, get_vnpy = _load_backtest_engine("vnpy")
    # vnpy_service 模块导入本身不依赖 vnpy 包（try/except 内置），
    # get_vnpy_strategies() 已按 VNPY_AVAILABLE 过滤，未安装时返回空列表。
    strategies += get_vnpy()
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


@app.post("/api/backtest/classify")
async def classify_api(request: Request, pwd: str = Depends(check_password)):
    """走势量化分类：判断选中股票是 区间型/趋势型/挤压待变/中性，并推荐策略"""
    data = await request.json()
    code = data.get("code")
    period = data.get("period", "1d")

    if not code:
        raise HTTPException(status_code=400, detail="缺少股票代码")

    klines = await _fetch_backtest_klines(code, period)
    from app.services.regime import classify_regime, REGIME_ADVICE
    info = classify_regime(klines)
    advice = REGIME_ADVICE[info["regime"]]
    info.pop("alert", None)
    return {**info, **advice}


# === 走势分类扫描页（全池共享数据） ===

REGIME_CACHE_FILE = BASE_DIR / "data" / "regime_scan.json"


@app.get("/regime", response_class=HTMLResponse)
async def regime_page(request: Request, pwd: str = Depends(check_password)):
    """走势分类已并入首页面板（302 兼容旧链接/收藏）"""
    return RedirectResponse(url=f"/?pwd={pwd}#position-regime")


@app.get("/api/regime/latest")
async def regime_latest(request: Request, pwd: str = Depends(check_password), refresh: int = 0):
    """最新全池分类扫描结果：当天已有缓存直接返回，否则现场扫描并落盘到 data/regime_scan.json"""
    from app.services.regime import classify_regime, combine_timeframes, REGIME_LABEL

    today = datetime.now().strftime("%Y-%m-%d")
    if not refresh and REGIME_CACHE_FILE.exists():
        try:
            cached = json.loads(REGIME_CACHE_FILE.read_text(encoding="utf-8"))
            cached_codes = {st["code"] for st in cached.get("stocks", [])}
            pconn = get_db()
            pos_codes = {r["code"] for r in pconn.execute("SELECT code FROM positions").fetchall()}
            pconn.close()
            if (cached.get("asOf") == today and cached.get("stocks")
                    and all("vol" in st for st in cached["stocks"])
                    and pos_codes <= cached_codes):
                return cached
        except Exception as exc:
            logger.warning("regime 行情缓存读取失败，重新扫描: %s", exc)  # 缓存损坏则重新扫描

    from app.services.market import fetch_kline_tencent, fetch_kline_sina_minute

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

    async def scan_one(s):
        """日线 + 30分钟双周期并发取数与分类"""
        try:
            kl_d, kl_m = await asyncio.gather(
                fetch_kline_tencent(s["symbol"], days=550, full_date=True),
                fetch_kline_sina_minute(s["symbol"], scale=30),
            )
        except Exception:
            kl_d, kl_m = [], []
        if len(kl_d) < 30:
            return None
        info_d = classify_regime(kl_d)
        info_m = classify_regime(kl_m) if len(kl_m) >= 30 else None
        regime = combine_timeframes(info_d, info_m)
        # 波动率 × 走势 合并面板：与持仓卡 calc_volatility_watch 同口径（共享真源
        # app/services/volatility.py），旧缓存无 vol 字段视为过期自动重扫。
        vol = calc_volatility(kl_d)
        return {
            "code": s["symbol"], "name": s["name"],
            "regime": regime, "label": REGIME_LABEL[regime],
            "regime_daily": info_d["regime"], "label_daily": info_d["label"],
            "regime_30m": info_m["regime"] if info_m else "unknown",
            "label_30m": info_m["label"] if info_m else "无数据",
            "outside_ratio": info_d["outside_ratio"],
            "bandwidth_pct": info_d["bandwidth_pct"],
            "bandwidth_pct_30m": info_m["bandwidth_pct"] if info_m else None,
            "ma_dev_pct": info_d["ma_dev_pct"],
            "vol": vol,
            "combined": combined_read(regime, vol),
            "alert": info_d.get("alert"),
            "as_of": kl_d[-1]["date"],
        }

    results = await asyncio.gather(*[scan_one(s) for s in pool])
    stocks, alerts, as_of = [], [], ""
    for r in results:
        if not r:
            continue
        if not as_of:
            as_of = r["as_of"]
        stocks.append({k: v for k, v in r.items() if k not in ("alert", "as_of")})
        if r["alert"]:
            alerts.append({
                "code": r["code"], "name": r["name"],
                "type": r["alert"][0], "text": r["alert"][1],
            })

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
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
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


@app.get("/research", response_class=HTMLResponse)
async def research_hub(request: Request, pwd: str = Depends(check_password)):
    """研究中心入口页"""
    return templates.TemplateResponse(
        request, "research_hub.html", {"request": request, "pwd": pwd}
    )


@app.get("/research/funds", response_class=HTMLResponse)
async def research_funds_page(request: Request, pwd: str = Depends(check_password)):
    """基金经理跟踪页"""
    return templates.TemplateResponse(
        request, "research_funds.html", {"request": request, "pwd": pwd}
    )


@app.get("/api/research/funds")
async def research_funds_api(request: Request, pwd: str = Depends(check_password), refresh: int = 0):
    """长跑型基金经理核心基金净值（缓存30分钟）"""
    from app.services import research as rs

    async def produce():
        return await rs.fetch_fund_nav()

    return await _research_produce("funds", 30, refresh, produce)


@app.get("/api/research/funds/holdings")
async def research_fund_holdings_api(request: Request, pwd: str = Depends(check_password), 
                                      fund_code: str | None = None, refresh: int = 0):
    """基金经理持仓和季度变化（缓存6小时）"""
    from app.services import research as rs
    
    if not fund_code:
        return {"error": "missing fund_code"}

    async def produce():
        return await rs.fetch_fund_holdings(fund_code)

    return await _research_produce(f"holdings_{fund_code}", 360, refresh, produce)


@app.get("/research/rankings", response_class=HTMLResponse)
async def research_rankings_page(request: Request, pwd: str = Depends(check_password)):
    """东财模拟组合排行榜页"""
    return templates.TemplateResponse(
        request, "research_rankings.html", {"request": request, "pwd": pwd}
    )


@app.get("/api/research/rankings")
async def research_rankings_api(request: Request, pwd: str = Depends(check_password),
                                refresh: int = 0, top: int = 30):
    """东财模拟组合排行榜五维度 + 热门股票统计（缓存30分钟）"""
    from app.services import research as rs
    top = max(10, min(top, 100))

    async def produce():
        return await rs.fetch_em_rankings(top)

    return await _research_produce("rankings", 30, refresh, produce, suffix=f"_{top}")


@app.get("/research/moneyflow", response_class=HTMLResponse)
async def research_moneyflow_page(request: Request, pwd: str = Depends(check_password)):
    """资金流向背离监测页"""
    return templates.TemplateResponse(
        request, "research_moneyflow.html", {"request": request, "pwd": pwd}
    )


@app.get("/api/research/moneyflow")
async def research_moneyflow_api(request: Request, pwd: str = Depends(check_password), refresh: int = 0):
    """价资背离信号 + 主力净流入榜（实时数据，缓存5分钟）"""
    from app.services import research as rs

    async def produce():
        return await rs.fetch_money_flow()

    return await _research_produce("moneyflow", 5, refresh, produce)


@app.get("/research/pboc", response_class=HTMLResponse)
async def research_pboc_page(request: Request, pwd: str = Depends(check_password)):
    """央行流动性仪表板页"""
    return templates.TemplateResponse(
        request, "research_pboc.html", {"request": request, "pwd": pwd}
    )


@app.get("/research/valuation", response_class=HTMLResponse)
async def research_valuation_page(request: Request, pwd: str = Depends(check_password)):
    """指数估值均值回归页"""
    return templates.TemplateResponse(
        request, "research_valuation.html", {"request": request, "pwd": pwd}
    )


@app.get("/api/research/valuation")
async def research_valuation_api(request: Request, pwd: str = Depends(check_password),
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
PBOC_CACHE_VERSION = 2


@app.get("/api/research/pboc")
async def research_pboc_api(request: Request, pwd: str = Depends(check_password), refresh: int = 0):
    """央行公开市场操作：逆回购/买断式，投放到期净投放（缓存6小时）"""
    from app.services import research as rs

    async def produce():
        result = await rs.fetch_pboc_liquidity()
        result["cache_version"] = PBOC_CACHE_VERSION
        return result

    return await _research_produce("pboc", 360, refresh, produce, cache_version=PBOC_CACHE_VERSION)


async def _research_produce(name: str, ttl_minutes: int, refresh: int, produce, suffix: str = "",
                            cache_version: int | None = None):
    """async 版通用缓存：TTL 内返回缓存，否则 await producer 并落盘。
    抓取失败时若有旧缓存则返回旧数据并标记 stale，否则抛 502。
    cache_version 仅央行显式使用：版本不匹配的旧口径缓存即使 TTL 内也触发重抓，
    重抓失败时旧缓存标 legacy（旧口径未核），不覆盖旧缓存文件。"""
    RESEARCH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = RESEARCH_CACHE_DIR / f"research_{name}{suffix}.json"
    if not refresh and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            fetched = datetime.strptime(cached.get("fetchedAt", ""), "%Y-%m-%d %H:%M:%S")
            fresh = (datetime.now() - fetched).total_seconds() < ttl_minutes * 60
            version_ok = cache_version is None or cached.get("cache_version") == cache_version
            if fresh and version_ok:
                return cached
        except Exception:
            pass
    try:
        result = await produce()
    except Exception as e:
        if cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                cached["stale"] = True
                cached["error"] = str(e)[:120]
                if cache_version is not None and cached.get("cache_version") != cache_version:
                    cached["legacy"] = True
                    cached["error"] = "旧口径缓存（未经统一事件账核对，仅供参考）；" + str(e)[:90]
                return cached
            except Exception:
                pass
        raise HTTPException(status_code=502, detail=str(e)[:200])
    try:
        cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass  # 落盘失败不影响返回
    return result


@app.get("/api/backtest/search")
async def search_stock(q: str, request: Request, pwd: str = Depends(check_password)):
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
async def lookup_stock(code: str, request: Request, pwd: str = Depends(check_password)):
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
async def run_backtest_api(request: Request, pwd: str = Depends(check_password)):
    """运行回测"""
    data = await request.json()

    code = data.get("code")
    strategy = data.get("strategy", "ma")
    initial_cash = data.get("initial_cash", 100000)
    engine = data.get("engine", "backtrader")
    commission = data.get("commission", 0.001)  # 单边手续费率，默认千一
    period = data.get("period", "1d")
    params = data.get("params") or {}  # 策略参数变体（仅 backtrader 透传）

    if not code:
        raise HTTPException(status_code=400, detail="缺少股票代码")

    klines = await _fetch_backtest_klines(code, period)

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
async def backtest_sweep_api(request: Request, pwd: str = Depends(check_password),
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

@app.get("/quant", response_class=HTMLResponse)
async def quant_hub(request: Request, pwd: str = Depends(check_password)):
    """量化信号中心入口页"""
    return templates.TemplateResponse(
        request, "quant.html", {"request": request, "pwd": pwd}
    )


@app.get("/api/quant/strategies")
async def quant_strategies(request: Request, pwd: str = Depends(check_password)):
    """可扫描策略列表"""
    from app.services.quant_scan import list_strategies
    return {"strategies": list_strategies()}


@app.get("/api/quant/signals")
async def quant_signals_api(request: Request, pwd: str = Depends(check_password),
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
    return await quant_jobs.run(
        key, lambda: scan_signals(strategy, True, bool(full)),
        force=bool(refresh))


@app.get("/api/quant/sentiment")
async def quant_sentiment_api(request: Request, pwd: str = Depends(check_password),
                              refresh: int = 0):
    """大盘情绪·智能点金（阳谱/阴谱+机构力道+金手指/银手指+信号日志+近3年回测）

    当日缓存+后台任务：首跑返回 status=scanning，前端轮询同一 URL（剥 refresh）。
    """
    from app.services import quant_jobs
    from app.services.market_sentiment import compute_sentiment_cached
    return await quant_jobs.run(
        "market_sentiment", compute_sentiment_cached, force=bool(refresh))


@app.get("/api/quant/trend")
async def quant_trend_api(request: Request, pwd: str = Depends(check_password),
                          mode: str = "strong", refresh: int = 0, full: int = 0):
    """趋势过滤（strong/oversold，full=1 全市场粗筛池）"""
    from app.services import quant_jobs
    from app.services.quant_scan import _TREND_MODES, scan_trend
    if mode not in _TREND_MODES:
        raise HTTPException(status_code=400, detail=f"未知模式: {mode}")
    key = f"trend_{mode}_{'market' if full else 'pool'}"
    return await quant_jobs.run(
        key, lambda: scan_trend(mode, True, bool(full)), force=bool(refresh))


@app.get("/api/quant/box")
async def quant_box_api(request: Request, pwd: str = Depends(check_password),
                        refresh: int = 0, full: int = 0):
    """箱体检测（full=1 全市场粗筛池）"""
    from app.services import quant_jobs
    from app.services.quant_scan import scan_box
    key = f"box_{'market' if full else 'pool'}"
    return await quant_jobs.run(
        key, lambda: scan_box(True, bool(full)), force=bool(refresh))


@app.get("/api/quant/chip")
async def quant_chip_api(request: Request, pwd: str = Depends(check_password),
                         refresh: int = 0, full: int = 0):
    """筹码集中度扫描（full=1 全市场粗筛池）"""
    from app.services import quant_jobs
    from app.services.quant_scan import scan_chip
    key = f"chip_{'market' if full else 'pool'}"
    return await quant_jobs.run(
        key, lambda: scan_chip(True, bool(full)), force=bool(refresh))


@app.get("/api/quant/chip/detail")
async def quant_chip_detail_api(request: Request, pwd: str = Depends(check_password),
                                symbol: str = ""):
    """单股筹码分布明细（画图用）"""
    from app.services import quant_jobs
    from app.services.quant_scan import chip_detail
    if not symbol:
        raise HTTPException(status_code=400, detail="缺少股票代码")
    try:
        return await asyncio.to_thread(chip_detail, symbol)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8090)
