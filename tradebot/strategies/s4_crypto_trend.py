"""S4 — crypto trend: Donchian breakout + ATR trailing stop, gated by money-flow regime.

Entry: close > highest high of previous `entry_n` days AND regime != "OFF".
Exit:  close < lowest low of previous `exit_n` days, or close < peak - trail_atr * ATR.
Size:  risk_per_trade / (trail_atr * ATR / price), capped at max_weight per coin.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr, donchian_high, donchian_low
from .base import Strategy


class CryptoTrend(Strategy):
    id = "s4"
    name = "S4 Крипто-тренд + фильтр потоков"
    asset_class = "crypto"

    def __init__(self, symbols: list[str] | None = None, entry_n: int = 20, exit_n: int = 10,
                 trail_atr: float = 3.0, risk_per_trade: float = 0.02, max_weight: float = 0.5):
        self.symbols = symbols or ["BTC/USD", "ETH/USD"]
        self.entry_n, self.exit_n, self.trail_atr = entry_n, exit_n, trail_atr
        self.risk, self.max_weight = risk_per_trade, max_weight

    def generate(self, bars, regime=None) -> pd.DataFrame:
        cols = {}
        for s in self.symbols:
            if s not in bars:
                continue
            b = bars[s]
            c = b["close"]
            hi, lo, a = donchian_high(b["high"], self.entry_n), donchian_low(b["low"], self.exit_n), atr(b, 14)
            reg = regime.reindex(b.index).ffill() if regime is not None else None
            w = pd.Series(0.0, index=b.index)
            pos, peak = 0.0, 0.0
            for i in range(len(b)):
                price = c.iat[i]
                if pos > 0:
                    peak = max(peak, price)
                    if price < lo.iat[i] or price < peak - self.trail_atr * a.iat[i]:
                        pos = 0.0
                else:
                    allowed = reg is None or reg.iat[i] != "OFF"
                    if allowed and pd.notna(hi.iat[i]) and price > hi.iat[i] and a.iat[i] > 0:
                        size = self.risk / (self.trail_atr * a.iat[i] / price)
                        if reg is not None and reg.iat[i] == "NEUTRAL":
                            size *= 0.5
                        pos, peak = min(self.max_weight, size), price
                w.iat[i] = pos
            cols[s] = w
        return self._clip(pd.DataFrame(cols).sort_index())
