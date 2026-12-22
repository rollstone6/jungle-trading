#!/usr/bin/env python3
"""测试回测功能"""
import asyncio
import sys
from pathlib import Path

# 自动定位仓库根目录，不再依赖服务器硬编码路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.market import fetch_kline_baidu
from app.services.backtest import run_backtest, get_available_strategies


def test_offline_backtest():
    """使用固定的合成日线验证两个策略，不依赖实时行情。"""
    import math
    from datetime import date, timedelta

    bars = []
    for i in range(120):
        price = 20 + 2 * math.sin(i / 6)
        bars.append(dict(date=(date(2025, 1, 1) + timedelta(days=i)).isoformat(),
                         open=price, high=price + 1, low=price - 1,
                         close=price, volume=100000))
    for strategy in ("ma", "macd"):
        result = run_backtest(klines=bars, strategy_name=strategy,
                              initial_cash=100000, commission=0.001)
        assert result["success"], result
        assert result["strategy"] == strategy
        assert math.isfinite(result["final_value"])
        assert result["total_trades"] > 0


async def network_smoke():
    """测试回测功能"""
    # 获取测试数据
    code = "603629"  # 利通电子
    print(f"获取 {code} 的K线数据...")
    klines = await fetch_kline_baidu(code, 120)
    
    if not klines:
        print("❌ 获取K线数据失败")
        return False
    
    print(f"✓ 获取到 {len(klines)} 条K线数据")
    
    # 显示可用策略
    strategies = get_available_strategies()
    print(f"\n可用策略: {len(strategies)}")
    for s in strategies:
        print(f"  - {s['display_name']}: {s['description']}")
    
    # 运行回测
    print("\n" + "="*50)
    print("运行均线策略回测...")
    print("="*50)
    
    result = run_backtest(
        klines=klines,
        strategy_name='ma',
        initial_cash=100000,
        commission=0.001
    )
    
    if result['success']:
        print(f"✓ 回测成功")
        print(f"策略: {result['strategy']}")
        print(f"初始资金: ¥{result['initial_cash']:,.2f}")
        print(f"最终价值: ¥{result['final_value']:,.2f}")
        print(f"总收益率: {result['total_return']}%")
        print(f"年化收益: {result['annual_return']}%")
        print(f"夏普比率: {result['sharpe_ratio']}")
        print(f"最大回撤: {result['max_drawdown']}%")
        print(f"交易次数: {result['total_trades']}")
        print(f"胜率: {result['win_rate']}%")
    else:
        print(f"❌ 回测失败: {result.get('error', '未知错误')}")
    
    ma_ok = result["success"]
    # 测试 MACD 策略
    print("\n" + "="*50)
    print("运行 MACD 策略回测...")
    print("="*50)
    
    result = run_backtest(
        klines=klines,
        strategy_name='macd',
        initial_cash=100000,
        commission=0.001
    )
    
    if result['success']:
        print(f"✓ 回测成功")
        print(f"策略: {result['strategy']}")
        print(f"总收益率: {result['total_return']}%")
        print(f"夏普比率: {result['sharpe_ratio']}")
        print(f"最大回撤: {result['max_drawdown']}%")
        print(f"交易次数: {result['total_trades']}")
        print(f"胜率: {result['win_rate']}%")
    else:
        print(f"❌ 回测失败: {result.get('error', '未知错误')}")


    return ma_ok and result["success"]


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(network_smoke()) else 1)
