"""Backtest all strategies and print/save a report.

  python scripts/run_backtest.py --synthetic            # no API keys needed
  python scripts/run_backtest.py --start 2016-01-01     # real Alpaca data
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.backtest import format_stats, passes_criteria, run_backtest  # noqa: E402
from tradebot.config import get_settings  # noqa: E402
from tradebot.data import load_bars, synthetic_bars  # noqa: E402
from tradebot.regime import compute_regime, fetch_fear_greed, fetch_stablecoin_supply  # noqa: E402
from tradebot.strategies import all_strategies  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--crypto-start", default="2018-01-01")
    args = ap.parse_args()

    settings = get_settings()
    strategies = all_strategies()
    symbols = sorted({s for st in strategies for s in st.symbols})
    if args.synthetic:
        bars = synthetic_bars(symbols)
        stable = fg = None
    else:
        bars = load_bars(symbols, start="2015-01-01", end=None, settings=settings)
        try:
            stable, fg = fetch_stablecoin_supply(), fetch_fear_greed()
        except Exception as e:
            print(f"[regime] внешние данные недоступны ({e}); использую только цену BTC")
            stable = fg = None

    btc = bars.get("BTC/USD")
    regime = compute_regime(btc["close"], stable, fg) if btc is not None else None

    lines = []
    for st in strategies:
        if hasattr(st, "fear_greed"):
            st.fear_greed = fg
        start = args.crypto_start if st.asset_class == "crypto" else args.start
        res = run_backtest(st, bars, settings, regime=regime, start=None if args.synthetic else start)
        ok, reasons = passes_criteria(res.stats)
        txt = format_stats(res.strategy, res.stats, ok, reasons)
        if res.stopped_at is not None:
            txt += f"\n  ⛔ корзина остановлена по просадке -15% на {res.stopped_at.date()}"
        lines.append(txt)
        print(txt, "\n")

    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    tag = "synthetic" if args.synthetic else "real"
    (out / f"backtest_{tag}.txt").write_text("\n\n".join(lines))
    print(f"Отчёт: reports/backtest_{tag}.txt")


if __name__ == "__main__":
    main()
