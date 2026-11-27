"""S3 — monthly sector rotation: top-N sector ETFs by momentum, only if above SMA200."""
from __future__ import annotations

import pandas as pd

from ..data import panel
from ..indicators import momentum, sma
from .base import Strategy

SECTORS = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC"]


class SectorRotation(Strategy):
    id = "s3"
    name = "S3 Ротация секторов"
    asset_class = "stock"

    def __init__(self, symbols: list[str] | None = None, top_n: int = 3, lookback: int = 126):
        self.symbols = symbols or SECTORS
        self.top_n, self.lookback = top_n, lookback

    def generate(self, bars, regime=None) -> pd.DataFrame:
        close = panel({s: bars[s] for s in self.symbols if s in bars})
        mom = close.apply(lambda c: momentum(c, self.lookback))
        ok = close > close.apply(lambda c: sma(c, 200))
        month_end = close.index.to_series().groupby(close.index.to_period("M")).max()
        w = pd.DataFrame(float("nan"), index=close.index, columns=close.columns)
        for t in month_end:
            scores = mom.loc[t].where(ok.loc[t]).dropna()
            row = pd.Series(0.0, index=close.columns)
            if not scores.empty:
                row[scores.nlargest(self.top_n).index] = 1.0 / self.top_n
            w.loc[t] = row
        return self._clip(w.ffill().fillna(0.0))
