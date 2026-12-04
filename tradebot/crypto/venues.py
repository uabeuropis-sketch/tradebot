"""Где торгуется монета крипто-книги: Bybit (главная площадка) или Alpaca (монеты, которых нет на Bybit). 04.12.2026.

Станислав 04.12 08:18–08:23 UTC: «то, что есть на Альпаче и нет на Байбите, — начинай торговать… это один кейс по
криптоторговле, акции — отдельно, площадки не дублируем». Значит, монеты «только Alpaca» входят в ТУ ЖЕ крипто-книгу
основного счёта: тот же мозг, общий риск-бюджет, тот же потолок беты и BTC, распределение по силе тренда. Отличие одно —
исполнение: Bybit такую монету пропускает («монеты нет на Bybit»), а бумажный крипто-счёт Alpaca её покупает.

Как у фондов: один портфель, а площадка — вопрос исполнения (best execution, «маршрутизация заявок»): монета идёт туда,
где она есть и где дешевле; Bybit главнее (перпы, шорт, плечо, комиссия 0,02–0,055%), Alpaca — только недостающее
(спот, ТОЛЬКО ЛОНГ, без плеча, комиссия 0,15–0,25%).

Пессимист: Alpaca держит ~30 монет, почти все они есть на Bybit — список «только Alpaca» короткий (0–3 монеты, обычно
старые DeFi-токены), ликвидность там тоньше, комиссия в 5–10 раз выше. Поэтому только тренд CTA (редкие сделки,
длинное удержание — комиссия не съедает), только лонг, стоп stop_limit у Alpaca с первой минуты.

Список считается на сервере раз в сутки по живым справочникам обеих бирж (Bybit V5 instruments-info, Alpaca
/v2/assets?asset_class=crypto) и лежит в venues.json; ALPACA_ONLY_COINS — свой список вручную, ALPACA_ONLY=off — выключить.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

FILE = "venues.json"
TTL = 24 * 3600
STABLES = {"USDC", "USDT", "DAI", "PYUSD", "USDG", "USD1", "FDUSD", "TUSD"}
# список из документации Alpaca (июнь 2024 + май 2026) — только для справки, решает живой справочник на сервере
ALPACA_DOC = ("AAVE,ADA,ARB,AVAX,BAT,BCH,BONK,BTC,CRV,DOGE,DOT,ETH,FIL,GRT,HYPE,LDO,LINK,LTC,MKR,ONDO,POL,RENDER,"
              "SHIB,SUSHI,UNI,WIF,XTZ,YFI").split(",")


def on() -> bool:
    return os.getenv("ALPACA_ONLY", "on").strip().lower() not in ("off", "no", "0")


def on_bybit(coin: str, symbols: set) -> bool:
    from .bybit_mirror import candidates
    return any(s in symbols for s, _ in candidates(coin))


def diff(alpaca_coins, bybit_symbols: set) -> list[str]:
    """Монеты Alpaca, которых нет среди перпов Bybit (с учётом 1000PEPE, SHIB1000 и т.п.), без стейблкоинов."""
    out = {str(c).upper().split("/")[0] for c in alpaca_coins} - STABLES
    return sorted(c for c in out if c and not on_bybit(c, bybit_symbols))


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def load(state_dir) -> dict:
    try:
        return json.loads(path(state_dir).read_text())
    except (OSError, ValueError):
        return {}


def alpaca_only(state_dir) -> list[str]:
    """Монеты крипто-книги, которые исполняются на Alpaca (только лонг). Пусто — выключено или ещё не считали."""
    if not on():
        return []
    manual = os.getenv("ALPACA_ONLY_COINS", "").strip()
    if manual:
        return [c.strip().upper() for c in manual.split(",") if c.strip()]
    return list(load(state_dir).get("alpaca_only") or [])


def long_only(coin: str, state_dir) -> bool:
    return str(coin or "").upper().split("-")[0] in set(alpaca_only(state_dir))


def _alpaca_assets(session=None) -> list[str]:
    """Активные торгуемые крипто-активы Alpaca (любой бумажный ключ — справочник общий). Ключи не печатаем."""
    import requests
    key = os.getenv("ALPACA_API_KEY", "") or os.getenv("ALPACA_CRYPTO_API_KEY", "")
    sec = os.getenv("ALPACA_SECRET_KEY", "") or os.getenv("ALPACA_CRYPTO_SECRET", "")
    if not (key and sec):
        raise RuntimeError("нет ключей Alpaca")
    r = (session or requests).get("https://paper-api.alpaca.markets/v2/assets", timeout=20,
                                  params={"asset_class": "crypto", "status": "active"},
                                  headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec})
    r.raise_for_status()
    return sorted({str(a.get("symbol", "")).split("/")[0] for a in r.json() or []
                   if a.get("tradable") and str(a.get("symbol", "")).endswith("/USD")})


def refresh(state_dir, force: bool = False, alpaca=None, bybit=None) -> dict:
    """Пересчитать список «только Alpaca» (раз в сутки). Ошибка сети — остаётся прежний список."""
    old = load(state_dir)
    if not on() or (not force and time.time() - float(old.get("t") or 0) < TTL):
        return old
    try:
        if alpaca is None:
            alpaca = _alpaca_assets()
        if bybit is None:
            from .market import BybitMarket
            bybit = BybitMarket().symbols()
        if not bybit:
            raise RuntimeError("пустой справочник Bybit")
        d = {"alpaca_only": diff(alpaca, set(bybit)), "alpaca": sorted(set(alpaca) - STABLES), "bybit_n": len(bybit),
             "t": int(time.time()), "error": ""}
    except Exception as e:  # noqa: BLE001 — справочник не важнее торговли
        d = dict(old, error=f"{type(e).__name__}: {str(e)[:160]}", t_err=int(time.time()))
    try:
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        path(state_dir).write_text(json.dumps(d, ensure_ascii=False))
    except OSError:
        pass
    return d


def text(state_dir) -> str:
    d = load(state_dir)
    if not on():
        return "Площадки крипты: Alpaca-только выключено (ALPACA_ONLY=off)."
    lst = alpaca_only(state_dir)
    return (f"Площадки крипты: Bybit — главная; на Alpaca доторговываем {len(lst)} монет(ы) "
            f"{', '.join(lst) or '—'} (только лонг, тренд CTA, стоп у Alpaca)"
            + (f"; справочник: {d['error']}" if d.get("error") else ""))
