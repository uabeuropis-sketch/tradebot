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


# 04.12 аудитор: сценарий гэпа на открытии после выходных (базовый рынок закрыт, перп держится на индексе)
GAP = {"metal": 0.05, "forex": 0.03, "oil": 0.10, "index": 0.07, "tradfi": 0.10}


def gap_depth(coin: str) -> float:
    """Глубина гэпа выходных для гэп-стресса риск-офиса: золото/серебро −5%, валюта −3%, нефть −10%, индексы −7%."""
    return GAP.get(market_of(coin), 0.0)


def _ny(ts: float):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(ts, ZoneInfo("America/New_York"))


def base_open(coin: str, ts: float) -> bool:
    """Открыт ли базовый рынок инструмента (CME Globex / межбанк, время NY): с воскресенья 18:30 до пятницы 16:00,
    кроме ежедневной паузы 17:00–18:00. В закрытые часы перп Bybit идёт по индексу — свечи плоские, а на открытии
    бывает гэп (золото 2–4%, нефть больше), который стоп по рынку не закроет. Крипта открыта всегда."""
    if market_of(coin) == "crypto":
        return True
    d = _ny(ts)
    wd, m = d.weekday(), d.hour * 60 + d.minute          # пн=0 … вс=6
    if wd == 5 or (wd == 4 and m >= 16 * 60) or (wd == 6 and m < 18 * 60 + 30):
        return False
    return not (17 * 60 <= m < 18 * 60)


def lot_window(coin: str, ts: float, life_s: float = 3600) -> str:
    """Можно ли открыть лот, который проживёт life_s: базовый рынок открыт сейчас и до конца жизни лота.
    Пусто — можно; иначе причина. Так к пятничному закрытию (16:00 NY) лоты в ноль сами: последний вход — до 15:00."""
    if market_of(coin) == "crypto":
        return ""
    for t in (ts, ts + life_s / 2, ts + life_s):
        if not base_open(coin, t):
            d = _ny(t)
            return (f"базовый рынок {coin} закрыт или закроется до конца жизни лота "
                    f"({d:%a %H:%M} NY: выходные пт 16:00 – вс 18:30, пауза 17:00–18:00)")
    return ""


def history_market(coin: str, default):
    """Откуда брать историю при запуске: монеты — как было (default), TradFi — Bybit (на Coinbase их нет)."""
    if not is_tradfi(coin):
        return default
    from .market import BybitMarket
    return BybitMarket()


# 04.12 вечер (координатор: «190 сделок TradFi почти все в шорт, −$122 — не берут ли сторону из режима крипты»).
# Корень: отдел режима рынка (RegimeDesk) и поворот рынка (mkt_override) считаются по крипте (BTC + ширина монет),
# а движок раздавал их ВСЕМ монетам бота — золоту, нефти, валюте и индексам тоже. Теперь у TradFi свой режим
# по своей цене; движок подставляет его ботам на время вызова по такой монете (Engine._safe).
OWN_MA_H = 480        # 20 дней часовых свечей: TradFi медленнее крипты, 50 дней — слишком поздно для разворота
OWN_SLOPE_H = 72      # наклон средней за 3 дня
_OWN: dict = {}


def own_regime(coin: str, hist) -> int:
    """Собственный режим TradFi-инструмента: +1 рост, −1 падение, 0 боковик/мало истории. Только по его цене,
    ни BTC, ни ширина крипты сюда не входят. Память на последнюю свечу — O(1) на повторный вызов в том же часе."""
    if not hist:
        return 0
    k = (getattr(hist[-1], "t", None), len(hist))
    v = _OWN.get(coin)
    if v is not None and v[0] == k:
        return v[1]
    from .strategies import market_regime
    r = market_regime(hist, OWN_MA_H, OWN_SLOPE_H)
    _OWN[coin] = (k, r)
    return r


def own_key(coin: str, hist) -> str:
    """Режим TradFi-инструмента словами книги режимов: up / down / range."""
    return {1: "up", -1: "down"}.get(own_regime(coin, hist), "range")
