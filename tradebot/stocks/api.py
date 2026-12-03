"""Тонкая обёртка над alpaca-py: только то, что нужно ботам на акциях. Только бумажный счёт.

Ботам нужно знать немного: часы биржи, счёт, позиции, цены (дневные и минутные свечи IEX, последняя сделка)
и рыночную заявку с ожиданием исполнения. Всё остальное держит StockEngine.
"""
from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timedelta, timezone

from ..config import Settings


def account_choice() -> str:
    """03.12 (Станислав: «торгуй на новом счёте на 100 000»): какой бумажный счёт Alpaca у ботов акций.
    main — ключи ALPACA_API_KEY/ALPACA_SECRET_KEY (старый счёт ~$10 000); new100k — ключи нового счёта $100 000,
    которые 02.12 легли в .env как ALPACA_CRYPTO_API_KEY/ALPACA_CRYPTO_SECRET (tradebot-key alpaca_crypto).
    Сам выбор не секрет — STOCKS_ALPACA_ACCOUNT в config/settings.env; ключи остаются только в .env."""
    v = os.getenv("STOCKS_ALPACA_ACCOUNT", "main").strip().lower()
    return "new100k" if v in ("new100k", "crypto", "100k") else "main"


def which() -> str:
    return "ALPACA_CRYPTO_API_KEY, ALPACA_CRYPTO_SECRET" if account_choice() == "new100k" else "ALPACA_API_KEY, ALPACA_SECRET_KEY"


def keys(settings: Settings) -> tuple[str, str]:
    if account_choice() == "new100k":
        return os.getenv("ALPACA_CRYPTO_API_KEY", ""), os.getenv("ALPACA_CRYPTO_SECRET", "")
    return settings.alpaca_key, settings.alpaca_secret


class AlpacaPaperAPI:
    def __init__(self, settings: Settings):
        if not settings.paper:
            # Разрешение 29.11.2026 касается только бумаги. Живой счёт этим кодом не открывается вообще.
            raise RuntimeError("Боты на акциях работают только с бумажным счётом Alpaca (ALPACA_PAPER=true).")
        key, sec = keys(settings)
        if not (key and sec):
            raise RuntimeError(f"Нет ключей Alpaca в .env ({which()}).")
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.trading.client import TradingClient

        self.trading = TradingClient(key, sec, paper=True)
        self.data = StockHistoricalDataClient(key, sec)
        self._keys = (key, sec)
        self._opt = None

    # --- счёт и биржа ---
    def clock(self) -> dict:
        c = self.trading.get_clock()
        return {"open": bool(c.is_open), "now": c.timestamp.timestamp(),
                "next_open": c.next_open.timestamp(), "next_close": c.next_close.timestamp()}

    def account(self) -> dict:
        a = self.trading.get_account()
        f = lambda x: float(x) if x not in (None, "") else 0.0  # noqa: E731
        return {"id": str(getattr(a, "id", "") or ""), "equity": f(a.equity), "last_equity": f(a.last_equity), "buying_power": f(a.buying_power),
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

    # --- стоп-ордера у брокера (03.12.2026: позиция защищена, даже если наш сервер упал; stocks/stops.py) ---
    @staticmethod
    def _order_dict(o) -> dict:
        f = lambda x: float(x) if x not in (None, "") else 0.0  # noqa: E731
        return {"id": str(o.id), "client_order_id": o.client_order_id or "", "symbol": o.symbol,
                "side": str(getattr(o.side, "value", o.side)).lower(), "qty": f(o.qty),
                "stop_price": f(o.stop_price), "status": str(getattr(o.status, "value", o.status)).lower(),
                "filled_qty": f(o.filled_qty), "filled_avg_price": f(o.filled_avg_price),
                "tif": str(getattr(o.time_in_force, "value", o.time_in_force)).lower()}

    def stop_order(self, symbol: str, qty: float, stop_price: float, tif: str, client_id: str) -> dict:
        """Стоп-ордер: qty со знаком (− продать при падении для лонга, + купить при росте для шорта).
        tif 'gtc' (целые акции, живёт и ночью, и при упавшем сервере) или 'day' (дробная часть: Alpaca даёт только DAY)."""
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import StopOrderRequest

        q = abs(qty)
        req = StopOrderRequest(symbol=symbol, qty=int(q) if q == int(q) else round(q, 3),
                               side=OrderSide.BUY if qty > 0 else OrderSide.SELL, stop_price=stop_price,
                               time_in_force=TimeInForce.GTC if tif == "gtc" else TimeInForce.DAY,
                               client_order_id=client_id)
        return self._order_dict(self.trading.submit_order(req))

    def get_order(self, order_id: str) -> dict:
        return self._order_dict(self.trading.get_order_by_id(order_id))

    def open_orders(self) -> list[dict]:
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        return [self._order_dict(o) for o in
                self.trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=500))]

    def cancel_order(self, order_id: str, wait_s: float = 6.0) -> dict:
        """Снять заявку и дождаться итога: canceled / filled / expired. Возвращает заявку в последнем состоянии
        (filled_qty > 0 — стоп успел сработать до снятия)."""
        try:
            self.trading.cancel_order_by_id(order_id)
        except Exception:  # noqa: BLE001 — уже исполнена или снята: смотрим состояние ниже
            pass
        t_end = time.time() + wait_s
        while True:
            o = self.get_order(order_id)
            if o["status"] in ("canceled", "filled", "expired", "rejected", "replaced") or time.time() > t_end:
                return o
            time.sleep(0.5)

    # --- опционы (01.12.2026: продажа опционов на бумаге по «да» Станислава; только с покрытием) ---
    def option_chain(self, underlying: str, kind: str, dte_min: int, dte_max: int) -> list[dict]:
        """Цепочка опционов: [{symbol, strike, exp (ГГГГ-ММ-ДД), delta, bid, ask}] для kind 'put'/'call'."""
        from alpaca.data.enums import OptionsFeed
        from alpaca.data.historical.option import OptionHistoricalDataClient
        from alpaca.data.requests import OptionChainRequest
        from alpaca.trading.enums import ContractType

        if self._opt is None:
            self._opt = OptionHistoricalDataClient(*self._keys)
        today = datetime.now(timezone.utc).date()
        req = OptionChainRequest(underlying_symbol=underlying, feed=OptionsFeed.INDICATIVE,
                                 type=ContractType.PUT if kind == "put" else ContractType.CALL,
                                 expiration_date_gte=today + timedelta(days=dte_min),
                                 expiration_date_lte=today + timedelta(days=dte_max))
        out = []
        for sym, snap in (self._opt.get_option_chain(req) or {}).items():
            q, g = getattr(snap, "latest_quote", None), getattr(snap, "greeks", None)
            occ = parse_occ(sym)
            if not (q and occ):
                continue
            out.append({"symbol": sym, "strike": occ["strike"], "exp": occ["exp"], "kind": occ["kind"],
                        "delta": float(getattr(g, "delta", 0) or 0) if g else None,
                        "bid": float(q.bid_price or 0), "ask": float(q.ask_price or 0)})
        return out

    def option_quotes(self, symbols) -> dict[str, tuple[float, float]]:
        """Последние котировки опционов: {символ: (bid, ask)}."""
        from alpaca.data.enums import OptionsFeed
        from alpaca.data.historical.option import OptionHistoricalDataClient
        from alpaca.data.requests import OptionLatestQuoteRequest

        if not symbols:
            return {}
        if self._opt is None:
            self._opt = OptionHistoricalDataClient(*self._keys)
        r = self._opt.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=list(symbols),
                                                                         feed=OptionsFeed.INDICATIVE))
        return {k: (float(q.bid_price or 0), float(q.ask_price or 0)) for k, q in (r or {}).items()}

    def option_order(self, symbol: str, contracts: int, limit: float, tag: str, wait_s: float = 30.0) -> tuple[int, float]:
        """Лимитная заявка на опцион: contracts со знаком (+ купить, − продать). Возвращает (исполнено со знаком, цена)."""
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import LimitOrderRequest

        if contracts == 0:
            return 0, 0.0
        req = LimitOrderRequest(symbol=symbol, qty=abs(int(contracts)), limit_price=round(max(limit, 0.01), 2),
                                side=OrderSide.BUY if contracts > 0 else OrderSide.SELL, time_in_force=TimeInForce.DAY,
                                client_order_id=f"{tag[:20]}-{uuid.uuid4().hex[:10]}")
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
            except Exception as e:  # noqa: BLE001 — уже исполнилась
                print(f"option cancel: {type(e).__name__}", flush=True)
        done = int(float(o.filled_qty or 0))
        return (done if contracts > 0 else -done), float(o.filled_avg_price or 0)


def parse_occ(sym: str) -> dict | None:
    """OCC-символ опциона: XLF261218P00048000 → {underlying XLF, exp 2026-12-18, kind put, strike 48.0}."""
    import re
    m = re.fullmatch(r"([A-Z.]{1,6})(\d{6})([CP])(\d{8})", sym or "")
    if not m:
        return None
    d = m.group(2)
    return {"underlying": m.group(1), "exp": f"20{d[:2]}-{d[2:4]}-{d[4:]}", "kind": "put" if m.group(3) == "P" else "call",
            "strike": int(m.group(4)) / 1000}
