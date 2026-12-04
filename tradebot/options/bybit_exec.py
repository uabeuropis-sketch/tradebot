"""Повтор сделок отдела опционов (крипта) на демо Bybit — настоящие заявки на демо-бирже (04.12).

Проверка сервера 04.12 (probe.json): демо Bybit видит 862 опциона BTC и принимает заявку category=option.
Счёт — тот же демо Станислава, что у основного (линейные контракты), поэтому осторожно:
  • масштаб OPT_BYBIT_SCALE (0,1: счёт отдела $100k → демо ~$10k), шаг лота биржи; нога округлилась в ноль — конструкцию
    не повторяем целиком (иначе риск перестанет быть ограниченным);
  • вход: сначала покупаем страховку (IOC по лучшей цене стакана демо), потом продаём — только столько, сколько купили;
  • выход: сначала откупаем проданное, потом продаём купленное; по рынку с reduceOnly — выход не блокирует никто;
  • предохранитель маржи: свободных денег на демо < OPT_BYBIT_FREE (40%) счёта — новых входов на бирже нет
    (основной счёт главнее: опционы не должны отнять у него маржу);
  • инструмент Deribit ищем у Bybit по (монета, день экспирации, страйк, тип); нет такого — не повторяем.
Журнал заявок — options/bybit_orders.csv, состояние — options/bybit.json. Выключить: OPT_BYBIT=off.
"""
from __future__ import annotations

import csv
import json
import math
import os
import time
import uuid
from pathlib import Path


def _step_round(q: float, step: float) -> float:
    return math.floor(abs(q) / step + 1e-9) * step


class BybitOptions:
    def __init__(self, state_dir: Path, key: str, secret: str, scale: float = 0.1, req=None):
        self.sd = Path(state_dir)
        self.scale = scale
        if req is None:
            from ..crypto.bybit_mirror import BybitDemoMirror
            req = BybitDemoMirror(self.sd, key, secret)._req
        self.req = req
        self.inst: dict[tuple, dict] = {}
        self.inst_t = 0.0
        self.free_min = float(os.getenv("OPT_BYBIT_FREE", "0.40"))
        self.legs: dict[str, list] = {}           # id позиции отдела → [(символ Bybit, кол-во со знаком)]
        self.stat = {"sent": 0, "filled": 0, "skipped": 0, "errors": 0, "last_error": "", "last": ""}
        self._load()

    # ---------- хранение ----------
    def _load(self) -> None:
        f = self.sd / "bybit.json"
        if f.exists():
            try:
                d = json.loads(f.read_text())
                self.legs = {k: [tuple(x) for x in v] for k, v in d.get("legs", {}).items()}
                self.stat.update(d.get("stat", {}))
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        (self.sd / "bybit.json").write_text(json.dumps({"legs": self.legs, "stat": self.stat, "scale": self.scale},
                                                       ensure_ascii=False, indent=1))

    def _log(self, pid, sym, side, qty, px, status, note=""):
        f = self.sd / "bybit_orders.csv"
        new = not f.exists()
        with f.open("a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "pos", "symbol", "side", "qty", "price", "status", "note"])
            w.writerow([time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), pid, sym, side, qty, px, status, note[:200]])

    # ---------- биржа ----------
    def instruments(self) -> None:
        if time.time() - self.inst_t < 3600 and self.inst:
            return
        out = {}
        for coin in ("BTC", "ETH", "SOL"):
            cursor = ""
            while True:
                p = {"category": "option", "baseCoin": coin, "limit": 1000}
                if cursor:
                    p["cursor"] = cursor
                res = self.req("GET", "/v5/market/instruments-info", p)
                for s in res.get("list", []):
                    parts = s["symbol"].split("-")
                    if len(parts) < 4 or s.get("status", "Trading") != "Trading":
                        continue
                    day = time.strftime("%Y-%m-%d", time.gmtime(int(s.get("deliveryTime") or 0) / 1000))
                    lf, pf = s.get("lotSizeFilter") or {}, s.get("priceFilter") or {}
                    out[(coin, day, float(parts[2]), parts[3])] = {
                        "symbol": s["symbol"], "step": float(lf.get("qtyStep") or lf.get("minOrderQty") or 0.01),
                        "min": float(lf.get("minOrderQty") or 0.01), "tick": float(pf.get("tickSize") or 0.1)}
                cursor = res.get("nextPageCursor") or ""
                if not cursor:
                    break
        self.inst, self.inst_t = out, time.time()

    def find(self, under: str, exp: float, strike: float, kind: str) -> dict | None:
        return self.inst.get((under, time.strftime("%Y-%m-%d", time.gmtime(exp)), float(strike), kind))

    def free_share(self) -> float:
        res = self.req("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        for acc in res.get("list", []):
            eq = float(acc.get("totalEquity") or 0)
            av = float(acc.get("totalAvailableBalance") or 0)
            return av / eq if eq > 0 else 0.0
        return 0.0

    def book(self, sym: str) -> tuple[float, float]:
        res = self.req("GET", "/v5/market/tickers", {"category": "option", "symbol": sym})
        it = (res.get("list") or [{}])[0]
        f = lambda x: float(x) if x not in (None, "") else 0.0  # noqa: E731
        return f(it.get("bid1Price")), f(it.get("ask1Price"))

    def _order(self, pid, sym, side, qty, price=None, reduce=False, tick=0.1) -> float:
        """Заявка; возвращает исполненное количество (IOC/рынок)."""
        lid = f"opt-{pid[-6:]}-{uuid.uuid4().hex[:10]}"
        body = {"category": "option", "symbol": sym, "side": side, "qty": f"{qty:g}", "orderLinkId": lid}
        if price:
            px = math.ceil(price / tick) * tick if side == "Buy" else math.floor(price / tick) * tick
            body.update(orderType="Limit", price=f"{px:g}", timeInForce="IOC")
        else:
            body.update(orderType="Market")
        if reduce:
            body["reduceOnly"] = True
        self.stat["sent"] += 1
        try:
            self.req("POST", "/v5/order/create", body)
        except Exception as e:  # noqa: BLE001
            self.stat["errors"] += 1
            self.stat["last_error"] = str(e)[:200]
            self._log(pid, sym, side, qty, body.get("price", "рынок"), "отклонена", str(e))
            return 0.0
        done = 0.0
        for _ in range(6):
            time.sleep(0.5)
            try:
                lst = self.req("GET", "/v5/order/realtime", {"category": "option", "symbol": sym, "orderLinkId": lid})
                o = (lst.get("list") or [{}])[0]
                if o.get("orderStatus") in ("Filled", "Cancelled", "PartiallyFilledCanceled", "Rejected", "Deactivated"):
                    done = float(o.get("cumExecQty") or 0)
                    break
            except Exception:  # noqa: BLE001
                continue
        self.stat["filled"] += done > 0
        self._log(pid, sym, side, qty, body.get("price", "рынок"), f"исполнено {done:g}")
        return done

    # ---------- повтор позиций отдела ----------
    def open(self, p) -> str:
        """p — book.Position отдела (крипта). Возвращает строку для журнала."""
        if p.venue not in ("deribit", "bybit"):
            return ""
        self.instruments()
        plan = []
        for lg in p.legs_obj():
            ins = self.find(p.under, lg.exp, lg.strike, lg.kind)
            if not ins:
                self.stat["skipped"] += 1
                return f"демо Bybit: нет опциона {lg.sym} — не повторяю"
            q = _step_round(lg.qty * self.scale, ins["step"])
            if q < ins["min"]:
                self.stat["skipped"] += 1
                return "демо Bybit: нога меньше лота биржи — не повторяю"
            plan.append((ins, q if lg.qty > 0 else -q))
        if self.free_share() < self.free_min:
            self.stat["skipped"] += 1
            return f"демо Bybit: свободных денег < {self.free_min:.0%} — основной счёт главнее, не повторяю"
        got = []
        for ins, q in sorted(plan, key=lambda x: -x[1]):          # сначала покупки (страховка), потом продажи
            bid, ask = self.book(ins["symbol"])
            if q > 0:
                if ask <= 0:
                    break
                done = self._order(p.id, ins["symbol"], "Buy", q, ask, tick=ins["tick"])
                if done <= 0:
                    break
                got.append((ins["symbol"], done))
            else:
                bought = sum(x for _, x in got)
                n = min(abs(q), _step_round(bought, ins["step"])) if bought else 0.0
                if n <= 0 or bid <= 0:
                    break
                done = self._order(p.id, ins["symbol"], "Sell", n, bid, tick=ins["tick"])
                if done > 0:
                    got.append((ins["symbol"], -done))
        if got:
            self.legs[p.id] = got
            self.save()
        self.stat["last"] = f"{p.id}: {len(got)} из {len(plan)} ног"
        return f"демо Bybit: {len(got)} из {len(plan)} ног исполнено"

    def close(self, pid: str) -> str:
        legs = self.legs.pop(pid, None)
        if not legs:
            return ""
        for sym, q in sorted(legs, key=lambda x: x[1]):          # сначала откупаем проданное
            self._order(pid, sym, "Buy" if q < 0 else "Sell", abs(q), reduce=True)
        self.save()
        return f"демо Bybit: {pid} закрыт ({len(legs)} ног)"


def from_env(state_dir: Path) -> BybitOptions | None:
    if os.getenv("OPT_BYBIT", "off").lower() not in ("on", "yes", "1"):
        return None
    key, sec = os.getenv("BYBIT_DEMO_API_KEY", ""), os.getenv("BYBIT_DEMO_SECRET", "")
    if not key or not sec:
        return None
    return BybitOptions(state_dir, key, sec, float(os.getenv("OPT_BYBIT_SCALE", "0.1")))
