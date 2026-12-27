"""小股票池批处理。按代码去重，保留输入顺序和各脚本自己的失败处理。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import TypeVar

from app.services.market import fetch_kline_sina_minute, fetch_kline_tencent

T = TypeVar("T")


async def fetch_by_symbol(codes: Iterable[str], fetch: Callable[[str], Awaitable[T]]) -> dict[str, T]:
    """只在当前批次内复用结果。与 Web 扫描一致，同时最多 4 个标的取数。"""
    slots = asyncio.Semaphore(4)
    symbols = list(dict.fromkeys(codes))

    async def one(code):
        async with slots:
            return await fetch(code)

    values = await asyncio.gather(*(one(code) for code in symbols))
    return dict(zip(symbols, values))


async def fetch_sweep(stocks: list[dict], scale: str) -> tuple[list[dict], dict[str, list[dict]]]:
    """三个全池扫描脚本共用行情入口。单股取数异常仍只跳过该股。"""
    pool = {}
    for stock in stocks:
        pool.setdefault(stock["symbol"], stock)

    async def bars(code):
        try:
            if scale == "1d":
                return await fetch_kline_tencent(code, days=550, full_date=True)
            return await fetch_kline_sina_minute(code, scale=int(scale[:-1]))
        except Exception:
            return []

    return list(pool.values()), await fetch_by_symbol(pool, bars)
