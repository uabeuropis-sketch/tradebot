"""Тонкая обёртка над alpaca-py: только то, что нужно ботам на акциях. Только бумажный счёт.

Ботам нужно знать немного: часы биржи, счёт, позиции, цены (дневные и минутные свечи IEX, последняя сделка)
и рыночную заявку с ожиданием исполнения. Всё остальное держит StockEngine.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

from ..config import Settings


class AlpacaPaperAPI:
    def __init__(self, settings: Settings):
        if not settings.paper:
            # Разрешение 29.11.2026 касается только бумаги. Живой счёт этим кодом не открывается вообще.
            raise RuntimeError("Боты на акциях работают только с бумажным счётом Alpaca (ALPACA_PAPER=true).")
        if not (settings.alpaca_key and settings.alpaca_secret):
            raise RuntimeError("Нет ключей Alpaca в .env (ALPACA_API_KEY, ALPACA_SECRET_KEY).")
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.trading.client import TradingClient

        self.trading = TradingClient(settings.alpaca_key, settings.alpaca_secret, paper=True)
        self.data = StockHistoricalDataClient(settings.alpaca_key, settings.alpaca_secret)

    # --- счёт и биржа ---
    def clock(self) -> dict:
        c = self.trading.get_clock()
        return {"open": bool(c.is_open), "now": c.timestamp.timestamp(),
                "next_open": c.next_open.timestamp(), "next_close": c.next_close.timestamp()}

    def account(self) -> dict:
        a = self.trading.get_account()
        f = lambda x: float(x) if x not in (None, "") else 0.0  # noqa: E731
        return {"equity": f(a.equity), "last_equity": f(a.last_equity), "buying_power": f(a.buying_power),
                "daytrading_buying_power": f(a.daytrading_buying_power), "regt_buying_power": f(a.regt_buying_power),
                "pdt": bool(a.pattern_day_trader), "daytrades": int(a.daytrade_count or 0),
                "shorting": bool(a.shorting_enabled), "multiplier": f(a.multiplier)}

    def positions(self) -> dict[str, float]:
        return {p.symbol: float(p.qty) for p in self.trading.get_all_positions()}

    # --- цены ---
    def _bars(self, symbols, tf, start, end=None) -> dict[str, list[tuple]]:
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest

        req = StockBarsRequest(symbol_or_symbols=list(symbols), timeframe=tf, start=start, end=end,
                               feed=DataFeed.IEX, adjustment="all")
        data = self.data.get_stock_bars(req).data
        return {s: [(b.timestamp.timestamp(), float(b.open), float(b.high), float(b.low), float(b.close))
                    for b in data.get(s, [])] for s in symbols}

    def daily_bars(self, symbols, days: int = 90) -> dict[str, list[tuple]]:
        from alpaca.data.timeframe import TimeFrame
        return self._bars(symbols, TimeFrame.Day, datetime.now(timezone.utc) - timedelta(days=days))

    def minute_bars(self, symbols, start_ts: float, end_ts: float | None = None) -> dict[str, list[tuple]]:
        from alpaca.data.timeframe import TimeFrame
        end = datetime.fromtimestamp(end_ts, timezone.utc) if end_ts else None
        return self._bars(symbols, TimeFrame.Minute, datetime.fromtimestamp(start_ts, timezone.utc), end)

    def last_prices(self, symbols) -> dict[str, float]:
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockLatestTradeRequest

        r = self.data.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=list(symbols), feed=DataFeed.IEX))
        return {s: float(t.price) for s, t in r.items()}

    # --- заявки ---
    def market_order(self, symbol: str, qty: float, tag: str, wait_s: float = 20.0) -> tuple[float, float]:
        """qty со знаком: + купить, − продать (в том числе в шорт). Ждём исполнения; возвращает (исполнено со знаком, средняя цена)."""
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        if qty == 0:
            return 0, 0.0
        req = MarketOrderRequest(symbol=symbol, qty=round(abs(qty), 3) if qty != int(qty) else abs(int(qty)), side=OrderSide.BUY if qty > 0 else OrderSide.SELL,
                                 time_in_force=TimeInForce.DAY, client_order_id=f"{tag[:20]}-{uuid.uuid4().hex[:10]}")
        o = self.trading.submit_order(req)
        t_end = time.time() + wait_s
        while True:
            o = self.trading.get_order_by_id(o.id)
            status = str(getattr(o.status, "value", o.status)).lower()
            if status == "filled" or time.time() > t_end or status in ("canceled", "rejected", "expired"):
                break
            time.sleep(1.0)
        if status not in ("filled", "canceled", "rejected", "expired"):
            try:
                self.trading.cancel_order_by_id(o.id)
                o = self.trading.get_order_by_id(o.id)
            except Exception:  # noqa: BLE001 — уже исполнилась
                pass
        done = float(o.filled_qty or 0)
        px = float(o.filled_avg_price or 0)
        return (done if qty > 0 else -done), px
