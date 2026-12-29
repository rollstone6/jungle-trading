"""在临时目录运行完整网页。测试账户、持仓和会话均随进程退出清除。"""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import date, timedelta

import uvicorn

ROOT = Path(__file__).resolve().parents[1]


def seed(database):
    database.init_db()
    bars = []
    for i in range(400):
        day = date(2026, 12, 28) - timedelta(days=i)
        if day.weekday() < 5:
            px = round(24 - i * .01, 2)
            bars.append(dict(date=day.isoformat(), open=px - .2, close=px, low=px - .7,
                             high=px + .8, volume=1200 - i))
    with closing(database.get_db()) as db, db:
        for i, name in enumerate(("测试甲", "较长名称的指数交易型开放式基金", "样本丙")):
            db.execute("""INSERT INTO positions
                (code,name,sector,quantity,cost_price,latest_price,change_pct,high,low,open_price,
                 volume,news,quote_time,kline_data)
                VALUES(?,?,'行业样例',200,12.5,24,?,25,23,23.5,500,?,'2026-12-28 15:00:00',?)""",
                       (f"60000{i + 1}", name, i - 1, '[{"title":"合成公告"}]', json.dumps(bars[::-1])))


def check(target):
    for name in ("app", "static", "templates"):
        shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "robots.txt", target)
    sys.path.insert(0, str(target))
    os.chdir(target)
    os.environ.update(SITE_PASSWORD=secrets.token_urlsafe(24), SITE_USERNAME="fixture-owner")
    from app import main
    from app.models import database

    if database.DB_PATH.parent.resolve() != target.resolve() / "data":
        raise RuntimeError("未使用隔离测试数据库")
    seed(database)

    async def offline(*args, **kwargs):
        return {}

    main._start_scheduler = lambda: None
    main.refresh_positions = main.fetch_realtime_tencent = main._fetch_backtest_klines = offline
    main.get_available_dates = lambda: []
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        config = uvicorn.Config(main.app, access_log=False, log_level="warning", lifespan="off")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            if not server.started:
                raise RuntimeError("本地服务未就绪")
            subprocess.run(["node", str(ROOT / "tests/workbench_browser.cjs"), url],
                           check=True, cwd=ROOT, timeout=180)
        finally:
            server.should_exit = True
            thread.join(timeout=8)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="jungle-ui-") as temp:
        try:
            check(Path(temp))
        finally:
            os.chdir(ROOT)
