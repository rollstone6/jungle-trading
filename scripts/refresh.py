#!/usr/bin/env python3
"""定时任务 - 刷新行情数据"""
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

# 允许从仓库任意位置运行：python scripts/refresh.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.database import get_db, init_db
from app.services.home_daily import SHANGHAI, refresh_positions
from app.services.market import fetch_realtime_tencent


async def refresh_all():
    """刷新所有持仓的行情数据"""
    conn = get_db()
    positions = [
        {"code": row["code"], "kline": json.loads(row["kline_data"] or "[]")}
        for row in conn.execute("SELECT code, kline_data FROM positions").fetchall()
    ]
    
    if not positions:
        conn.close()
        print("无持仓数据")
        return
    
    codes = [p["code"] for p in positions]
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 刷新行情: {codes}")
    
    # 获取实时行情
    quotes = await fetch_realtime_tencent(codes)
    
    for code in codes:
        q = quotes.get(code, {})
        if not q:
            continue
            
        # 更新实时价格
        conn.execute("""
            UPDATE positions 
            SET latest_price=?, change_pct=?, high=?, low=?, open_price=?, volume=?,
                quote_time=?, updated_at=CURRENT_TIMESTAMP
            WHERE code=?
        """, (
            q.get("latest_price", 0),
            q.get("change_pct", 0),
            q.get("high", 0),
            q.get("low", 0),
            q.get("open_price", 0),
            q.get("volume", 0),
            q.get("quote_time", ""),
            code
        ))
        
    conn.commit()
    conn.close()
    await refresh_positions(positions, quotes, datetime.now(SHANGHAI))
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 刷新完成")

def main():
    init_db()  # 首次运行时自动建库建表
    asyncio.run(refresh_all())

if __name__ == "__main__":
    main()
