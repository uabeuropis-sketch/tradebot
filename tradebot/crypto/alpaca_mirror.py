"""Второй счёт биржи для крипты: отдельный БУМАЖНЫЙ крипто-счёт Alpaca (03.12.2026).

Зачем: Станислав живёт в США, демо Binance/Bybit/OKX/Hyperliquid для жителей США закрыты, открытый демо фьючерсов
Kraken закрыт. Законный вариант — отдельный бумажный счёт Alpaca только под крипту (ключи ALPACA_CRYPTO_API_KEY /
ALPACA_CRYPTO_SECRET, `tradebot-key alpaca_crypto`). Баланс и исполнение считает Alpaca, стоп-ордер живёт у Alpaca.

Ограничения Alpaca (документация, крипта): только покупка — без шортов и плеча; ордера market / limit / stop_limit,
срок gtc / ioc; комиссия 0,15% / 0,25%. Значит, этот счёт повторяет только ЛОНГИ основного счёта: открытие и
увеличение шорта пропускаются (счётчик «шортов пропущено»), продажа не больше, чем есть на счёте.

Правила:
* Только бумага: адрес paper-api.alpaca.markets зашит, живого адреса в модуле нет.
* Ключ должен отличаться от ключа акций (ALPACA_API_KEY): иначе крипта смешалась бы с позициями ботов на акциях.
* Стоп у Alpaca: stop_limit на продажу всего остатка монеты, уровень — самый дальний стоп ботов (как на Binance),
  лимит на 1% ниже стопа. Открытая заявка на продажу держит монеты, поэтому перед нашей заявкой по монете стоп
  снимается, а следующая сверка (раз в минуту) ставит его снова.
* Масштаб (03.12, «вариант 1»): счёт торгует на весь свой депозит ($100k) — объём входа × (капитал Alpaca / капитал
  основного), продажа — та же доля монет на счёте, что закрыл основной. Плеча у Alpaca нет: покупка не больше
  свободных денег счёта (урезаем и пишем «урезано: нет плеча»).
* Ошибки не мешают торговле: отдельный поток, итог — в mirror_alpaca_crypto.json.
"""
from __future__ import annotations

import json
import math
import os
import queue
import threading
import time
from pathlib import Path

from .mirror import STOP_MOVE, STOP_PREFIX, AutoScale, client_id, close_fraction, legs, scale_from_env

PAPER_URL = "https://paper-api.alpaca.markets"
STOP_LIMIT_GAP = 0.01


def pair(coin: str) -> str:
    return f"{coin.upper().split('-')[0]}/USD"


def _dec(step: float) -> int:
    return max(0, -int(f"{step:e}".split("e")[1])) if 0 < step < 1 else 0


class AlpacaCryptoMirror(AutoScale):
    title = "бумажный крипто-счёт Alpaca"

    def __init__(self, state_dir: Path, key: str, secret: str, scale: float = 1.0, session=None,
                 name: str = "alpaca_crypto", auto: bool = False):
        import requests
        self.name = name
        self.auto = auto
        self.sd = Path(state_dir)
        self.key, self.secret, self.scale = key, secret, scale
        self.http = session or requests.Session()
        self.base = None
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.rules: dict[str, dict] = {}
        self.only: set[str] | None = None    # 04.12 режим «missing»: только монеты, которых нет на Bybit (venues.py)
        self.stat = {"sent": 0, "errors": 0, "skipped": 0, "shorts_skipped": 0, "last_error": "", "last_order": "",
                     "base": "", "stops": 0, "positions": 0, "stops_placed": 0, "stops_error": "",
                     "unprotected": [], "stops_t": 0, "capped": 0}
        self.thread: threading.Thread | None = None

    # ---------- брокер ----------
    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        r = self.http.request(method, f"{PAPER_URL}{path}", params=params, json=body, timeout=20,
                              headers={"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret})
        if r.status_code not in (200, 204, 207):
            try:
                msg = str(r.json().get("message", ""))[:160]
            except ValueError:
                msg = ""
            raise RuntimeError(f"{r.status_code} {msg}")
        try:
            return r.json()
        except ValueError:
            return {}

    def connect(self) -> bool:
        try:
            self._req("GET", "/v2/account")
            for a in self._req("GET", "/v2/assets", {"asset_class": "crypto", "status": "active"}) or []:
                if a.get("tradable"):
                    self.rules[a["symbol"]] = {"step": float(a.get("min_trade_increment") or 1e-9),
                                               "min_qty": float(a.get("min_order_size") or 0),
                                               "tick": float(a.get("price_increment") or 0)}
            self.base = PAPER_URL
            self.stat["base"] = "paper-api.alpaca.markets"
            return True
        except Exception as e:  # noqa: BLE001
            self.stat["last_error"] = f"нет связи: {e}"[:300]
            return False

    def _held(self) -> dict[str, float]:
        out = {}
        for p in self._req("GET", "/v2/positions") or []:
            sym = str(p.get("symbol", ""))
            s = sym if "/" in sym else (sym[:-3] + "/USD" if sym.endswith("USD") else sym)
            q = float(p.get("qty_available") or p.get("qty") or 0)
            if self.rules and s not in self.rules:
                continue                                # не крипта (акции прежнего счёта) — не наше
            if self.only is not None and s not in {pair(c) for c in self.only}:
                continue
            if q > 0:
                out[s] = q
        return out

    def _my_stops(self) -> dict[str, list]:
        mine: dict[str, list] = {}
        for o in self._req("GET", "/v2/orders", {"status": "open", "limit": 500}) or []:
            if str(o.get("client_order_id", "")).startswith(STOP_PREFIX):
                sym = str(o.get("symbol", ""))
                s = sym if "/" in sym else (sym[:-3] + "/USD" if sym.endswith("USD") else sym)
                mine.setdefault(s, []).append(o)
        return mine

    def _cancel_stops(self, sym: str) -> None:
        for o in self._my_stops().get(sym, []):
            self._req("DELETE", f"/v2/orders/{o['id']}")

    def _exchange_equity(self) -> float:
        return float((self._req("GET", "/v2/account") or {}).get("equity") or 0)

    def _order(self, sym: str, side: str, qty: float, cid: str, frac: float | None = None, price: float = 0.0) -> None:
        """frac — доля монет на счёте к продаже (закрытие); иначе qty в монетах."""
        rule = self.rules.get(sym)
        if rule is None:
            self.stat["skipped"] += 1
            self.stat["no_coin"] = self.stat.get("no_coin", 0) + 1
            self._log(cid, sym, side, n_qty=qty, note="пропуск: монеты нет на Alpaca")
            return
        step = rule["step"]
        if side == "sell":
            self._cancel_stops(sym)                     # стоп держит монеты (qty_available) — снять до подсчёта
            held = self._held().get(sym, 0.0)
            qty = (held if frac >= 0.999 else held * frac) if frac is not None else min(qty, held)
        note = "отправлен"
        if side == "buy" and price > 0:                 # плеча нет: не больше свободных денег счёта
            acct = self._req("GET", "/v2/account") or {}
            cash = float(acct.get("non_marginable_buying_power") or acct.get("cash") or 0)
            if qty * price > cash * 0.98:
                qty = max(0.0, cash * 0.98 / price)
                self.stat["capped"] += 1
                note = "отправлен, урезано: нет плеча, не хватает денег"
        n = math.floor(qty / step + 1e-6) * step
        if n <= 0 or n < rule["min_qty"]:
            self.stat["skipped"] += 1
            self._log(cid, sym, side, n_qty=qty, note="пропуск: меньше минимума или нечего продавать")
            return
        if side == "buy":
            self._cancel_stops(sym)                     # встречная заявка на продажу — снять до покупки
        self._req("POST", "/v2/orders", body={"symbol": sym, "qty": f"{n:.{_dec(step)}f}", "side": side,
                                              "type": "market", "time_in_force": "gtc", "client_order_id": cid})
        self.stat["sent"] += 1
        self.stat["last_order"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {side} {n:g} {sym} ({cid})"
        self._log(cid, sym, side, n_qty=n, note=note)

    def _log(self, cid: str, sym: str, side: str, n_qty: float, note: str) -> None:
        """mirror_alpaca_crypto_orders.csv: каждая сделка основного — отправлена или пропущена и почему."""
        try:
            p = self.sd / f"mirror_{self.name}_orders.csv"
            new = not p.exists()
            with p.open("a") as fh:
                if new:
                    fh.write("time_utc,client_order_id,symbol,side,qty,note\n")
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())},{cid},{sym},{side},{n_qty:g},{note}\n")
        except Exception:  # noqa: BLE001 — журнал заявок не валит заявку (05.12, side_report)
            pass

    # ---------- стопы ----------
    def set_stops(self, want: dict) -> None:
        try:
            self.q.put_nowait((dict(want), "__stops__"))
        except queue.Full:
            pass

    def sync_stops(self, want: dict) -> None:
        if self.base is None:
            return
        held = self._held()
        mine = self._my_stops()
        target = {pair(c): float(px) for (c, ps), px in want.items() if ps == "LONG"
                  and (self.only is None or str(c).upper().split("-")[0] in self.only)}
        unprotected, n_ok = [], 0
        for sym, orders in mine.items():
            if sym not in held:
                for o in orders:
                    self._req("DELETE", f"/v2/orders/{o['id']}")
        for sym, q in held.items():
            px = target.get(sym)
            have = mine.get(sym, [])
            if px is None:
                if have:
                    n_ok += 1
                else:
                    unprotected.append(sym)
                continue
            tick = (self.rules.get(sym) or {}).get("tick") or 0
            if tick:
                px = math.floor(px / tick + 1e-6) * tick
            keep = [o for o in have if abs(float(o.get("stop_price") or 0) / px - 1) <= STOP_MOVE
                    and abs(float(o.get("qty") or 0) - q) <= max(q * 0.001, 1e-9)]
            for o in have:
                if o not in keep[:1]:
                    self._req("DELETE", f"/v2/orders/{o['id']}")
            if keep:
                n_ok += 1
                continue
            step = (self.rules.get(sym) or {}).get("step") or 1e-9
            qq = math.floor(q / step + 1e-6) * step
            dec = _dec(tick) if tick else 6
            try:
                self._req("POST", "/v2/orders", body={
                    "symbol": sym, "qty": f"{qq:.{_dec(step)}f}", "side": "sell", "type": "stop_limit",
                    "time_in_force": "gtc", "stop_price": f"{px:.{dec}f}",
                    "limit_price": f"{px * (1 - STOP_LIMIT_GAP):.{dec}f}",
                    "client_order_id": f"{STOP_PREFIX}-{sym.replace('/', '')}-{int(time.time()) % 10**7}"})
                n_ok += 1
                self.stat["stops_placed"] += 1
            except RuntimeError as e:
                unprotected.append(sym)
                self.stat["stops_error"] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} {sym}: {e}"[:300]
        self.stat.update(stops=n_ok, positions=len(held), unprotected=unprotected[:10], stops_t=int(time.time()))

    # ---------- поток ----------
    def submit(self, f: dict, tid: str, tag: str = "") -> None:
        try:
            self.q.put_nowait((dict(f, _tag=tag), str(tid)))
        except queue.Full:
            self.stat["skipped"] += 1

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name=f"mirror-{self.name}", daemon=True)
        self.thread.start()

    def handle(self, f: dict, tid: str) -> None:
        sym = pair(f["coin"])
        if self.only is not None and f["coin"].upper().split("-")[0] not in self.only:
            return                                       # монета есть на Bybit — исполняет Bybit, не дублируем
        for i, (side, pos_side, qty) in enumerate(legs(f)):
            cid = client_id(f.get("bot", ""), tid, f["coin"], f.get("_tag", ""), i)
            if pos_side == "SHORT":                  # у Alpaca крипту в шорт не продать — пропуск с записью
                self.stat["shorts_skipped"] += 1
                self._log(cid, sym, side.lower(), n_qty=qty, note="пропуск: шорт (у Alpaca только покупка)")
                continue
            if side == "SELL":                       # закрытие лонга: та же доля монет на счёте
                self._order(sym, "sell", qty, cid, frac=close_fraction(qty, f))
            else:
                self._order(sym, "buy", qty * self.entry_scale(), cid, price=float(f.get("price") or 0))

    def _run(self) -> None:
        while self.base is None:
            if self.connect():
                break
            self._save()
            time.sleep(600)
        try:                                     # баланс счёта сразу после связи — в mirror_<имя>.json
            self._refresh_equity(force=True)
        except Exception:  # noqa: BLE001
            pass
        self._save()
        while True:
            f, tid = self.q.get()
            try:
                if tid == "__stops__":
                    self.sync_stops(f)
                else:
                    self.handle(f, tid)
            except Exception as e:  # noqa: BLE001 — второй счёт никогда не мешает торговле
                key = "stops_error" if tid == "__stops__" else "last_error"
                if tid != "__stops__":
                    self.stat["errors"] += 1
                self.stat[key] = f"{time.strftime('%m-%d %H:%M', time.gmtime())} №{tid}: {e}"[:300]
                print(f"mirror {self.name}: {self.stat[key]}", flush=True)
            self._save()

    def _save(self) -> None:
        try:
            (self.sd / f"mirror_{self.name}.json").write_text(json.dumps(
                dict(self.stat, connected=self.base is not None, name=self.name, queue=self.q.qsize(),
                     t=int(time.time())), ensure_ascii=False))
        except Exception:  # noqa: BLE001 — отчёт зеркала не валит заявки (05.12)
            pass

    def text(self) -> str:
        s = self.stat
        return (f"🪞 Бумажный крипто-счёт Alpaca (только лонги){self.scale_text('Alpaca')}: {'связь есть' if self.base else 'нет связи'}, "
                f"ордеров {s['sent']}, пропущено: шортов {s['shorts_skipped']}, монет нет на Alpaca {s.get('no_coin', 0)}, "
                f"урезано без плеча {s.get('capped', 0)}, ошибок {s['errors']}"
                f"\n   🛡 стоп-ордеров у Alpaca {s.get('stops', 0)} из {s.get('positions', 0)} позиций"
                + (f", БЕЗ СТОПА: {', '.join(s['unprotected'])}" if s.get("unprotected") else "")
                + (f"\n   последний: {s['last_order']}" if s["last_order"] else "")
                + (f"\n   ошибка: {s['last_error']}" if s["last_error"] else ""))


def from_env(state_dir: Path) -> AlpacaCryptoMirror | None:
    mode = os.getenv("ALPACA_CRYPTO_MIRROR", "on").strip().lower()
    if mode == "missing":
        return _missing_from_env(state_dir)
    if mode in ("off", "no", "0"):
        return None                  # 03.12 Станислав: крипту проверяем на Bybit; ключи остаются в .env, включить — on
    key, sec = os.getenv("ALPACA_CRYPTO_API_KEY", ""), os.getenv("ALPACA_CRYPTO_SECRET", "")
    if not key or not sec:
        return None
    from tradebot.stocks.api import account_choice
    if account_choice() == "new100k":           # 03.12: этот счёт теперь у ботов акций — крипта туда не идёт никогда
        print("mirror: счёт ALPACA_CRYPTO отдан акциям (STOCKS_ALPACA_ACCOUNT=new100k) — крипто-зеркало выключено", flush=True)
        return None
    if key == os.getenv("ALPACA_API_KEY", ""):
        print("mirror: ALPACA_CRYPTO_API_KEY совпадает с ключом акций — нужен ОТДЕЛЬНЫЙ бумажный счёт, выключено",
              flush=True)
        return None
    scale, auto = scale_from_env("ALPACA_CRYPTO")
    return AlpacaCryptoMirror(state_dir, key, sec, scale, auto=auto)


def _missing_from_env(state_dir: Path) -> AlpacaCryptoMirror | None:
    """04.12 (Станислав: «то, что есть на Альпаче и нет на Байбите, — торгуй; это один кейс крипты»): Alpaca исполняет
    ТОЛЬКО монеты крипто-книги, которых нет на Bybit (venues.alpaca_only). Остальное — Bybit, без дублей.
    Счёт: бумажный счёт Alpaca, который НЕ занят ботами акций (при STOCKS_ALPACA_ACCOUNT=new100k — прежний счёт
    ALPACA_API_KEY ~$10k, равный основному крипто-счёту; масштаб 1:1 по капиталу). Акции прежнего счёта не трогаем:
    сверка видит только крипто-пары своих монет."""
    from tradebot.stocks.api import account_choice
    from . import venues
    if not venues.on():
        return None
    if account_choice() == "new100k":
        key, sec = os.getenv("ALPACA_API_KEY", ""), os.getenv("ALPACA_SECRET_KEY", "")
    else:
        key, sec = os.getenv("ALPACA_CRYPTO_API_KEY", ""), os.getenv("ALPACA_CRYPTO_SECRET", "")
    if not key or not sec:
        return None
    scale, auto = scale_from_env("ALPACA_CRYPTO")
    m = AlpacaCryptoMirror(state_dir, key, sec, scale, auto=auto, name="alpaca_only")
    m.only = set(venues.alpaca_only(state_dir))
    return m
