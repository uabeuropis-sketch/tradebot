"""Цепочки опционов из трёх мест в одном виде (Opt): Deribit (крипта, публичные данные), Bybit (крипта),
Alpaca (опционы на фонды США, бумажный счёт).

Цена у Opt — в долларах за одну единицу базового актива (у Deribit BTC/ETH цены в монете — переводим по цене
базового). mult — сколько единиц базового в одном контракте (крипта 1, США 100), lot — минимальный шаг в единицах.
Источник крипты: OPT_SOURCE=deribit|bybit|auto (auto: Deribit, при сбое — Bybit).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import bs

DERIBIT = "https://www.deribit.com/api/v2/public"
BYBIT = "https://api.bybit.com"
MONTHS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
# Минимальный шаг (единицы базового): Deribit BTC 0.1, ETH 1, SOL 1 (линейные USDC); США — один контракт = 100 акций.
LOT = {("deribit", "BTC"): 0.1, ("deribit", "ETH"): 1.0, ("deribit", "SOL"): 1.0,
       ("bybit", "BTC"): 0.01, ("bybit", "ETH"): 0.1, ("bybit", "SOL"): 1.0}
US_LOT, US_MULT = 100.0, 100.0
CRYPTO = ("BTC", "ETH", "SOL")
US = ("SPY", "QQQ", "IWM")


@dataclass
class Opt:
    sym: str
    venue: str
    under: str
    exp: float                 # время экспирации, UTC секунды
    strike: float
    kind: str                  # 'C' / 'P'
    bid: float                 # $ за единицу базового
    ask: float
    mark: float
    iv: float                  # доля (0.55 = 55%)
    und: float                 # цена базового
    oi: float = 0.0
    lot: float = 1.0
    delta: float = 0.0
    extra: dict = field(default_factory=dict)

    def dte(self, now: float) -> float:
        return (self.exp - now) / 86400

    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2
        return self.mark


def _exp_ts(tok: str) -> float | None:
    """'5DEC26' / '27DEC26' → 08:00 UTC этого дня (экспирация Deribit и Bybit)."""
    m = re.fullmatch(r"(\d{1,2})([A-Z]{3})(\d{2})", tok)
    if not m or m.group(2) not in MONTHS:
        return None
    d = datetime(2000 + int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)), 8, tzinfo=timezone.utc)
    return d.timestamp()


def parse_name(name: str) -> dict | None:
    """BTC-27DEC26-100000-C, SOL_USDC-5DEC26-200-P, BTC-27DEC26-100000-C-USDT → части."""
    p = name.split("-")
    if len(p) < 4 or p[3] not in ("C", "P"):
        return None
    exp = _exp_ts(p[1])
    try:
        k = float(p[2].replace("d", "."))
    except ValueError:
        return None
    if exp is None:
        return None
    return {"under": p[0].split("_")[0], "exp": exp, "strike": k, "kind": p[3]}


def _with_delta(o: Opt, now: float) -> Opt:
    t = max(o.exp - now, 0) / bs.YEAR_S
    o.delta = bs.delta(o.und, o.strike, t, o.iv, o.kind) if o.iv > 0 and o.und > 0 else 0.0
    return o


def parse_deribit(items: list, now: float, index: float | None = None) -> list[Opt]:
    """Ответ public/get_book_summary_by_currency kind=option. BTC/ETH — цены в монете, SOL_USDC — в USDC."""
    out = []
    for it in items or []:
        name = it.get("instrument_name", "")
        n = parse_name(name)
        if not n or n["exp"] <= now:
            continue
        und = float(it.get("underlying_price") or index or 0)
        if und <= 0:
            continue
        inverse = "_" not in name.split("-")[0]
        k = und if inverse else 1.0
        f = lambda x: float(x) * k if x not in (None, "") else 0.0  # noqa: E731
        o = Opt(name, "deribit", n["under"], n["exp"], n["strike"], n["kind"], f(it.get("bid_price")),
                f(it.get("ask_price")), f(it.get("mark_price")), float(it.get("mark_iv") or 0) / 100, und,
                float(it.get("open_interest") or 0), LOT.get(("deribit", n["under"]), 1.0))
        out.append(_with_delta(o, now))
    return out


def parse_bybit(items: list, now: float) -> list[Opt]:
    """Ответ /v5/market/tickers category=option (цены уже в USD(C/T))."""
    out = []
    for it in items or []:
        n = parse_name(it.get("symbol", ""))
        if not n or n["exp"] <= now:
            continue
        f = lambda x: float(x) if x not in (None, "") else 0.0  # noqa: E731
        und = f(it.get("underlyingPrice")) or f(it.get("indexPrice"))
        if und <= 0:
            continue
        o = Opt(it["symbol"], "bybit", n["under"], n["exp"], n["strike"], n["kind"], f(it.get("bid1Price")),
                f(it.get("ask1Price")), f(it.get("markPrice")), f(it.get("markIv")), und, f(it.get("openInterest")),
                LOT.get(("bybit", n["under"]), 1.0))
        o = _with_delta(o, now)
        if it.get("delta") not in (None, ""):
            o.delta = f(it.get("delta"))
        out.append(o)
    return out


class CryptoChains:
    """Загрузка цепочек крипты. Сеть только здесь — остальное считает без неё (и проверяется тестами)."""

    def __init__(self, session=None, source: str | None = None):
        import requests
        self.http = session or requests.Session()
        self.source = (source or os.getenv("OPT_SOURCE", "auto")).lower()
        self.last_venue: dict[str, str] = {}
        self.errors: dict[str, str] = {}

    def _deribit(self, coin: str, now: float) -> list[Opt]:
        cur = "USDC" if coin == "SOL" else coin
        r = self.http.get(f"{DERIBIT}/get_book_summary_by_currency", params={"currency": cur, "kind": "option"}, timeout=15)
        r.raise_for_status()
        items = [x for x in r.json().get("result", []) if x.get("instrument_name", "").split("-")[0].split("_")[0] == coin]
        return parse_deribit(items, now)

    def _bybit(self, coin: str, now: float) -> list[Opt]:
        r = self.http.get(f"{BYBIT}/v5/market/tickers", params={"category": "option", "baseCoin": coin}, timeout=15)
        r.raise_for_status()
        return parse_bybit((r.json().get("result") or {}).get("list", []), now)

    def get(self, coin: str, now: float | None = None) -> list[Opt]:
        now = now or time.time()
        order = {"deribit": ["deribit"], "bybit": ["bybit"]}.get(self.source, ["deribit", "bybit"])
        for v in order:
            try:
                ch = (self._deribit if v == "deribit" else self._bybit)(coin, now)
                if ch:
                    self.last_venue[coin] = v
                    self.errors.pop(f"{v}:{coin}", None)
                    return ch
            except Exception as e:  # noqa: BLE001 — нет связи: пробуем следующий источник
                self.errors[f"{v}:{coin}"] = f"{type(e).__name__}: {str(e)[:120]}"
        return []

    def daily_closes(self, coin: str, days: int = 70) -> list[float]:
        name = "SOL_USDC-PERPETUAL" if coin == "SOL" else f"{coin}-PERPETUAL"
        end = int(time.time() * 1000)
        r = self.http.get(f"{DERIBIT}/get_tradingview_chart_data", timeout=15, params={
            "instrument_name": name, "resolution": "1D", "start_timestamp": end - days * 86400_000, "end_timestamp": end})
        r.raise_for_status()
        c = (r.json().get("result") or {}).get("close") or []
        return [float(x) for x in c[:-1]]        # последний день ещё не закрыт


def parse_occ_us(sym: str) -> dict | None:
    m = re.fullmatch(r"([A-Z.]{1,6})(\d{6})([CP])(\d{8})", sym or "")
    if not m:
        return None
    d = m.group(2)
    exp = datetime(2000 + int(d[:2]), int(d[2:4]), int(d[4:]), 21, tzinfo=timezone.utc).timestamp()  # 16:00 NY ≈ 21:00 UTC
    return {"under": m.group(1), "exp": exp, "strike": int(m.group(4)) / 1000, "kind": m.group(3)}


class USChains:
    """Опционы на фонды США с бумажного счёта Alpaca (данные indicative, бесплатные)."""

    def __init__(self):
        from ..config import Settings
        from ..stocks.api import keys
        key, sec = keys(Settings())
        if not (key and sec):
            raise RuntimeError("нет ключей Alpaca")
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.historical.option import OptionHistoricalDataClient
        self.opt = OptionHistoricalDataClient(key, sec)
        self.stk = StockHistoricalDataClient(key, sec)
        self.errors: dict[str, str] = {}

    def price(self, sym: str) -> float:
        from alpaca.data.requests import StockLatestTradeRequest
        r = self.stk.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=sym))
        return float(r[sym].price)

    def get(self, sym: str, now: float | None = None, dte_max: int = 50) -> list[Opt]:
        from datetime import timedelta
        from alpaca.data.enums import OptionsFeed
        from alpaca.data.requests import OptionChainRequest
        now = now or time.time()
        try:
            und = self.price(sym)
            today = datetime.now(timezone.utc).date()
            req = OptionChainRequest(underlying_symbol=sym, feed=OptionsFeed.INDICATIVE,
                                     expiration_date_gte=today, expiration_date_lte=today + timedelta(days=dte_max),
                                     strike_price_gte=und * 0.8, strike_price_lte=und * 1.2)
            snaps = self.opt.get_option_chain(req) or {}
        except Exception as e:  # noqa: BLE001
            self.errors[sym] = f"{type(e).__name__}: {str(e)[:120]}"
            return []
        out = []
        for s, snap in snaps.items():
            n = parse_occ_us(s)
            q = getattr(snap, "latest_quote", None)
            if not n or not q or n["exp"] <= now:
                continue
            iv = float(getattr(snap, "implied_volatility", 0) or 0)
            b, a = float(q.bid_price or 0), float(q.ask_price or 0)
            o = Opt(s, "alpaca", sym, n["exp"], n["strike"], n["kind"], b, a, (b + a) / 2 if a else b, iv, und,
                    lot=US_LOT)
            g = getattr(snap, "greeks", None)
            o = _with_delta(o, now)
            if g is not None and getattr(g, "delta", None) is not None:
                o.delta = float(g.delta)
            out.append(o)
        self.errors.pop(sym, None)
        return out

    def daily_closes(self, sym: str, days: int = 100) -> list[float]:
        from datetime import timedelta
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        end = datetime.now(timezone.utc)
        r = self.stk.get_stock_bars(StockBarsRequest(symbol_or_symbols=sym, timeframe=TimeFrame.Day,
                                                      start=end - timedelta(days=days), feed=DataFeed.IEX))
        bars = r.data.get(sym, []) if hasattr(r, "data") else []
        today = end.astimezone().date()
        return [float(b.close) for b in bars if b.timestamp.date() < today]


# ---------- выбор страйков ----------
def expiries(chain: list[Opt]) -> list[float]:
    return sorted({o.exp for o in chain})


def pick_exp(chain: list[Opt], now: float, dmin: float, dmax: float, target: float) -> float | None:
    ex = [e for e in expiries(chain) if dmin <= (e - now) / 86400 <= dmax]
    return min(ex, key=lambda e: abs((e - now) / 86400 - target)) if ex else None


def by_delta(chain: list[Opt], exp: float, kind: str, target: float, side: str, lo: float = 0.0, hi: float = 1.0) -> Opt | None:
    """Опцион срока exp с |дельтой| ближе к target в [lo, hi]. side 'sell' — нужен bid, 'buy' — ask."""
    best = None
    for o in chain:
        if o.exp != exp or o.kind != kind:
            continue
        d = abs(o.delta)
        if not (lo <= d <= hi):
            continue
        if (side == "sell" and o.bid <= 0) or (side == "buy" and o.ask <= 0):
            continue
        if best is None or abs(d - target) < abs(abs(best.delta) - target):
            best = o
    return best


def atm(chain: list[Opt], exp: float, kind: str) -> Opt | None:
    xs = [o for o in chain if o.exp == exp and o.kind == kind and o.ask > 0]
    return min(xs, key=lambda o: abs(o.strike - o.und)) if xs else None


def atm_iv(chain: list[Opt], exp: float) -> float | None:
    vals = [o.iv for o in (atm(chain, exp, "C"), atm(chain, exp, "P")) if o and o.iv > 0]
    return sum(vals) / len(vals) if vals else None
