"""Offline comparison: python -m scripts.valuation_signal_compare INPUT_DIR OUTPUT_JSON."""
import argparse
import json
from pathlib import Path

import pandas as pd

from app.services.valuation import PE_INDEXES
from app.services.valuation_signals import METHODS, features, simulate, summarize

WINDOWS = {
    'early': ('2018-01-01', '2021-12-31'),
    'recent': ('2022-01-01', '2026-12-21'),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    comparison = {}
    for name in PE_INDEXES:
        raw = pd.read_csv(args.inputs / f'{name}.csv', parse_dates=['date'])
        comparison[name] = {}
        for delay in (0, 1):
            frame = features(raw, pe_delay=delay)
            for window, (lo, hi) in WINDOWS.items():
                start = int(frame.date.searchsorted(pd.Timestamp(lo)))
                stop = int(frame.date.searchsorted(pd.Timestamp(hi), side='right'))
                if stop - start < 252:
                    raise ValueError(f'{name}: {window} 样本不足')
                for method in METHODS:
                    trial = simulate(frame, method)
                    summary = summarize(frame, trial, start, stop)
                    comparison[name].setdefault(f'{delay}:{window}', {})[method] = summary
    args.output.write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
