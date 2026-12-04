"""Не-крипто рынки на Bybit (04.12.2026): золото, серебро, нефть, валюта, индексы — бессрочные фьючерсы TradFi в USDT.

Станислав 04.12 00:41 NY: «давай фьючерсы, золото и нефть, обязательно… биткоин — лишь один вид стратегии на сильном рынке,
распределение капитала — по силе тренда, как у фондов топ-100». Разбор: https://claude.ai/artifact/3Df4vCRWkCA8TBJiQDSrRE.

Как у фондов: Man AHL, Winton, Aspect держат тренд по 100+ рынкам — товары, валюта, индексы; доход от того, что рынки
трендуют в разное время. У нас тот же движок тренда, что у крипты: инструменты встают на арену под своими тикерами
(XAU, CL, EURUSD…) и попадают в общий словарь свечей движка (eng.hist). Свечи — Bybit V5 category=linear
(XAUUSDT, CLUSDT, EURUSDUSDT…), та же цена, что у монет. Распределение по силе тренда — ветка диверсификации.

Отличия от монет, которые учтены:
- фильтр «не входить против BTC» (brain._btc_side, аудит Т-1) к ним не применяется: их направление не рынок крипты;
- разведка hunt.py их по-прежнему не берёт (свой отбор по объёму крипты);
- в выходные базовый рынок закрыт, перп держится на индексе — свечи бывают плоскими, спред шире (пессимист в отчёте).

Пессимист: рынки молодые (с апреля 2026), выбросы фандинга, на демо-счёте Bybit могут отсутствовать — поэтому сначала
только арена (бумага на ценах боевого рынка), в основной счёт — через конвейер (≥30 сделок, плюс с открытыми).
ARENA_TRADFI=off — выключить; TRADFI_COINS — свой список.
"""
from __future__ import annotations

import os

# тикер на арене -> (вид рынка, название); символ Bybit = тикер + USDT (bybit_mirror.candidates)
KINDS: dict[str, tuple[str, str]] = {
    "XAU": ("metal", "золото"), "XAG": ("metal", "серебро"),
    "CL": ("oil", "нефть WTI"), "BZ": ("oil", "нефть Brent"),
    "EURUSD": ("forex", "евро/доллар"), "GBPUSD": ("forex", "фунт/доллар"), "USDJPY": ("forex", "доллар/иена"),
    "QQQ": ("index", "Nasdaq-100"), "SPY": ("index", "S&P 500"),
}
DEFAULT = ",".join(KINDS)
SYMBOL_TYPES = ("commodity", "forex", "ETF", "stock")   # фильтры Bybit V5 instruments-info для не-крипто перпов


def on() -> bool:
    return os.getenv("ARENA_TRADFI", "on").strip().lower() not in ("off", "no", "0")


def coins() -> list[str]:
    """Тикеры TradFi для арены (пусто, если выключено)."""
    if not on():
        return []
    return [c.strip().upper() for c in os.getenv("TRADFI_COINS", DEFAULT).split(",") if c.strip()]


def is_tradfi(coin: str) -> bool:
    c = str(coin or "").upper().split("-")[0]
    return c in KINDS or c in coins()


def market_of(coin: str) -> str:
    """Флаг рынка для распределителя: crypto / metal / oil / forex / index / tradfi."""
    c = str(coin or "").upper().split("-")[0]
    if c in KINDS:
        return KINDS[c][0]
    return "tradfi" if c in coins() else "crypto"


def history_market(coin: str, default):
    """Откуда брать историю при запуске: монеты — как было (default), TradFi — Bybit (на Coinbase их нет)."""
    if not is_tradfi(coin):
        return default
    from .market import BybitMarket
    return BybitMarket()
