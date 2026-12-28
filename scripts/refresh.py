#!/usr/bin/env python3
"""定时任务 - 刷新行情数据"""
import asyncio
import json
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

# 允许从仓库任意位置运行：python scripts/refresh.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.database import get_db, init_db
from app.services.home_daily import SHANGHAI, apply_quotes, refresh_positions
from app.services.market import fetch_realtime_tencent


async def refresh_all() -> int:
    """仅更新有效报价，空行情保留旧快照并通知定时任务失败。"""
    with closing(get_db()) as conn:
        positions = [
            {"code": row["code"], "kline": json.loads(row["kline_data"] or "[]")}
            for row in conn.execute("SELECT code, kline_data FROM positions")
        ]
    if not positions:
        print("无持仓数据")
        return 0

    codes = [p["code"] for p in positions]
    quotes = await fetch_realtime_tencent(codes)
    updated = await asyncio.to_thread(apply_quotes, positions, quotes)
    if not updated:
        print("未获取有效的新报价，已保留原有行情。", file=sys.stderr)
        return 1
    await refresh_positions(positions, updated, datetime.now(SHANGHAI))
    print(f"行情已刷新 {len(updated)}/{len(codes)}，跳过 {len(codes) - len(updated)}")
    return 0


def main():
    init_db()
    return asyncio.run(refresh_all())


if __name__ == "__main__":
    sys.exit(main())
