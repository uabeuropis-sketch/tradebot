"""Рыночные данные Coinbase Advanced Trade (публичные эндпоинты, ключи не нужны)."""
from __future__ import annotations

import time
from dataclasses import dataclass

import requests

BASE = "https://api.coinbase.com/api/v3/brokerage/market/products"
GRAN = {60: "ONE_MINUTE", 300: "FIVE_MINUTE", 900: "FIFTEEN_MINUTE", 3600: "ONE_HOUR", 86400: "ONE_DAY"}
MAX_CANDLES = 350


@dataclass
class Bar:
    t: int        # начало свечи, unix-секунды UTC
    open: float
    high: float
    low: float
    close: float


def product_id(coin: str) -> str:
    return f"{coin.upper()}-USD"


class CoinbaseMarket:
    def __init__(self, session: requests.Session | None = None):
        self.s = session or requests.Session()

    def candles(self, coin: str, seconds: int, start: int, end: int) -> list[Bar]:
        """Свечи [start, end) по возрастанию времени, с разбивкой на запросы по 350 штук."""
        out: dict[int, Bar] = {}
        step = seconds * (MAX_CANDLES - 1)
        a = start
        while a < end:
            b = min(a + step, end)
            r = self.s.get(f"{BASE}/{product_id(coin)}/candles",
                           params={"start": str(a), "end": str(b), "granularity": GRAN[seconds]}, timeout=20)
            r.raise_for_status()
            for c in r.json().get("candles", []):
                bar = Bar(int(c["start"]), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]))
                out[bar.t] = bar
            a = b
            time.sleep(0.15)  # бережём лимит запросов
        return [out[k] for k in sorted(out)]

    def closed_minutes(self, coin: str, since: int, now: int | None = None) -> list[Bar]:
        """Закрытые минутные свечи после since (не включая текущую незакрытую)."""
        now = int(now or time.time())
        cur = now - now % 60
        if cur <= since + 60:
            return []
        return [b for b in self.candles(coin, 60, since + 60, cur) if since < b.t < cur]
