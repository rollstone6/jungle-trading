#!/usr/bin/env python
"""量化管线 CLI：python scripts/quant_pipeline.py [ingest|run] [fast slow]

run    = 完整闭环（默认自适应，指定 fast slow 时使用固定参数）
ingest = 只更新行情库
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import quant_pipeline as qp  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("ingest", "run"), nargs="?", default="run")
    parser.add_argument("fast", type=int, nargs="?")
    parser.add_argument("slow", type=int, nargs="?")
    args = parser.parse_args(argv)
    if args.mode == "ingest":
        if args.fast is not None:
            parser.error("ingest 不接受均线参数")
        stats = asyncio.run(qp.ingest(qp.STOCK_LIST))
        print(json.dumps(stats, ensure_ascii=False, indent=1))
        failed = [s["symbol"] for s in qp.STOCK_LIST if not stats.get(s["symbol"], {}).get("bars")]
        if failed:
            print(f"行情拉取失败: {','.join(failed)}", file=sys.stderr)
        return int(not stats or bool(failed))
    else:
        adaptive = args.fast is None
        if not adaptive and (args.slow is None or not 2 <= args.fast < args.slow <= 250):
            parser.error("请同时指定 fast、slow 并满足 2 ≤ fast < slow ≤ 250")
        payload = asyncio.run(qp.run_pipeline(args.fast, args.slow, trigger="cli", adaptive=adaptive))
        print(f"run_id={payload['run_id']} ok={len(payload['stocks'])} failed={payload['failed']}")
        for r in payload["stocks"]:
            m = r["metrics"]
            print(f"  {r['code']} {r['name']:<6} bars={r['bars']} "
                  f"ret={m['total_return']}% dd={m['max_drawdown']}% "
                  f"sharpe={m['sharpe']} trades={m['trade_count']}")
        return int(bool(payload["failed"]))


if __name__ == "__main__":
    sys.exit(main())
