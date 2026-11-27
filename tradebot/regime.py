"""Crypto money-flow regime filter ("ёмкость корзины").

Votes (each +1 bullish / -1 bearish):
  * stablecoin supply 30-day change (DefiLlama)      > 0 bullish, < 0 bearish
  * BTC above / below SMA200                          trend vote
  * BTC 30-day momentum                               > 0 bullish, < 0 bearish
  * Fear & Greed (alternative.me)                     >= 60 bullish, <= 25 bearish
Score >= 2 -> "ON", score <= -2 -> "OFF", else "NEUTRAL".
TODO: BTC-ETF flows (Farside), funding rate / open interest / liquidations (Coinglass).
"""
from __future__ import annotations

import pandas as pd
import requests

from .indicators import momentum, sma

STABLECOIN_URL = "https://stablecoins.llama.fi/stablecoincharts/all"
FEAR_GREED_URL = "https://api.alternative.me/fng/?limit=0&format=json"


def fetch_stablecoin_supply(timeout: int = 20) -> pd.Series:
    rows = requests.get(STABLECOIN_URL, timeout=timeout).json()
    s = pd.Series(
        {pd.to_datetime(int(r["date"]), unit="s"): r["totalCirculatingUSD"]["peggedUSD"] for r in rows}
    )
    return s.sort_index().astype(float)


def fetch_fear_greed(timeout: int = 20) -> pd.Series:
    rows = requests.get(FEAR_GREED_URL, timeout=timeout).json()["data"]
    s = pd.Series({pd.to_datetime(int(r["timestamp"]), unit="s"): int(r["value"]) for r in rows})
    return s.sort_index()


def compute_regime(btc_close: pd.Series, stablecoins: pd.Series | None = None,
                   fear_greed: pd.Series | None = None) -> pd.Series:
    idx = btc_close.index
    score = pd.Series(0, index=idx, dtype=float)
    trend = btc_close > sma(btc_close, 200)
    score += trend.map({True: 1, False: -1}).where(sma(btc_close, 200).notna(), 0)
    mom = momentum(btc_close, 30)
    score += (mom > 0).astype(int) - (mom < 0).astype(int)
    if stablecoins is not None and not stablecoins.empty:
        chg = stablecoins.reindex(idx, method="ffill").pct_change(30, fill_method=None)
        score += (chg > 0).astype(int) - (chg < 0).astype(int)
    if fear_greed is not None and not fear_greed.empty:
        fg = fear_greed.reindex(idx, method="ffill")
        score += (fg >= 60).astype(int) - (fg <= 25).astype(int)
    regime = pd.Series("NEUTRAL", index=idx)
    regime[score >= 2] = "ON"
    regime[score <= -2] = "OFF"
    return regime
