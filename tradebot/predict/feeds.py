"""Данные и исполнение капсулы прогнозных рынков. Только бумага.

Цены: у Alpaca нет документированного запроса котировок контрактов на события (только справочник series/events/
contracts), а бумажные сделки Alpaca исполняются по живой котировке Kalshi (покупка — по лучшей цене продавца,
продажа — по лучшей цене покупателя). Поэтому котировки берём из открытого API Kalshi (без ключа, только чтение),
а заявки ставим в бумажный счёт Alpaca: лимит, целое число контрактов, цена 0,01–0,99, event_outcome yes/no.
Символ контракта у Alpaca = тикер рынка Kalshi; перед заявкой сверяем его со справочником Alpaca.
"""
from __future__ import annotations

import os
import time
import uuid
from datetime import datetime

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
ALPACA_DATA = "https://data.alpaca.markets/v1/event_contracts"
PAPER = "https://paper-api.alpaca.markets"     # живого адреса в модуле нет


def price(m: dict, key: str) -> float | None:
    """Цена из рынка Kalshi в долларах: поля *_dollars (строка) или старые центы (целое)."""
    v = m.get(f"{key}_dollars")
    if v not in (None, ""):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    v = m.get(key)
    if v in (None, ""):
        return None
    try:
        return float(v) / 100.0
    except (TypeError, ValueError):
        return None


def ts(s) -> float:
    if not s:
        return 0.0
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


class Kalshi:
    """Открытые данные Kalshi: рынки серии и итог рынка. Только чтение, без ключей."""

    def __init__(self, session=None):
        import requests
        self.http = session or requests.Session()

    def _get(self, path: str, params: dict | None = None) -> dict:
        r = self.http.get(f"{KALSHI}{path}", params=params, timeout=20)
        r.raise_for_status()
        return r.json() or {}

    def markets(self, series: str, status: str = "open", pages: int = 5) -> list[dict]:
        out, cursor = [], ""
        for _ in range(pages):
            p = {"series_ticker": series, "status": status, "limit": 1000}
            if cursor:
                p["cursor"] = cursor
            d = self._get("/markets", p)
            out += d.get("markets") or []
            cursor = d.get("cursor") or ""
            if not cursor:
                break
        return out

    def market(self, ticker: str) -> dict:
        return self._get(f"/markets/{ticker}").get("market") or {}

    def series_list(self, category: str = "Crypto") -> list[dict]:
        """Все серии категории (тикер, название) — для автопоиска новых типов событий."""
        return self._get("/series", {"category": category}).get("series") or []


class AlpacaEvents:
    """Бумажный счёт Alpaca для контрактов на события. По умолчанию — прежний счёт ALPACA_API_KEY (~$10k), не счёт акций."""

    def __init__(self, key: str, secret: str, session=None):
        import requests
        if os.getenv("ALPACA_PAPER", "true").lower() != "true":
            raise RuntimeError("капсула событий — только бумага")
        self.http = session or requests.Session()
        self.h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    def _req(self, method: str, url: str, params=None, body=None):
        r = self.http.request(method, url, params=params, json=body, headers=self.h, timeout=20)
        if r.status_code not in (200, 201, 204, 207):
            try:
                msg = str(r.json().get("message", ""))[:160]
            except ValueError:
                msg = ""
            raise RuntimeError(f"{r.status_code} {msg}")
        try:
            return r.json()
        except ValueError:
            return {}

    def account(self) -> dict:
        return self._req("GET", f"{PAPER}/v2/account") or {}

    def listed(self, event_symbol: str) -> set[str]:
        """Символы контрактов события в справочнике Alpaca."""
        d = self._req("GET", f"{ALPACA_DATA}/contracts", {"event_symbols": event_symbol}) or {}
        rows = d.get("contracts") if isinstance(d, dict) else d
        return {str(c.get("symbol", "")) for c in rows or [] if isinstance(c, dict)}

    def order(self, symbol: str, outcome: str, side: str, qty: int, limit: float, wait_s: float = 4.0) -> tuple[int, float]:
        """Лимит IOC. Возвращает (исполнено контрактов, средняя цена)."""
        if qty <= 0:
            return 0, 0.0
        body = {"symbol": symbol, "qty": str(int(qty)), "side": side, "type": "limit",
                "limit_price": f"{min(max(limit, 0.01), 0.99):.2f}", "time_in_force": "ioc",
                "event_outcome": outcome, "client_order_id": f"ev-{uuid.uuid4().hex[:16]}"}
        o = self._req("POST", f"{PAPER}/v2/orders", body=body) or {}
        oid, t_end = o.get("id"), time.time() + wait_s
        while oid and time.time() < t_end and str(o.get("status")) not in ("filled", "canceled", "expired", "rejected"):
            time.sleep(0.5)
            o = self._req("GET", f"{PAPER}/v2/orders/{oid}") or o
        return int(float(o.get("filled_qty") or 0)), float(o.get("filled_avg_price") or 0)


def alpaca_from_env(session=None) -> AlpacaEvents | None:
    acc = os.getenv("EVENTS_ALPACA_ACCOUNT", "main").strip().lower()
    if acc in ("new100k", "crypto"):
        key, sec = os.getenv("ALPACA_CRYPTO_API_KEY", ""), os.getenv("ALPACA_CRYPTO_SECRET", "")
    else:
        key, sec = os.getenv("ALPACA_API_KEY", ""), os.getenv("ALPACA_SECRET_KEY", "")
    if not (key and sec):
        return None
    return AlpacaEvents(key, sec, session)
