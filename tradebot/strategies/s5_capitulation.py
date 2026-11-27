"""S5 — crypto capitulation (contrarian, small size).

Entry (all must hold):
  * extreme fear: Fear&Greed <= fear_max when available, else proxy:
    5-day return <= -crash_5d
  * price at least `stretch` below SMA50
Position: `size` of the basket. Exit: +take_profit, close > SMA20, stop -stop_loss,
or max_hold days.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import sma
from .base import Strategy


class Capitulation(Strategy):
    id = "s5"
    name = "S5 Капитуляция (контртренд)"
    asset_class = "crypto"

    def __init__(self, symbols: list[str] | None = None, fear_max: int = 15,
                 crash_5d: float = 0.15, stretch: float = 0.25, size: float = 0.25,
                 take_profit: float = 0.12, stop_loss: float = 0.08, max_hold: int = 15):
        self.symbols = symbols or ["BTC/USD", "ETH/USD"]
        self.fear_max, self.crash_5d, self.stretch = fear_max, crash_5d, stretch
        self.size, self.tp, self.sl, self.max_hold = size, take_profit, stop_loss, max_hold
        self.fear_greed: pd.Series | None = None  # set by runner if data is available

    def generate(self, bars, regime=None) -> pd.DataFrame:
        cols = {}
        for s in self.symbols:
            if s not in bars:
                continue
            c = bars[s]["close"]
            s20, s50 = sma(c, 20), sma(c, 50)
            ret5 = c / c.shift(5) - 1
            fg = self.fear_greed.reindex(c.index).ffill() if self.fear_greed is not None else None
            w = pd.Series(0.0, index=c.index)
            pos, entry, held = 0.0, 0.0, 0
            for i in range(len(c)):
                price = c.iat[i]
                if pos > 0:
                    held += 1
                    chg = price / entry - 1
                    if chg >= self.tp or chg <= -self.sl or price > s20.iat[i] or held >= self.max_hold:
                        pos = 0.0
                elif pd.notna(s50.iat[i]):
                    fear = (fg.iat[i] <= self.fear_max) if fg is not None and pd.notna(fg.iat[i]) \
                        else (ret5.iat[i] <= -self.crash_5d)
                    if fear and price <= s50.iat[i] * (1 - self.stretch):
                        pos, entry, held = self.size, price, 0
                w.iat[i] = pos
            cols[s] = w
        return self._clip(pd.DataFrame(cols).sort_index())
