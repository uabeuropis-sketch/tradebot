"""Зеркало сделок основного счёта на ДЕМО-счёт фьючерсов Binance (просьба Станислава 02.12.2026).

Зачем: дневник TradersDiaries (CScalp), которым пользуется Сергей, берёт сделки только с биржи по ключу «только чтение».
Наша крипта бумажная, поэтому каждую сделку основного счёта повторяем на демо-счёте Binance (виртуальные деньги):
TradersDiaries видит их по ключу «только чтение», а мы ставим метку в номер ордера: бот, номер сделки, монета.

Правила:
* Только демо. Адреса — демо и testnet Binance (`BINANCE_DEMO_URL`), ключи `BINANCE_DEMO_API_KEY`/`BINANCE_DEMO_SECRET`
  в .env (`tradebot-key binance`). Живого адреса в модуле нет вовсе.
* Зеркало не влияет на торговлю: заявки уходят из отдельного потока, ошибки только в журнал и mirror.json.
  Главный учёт — наш журнал; цены на демо отличаются, итог там примерный.
* Режим хеджа (длинные и короткие позиции отдельно), рыночные ордера, объём округляется к шагу биржи; остаток меньше
  шага или меньше минимальной суммы копится и уходит со следующей сделкой.
* MIRROR=off выключает, MIRROR_SCALE — множитель объёма (по умолчанию 1).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

DEMO_URLS = ("https://demo-fapi.binance.com", "https://testnet.binancefuture.com")
THOUSAND = {"PEPE", "SHIB", "BONK", "FLOKI", "LUNC", "XEC", "SATS", "RATS", "CAT"}   # на фьючерсах как 1000PEPEUSDT


def symbol_of(coin: str) -> tuple[str, float]:
    """Монета → (символ фьючерса Binance, множитель цены). PEPE → 1000PEPEUSDT: 1 контракт = 1000 монет."""
    c = coin.upper().split("-")[0]
    return (f"1000{c}USDT", 1000.0) if c in THOUSAND else (f"{c}USDT", 1.0)


def legs(f: dict) -> list[tuple[str, str, float]]:
    """Исполнение нашего счёта → ноги ордеров в режиме хеджа: (side BUY/SELL, positionSide LONG/SHORT, кол-во монет).
    Переворот (был лонг, стал шорт) — две ноги: закрыть старую сторону и открыть новую."""
    b, a = float(f.get("before_qty") or 0), float(f.get("after_qty") or 0)
    out = []
    if b > 0 and a < 0 or b < 0 and a > 0:
        out.append(("SELL" if b > 0 else "BUY", "LONG" if b > 0 else "SHORT", abs(b)))
        out.append(("BUY" if a > 0 else "SELL", "LONG" if a > 0 else "SHORT", abs(a)))
        return out
    q = float(f.get("qty") or 0)
    if not q:
        return out
    if a > 0 or (a == 0 and b > 0):          # лонговая сторона: покупка открывает/добирает, продажа сокращает
        out.append(("BUY" if q > 0 else "SELL", "LONG", abs(q)))
    else:
        out.append(("SELL" if q < 0 else "BUY", "SHORT", abs(q)))
    return out


def client_id(bot: str, tid: str, coin: str, tag: str = "", leg: int = 0) -> str:
    """Метка в номере ордера (видна на бирже и в выгрузке), до 36 знаков.
    Без метки: mrc-<бот>-<№сделки>-<монета>. С меткой (02.12, tags.order_tag): mrc-<№сделки>-<монета>-<метка>,
    например mrc-705-ADA-grd.in.half.flat (сетка, вход, мозг «половиной», боковик). Вторая нога переворота — «.2»."""
    raw = f"mrc-{tid}-{coin}-{tag}" if tag else f"mrc-{bot}-{tid}-{coin}"
    raw = re.sub(r"[^A-Za-z0-9._:/-]", "", raw.replace("А-", "A"))
    return raw[:34] + (f".{leg + 1}" if leg else "") if leg else raw[:36]


class Mirror:
    def __init__(self, state_dir: Path, key: str, secret: str, base: str | None = None, scale: float = 1.0,
                 session=None):
        import requests
        self.sd = Path(state_dir)
        self.key, self.secret, self.scale = key, secret, scale
        self.bases = [base] if base else list(DEMO_URLS)
        self.base = None
        self.http = session or requests.Session()
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.rules: dict[str, dict] = {}
        self.rest: dict[tuple, float] = {}     # (символ, side, positionSide) -> недоотправленный остаток в контрактах
        self.stat = {"sent": 0, "errors": 0, "skipped": 0, "last_error": "", "last_order": "", "base": ""}
        self.thread: threading.Thread | None = None

    # ---------- биржа ----------
    def _signed(self, method: str, path: str, params: dict) -> dict:
        p = dict(params, timestamp=int(time.time() * 1000), recvWindow=10000)
        q = urlencode(p)
        sig = hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
        r = self.http.request(method, f"{self.base}{path}?{q}&signature={sig}", headers={"X-MBX-APIKEY": self.key},
                              timeout=20)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code in (403, 451):
            raise RuntimeError(f"Binance закрыт для страны сервера ({r.status_code})")
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code} {data.get('code', '')} {str(data.get('msg', ''))[:120]}")
        return data

    def connect(self) -> bool:
        last = ""
        for b in self.bases:
            self.base = b
            try:
                info = self.http.get(f"{b}/fapi/v1/exchangeInfo", timeout=20)
                if info.status_code != 200:
                    last = f"{b.split('//')[1]}: {info.status_code}"
                    continue
                for s in info.json().get("symbols", []):
                    flt = {x["filterType"]: x for x in s.get("filters", [])}
                    lot = flt.get("MARKET_LOT_SIZE") or flt.get("LOT_SIZE") or {}
                    self.rules[s["symbol"]] = {"step": float(lot.get("stepSize") or 0.001),
                                               "min_qty": float(lot.get("minQty") or 0),
                                               "min_usd": float((flt.get("MIN_NOTIONAL") or {}).get("notional") or 5)}
                try:
                    self._signed("POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "true"})
                except RuntimeError as e:
                    if "-4059" not in str(e):            # «уже в режиме хеджа» — это нормально
                        raise
                self.stat["base"] = b.split("//")[1]
                return True
            except Exception as e:  # noqa: BLE001
                last = f"{b.split('//')[1]}: {e}"
        self.stat["last_error"] = last
        self.base = None
        return False

    def _order(self, symbol: str, side: str, pos_side: str, contracts: float, price: float, cid: str) -> None:
        rule = self.rules.get(symbol)
        if rule is None:
            self.stat["skipped"] += 1
            self.stat["last_error"] = f"{symbol} нет на демо-бирже"
            return
        k = (symbol, side, pos_side)
        want = contracts + self.rest.get(k, 0.0)
        step = rule["step"]
        n = int(want / step + 1e-9) * step
        if n < rule["min_qty"] or n * price < rule["min_usd"]:
            self.rest[k] = want                     # мало для биржи — копим до следующей сделки
            self.stat["skipped"] += 1
            return
        self.rest[k] = want - n
        dec = max(0, -int(f"{step:e}".split("e")[1])) if step < 1 else 0
        self._signed("POST", "/fapi/v1/order", {"symbol": symbol, "side": side, "positionSide": pos_side,
                                                "type": "MARKET", "quantity": f"{n:.{dec}f}", "newClientOrderId": cid})
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {side} {pos_side} {n:g} {symbol} ({cid})"

    # ---------- поток ----------
    def submit(self, f: dict, tid: str, tag: str = "") -> None:
        """Из _on_fill основного счёта: в очередь, без ожидания биржи. tag — метка сделки для номера ордера."""
        try:
            self.q.put_nowait((dict(f, _tag=tag), str(tid)))
        except queue.Full:
            self.stat["skipped"] += 1

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="mirror", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while self.base is None:
            if self.connect():
                break
            self._save()
            time.sleep(600)
        self._save()
        while True:
            f, tid = self.q.get()
            try:
                sym, mult = symbol_of(f["coin"])
                for i, (side, pos_side, qty) in enumerate(legs(f)):
                    cid = client_id(f.get("bot", ""), tid, f["coin"], f.get("_tag", ""), i)
                    self._order(sym, side, pos_side, qty * self.scale / mult, float(f["price"]) * mult, cid)
                    self._log(tid, cid, sym, side, pos_side)
            except Exception as e:  # noqa: BLE001 — зеркало никогда не мешает торговле
                self.stat["errors"] += 1
                self.stat["last_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} №{tid}: {e}"[:300]
                print(f"mirror: {self.stat['last_error']}", flush=True)
            self._save()

    def _log(self, tid: str, cid: str, sym: str, side: str, pos_side: str) -> None:
        """mirror_orders.csv: номер ордера на демо → номер сделки у нас (по нему /find №… даёт все метки)."""
        try:
            p = self.sd / "mirror_orders.csv"
            new = not p.exists()
            with p.open("a") as fh:
                if new:
                    fh.write("time_utc,trade_id,client_order_id,symbol,side,position_side\n")
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())},{tid},{cid},{sym},{side},{pos_side}\n")
        except OSError:
            pass

    def _save(self) -> None:
        try:
            (self.sd / "mirror.json").write_text(json.dumps(dict(self.stat, connected=self.base is not None,
                                                                 queue=self.q.qsize(), t=int(time.time())),
                                                            ensure_ascii=False))
        except OSError:
            pass

    def text(self) -> str:
        s = self.stat
        return (f"🪞 Зеркало на демо Binance: {'связь есть' if self.base else 'нет связи'} ({s['base'] or '—'}), "
                f"ордеров {s['sent']}, пропущено мелких {s['skipped']}, ошибок {s['errors']}"
                + (f"\n   последний: {s['last_order']}" if s["last_order"] else "")
                + (f"\n   ошибка: {s['last_error']}" if s["last_error"] else ""))


def from_env(state_dir: Path) -> Mirror | None:
    """Зеркало включается само, когда на сервере есть демо-ключи (tradebot-key binance) и MIRROR не off."""
    key, sec = os.getenv("BINANCE_DEMO_API_KEY", ""), os.getenv("BINANCE_DEMO_SECRET", "")
    if not key or not sec or os.getenv("MIRROR", "on").lower() in ("off", "no", "0"):
        return None
    base = os.getenv("BINANCE_DEMO_URL", "") or None
    if base and not any(base.rstrip("/") == u for u in DEMO_URLS):
        print("mirror: BINANCE_DEMO_URL не демо-адрес Binance — зеркало выключено", flush=True)
        return None
    try:
        scale = float(os.getenv("MIRROR_SCALE", "1"))
    except ValueError:
        scale = 1.0
    m = Mirror(state_dir, key, sec, base, scale)
    m.start()
    return m
