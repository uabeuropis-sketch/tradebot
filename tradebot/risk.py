"""Risk controls shared by backtest and live loop."""
from __future__ import annotations

import pandas as pd

from .config import RiskConfig


def apply_basket_stop(weights: pd.DataFrame, asset_returns: pd.DataFrame,
                      cfg: RiskConfig, cost_rate: float,
                      resume_after: int | None = None) -> tuple[pd.DataFrame, pd.Timestamp | None]:
    """Simulate the basket; at the drawdown limit it goes to cash and PAUSES.

    Live trading resumes only by hand (Telegram /resume_basket). The backtest cannot
    model a human, so `resume_after` = number of bars of pause before an automatic
    restart (a proxy for "reviewed and restarted"); the peak is reset at restart.
    resume_after=None means the pause never ends (the most conservative case).

    Returns (adjusted weights, date of the FIRST stop or None).
    """
    held = weights.shift(1).fillna(0.0)
    equity, peak = 1.0, 1.0
    first_stop = None
    paused_bars = None  # None = active, int = bars spent in pause
    w = weights.copy()
    prev = pd.Series(0.0, index=weights.columns)
    for t in weights.index:
        if paused_bars is not None:
            paused_bars += 1
            if resume_after is not None and paused_bars > resume_after:
                paused_bars, peak = None, equity  # restart: drawdown counted from here
            else:
                w.loc[t] = 0.0
                prev = pd.Series(0.0, index=weights.columns)
                continue
        h = held.loc[t]
        turnover = (h - prev).abs().sum()
        equity *= 1 + float((h * asset_returns.loc[t].fillna(0.0)).sum()) - turnover * cost_rate
        prev = h
        peak = max(peak, equity)
        if equity / peak - 1 <= -cfg.basket_max_drawdown:
            first_stop = first_stop or t
            paused_bars = 0
            w.loc[t] = 0.0
    return w, first_stop


def daily_loss_breached(start_equity: float, current_equity: float, cfg: RiskConfig) -> bool:
    return start_equity > 0 and current_equity / start_equity - 1 <= -cfg.daily_loss_limit
