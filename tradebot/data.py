"""Daily bar loading: Alpaca historical data with CSV cache, plus synthetic data for tests.

Bars format everywhere: dict[symbol] -> DataFrame indexed by tz-naive date with
columns open, high, low, close, volume.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .config import Settings

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
COLUMNS = ["open", "high", "low", "close", "volume"]


def is_crypto(symbol: str) -> bool:
    return "/" in symbol  # Alpaca crypto symbols look like "BTC/USD"


def _cache_path(symbol: str) -> Path:
    return DATA_DIR / f"{symbol.replace('/', '-')}.csv"


def load_bars(symbols: list[str], start: str, end: str | None, settings: Settings,
              use_cache: bool = True) -> dict[str, pd.DataFrame]:
    """Download daily bars from Alpaca (cached to data/*.csv)."""
    DATA_DIR.mkdir(exist_ok=True)
    out: dict[str, pd.DataFrame] = {}
    missing = []
    for s in symbols:
        p = _cache_path(s)
        if use_cache and p.exists():
            df = pd.read_csv(p, index_col=0, parse_dates=True)
            if str(df.index.min().date()) <= start:
                out[s] = df
                continue
        missing.append(s)
    if missing:
        out.update(_fetch_alpaca(missing, start, end, settings))
        for s in missing:
            if s in out:
                out[s].to_csv(_cache_path(s))
    return out


def _fetch_alpaca(symbols: list[str], start: str, end: str | None,
                  settings: Settings) -> dict[str, pd.DataFrame]:
    from alpaca.data.enums import Adjustment
    from alpaca.data.historical import CryptoHistoricalDataClient, StockHistoricalDataClient
    from alpaca.data.requests import CryptoBarsRequest, StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    stocks = [s for s in symbols if not is_crypto(s)]
    cryptos = [s for s in symbols if is_crypto(s)]
    frames = []
    if stocks:
        client = StockHistoricalDataClient(settings.alpaca_key, settings.alpaca_secret)
        req = StockBarsRequest(symbol_or_symbols=stocks, timeframe=TimeFrame.Day,
                               start=pd.Timestamp(start), end=pd.Timestamp(end) if end else None,
                               adjustment=Adjustment.ALL)
        frames.append(client.get_stock_bars(req).df)
    if cryptos:
        client = CryptoHistoricalDataClient(settings.alpaca_key, settings.alpaca_secret)
        req = CryptoBarsRequest(symbol_or_symbols=cryptos, timeframe=TimeFrame.Day,
                                start=pd.Timestamp(start), end=pd.Timestamp(end) if end else None)
        frames.append(client.get_crypto_bars(req).df)
    out: dict[str, pd.DataFrame] = {}
    for df in frames:
        if df.empty:
            continue
        for sym, g in df.groupby(level="symbol"):
            g = g.droplevel("symbol")
            g.index = pd.to_datetime(g.index).tz_localize(None).normalize()
            out[sym] = g[COLUMNS].astype(float)
    return out


def synthetic_bars(symbols: list[str], start: str = "2015-01-01", periods: int = 2500,
                   seed: int = 7) -> dict[str, pd.DataFrame]:
    """Regime-switching random walk, for tests and dry runs without API keys."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=periods)
    out = {}
    for i, s in enumerate(symbols):
        vol = 0.04 if is_crypto(s) else 0.012
        drift_regimes = rng.choice([0.0012, -0.0010, 0.0003], size=periods // 120 + 1,
                                   p=[0.5, 0.2, 0.3])
        drift = np.repeat(drift_regimes, 120)[:periods]
        rets = drift + vol * rng.standard_normal(periods)
        close = 100 * (1 + i * 0.1) * np.exp(np.cumsum(rets))
        open_ = close * np.exp(vol * 0.3 * rng.standard_normal(periods))
        high = np.maximum(open_, close) * (1 + np.abs(vol * 0.5 * rng.standard_normal(periods)))
        low = np.minimum(open_, close) * (1 - np.abs(vol * 0.5 * rng.standard_normal(periods)))
        volume = rng.integers(1_000_000, 5_000_000, periods).astype(float)
        out[s] = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                               "volume": volume}, index=idx)
    return out


def panel(bars: dict[str, pd.DataFrame], field: str = "close") -> pd.DataFrame:
    """Wide DataFrame date x symbol for one field, forward-filled across calendars."""
    return pd.DataFrame({s: df[field] for s, df in bars.items()}).sort_index().ffill()
