"""Данные деривативов и стакана из бесплатных публичных API (ключи не нужны). Только чтение, никаких заявок.

- Hyperliquid (крупнейшая децентрализованная биржа перпов): ставка финансирования (фандинг) за час,
  открытый интерес, премия перпа к споту, оборот за сутки — по всем нашим монетам одним запросом.
- Deribit: индекс ожидаемой волатильности DVOL (BTC, ETH) — «индекс страха» по опционам — и фандинг BTC/ETH.
- Coinbase: стакан по монете — спред и перекос заявок покупателей/продавцов в пределах ±0.5% от цены.
- alternative.me: индекс страха и жадности (0–100).

Что это даёт ботам: перегретый фандинг (все в лонгах с плечом) часто предшествует проливу вниз,
рост открытого интереса вместе с ценой подтверждает тренд, всплеск DVOL — впереди сильные движения.
Пока это ТОЛЬКО признаки для базы и подсказки в Telegram: правила ботов не меняются без проверки
по docs/STRATEGY_PROCESS_RU.md.

Любая ошибка сети → пустой результат и запись в лог; торговлю это не задевает. Ответы кешируются.
"""
from __future__ import annotations

import time

import requests

HL_URL = "https://api.hyperliquid.xyz/info"
DERIBIT = "https://www.deribit.com/api/v2/public"
CB_BOOK = "https://api.coinbase.com/api/v3/brokerage/market/product_book"
FNG_URL = "https://api.alternative.me/fng/?limit=1&format=json"
HL_ALIASES = {"PEPE": "kPEPE", "SHIB": "kSHIB", "BONK": "kBONK", "FLOKI": "kFLOKI"}   # на Hyperliquid цена за 1000 шт.
CACHE_SEC = 240

_cache: dict[str, tuple[float, object]] = {}
_failed: dict[str, float] = {}
FAIL_BACKOFF_S = 300


def _cached(key: str, fn, ttl: float = CACHE_SEC):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    if now - _failed.get(key, 0.0) < FAIL_BACKOFF_S:   # 03.12: после отказа (429 Coinbase) не долбить источник —
        return hit[1] if hit else None                   # те же запросы делят лимит с ценами, цикл тормозил до 109 с
    try:
        val = fn()
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as e:
        _failed[key] = now
        print(f"derivs {key}: {type(e).__name__}: {e}", flush=True)
        val = hit[1] if hit else None            # старое значение лучше пустого
    if val is not None:
        _cache[key] = (now, val)
    return val


def parse_hyperliquid(payload) -> dict[str, dict]:
    """Ответ metaAndAssetCtxs → {монета: {funding_1h, funding_ann, oi_usd, premium, vol_24h, chg_24h}}."""
    meta, ctxs = payload[0], payload[1]
    back = {v: k for k, v in HL_ALIASES.items()}
    out = {}
    for u, c in zip(meta["universe"], ctxs):
        name = back.get(u["name"], u["name"])
        mark = float(c.get("markPx") or 0)
        prev = float(c.get("prevDayPx") or 0)
        f = float(c.get("funding") or 0)
        out[name] = {"funding_1h": f, "funding_ann": f * 24 * 365, "oi_usd": float(c.get("openInterest") or 0) * mark,
                     "premium": float(c.get("premium") or 0), "vol_24h": float(c.get("dayNtlVlm") or 0),
                     "chg_24h": (mark / prev - 1) if prev else 0.0, "mark": mark}
    return out


def hyperliquid(session: requests.Session | None = None) -> dict[str, dict]:
    s = session or requests

    def go():
        r = s.post(HL_URL, json={"type": "metaAndAssetCtxs"}, timeout=10)
        r.raise_for_status()
        return parse_hyperliquid(r.json())
    return _cached("hl", go) or {}


def deribit_dvol(currency: str = "BTC", session: requests.Session | None = None) -> dict:
    """DVOL сейчас и сутки назад (годовая ожидаемая волатильность в %)."""
    s = session or requests

    def go():
        end = int(time.time() * 1000)
        r = s.get(f"{DERIBIT}/get_volatility_index_data", timeout=10,
                  params={"currency": currency, "start_timestamp": end - 26 * 3600_000, "end_timestamp": end,
                          "resolution": "3600"})
        r.raise_for_status()
        data = r.json()["result"]["data"]
        return {"dvol": float(data[-1][4]), "dvol_24h_ago": float(data[max(0, len(data) - 25)][4])}
    return _cached(f"dvol:{currency}", go) or {}


def deribit_perp(currency: str = "BTC", session: requests.Session | None = None) -> dict:
    s = session or requests

    def go():
        r = s.get(f"{DERIBIT}/get_book_summary_by_instrument", params={"instrument_name": f"{currency}-PERPETUAL"},
                  timeout=10)
        r.raise_for_status()
        x = r.json()["result"][0]
        return {"funding_8h": float(x.get("funding_8h") or 0), "oi_usd": float(x.get("open_interest") or 0)}
    return _cached(f"dbperp:{currency}", go) or {}


_MON = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}


def parse_deribit_futures(items: list, now: float) -> list[dict]:
    """Ответ get_book_summary_by_currency(kind=future) → срочные фьючерсы с годовым базисом.
    Базис = цена фьючерса / индекс − 1, в годовых — на оставшиеся дни (экспирация 08:00 UTC)."""
    from datetime import datetime, timezone
    out = []
    for x in items or []:
        name = str(x.get("instrument_name") or "")
        parts = name.split("-")
        if len(parts) != 2 or parts[1] == "PERPETUAL":
            continue
        d = parts[1]
        try:
            day, mon, yr = int(d[:-5]), _MON[d[-5:-2]], 2000 + int(d[-2:])
            exp = datetime(yr, mon, day, 8, tzinfo=timezone.utc).timestamp()
        except (KeyError, ValueError):
            continue
        mark, idx = float(x.get("mark_price") or 0), float(x.get("estimated_delivery_price") or 0)
        days = (exp - now) / 86400
        if mark <= 0 or idx <= 0 or days < 1:
            continue
        b = mark / idx - 1
        out.append({"instrument": name, "expiry": exp, "days": days, "basis": b, "basis_ann": b * 365 / days,
                    "mark": mark, "index": idx})
    return sorted(out, key=lambda r: r["expiry"])


def deribit_futures(currency: str = "BTC", session: requests.Session | None = None) -> list[dict]:
    s = session or requests

    def go():
        r = s.get(f"{DERIBIT}/get_book_summary_by_currency", params={"currency": currency, "kind": "future"}, timeout=10)
        r.raise_for_status()
        return parse_deribit_futures(r.json()["result"], time.time())
    return _cached(f"dbfut:{currency}", go) or []


def book_stats(book: dict, band: float = 0.005) -> dict:
    """Стакан Coinbase → спред (б.п.) и перекос: (покупки − продажи)/(сумма) в $ в пределах ±band от середины."""
    pb = book.get("pricebook", book)
    bids = [(float(x["price"]), float(x["size"])) for x in pb.get("bids", [])]
    asks = [(float(x["price"]), float(x["size"])) for x in pb.get("asks", [])]
    if not bids or not asks:
        return {}
    bb, ba = max(p for p, _ in bids), min(p for p, _ in asks)
    mid = (bb + ba) / 2
    bid_usd = sum(p * q for p, q in bids if p >= mid * (1 - band))
    ask_usd = sum(p * q for p, q in asks if p <= mid * (1 + band))
    tot = bid_usd + ask_usd
    return {"spread_bps": (ba - bb) / mid * 1e4, "imbalance": (bid_usd - ask_usd) / tot if tot else 0.0,
            "depth_usd": tot}


def coinbase_book(coin: str, session: requests.Session | None = None) -> dict:
    s = session or requests

    def go():
        r = s.get(CB_BOOK, params={"product_id": f"{coin.upper()}-USD", "limit": 250}, timeout=10)
        r.raise_for_status()
        return book_stats(r.json())
    return _cached(f"book:{coin}", go, ttl=60) or {}


def fear_greed(session: requests.Session | None = None) -> dict:
    s = session or requests

    def go():
        r = s.get(FNG_URL, timeout=10)
        r.raise_for_status()
        x = r.json()["data"][0]
        return {"value": int(x["value"]), "label": x.get("value_classification", "")}
    return _cached("fng", go, ttl=1800) or {}


def snapshot(coins: list[str], with_books: bool = True) -> dict:
    """Всё сразу: {'hl': {...}, 'dvol': {'BTC':..,'ETH':..}, 'deribit': {...}, 'books': {...}, 'fng': {...}, 't': ...}."""
    out = {"t": int(time.time()), "hl": hyperliquid(), "fng": fear_greed(),
           "dvol": {c: deribit_dvol(c) for c in ("BTC", "ETH")},
           "deribit": {c: deribit_perp(c) for c in ("BTC", "ETH")}, "books": {}}
    if with_books:
        out["books"] = {c: coinbase_book(c) for c in coins}
    return out
