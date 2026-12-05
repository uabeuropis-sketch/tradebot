"""Исполнение капсулы кэрри на ДЕМО Bybit (04.12.2026). Адрес демо зашит, живого адреса в модуле нет.

Почему так (проверка демо с сервера 04.12 12:33 UTC, carry/probe.json): спот на демо принимается, USDC-перпов 68.
Сверка зеркала основного (bybit_mirror.reconcile) раз в минуту закрывает любую USDT-позицию, которой нет у основного,
и /kill закрывает USDT-позиции. Поэтому нога кэрри: спот <монета>USDT в лонг + USDC-перп <монета>PERP в шорт
(settleCoin USDC — зеркало его не видит). Как у фондов — отдельная «капсула» на общем залоге; полная изоляция —
демо-субсчёт со своим ключом (CARRY_DEMO_API_KEY/SECRET, если задан — берётся он).

Правила:
* Вход: покупка спота по рынку на сумму (marketUnit=quoteCoin) → сколько купили (cumExecQty) → шорт USDC-перпа на то же
  количество (к шагу биржи) + стоп-лосс позиции у биржи +20% от цены (золотое правило: ни одной позиции без стопа).
  Шорт не встал — спот продаём обратно (никакой голой ноги).
* Выход: откуп перпа reduceOnly, продажа спота (не больше, чем есть на балансе).
* Сверка раз в шаг: перпа на бирже нет, а в книге есть (сработал стоп) — книга закрывает позицию и продаёт спот;
  USDC-перп на бирже без книги — закрываем (сирота).
Календарный базис (05.12): та же схема, шорт — срочный USDC-фьючерс (contractType LinearFutures, settleCoin USDC);
срочные USDT зеркало основного закроет (оно сверяет все USDT-позиции linear), поэтому только USDC.
Позиции на бирже ведутся по символу, книга — по ключу позиции («cash:SOL», «basis:BTC»): у одной монеты может быть
и кэрри, и базис.
Ошибки не роняют службу: итог — carry/exec.json, каждая заявка — carry/exec_orders.csv.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import json
import math
import os
import time
from pathlib import Path
from urllib.parse import urlencode

DEMO_URL = "https://api-demo.bybit.com"
STOP_UP = float(os.getenv("CARRY_EXEC_STOP", "0.20"))


def _f(x, d=0.0) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


def _floor(q: float, step: float) -> float:
    return math.floor(q / step + 1e-9) * step if step > 0 else q


def _dec(step: float) -> int:
    s = f"{step:.10f}".rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


class CarryExec:
    def __init__(self, folder: Path, key: str, secret: str, session=None):
        import requests
        self.dir = Path(folder)
        self.key, self.secret = key, secret
        self.http = session or requests.Session()
        self.spot: dict[str, dict] = {}       # монета → {sym, step, min_amt}
        self.perp: dict[str, dict] = {}       # монета → {sym, step, min_qty, tick}
        self.fut: dict[str, dict] = {}        # символ срочного USDC → {coin, step, min_qty, tick, exp}
        self.stat = {"connected": False, "sent": 0, "errors": 0, "last_error": "", "last_order": ""}

    # ---------- связь
    def _req(self, method: str, path: str, params: dict | None = None) -> dict:
        ts, rw = str(int(time.time() * 1000)), "10000"
        if method == "GET":
            payload = urlencode(params or {})
            url, body = f"{DEMO_URL}{path}" + (f"?{payload}" if payload else ""), None
        else:
            payload = json.dumps(params or {}, separators=(",", ":"))
            url, body = DEMO_URL + path, payload
        sig = hmac.new(self.secret.encode(), (ts + self.key + rw + payload).encode(), hashlib.sha256).hexdigest()
        r = self.http.request(method, url, data=body, timeout=20, headers={
            "X-BAPI-API-KEY": self.key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": rw, "X-BAPI-SIGN": sig,
            "Content-Type": "application/json"})
        d = r.json()
        if r.status_code != 200 or d.get("retCode", 0) != 0:
            raise RuntimeError(f"{r.status_code} {d.get('retCode')} {str(d.get('retMsg'))[:120]}")
        return d.get("result") or {}

    def connect(self) -> bool:
        try:
            for s in self._req("GET", "/v5/market/instruments-info", {"category": "spot", "limit": 1000}).get("list", []):
                if s.get("quoteCoin") == "USDT" and s.get("status", "Trading") == "Trading":
                    lot = s.get("lotSizeFilter") or {}
                    self.spot[s.get("baseCoin", "")] = {"sym": s["symbol"], "step": _f(lot.get("basePrecision"), 1e-6),
                                                        "min_amt": _f(lot.get("minOrderAmt"), 5)}
            cursor = ""
            for _ in range(5):
                p = {"category": "linear", "limit": 1000}
                if cursor:
                    p["cursor"] = cursor
                res = self._req("GET", "/v5/market/instruments-info", p)
                for s in res.get("list", []):
                    if s.get("settleCoin") != "USDC" or s.get("status", "Trading") != "Trading":
                        continue
                    lot, pf = s.get("lotSizeFilter") or {}, s.get("priceFilter") or {}
                    rule = {"sym": s["symbol"], "step": _f(lot.get("qtyStep"), 0.001),
                            "min_qty": _f(lot.get("minOrderQty")), "tick": _f(pf.get("tickSize"), 0.01)}
                    if s.get("contractType") == "LinearPerpetual":
                        self.perp[s.get("baseCoin", "")] = rule
                    elif s.get("contractType") == "LinearFutures":
                        self.fut[s["symbol"]] = {**rule, "coin": s.get("baseCoin", ""),
                                                 "exp": _f(s.get("deliveryTime")) / 1000}
                cursor = res.get("nextPageCursor") or ""
                if not cursor:
                    break
            self.stat["connected"] = True
            self.stat["pairs"] = len(self.supported())
            self.stat["usdc_dated"] = sorted(self.fut)[:40]
            return True
        except Exception as e:  # noqa: BLE001
            self._err(f"нет связи: {e}")
            return False

    def supported(self) -> list[str]:
        return sorted(set(self.spot) & set(self.perp))

    def supports(self, coin: str) -> bool:
        return coin in self.spot and coin in self.perp

    def has(self, sym: str) -> bool:
        """Срочный USDC-контракт на демо есть, и у его монеты есть спот."""
        f = self.fut.get(sym)
        return bool(f) and f["coin"] in self.spot

    def _rule(self, coin: str, sym: str | None) -> dict:
        if sym and sym in self.fut:
            return self.fut[sym]
        return self.perp[coin]

    # ---------- журнал
    def _err(self, text: str) -> None:
        self.stat["errors"] += 1
        self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {text}"[:300]
        self.save()

    def _log(self, coin: str, what: str, qty: float, note: str) -> None:
        p = self.dir / "exec_orders.csv"
        new = not p.exists()
        with p.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "coin", "what", "qty", "note"])
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), coin, what, f"{qty:g}", note])
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {coin} {what} {qty:g}"

    def save(self) -> None:
        try:
            (self.dir / "exec.json").write_text(json.dumps(self.stat, ensure_ascii=False, indent=1))
        except OSError:
            pass

    # ---------- заявки
    def _spot_filled(self, order_id: str) -> float:
        for _ in range(5):
            res = self._req("GET", "/v5/order/history", {"category": "spot", "orderId": order_id})
            lst = res.get("list") or []
            if lst and lst[0].get("orderStatus") in ("Filled", "PartiallyFilledCanceled", "Cancelled"):
                return _f(lst[0].get("cumExecQty"))
            time.sleep(0.5)
        return 0.0

    def _spot_balance(self, coin: str) -> float:
        res = self._req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": coin})
        for c in (res.get("list") or [{}])[0].get("coin", []):
            if c.get("coin") == coin:
                return _f(c.get("walletBalance"))
        return 0.0

    def _spot_sell(self, coin: str, qty: float, why: str) -> float:
        s = self.spot[coin]
        q = _floor(min(qty, self._spot_balance(coin)), s["step"])
        if q <= 0:
            return 0.0
        self._req("POST", "/v5/order/create", {"category": "spot", "symbol": s["sym"], "side": "Sell",
                                               "orderType": "Market", "qty": f"{q:.{_dec(s['step'])}f}"})
        self._log(coin, "spot_sell", q, why)
        return q

    def open(self, coin: str, usd: float, mark: float, sym: str | None = None) -> dict | None:
        """Спот лонг + шорт USDC-перпа (или срочного USDC sym) на usd. Возвращает {spot_qty, perp_qty, sym} или None
        (ничего не осталось открытым)."""
        ok = self.has(sym) if sym else self.supports(coin)
        if not ok or usd < self.spot[coin]["min_amt"] or mark <= 0:
            return None
        s, p = self.spot[coin], self._rule(coin, sym)
        try:
            r = self._req("POST", "/v5/order/create", {"category": "spot", "symbol": s["sym"], "side": "Buy",
                                                       "orderType": "Market", "qty": f"{usd:.2f}",
                                                       "marketUnit": "quoteCoin"})
            got = self._spot_filled(r.get("orderId", ""))
            self._log(coin, "spot_buy", got, f"${usd:,.0f}")
        except Exception as e:  # noqa: BLE001
            self._err(f"{coin} спот не куплен: {e}")
            return None
        n = _floor(got, p["step"])
        if n <= 0 or n < p["min_qty"]:
            try:
                self._spot_sell(coin, got, "шорт меньше минимума биржи — спот обратно")
            except Exception as e:  # noqa: BLE001
                self._err(f"{coin} спот не продан обратно: {e}")
            return None
        try:
            self._req("POST", "/v5/order/create", {"category": "linear", "symbol": p["sym"], "side": "Sell",
                                                   "orderType": "Market", "qty": f"{n:.{_dec(p['step'])}f}",
                                                   "positionIdx": 0})
            self._log(coin, "perp_short", n, p["sym"])
        except Exception as e:  # noqa: BLE001
            self._err(f"{coin} шорт не встал: {e} — спот обратно")
            try:
                self._spot_sell(coin, got, "шорт не встал — спот обратно")
            except Exception as e2:  # noqa: BLE001
                self._err(f"{coin} спот не продан обратно: {e2}")
            return None
        try:
            sl = math.ceil(mark * (1 + STOP_UP) / p["tick"]) * p["tick"]
            self._req("POST", "/v5/position/trading-stop", {"category": "linear", "symbol": p["sym"], "positionIdx": 0,
                                                            "tpslMode": "Full", "stopLoss": f"{sl:.{_dec(p['tick'])}f}",
                                                            "slTriggerBy": "MarkPrice"})
            self._log(coin, "perp_stop", n, f"стоп +{STOP_UP:.0%} на {sl:g}")
        except Exception as e:  # noqa: BLE001
            self._err(f"{coin} стоп шорта не встал: {e}")      # сверка поставит снова
        return {"spot_qty": got, "perp_qty": n, "stop": True, "sym": p["sym"]}

    def close(self, coin: str, info: dict, why: str) -> None:
        """Откуп перпа и продажа спота. Ошибка — исключение: книга позицию не снимает и повторит через минуту."""
        p = self._rule(coin, info.get("sym"))
        size = self.positions().get(p["sym"], 0.0)
        if size > 0:
            self._req("POST", "/v5/order/create", {"category": "linear", "symbol": p["sym"], "side": "Buy",
                                                   "orderType": "Market", "qty": f"{size:.{_dec(p['step'])}f}",
                                                   "positionIdx": 0, "reduceOnly": True})
            self._log(coin, "perp_cover", size, why)
        self._spot_sell(coin, info.get("spot_qty", 0.0), why)

    def _rules_by_sym(self) -> dict[str, dict]:
        return {**{r["sym"]: {**r, "coin": c} for c, r in self.perp.items()}, **self.fut}

    def positions(self) -> dict[str, float]:
        """Шорты USDC (перпы и срочные) на бирже: символ → размер. Только наши символы."""
        res = self._req("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDC", "limit": 200})
        known = self._rules_by_sym()
        out = {}
        for x in res.get("list", []):
            sz = _f(x.get("size"))
            if sz > 0 and x.get("side") == "Sell" and x.get("symbol") in known:
                out[x["symbol"]] = sz
        return out

    def reconcile(self, book: dict[str, dict]) -> list[str]:
        """book: ключ позиции → {coin, sym?, …}. Возвращает ключи, чьего шорта на бирже уже нет (стоп) — книге их
        закрыть. Шорт USDC без книги — закрываем (сирота)."""
        try:
            have = self.positions()
        except Exception as e:  # noqa: BLE001
            self._err(f"сверка: {e}")
            return []
        rules = self._rules_by_sym()
        want = {}
        for k, info in book.items():
            sym = info.get("sym") or (self.perp.get(info.get("coin", "")) or {}).get("sym")
            want[k] = sym
        gone = [k for k, sym in want.items() if sym not in have]
        for sym, sz in have.items():
            if sym in want.values():
                continue
            try:
                p = rules[sym]
                self._req("POST", "/v5/order/create", {"category": "linear", "symbol": sym, "side": "Buy",
                                                       "orderType": "Market", "qty": f"{sz:.{_dec(p['step'])}f}",
                                                       "positionIdx": 0, "reduceOnly": True})
                self._log(p.get("coin", sym), "perp_cover", sz, f"сирота: шорт {sym} без книги")
            except Exception as e:  # noqa: BLE001
                self._err(f"сирота {sym}: {e}")
        self.stat["open"] = len(have)
        self.save()
        return gone


def from_env(folder: Path) -> CarryExec | None:
    if os.getenv("CARRY_EXEC", "off").lower() != "demo":
        return None
    key = os.getenv("CARRY_DEMO_API_KEY") or os.getenv("BYBIT_DEMO_API_KEY", "")
    sec = os.getenv("CARRY_DEMO_SECRET") or os.getenv("BYBIT_DEMO_SECRET", "")
    if not key or not sec:
        return None
    ex = CarryExec(folder, key, sec)
    return ex if ex.connect() else None
