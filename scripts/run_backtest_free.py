"""Preliminary backtest of S1–S5 on FREE public data (no Alpaca keys needed).

Data (downloaded once into data_free/, see data_free/SOURCES.md):
  kr/  ETFs + 12 large caps, daily, split/dividend adjusted, 2015-01 .. 2026-04
  bb/  all 20 S2 large caps, daily, adjusted, 2019-01 .. 2026-08
  cr/  BTC/ETH daily spot (Binance USDT pairs) 2017-08 .. 2026-11, Fear&Greed 2018-02 ..

  python scripts/run_backtest_free.py

This is a PRELIMINARY check. Final numbers must be re-run on Alpaca data
(scripts/run_backtest.py) once keys exist.
"""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot.backtest import passes_criteria, run_backtest, stats_from_equity  # noqa: E402
from tradebot.config import CostConfig, get_settings  # noqa: E402
from tradebot.regime import compute_regime  # noqa: E402
from tradebot.strategies import Capitulation, CryptoTrend, ETFTrend, Pullback, SectorRotation  # noqa: E402

D = ROOT / "data_free"
# Backtest proxy for "paused, reviewed, restarted by hand": restart after ~1 month
RESUME_AFTER = 21
COLS = ["open", "high", "low", "close", "volume"]


def _kr(sym):
    df = pd.read_csv(D / "kr" / f"{sym}.csv", parse_dates=["timestamps"], index_col="timestamps")
    df.index = df.index.normalize()
    return df[COLS].astype(float)


def _bb(sym):
    df = pd.read_csv(D / "bb" / f"bb_{sym}.csv", parse_dates=["Date"], index_col="Date")
    f = df["Adj Close"] / df["Close"]  # adjust OHLC for dividends/splits
    out = pd.DataFrame({"open": df["Open"] * f, "high": df["High"] * f, "low": df["Low"] * f,
                        "close": df["Adj Close"], "volume": df["Volume"]})
    return out.astype(float)


def _cr(name):
    df = pd.read_csv(D / "cr" / f"{name}.csv", parse_dates=["timestamp"], index_col="timestamp")
    df.index = df.index.tz_localize(None).normalize()
    return df[COLS].astype(float)


def _fg():
    df = pd.read_csv(D / "cr" / "fg.csv", parse_dates=["timestamp"])
    s = pd.Series(df["fear_greed_value"].values, index=df["timestamp"].dt.tz_localize(None).dt.normalize())
    return s[~s.index.duplicated()].sort_index()


def load():
    bars = {s: _kr(s) for s in [p.stem for p in (D / "kr").glob("*.csv")]}
    bars_bb = {p.stem[3:]: _bb(p.stem[3:]) for p in (D / "bb").glob("bb_*.csv")}
    bars["BTC/USD"], bars["ETH/USD"] = _cr("btc"), _cr("eth")
    return bars, bars_bb, _fg()


def yearly(equity: pd.Series) -> pd.Series:
    y = equity.resample("YE").last()
    first = equity.iloc[0]
    return pd.concat([pd.Series([first], index=[equity.index[0]]), y]).pct_change().dropna()


def fmt_row(name, st, ok, reasons, stopped):
    verdict = "проходит" if ok else "НЕ проходит: " + "; ".join(reasons)
    stop = f" | первая пауза {stopped.date()}" if stopped is not None else ""
    return (f"{name}\n"
            f"  CAGR {st['CAGR']:.1%} | MaxDD {st['MaxDD']:.1%} | Sharpe {st['Sharpe']:.2f} | "
            f"Calmar {st['Calmar']:.2f} | сделок {st['Trades']} | в рынке {st['Exposure']:.0%} | "
            f"оборот {st['Turnover/yr']:.1f}x/год{stop}\n"
            f"  buy&hold тех же активов: CAGR {st['BH_CAGR']:.1%} | MaxDD {st['BH_MaxDD']:.1%}\n"
            f"  критерии: {verdict}")


def main():
    settings = get_settings()
    bars, bars_bb, fg = load()
    regime = compute_regime(bars["BTC/USD"]["close"], None, fg)
    s2_syms_kr = [s for s in Pullback().symbols if s in bars]

    s5 = Capitulation()
    s5.fear_greed = fg
    runs = [
        ("S1 ETF-тренд SPY/QQQ (2016–2026.04)", ETFTrend(), bars, "2016-01-01"),
        ("S2 Откат RSI2, 20 акций (2020–2026.08)", Pullback(), bars_bb, "2020-01-01"),
        (f"S2 Откат RSI2, {len(s2_syms_kr)} акций (2016–2026.04)", Pullback(symbols=s2_syms_kr), bars, "2016-01-01"),
        ("S3 Ротация секторов (2016–2026.04)", SectorRotation(), bars, "2016-01-01"),
        ("S4 Крипто-тренд + режим (2018–2026.11)", CryptoTrend(), bars, "2018-01-01"),
        ("S5 Капитуляция (2018–2026.11)", s5, bars, "2018-01-01"),
    ]

    out = ["ПРЕДВАРИТЕЛЬНЫЙ БЭКТЕСТ S1–S5 НА БЕСПЛАТНЫХ ДАННЫХ",
           f"Издержки: акции {settings.costs.stock_cost_bps:.0f} б.п., крипта "
           f"{settings.costs.crypto_cost_bps:.0f} б.п. на сторону. Решение на закрытии, сделка на следующем баре.",
           ""]
    table = []
    for label, st, b, start in runs:
        for stop in (False, True):
            r = run_backtest(st, b, settings, regime=regime, start=start, basket_stop=stop,
                             resume_after=RESUME_AFTER if stop else None)
            ok, reasons = passes_criteria(r.stats)
            tag = (f"со стопом −15% → пауза {RESUME_AFTER} баров → перезапуск" if stop else "без стопа корзины")
            out.append(fmt_row(f"{label} — {tag}", r.stats, ok, reasons, r.stopped_at))
            if not stop:
                yr = yearly(r.equity)
                bh = yearly(r.benchmark)
                out.append("  по годам (стратегия / buy&hold): " + ", ".join(
                    f"{d.year}: {v:+.0%}/{bh.get(d, np.nan):+.0%}" for d, v in yr.items()))
                # cost sensitivity: double costs
                c2 = replace(settings, costs=CostConfig(settings.costs.stock_cost_bps * 2,
                                                        settings.costs.crypto_cost_bps * 2))
                r2 = run_backtest(st, b, c2, regime=regime, start=start, basket_stop=False)
                out.append(f"  при двойных издержках: CAGR {r2.stats['CAGR']:.1%}, MaxDD {r2.stats['MaxDD']:.1%}")
                table.append({"strategy": label, **{k: r.stats[k] for k in
                              ["CAGR", "MaxDD", "Sharpe", "Calmar", "Trades", "Exposure", "BH_CAGR", "BH_MaxDD"]},
                              "passes": ok, "reasons": "; ".join(reasons)})
            out.append("")

    # Correlation of daily returns between strategies (no stop), on the common period
    eqs = {}
    for label, st, b, start in runs:
        r = run_backtest(st, b, settings, regime=regime, start=start, basket_stop=False)
        eqs[label.split(" ")[0] + ("" if "20 акций" not in label else "(20)")] = r.equity
    rets = pd.DataFrame({k: v.pct_change() for k, v in eqs.items()}).dropna()
    out.append("Корреляция дневных доходностей (общий период, торговые дни акций):")
    out.append(rets.corr().round(2).to_string())

    rep = ROOT / "reports"
    rep.mkdir(exist_ok=True)
    (rep / "backtest_free_data.txt").write_text("\n".join(out))
    pd.DataFrame(table).to_csv(rep / "backtest_free_data.csv", index=False)
    print("\n".join(out))


if __name__ == "__main__":
    main()
