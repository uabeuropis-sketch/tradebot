"""Специфика рынка — одна карточка на каждый вид торговли.

Механизмы каркаса (мозг-привратник, план сделки, разбор, тени, цена ошибки) одинаковые для всех рынков,
а разница между рынками живёт только здесь: часы торговли, гэпы, правило дневных сделок, отчётности компаний,
плечо днём и на ночь, комиссии, с чем сравниваем рынок («вожак»). Новый вид торговли = новая карточка +
подключение движка к Gatekeeper и TradeReview (docs/MARKETS_RU.md).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketSpec:
    key: str
    name: str
    bench: str                   # вожак рынка: с ним сравниваем «рынок за/против» (BTC для крипты, SPY для акций)
    hours: str                   # "24/7" или "NYSE"
    overnight_lev: float         # плечо, которое можно держать через ночь
    day_lev: float               # плечо внутри дня
    fee_side: float              # комиссия за сторону, доля
    pdt: bool = False            # правило дневных сделок США (счёт < $25 000 → 3 дневные сделки за 5 дней)
    earnings: bool = False       # у бумаг бывают отчётности (резкий гэп в один день)
    gap_risk: float = 0.0        # типичный гэп открытия против позиции в долях ATR дня: стоп может не спасти
    open_calm_min: int = 0       # первые минуты сессии — самые рваные: позиционным ботам не входить
    notes: str = ""


CRYPTO = MarketSpec("crypto", "Крипта (Coinbase, бумага)", "BTC", "24/7", 4.0, 4.0, 0.0005,
                    notes="круглосуточно, гэпов нет; почти все монеты ходят за BTC (связь 0.63–0.95 на 1.12)")
STOCKS = MarketSpec("stocks", "Акции США (Alpaca, бумага)", "SPY", "NYSE", 2.0, 4.0, 0.0, pdt=True, earnings=True,
                    gap_risk=1.0, open_calm_min=15,
                    notes="9:30–16:00 Нью-Йорк; гэпы на открытии; отчётности 4 раза в год; правило дневных сделок")
# будущие виды на том же счёте Alpaca — фонды сырья, золота, облигаций, валют (биржевые фонды, часы NYSE)
ETF_MACRO = MarketSpec("etf_macro", "Золото, сырьё, облигации, валюты (фонды на Alpaca)", "SPY", "NYSE", 2.0, 4.0, 0.0,
                       pdt=True, earnings=False, gap_risk=0.7, open_calm_min=15,
                       notes="GLD, SLV, USO, DBA, TLT, IEF, UUP, FXE: слабая связь с BTC и SPY; без отчётностей")

SPECS = {s.key: s for s in (CRYPTO, STOCKS, ETF_MACRO)}
