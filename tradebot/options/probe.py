"""Проверка доступности опционов с сервера (из облака Bybit закрыт — судит сам сервер). Пишет probe.json.

  • Deribit публичные цепочки BTC/ETH/SOL (котировки отдела);
  • Bybit публичные цепочки (запасной источник);
  • Bybit ДЕМО: видит ли опционы и принимает ли заявку — крошечная покупка пута по минимальной цене,
    которая не исполнится, и сразу отмена (ничего не продаём, риск ≤ минимальной цены);
  • Alpaca бумажный счёт: уровень опционов и цепочка SPY.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path


def _try(fn):
    try:
        return {"ok": True, **(fn() or {})}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}


def deribit(http) -> dict:
    out = {}
    for cur in ("BTC", "ETH", "USDC"):
        r = http.get("https://www.deribit.com/api/v2/public/get_book_summary_by_currency",
                     params={"currency": cur, "kind": "option"}, timeout=15)
        r.raise_for_status()
        out[cur] = len(r.json().get("result", []))
    return {"instruments": out}


def bybit_public(http) -> dict:
    out = {}
    for c in ("BTC", "ETH", "SOL"):
        r = http.get("https://api.bybit.com/v5/market/instruments-info", params={"category": "option", "baseCoin": c,
                                                                                "limit": 1000}, timeout=15)
        out[c] = {"http": r.status_code, "n": len(((r.json() if r.status_code == 200 else {}).get("result") or {}).get("list", []))}
    return {"instruments": out}


def bybit_demo(state_dir: Path) -> dict:
    key, sec = os.getenv("BYBIT_DEMO_API_KEY", ""), os.getenv("BYBIT_DEMO_SECRET", "")
    if not key or not sec:
        return {"ok": False, "error": "нет ключа демо Bybit в .env"}
    from ..crypto.bybit_mirror import BybitDemoMirror
    m = BybitDemoMirror(state_dir, key, sec)
    res = m._req("GET", "/v5/market/instruments-info", {"category": "option", "baseCoin": "BTC", "limit": 1000})
    lst = [s for s in res.get("list", []) if s.get("status", "Trading") == "Trading"]
    out = {"demo_instruments_btc": len(lst)}
    if not lst:
        return out
    puts = sorted([s for s in lst if s["symbol"].split("-")[3:4] == ["P"]],
                  key=lambda s: (int(s.get("deliveryTime") or 0), float(s["symbol"].split("-")[2])))
    s = puts[0] if puts else lst[0]
    pf, lf = s.get("priceFilter") or {}, s.get("lotSizeFilter") or {}
    px, qty = pf.get("minPrice") or pf.get("tickSize") or "5", lf.get("minOrderQty") or "0.01"
    lid = f"optprobe-{uuid.uuid4().hex[:12]}"
    out["order_symbol"], out["order_price"], out["order_qty"] = s["symbol"], px, qty
    try:
        m._req("POST", "/v5/order/create", {"category": "option", "symbol": s["symbol"], "side": "Buy",
                                            "orderType": "Limit", "qty": str(qty), "price": str(px),
                                            "orderLinkId": lid, "timeInForce": "GTC"})
        out["order"] = "принята"
        try:
            m._req("POST", "/v5/order/cancel", {"category": "option", "symbol": s["symbol"], "orderLinkId": lid})
            out["cancel"] = "отменена"
        except Exception as e:  # noqa: BLE001
            out["cancel"] = f"не отменилась: {str(e)[:150]}"
    except Exception as e:  # noqa: BLE001
        out["order"] = f"отклонена: {str(e)[:200]}"
    return out


def alpaca() -> dict:
    from ..config import Settings
    from ..stocks.api import keys
    key, sec = keys(Settings())
    if not key:
        return {"ok": False, "error": "нет ключей Alpaca"}
    from alpaca.trading.client import TradingClient
    a = TradingClient(key, sec, paper=True).get_account()
    lvl = {k: getattr(a, k, None) for k in ("options_approved_level", "options_trading_level", "options_buying_power")}
    from .chain import USChains
    n = len(USChains().get("SPY", dte_max=20))
    return {"account": {k: (str(v) if v is not None else None) for k, v in lvl.items()}, "spy_options": n}


def run(state_dir: Path, http=None) -> dict:
    import requests
    http = http or requests.Session()
    sd = Path(state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    rep = {"time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "deribit": _try(lambda: deribit(http)), "bybit_public": _try(lambda: bybit_public(http)),
           "bybit_demo": _try(lambda: bybit_demo(sd)), "alpaca": _try(alpaca)}
    (sd / "probe.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    return rep
