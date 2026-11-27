"""Target-weight backtester for daily bars.

Weights decided at close t are held over t -> t+1 (shifted by one bar: no look-ahead).
Costs are charged on turnover. Optional basket stop (-15% from peak -> pause) from risk.py;
`resume_after` = bars of pause before the backtest restarts the basket (None = never).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import Settings
from .data import panel
from .risk import apply_basket_stop
from .strategies.base import Strategy


@dataclass
class Result:
    strategy: str
    equity: pd.Series
    benchmark: pd.Series
    weights: pd.DataFrame
    stats: dict
    stopped_at: pd.Timestamp | None


def periods_per_year(asset_class: str) -> int:
    return 365 if asset_class == "crypto" else 252


def stats_from_equity(equity: pd.Series, ppy: int) -> dict:
    rets = equity.pct_change().dropna()
    if rets.empty:
        return {}
    years = len(rets) / ppy
    cagr = equity.iloc[-1] ** (1 / years) - 1 if years > 0 and equity.iloc[-1] > 0 else np.nan
    vol = rets.std() * np.sqrt(ppy)
    sharpe = rets.mean() / rets.std() * np.sqrt(ppy) if rets.std() > 0 else np.nan
    dd = equity / equity.cummax() - 1
    max_dd = dd.min()
    return {
        "CAGR": cagr,
        "Vol": vol,
        "Sharpe": sharpe,
        "MaxDD": max_dd,
        "Calmar": cagr / abs(max_dd) if max_dd < 0 else np.nan,
        "Total": equity.iloc[-1] - 1,
    }


def run_backtest(strategy: Strategy, bars: dict[str, pd.DataFrame], settings: Settings,
                 regime: pd.Series | None = None, start: str | None = None,
                 basket_stop: bool = True, resume_after: int | None = None) -> Result:
    weights = strategy.generate(bars, regime)
    close = panel({s: bars[s] for s in weights.columns})
    weights = weights.reindex(close.index).ffill().fillna(0.0)
    if start:
        close, weights = close.loc[start:], weights.loc[start:]
    rets = close.pct_change().fillna(0.0)
    bps = settings.costs.crypto_cost_bps if strategy.asset_class == "crypto" else settings.costs.stock_cost_bps
    cost_rate = bps / 10_000

    stopped_at = None
    if basket_stop:
        weights, stopped_at = apply_basket_stop(weights, rets, settings.risk, cost_rate, resume_after)

    held = weights.shift(1).fillna(0.0)
    turnover = held.diff().abs().sum(axis=1).fillna(held.abs().sum(axis=1))
    port = (held * rets).sum(axis=1) - turnover * cost_rate
    equity = (1 + port).cumprod()
    bench = (1 + rets.mean(axis=1)).cumprod()  # equal-weight buy & hold of the same symbols

    ppy = periods_per_year(strategy.asset_class)
    st = stats_from_equity(equity, ppy)
    entries = ((held > 0) & (held.shift(1).fillna(0.0) == 0)).sum().sum()
    st.update({
        "Trades": int(entries),
        "Exposure": float((held.sum(axis=1) > 0).mean()),
        "Turnover/yr": float(turnover.sum() / max(len(turnover) / ppy, 1e-9)),
        "BH_CAGR": stats_from_equity(bench, ppy).get("CAGR", np.nan),
        "BH_MaxDD": stats_from_equity(bench, ppy).get("MaxDD", np.nan),
    })
    return Result(strategy.name, equity, bench, weights, st, stopped_at)


def passes_criteria(stats: dict, min_trades: int = 30) -> tuple[bool, list[str]]:
    """Acceptance rules from the knowledge base (section 6)."""
    reasons = []
    if not stats:
        return False, ["нет данных"]
    if stats["MaxDD"] < -0.25:
        reasons.append(f"просадка {stats['MaxDD']:.0%} хуже -25%")
    if not (stats["CAGR"] > 0):
        reasons.append("доходность не положительная")
    bh_calmar = stats["BH_CAGR"] / abs(stats["BH_MaxDD"]) if stats["BH_MaxDD"] < 0 else np.nan
    if pd.notna(bh_calmar) and pd.notna(stats["Calmar"]) and stats["Calmar"] <= bh_calmar:
        reasons.append("доходность/просадка не лучше buy & hold")
    if stats["Trades"] < min_trades:
        reasons.append(f"мало сделок ({stats['Trades']}) — статистика ненадёжна")
    return not reasons, reasons


def walk_forward(strategy_factory, param_grid: list[dict], bars, settings, regime=None,
                 train_years: int = 3, test_years: int = 1) -> pd.DataFrame:
    """Pick the best params (by Calmar) on each train window, evaluate on the next test window."""
    close = panel(bars)
    start, end = close.index.min(), close.index.max()
    ppy = periods_per_year(strategy_factory(**param_grid[0]).asset_class)
    rows = []
    t0 = start
    while True:
        train_end = t0 + pd.DateOffset(years=train_years)
        test_end = train_end + pd.DateOffset(years=test_years)
        if test_end > end:
            break
        best, best_score = None, -np.inf
        for params in param_grid:
            r = run_backtest(strategy_factory(**params), bars, settings, regime, basket_stop=False)
            eq = r.equity.loc[t0:train_end]
            s = stats_from_equity(eq / eq.iloc[0], ppy).get("Calmar", np.nan)
            if pd.notna(s) and s > best_score:
                best, best_score = params, s
        if best is None:
            best = param_grid[0]
        r = run_backtest(strategy_factory(**best), bars, settings, regime, basket_stop=False)
        eq = r.equity.loc[train_end:test_end]
        st = stats_from_equity(eq / eq.iloc[0], ppy)
        rows.append({"test_start": train_end.date(), "test_end": test_end.date(), "params": best, **st})
        t0 = t0 + pd.DateOffset(years=test_years)
    return pd.DataFrame(rows)


def format_stats(name: str, st: dict, ok: bool, reasons: list[str]) -> str:
    if not st:
        return f"{name}: нет данных"
    verdict = "✅ проходит" if ok else "❌ не проходит: " + "; ".join(reasons)
    return (f"{name}\n  CAGR {st['CAGR']:.1%} | MaxDD {st['MaxDD']:.1%} | Sharpe {st['Sharpe']:.2f} | "
            f"Calmar {st['Calmar']:.2f} | сделок {st['Trades']} | в рынке {st['Exposure']:.0%}\n"
            f"  buy&hold: CAGR {st['BH_CAGR']:.1%} | MaxDD {st['BH_MaxDD']:.1%}\n  {verdict}")
