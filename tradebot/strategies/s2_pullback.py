"""S2 — pullback in an uptrend (Connors-style RSI(2)).

Entry: close > SMA200 and RSI(2) < entry_rsi.
Exit:  RSI(2) > exit_rsi, or max_hold days, or stop at entry - stop_atr * ATR.
Size:  risk_per_trade of basket / stop distance, capped per position.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr, rsi, sma
from .base import Strategy

DEFAULT_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "JPM", "V", "UNH", "XOM",
    "JNJ", "PG", "HD", "COST", "MA", "AVGO", "LLY", "WMT", "KO", "PEP",
]


class Pullback(Strategy):
    id = "s2"
    name = "S2 Откат в тренде (RSI2)"
    asset_class = "stock"

    def __init__(self, symbols: list[str] | None = None, entry_rsi: float = 10,
                 exit_rsi: float = 70, max_hold: int = 5, stop_atr: float = 2.0,
                 risk_per_trade: float = 0.01, max_weight: float = 0.25):
        self.symbols = symbols or DEFAULT_UNIVERSE
        self.entry_rsi, self.exit_rsi, self.max_hold = entry_rsi, exit_rsi, max_hold
        self.stop_atr, self.risk, self.max_weight = stop_atr, risk_per_trade, max_weight

    def generate(self, bars, regime=None) -> pd.DataFrame:
        cols = {}
        for s in self.symbols:
            if s not in bars:
                continue
            b = bars[s]
            c = b["close"]
            r2, trend, a = rsi(c, 2), c > sma(c, 200), atr(b, 14)
            w = pd.Series(0.0, index=b.index)
            pos, entry, stop, held = 0.0, 0.0, 0.0, 0
            for i, t in enumerate(b.index):
                price = c.iat[i]
                if pos > 0:
                    held += 1
                    if price <= stop or r2.iat[i] > self.exit_rsi or held >= self.max_hold:
                        pos = 0.0
                elif trend.iat[i] and r2.iat[i] < self.entry_rsi and a.iat[i] > 0:
                    stop_dist = self.stop_atr * a.iat[i] / price
                    pos = min(self.max_weight, self.risk / stop_dist)
                    entry, held = price, 0
                    stop = entry - self.stop_atr * a.iat[i]
                w.iat[i] = pos
            cols[s] = w
        return self._clip(pd.DataFrame(cols).sort_index())
