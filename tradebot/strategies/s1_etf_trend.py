"""S1 — ETF trend (Faber-style): hold each ETF while close > SMA200, else cash."""
from __future__ import annotations

import pandas as pd

from ..data import panel
from ..indicators import sma
from .base import Strategy


class ETFTrend(Strategy):
    id = "s1"
    name = "S1 ETF-тренд (SMA200)"
    asset_class = "stock"

    def __init__(self, symbols: list[str] | None = None, lookback: int = 200):
        self.symbols = symbols or ["SPY", "QQQ"]
        self.lookback = lookback

    def generate(self, bars, regime=None) -> pd.DataFrame:
        close = panel({s: bars[s] for s in self.symbols})
        above = close > close.apply(lambda c: sma(c, self.lookback))
        w = above.astype(float) / len(self.symbols)
        return self._clip(w)
