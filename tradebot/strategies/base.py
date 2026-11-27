"""Strategy interface.

A strategy turns daily bars into TARGET WEIGHTS: DataFrame (date x symbol) where the
row for date t is decided using data up to and including the close of t, and is held
from the next bar. Weights are fractions of the strategy's own basket, sum <= 1
(no leverage, no shorts).
"""
from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd


class Strategy(ABC):
    id: str = "base"
    name: str = "base"
    asset_class: str = "stock"  # "stock" or "crypto"
    symbols: list[str] = []

    @abstractmethod
    def generate(self, bars: dict[str, pd.DataFrame],
                 regime: pd.Series | None = None) -> pd.DataFrame:
        ...

    @staticmethod
    def _clip(weights: pd.DataFrame) -> pd.DataFrame:
        """No shorts; scale down any row whose total exceeds 1."""
        w = weights.clip(lower=0.0).fillna(0.0)
        total = w.sum(axis=1)
        scale = (1.0 / total).where(total > 1.0, 1.0)
        return w.mul(scale, axis=0)
