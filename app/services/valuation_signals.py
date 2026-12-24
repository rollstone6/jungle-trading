"""Causal PE timing experiments. Read signals at close, rebalance at the next close."""
from __future__ import annotations

import numpy as np
import pandas as pd

# PE / 均值 - 1 的浮点运算可能把精确 10% 计算成 0.10000000000000009。
# 只吸收机器舍入误差，保持严格的减仓线和含等号的再进入线。
PREMIUM_EPS = 1e-12

METHODS = {
    'premium': '原溢价规则',
    'percentile': '滚动分位',
    'trend': '溢价 + 趋势确认',
    'staged': '分档减仓与回补',
    'rank_rebound': '分位减仓 + 趋势回补',
}


def _check_sessions(df: pd.DataFrame) -> None:
    days = df["date"].dt.normalize()
    if not days.is_unique or not days.is_monotonic_increasing:
        raise ValueError("回测交易日必须按日期严格递增，每日只允许一条记录")


def features(df: pd.DataFrame, pe_delay: int = 0) -> pd.DataFrame:
    _check_sessions(df)
    if pe_delay < 0 or not np.isfinite(df[["close", "pe"]]).all().all():
        raise ValueError("估值时滞或回测数据无效")
    d = df[['date', 'close', 'pe']].copy()
    d['pe'] = d['pe'].shift(pe_delay)
    roll = d['pe'].rolling(2440, min_periods=600)
    d['roll_mean'] = roll.mean()
    d['premium'] = d['pe'] / d['roll_mean'] - 1
    d['rank'] = roll.rank(method='average', pct=True)
    d['ma60'] = d['close'].rolling(60).mean()
    return d.dropna().reset_index(drop=True)


def simulate(d, method, exit_premium=.5, reenter_premium=.1, exit_ratio=1., fee=.001):
    """Start at 100%. New target exposure earns returns only after the execution close."""
    if method not in METHODS or len(d) < 2 or not 0 <= reenter_premium < exit_premium or not 0 < exit_ratio <= 1:
        raise ValueError('回测样本或阈值无效')
    _check_sessions(d)
    c = d.close.to_numpy(dtype=float)
    p = d.premium.to_numpy(dtype=float)
    dates = d.date.dt.strftime('%Y-%m-%d').tolist()
    pe, rank, ma = (d[k].to_numpy(dtype=float) for k in ('pe', 'rank', 'ma60'))
    floor, mid = 1 - exit_ratio, 1 - exit_ratio / 2
    middle_premium = (exit_premium + reenter_premium) / 2
    target = exposure = 1.
    returns, exposures, moves, events = np.zeros(len(d)), np.ones(len(d)), np.zeros(len(d)), []
    benchmark = np.r_[0., c[1:] / c[:-1] - 1]
    for i in range(len(d)):
        if i:
            change = benchmark[i]
            gross = exposure * change
            exposure = exposure * (1 + change) / (1 + gross)
            if events and events[-1]['index'] == i - 1:
                moves[i] = abs(target - exposure)
                exposure = target
            returns[i] = (1 + gross) * (1 - moves[i] * fee) - 1
        exposures[i] = exposure
        previous = target
        why = ''
        above_exit = p[i] > exit_premium + PREMIUM_EPS
        at_reentry = p[i] <= reenter_premium + PREMIUM_EPS
        if method == 'staged':
            if at_reentry:
                target, why = 1., '溢价回到再进入线'
            elif p[i] > exit_premium + .15 + PREMIUM_EPS:
                target, why = floor, '溢价超过减仓线 15 个百分点'
            elif target > mid and above_exit:
                target, why = mid, '超过减仓线，先执行一半减仓额度'
            elif target < mid and p[i] <= middle_premium + PREMIUM_EPS:
                target, why = mid, '溢价回到两条线的中点，先回补一档'
        else:
            if method in ('percentile', 'rank_rebound'):
                trim, enter = rank[i] >= .85, rank[i] <= .55
                trim_why, enter_why = '滚动 PE 分位达到 85%', '滚动 PE 分位回到 55% 以内'
                if method == 'rank_rebound':
                    enter = enter and c[i] >= ma[i]
                    enter_why += '且收盘站上 MA60'
            elif method == 'trend':
                trim, enter = above_exit and c[i] < ma[i], at_reentry and c[i] >= ma[i]
                trim_why, enter_why = '高溢价且收盘跌破 MA60', '溢价回落且收盘站上 MA60'
            else:
                trim, enter = above_exit, at_reentry
                trim_why, enter_why = '超过减仓溢价线', '溢价回到再进入线'
            if target == 1 and trim:
                target, why = floor, trim_why
            elif target < 1 and enter:
                target, why = 1., enter_why
        if target != previous:
            events.append({'index': i, 'date': dates[i], 'effective_date': dates[i+1] if i+1 < len(d) else None,
                           'act': '减仓' if target < previous else '再进入', 'before': round(previous * 100, 1),
                           'after': round(target * 100, 1), 'reason': why, 'pe': round(pe[i], 2),
                           'premium': round(p[i] * 100, 1), 'rank': round(rank[i] * 100, 1)})
    return {'returns': returns, 'benchmark': benchmark, 'moves': moves, 'exposure': exposures, 'events': events}


def performance(r):
    nav = np.r_[1., np.cumprod(1 + r)]
    yrs = len(r) / 244
    dd = (nav / np.maximum.accumulate(nav) - 1).min()
    return {'total_return_pct': round(float(nav[-1] - 1) * 100, 1),
            'cagr_pct': round(float(nav[-1] ** (1 / yrs) - 1) * 100, 2) if yrs else 0.,
            'max_drawdown_pct': round(float(dd) * 100, 1),
            'sharpe': round(float(r.mean() / r.std() * np.sqrt(244)), 2) if len(r) and r.std() else 0.}


def summarize(d, run, start=0, stop=None, horizon=20):
    stop = len(d) if stop is None else stop
    if not 0 <= start < stop <= len(d) or stop - max(start, 1) < 1:
        raise ValueError('回测区间无可用收益')
    sample = slice(max(start, 1), stop)
    events = [e for e in run['events'] if start <= e['index'] < stop]
    outcomes = {'减仓': [], '再进入': []}
    for e in events:
        execution = e['index'] + 1
        if execution + horizon < stop:
            outcomes[e['act']].append(float(d.close.iloc[execution + horizon] / d.close.iloc[execution] - 1))
    signal = {action: {'samples': len(r), 'hits': int(sum((x < 0 if action == '减仓' else x > 0) for x in r)),
                       'mean_pct': round(float(np.mean(r)) * 100, 2) if r else None} for action,r in outcomes.items()}
    return {'strategy': performance(run['returns'][sample]), 'buy_hold': performance(run['benchmark'][sample]),
            'time_in_market_pct': round(float(np.mean(run['exposure'][sample] > .5)) * 100, 1),
            'avg_exposure_pct': round(float(run['exposure'][sample].mean()) * 100, 1),
            'turnover': round(float(run['moves'][sample].sum()), 2),
            'event_count': len(events), 'signals': signal, 'events': events,
            'period': f'{d.date.iloc[start]:%Y-%m-%d} ~ {d.date.iloc[stop-1]:%Y-%m-%d}'}
