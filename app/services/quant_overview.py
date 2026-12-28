"""信号、趋势、箱体和筹码综合扫描。仅显式启动，按代码逐批发布，查询时匹配当前持仓。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from concurrent.futures import CancelledError, FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from datetime import datetime
from typing import NamedTuple
from uuid import uuid4

from app.models import database
from app.services import overview_market, quant_scan
from app.services.home_daily import SHANGHAI

logger = logging.getLogger(__name__)
PAGE_SIZE = 50
# 每个组合只保留一轮结果。可跨进程查看进度，工作进程退出后不永久占用扫描入口。
LEASE_SECONDS = 180
_COORDINATOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="overview")
FILTERS = {
    "all": "1", "signal": "sig", "trend": "passed", "box": "boxed",
    "any": "hits > 0", "triple": "hits = 3", "error": "failed", "shift": "shift_triggered",
}


class Spec(NamedTuple):
    scope: str
    strategy: str
    mode: str

    @property
    def key(self):
        return ":".join(self)


class Busy(Exception):
    pass


def holdings() -> dict[str, str]:
    # 与持仓清单一致，按代码匹配，不读取交易金额、成本和数量。
    with closing(database.get_db()) as conn:
        return dict(conn.execute("SELECT code, name FROM positions ORDER BY code"))


def _now():
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def _connection():
    # 独立于账户数据库，扫描写入不与持仓编辑、登录争锁。
    path = database.DB_PATH.with_name("quant_overview.sqlite3")
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                key TEXT PRIMARY KEY, token TEXT UNIQUE, status TEXT, heartbeat REAL,
                started TEXT, finished TEXT DEFAULT '', total INTEGER DEFAULT 0,
                source TEXT DEFAULT '', warning TEXT DEFAULT '', error TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS results(
                key TEXT, symbol TEXT, name TEXT, sig INTEGER, passed INTEGER, boxed INTEGER,
                failed INTEGER, signal_date TEXT, payload TEXT, PRIMARY KEY(key, symbol)
            );
            CREATE TABLE IF NOT EXISTS chip_shifts(
                key TEXT, symbol TEXT, token TEXT NOT NULL, eligible INTEGER NOT NULL,
                triggered INTEGER NOT NULL, strength REAL, PRIMARY KEY(key, symbol)
            ) WITHOUT ROWID;
        """)
        yield db


def _active(db):
    return db.execute("SELECT * FROM runs WHERE status='scanning' AND heartbeat >= ?",
                      (time.time() - LEASE_SECONDS,)).fetchone()


def start(spec: Spec, positions: dict):
    """用短写事务原子取得唯一任务，不在持锁期间取行情。"""
    token, started = uuid4().hex, _now()
    with _connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        active = _active(db)
        if active:
            if active["key"] != spec.key:
                raise Busy
            return
        db.execute("UPDATE runs SET status='stopped', warning='任务中断，请重新扫描' WHERE status='scanning'")
        old = db.execute("SELECT * FROM runs WHERE key=?", (spec.key,)).fetchone()
        refresh = bool(old and old["status"] == "ready" and old["started"][:10] == started[:10])
        db.execute("DELETE FROM results WHERE key=?", (spec.key,))
        db.execute("DELETE FROM chip_shifts WHERE key=?", (spec.key,))
        db.execute("""INSERT OR REPLACE INTO runs(key,token,status,heartbeat,started)
                       VALUES(?,?,'scanning',?,?)""", (spec.key, token, time.time(), started))
    _COORDINATOR.submit(_run, spec, token, positions, refresh)


def stop(spec: Spec, token: str):
    with _connection() as db, db:
        db.execute("""UPDATE runs SET status='stopped', finished=?
                      WHERE key=? AND token=? AND status='scanning'""", (_now(), spec.key, token))


def _universe(scope, positions, cancelled):
    if scope == "market":
        pool, info = overview_market.market_universe(cancelled)
    else:
        pool, info = quant_scan._pool(), {"source": "策略股票池", "warning": ""}
    if not pool:
        raise ValueError("股票名单为空")
    # 持仓优先，补上不在 A 股名单中的 ETF 等。存在于名单时使用统一行情名称。
    names = dict(positions)
    names.update((stock["symbol"], stock["name"]) for stock in pool)
    return [{"symbol": code, "name": name or code} for code, name in names.items()], info


def _one(stock, evaluator, refresh):
    def load(period):
        try:
            return overview_market.load_bars(stock["symbol"], period, refresh)
        except Exception:
            return None

    try:
        daily = load("1d")
        minutes = load("60m") if evaluator.intraday else None
        row = evaluator.evaluate(stock, daily, minutes)
        data = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except Exception:
        logger.exception("综合扫描单只标的异常")
        row = {**stock, "date": None, "price": None, "signal": None, "trend": None, "box": None,
               "errors": {k: "计算失败" for k in ("signal", "trend", "box")}}
        data = json.dumps(row, ensure_ascii=False)
    result = (stock["symbol"], stock["name"], bool(row["signal"]) and "signal" not in row["errors"],
              bool((row["trend"] or {}).get("pass")), bool(row["box"]), bool(row["errors"]),
              (row["signal"] or {}).get("date") or "", data)
    shift = row.get("chipShift") or {}
    eligible = bool(shift.get("available") and shift.get("confirmed"))
    triggered = eligible and bool(shift.get("triggered"))
    return result, (eligible, triggered, shift.get("strengthPp") if triggered else None)


def _run(spec, token, positions, refresh):
    """流水线最多保留四只进行中标的，逐批提交。停止后迟到的旧批次不能覆盖新任务。"""
    with _connection() as db:
        def cancelled():
            return not db.execute("SELECT 1 FROM runs WHERE token=? AND status='scanning'", (token,)).fetchone()

        def publish(batch):
            with db:
                changed = db.execute("UPDATE runs SET heartbeat=? WHERE token=? AND status='scanning'",
                                     (time.time(), token))
                if not changed.rowcount:
                    raise CancelledError
                db.executemany("INSERT INTO results VALUES(?,?,?,?,?,?,?,?,?)",
                               [(spec.key, *result) for result, _ in batch])
                # 与原表原子发布，兼容旧库且轮询统计时无需逐行解析 JSON。
                db.executemany("INSERT INTO chip_shifts VALUES(?,?,?,?,?,?)",
                               [(spec.key, result[0], token, *shift) for result, shift in batch])

        try:
            if cancelled():
                return
            evaluator = quant_scan.OverviewEvaluator(spec.strategy, spec.mode)
            pool, info = _universe(spec.scope, positions, cancelled)
            with db:
                changed = db.execute("""UPDATE runs SET total=?,source=?,warning=?,heartbeat=?
                                WHERE token=? AND status='scanning'""",
                                     (len(pool), info["source"], info.get("warning", ""), time.time(), token))
                if not changed.rowcount:
                    return
            stocks = iter(pool)
            workers = quant_scan.MAX_WORKERS
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="overview-quote") as executor:
                pending, batch = set(), []
                last = time.monotonic()
                while True:
                    if cancelled():
                        return
                    while len(pending) < workers and (stock := next(stocks, None)):
                        pending.add(executor.submit(_one, stock, evaluator, refresh))
                    if not pending:
                        break
                    done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
                    batch.extend(job.result() for job in done)
                    if len(batch) >= 16 or time.monotonic() - last >= 1:
                        publish(batch)
                        batch.clear()
                        last = time.monotonic()
                publish(batch)
            status, error = "ready", ""
        except CancelledError:
            return
        except Exception:
            logger.exception("综合扫描未能完成")
            status, error = "error", "综合扫描未完成，请检查股票名单和行情服务后重试"
        with db:
            db.execute("""UPDATE runs SET status=?,error=?,finished=?
                          WHERE token=? AND status='scanning'""", (status, error, _now(), token))


def page(spec: Spec, positions: dict, *, page_number: int, query: str, held: bool, match: str):
    # 筛选发生在分页之前。持仓标签只在读快照时生成，不写进磁盘快照或共享行情缓存。
    with _connection() as db, db:
        db.execute("BEGIN")
        db.execute("CREATE TEMP TABLE current_holdings(symbol TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO current_holdings VALUES(?)", [(symbol,) for symbol in positions])
        active = _active(db)
        run = db.execute("SELECT * FROM runs WHERE key=?", (spec.key,)).fetchone()
        status = run["status"] if run else "idle"
        warnings = []
        if run and run["warning"]:
            warnings.append(run["warning"])
        if status == "scanning" and (not active or active["key"] != spec.key):
            status = "stopped"
            warnings.append("扫描已中断，请重新扫描")
        if run and run["started"][:10] != _now()[:10]:
            warnings.append("此轮扫描开始于 " + run["started"] + "，请留意行情日期")
        selected = """WITH items AS (
            SELECT r.*, h.symbol IS NOT NULL AS held, (sig + passed + boxed) AS hits,
                   s.eligible AS shift_eligible, s.triggered AS shift_triggered, s.strength AS shift_strength
            FROM results r LEFT JOIN current_holdings h USING(symbol)
            LEFT JOIN chip_shifts s ON s.key=r.key AND s.symbol=r.symbol AND s.token=:token
            WHERE r.key=:key
        ) """
        filters = ("(" + FILTERS[match] + ") AND (NOT :held OR held) AND "
                   "(instr(symbol, :query) OR instr(lower(name), :query))")
        params = {"key": spec.key, "token": run["token"] if run else "", "query": query.strip().lower(), "held": held}
        # FILTERS 只包含静态条件，用户输入全部绑定为参数。
        counts = dict(db.execute(selected + """
            SELECT count(*) AS processed, count(*) FILTER (WHERE held) AS held,
                   count(*) FILTER (WHERE sig) AS signal, count(*) FILTER (WHERE passed) AS trend,
                   count(*) FILTER (WHERE boxed) AS box, count(*) FILTER (WHERE hits>0) AS 'any',
                   count(*) FILTER (WHERE hits=3) AS triple, count(*) FILTER (WHERE failed) AS error,
                   count(*) FILTER (WHERE shift_eligible) AS shiftEligible,
                   count(*) FILTER (WHERE shift_triggered) AS shiftCount,
                   count(*) FILTER (WHERE shift_eligible IS NULL) AS legacy,
                   count(*) FILTER (WHERE """ + filters + ") AS matched FROM items", params).fetchone())
        processed, matched = counts.pop("processed"), counts.pop("matched")
        shift_eligible, shift_count = counts.pop("shiftEligible"), counts.pop("shiftCount")
        if counts.pop("legacy"):
            warnings.append("旧版扫描未计算筹码变动，请重新扫描")
        if status == "ready" and counts["held"] < len(positions):
            warnings.append("当前持仓有标的未在本轮扫描中，请重新扫描")
        if processed and counts["error"] == processed:
            warnings.append("所有已扫描标的均有缺数或计算异常，请核对明细")
        page_number = min(max(1, page_number), max(1, (matched + PAGE_SIZE - 1) // PAGE_SIZE))
        params.update(limit=PAGE_SIZE, offset=(page_number - 1) * PAGE_SIZE)
        order = ("held DESC, shift_strength DESC, symbol" if match == "shift" else
                 "held DESC, hits DESC, sig DESC, signal_date DESC, failed, symbol")
        rows = db.execute(selected + "SELECT held,payload FROM items WHERE " + filters +
                          " ORDER BY " + order + " LIMIT :limit OFFSET :offset", params)
        return {
            **spec._asdict(), "status": status, "runId": run["token"] if run else "",
            "busy": bool(active and active["key"] != spec.key),
            "active": Spec(*active["key"].split(":"))._asdict() if active else None,
            "startedAt": run["started"] if run else "", "fetchedAt": run["finished"] if run else "",
            "source": run["source"] if run else "", "warning": "。".join(warnings),
            "error": run["error"] if run else "", "total": run["total"] if run else 0,
            "processed": processed, "counts": counts, "matched": matched,
            "shiftCount": shift_count, "shiftEligible": shift_eligible,
            "page": page_number, "pageSize": PAGE_SIZE,
            "rows": [{**json.loads(row["payload"]), "held": bool(row["held"])} for row in rows],
        }
