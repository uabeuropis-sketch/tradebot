"""Стоп-ордера у брокера для ботов на акциях (03.12.2026, требование Станислава: «сервер пропал — стопы не должны
пропасть»; условие живых денег).

Раньше стоп каждой позиции жил только в нашем сервере: бот раз в минуту сравнивал цену со стопом и сам слал рыночную
заявку. Упал сервер или завис цикл — позиция без защиты. Теперь у каждой позиции есть настоящий стоп-ордер на стороне
Alpaca, который сработает и без нас.

Как устроено (один счёт Alpaca делится на виртуальные счета ботов):
- По каждой бумаге считаем чистую позицию счёта (сумма позиций ботов). Защищаем её: стоп-ордер на каждую ногу той
  стороны, что составляет чистую позицию, самые близкие к цене стопы — первыми. Встречные ноги разных ботов
  друг друга гасят на счёте, и брокеру защищать там нечего (а встречные стоп-ордера Alpaca не принял бы).
- Уровень стопа — самый защитный из двух: стоп бота (у пробоя утра он сам переходит в безубыток и тянется за ценой)
  и стоп мозга из плана сделки (безубыток → скользящий). Стоп только подтягивается, ордер двигается за ним.
- Целые акции — ордер GTC (живёт ночью и при упавшем сервере), дробный хвост — ордер DAY (у Alpaca для дробных
  акций только DAY), он ставится заново каждый торговый день. Риск хвоста — меньше одной акции.
- Перед любой нашей рыночной заявкой по бумаге стоп-ордера по ней снимаются (у Alpaca открытый стоп на продажу
  блокирует покупку — «wash trade», и держит акции, которые мы хотим продать). Если стоп успел сработать — эта
  продажа записывается боту, а наша рыночная заявка урезается или не отправляется: двойной продажи и случайного
  шорта нет. После заявки стопы ставятся снова.
- Каждую минуту (и при старте после падения) сверка: стоп-ордер исполнился у брокера → закрытие записывается боту
  как обычная сделка (журнал, разбор); ордер пропал или истёк → ставится заново; чужой «наш» ордер без записи → снимается.

STOCK_BROKER_STOPS=off выключает (тогда остаётся только стоп в сервере, как раньше).
"""
from __future__ import annotations

import math
import os
import uuid

PREFIX = "stp"


def _sign(x: float) -> int:
    return 1 if x > 0 else -1 if x < 0 else 0


def round_stop(stop: float, side: int) -> float:
    """Цена стопа по шагу цены Alpaca (≥$1 — центы, <$1 — 4 знака), округляем в сторону цены входа не дальше цента:
    для лонга вниз, для шорта вверх — чтобы ордер не отклонили за «субпенни»."""
    k = 100 if stop >= 1 else 10_000
    v = math.floor(stop * k + 1e-9) / k if side > 0 else math.ceil(stop * k - 1e-9) / k
    return round(v, 2 if stop >= 1 else 4)


class BrokerStops:
    def __init__(self, eng):
        self.eng = eng
        self.reg: dict[str, dict] = {}        # "бот|бумага|gtc/day" -> {id, sym, bot, qty (со знаком заявки), stop, booked}
        self.placed_text: dict[str, str] = {}

    @property
    def enabled(self) -> bool:
        return (os.getenv("STOCK_BROKER_STOPS", "on").lower() not in ("off", "no", "0")
                and all(hasattr(self.eng.api, m) for m in ("stop_order", "cancel_order", "get_order", "open_orders")))

    # ---------- какие стопы нужны ----------
    def leg_stop(self, bot: str, sym: str, p: dict) -> float | None:
        side = _sign(p["qty"])
        plan = self.eng.review.plans.get(f"{bot}|{sym}") or {}
        cands = [float(x) for x in (p.get("stop"), plan.get("bstop"), plan.get("stop")) if x]
        cands = [x for x in cands if x > 0]
        if not cands:
            return None
        return max(cands) if side > 0 else min(cands)

    def desired(self, broker: dict[str, float], only: set[str] | None = None) -> dict[str, dict]:
        from .api import parse_occ

        legs: dict[str, list] = {}
        for bot, s in self.eng.sleeves.items():
            for sym, p in s.pos.items():
                if parse_occ(sym) or (only and sym not in only) or not p.get("qty"):
                    continue
                legs.setdefault(sym, []).append((bot, p))
        out = {}
        for sym, ls in legs.items():
            net = sum(p["qty"] for _, p in ls)
            side = _sign(round(net, 6))
            if not side:
                continue
            have = broker.get(sym, 0.0)
            cover = min(abs(net), abs(have)) if _sign(have) == side else 0.0
            if cover + 1e-9 < abs(net):
                self.eng.note(f"стоп-ордера: {sym} у ботов {net:+g}, на счёте Alpaca {have:+g} — защищаю {cover:g}")
            px = self.eng.prices.get(sym)
            mine = []
            for bot, p in ls:
                if _sign(p["qty"]) != side:
                    continue
                st = self.leg_stop(bot, sym, p)
                if st is None:
                    self.eng.note(f"стоп-ордера: у {bot} {sym} нет уровня стопа — ордер не поставлен")
                    continue
                mine.append((-(st * side), bot, p, st))          # самый близкий к цене стоп — первым
            for _, bot, p, st in sorted(mine, key=lambda x: x[0]):
                q = min(abs(p["qty"]), cover)
                cover -= q
                if q <= 1e-9:
                    continue
                if px and (px - st) * side <= 0:
                    # цена уже за стопом (гэп на открытии, или бот проверяет стоп только у закрытия, как усреднение):
                    # без ордера позиция голая до решения бота. Ставим аварийный стоп ещё на один риск сделки
                    # от текущей цены (не меньше 1%) — если бот закроет сам, ордер снимется перед его заявкой.
                    r = max(abs(p["avg"] - st), 0.01 * px)
                    st = px - side * r
                price = round_stop(st, side)
                whole = float(int(q + 1e-9))
                frac = round(q - whole, 3)
                for tif, part in (("gtc", whole), ("day", frac)):
                    if part > 1e-9:
                        out[f"{bot}|{sym}|{tif}"] = {"bot": bot, "sym": sym, "qty": -side * part, "stop": price, "tif": tif}
        return out

    # ---------- учёт исполнений ----------
    def _book(self, key: str, o: dict) -> None:
        r = self.reg.get(key)
        if not r:
            return
        new = round(float(o.get("filled_qty") or 0) - r.get("booked", 0.0), 6)
        if new <= 1e-9:
            return
        r["booked"] = r.get("booked", 0.0) + new
        self.eng.book_stop_fill(r["bot"], r["sym"], _sign(r["qty"]) * new, float(o.get("filled_avg_price") or r["stop"]),
                                f"сработал стоп-ордер у брокера ${r['stop']:,.2f}")

    def _cancel(self, key: str) -> None:
        r = self.reg.get(key)
        if not r:
            return
        o = self.eng.api.cancel_order(r["id"])
        self._book(key, o)
        if o.get("status") in ("canceled", "filled", "expired", "rejected", "replaced"):
            self.reg.pop(key, None)
        else:
            raise RuntimeError(f"стоп-ордер {r['sym']} не снялся ({o.get('status')})")

    def before_trade(self, sym: str) -> None:
        """Снять стоп-ордера по бумаге перед нашей рыночной заявкой; исполненное — записать ботам."""
        if not self.enabled:
            return
        for key in [k for k, r in self.reg.items() if r["sym"] == sym]:
            self._cancel(key)

    # ---------- сверка раз в минуту ----------
    def sync(self, only: set[str] | None = None) -> None:
        if not self.enabled:
            return
        eng = self.eng
        try:
            opened = {o["id"]: o for o in eng.api.open_orders()}
            for key, r in list(self.reg.items()):
                if only and r["sym"] not in only:
                    continue
                o = opened.get(r["id"]) or eng.api.get_order(r["id"])
                self._book(key, o)
                if r["id"] not in opened:                       # исполнен, истёк (DAY), снят в кабинете
                    self.reg.pop(key, None)
            mine = {r["id"] for r in self.reg.values()}
            for oid, o in opened.items():                       # наш ордер без записи (упали между заявкой и записью)
                if o.get("client_order_id", "").startswith(PREFIX + "-") and oid not in mine \
                        and (not only or o["symbol"] in only):
                    eng.api.cancel_order(oid)
            want = self.desired(eng.api.positions(), only)
            for key, r in list(self.reg.items()):
                if only and r["sym"] not in only:
                    continue
                w = want.get(key)
                px = eng.prices.get(r["sym"]) or r["stop"]
                if w is None or abs(w["qty"] - r["qty"]) > 1e-6 or abs(w["stop"] - r["stop"]) >= max(0.01, 0.0005 * px):
                    self._cancel(key)
            for key, w in want.items():
                if key in self.reg:
                    continue
                cid = f"{PREFIX}-{w['bot'][:12]}-{uuid.uuid4().hex[:10]}"
                try:
                    o = eng.api.stop_order(w["sym"], w["qty"], w["stop"], w["tif"], cid)
                except Exception as e:  # noqa: BLE001 — отказ по одной бумаге не должен оставлять без стопа остальные
                    if "stop price must be" in str(e):          # цена у брокера уже за стопом: закроет стоп сервера
                        eng.note(f"стоп-ордера: {w['sym']} ({w['bot']}) цена у Alpaca уже за стопом "
                                 f"${w['stop']:,.2f} — через минуту поставлю аварийный стоп ниже цены")
                    else:
                        eng.note(f"стоп-ордера Alpaca: сбой {type(e).__name__} по {w['sym']} ({w['bot']}): "
                                 f"{str(e)[:120]} — повторю через минуту")
                    continue
                if o.get("status") in ("rejected", "canceled", "expired"):
                    eng.events.append(f"⚠️ Акции: Alpaca отклонила стоп-ордер {w['sym']} ${w['stop']:,.2f} "
                                      f"({w['bot']}) — позицию держит стоп сервера, повторю через минуту")
                    continue
                self.reg[key] = {"id": o["id"], "sym": w["sym"], "bot": w["bot"], "qty": w["qty"], "stop": w["stop"],
                                 "tif": w["tif"], "booked": 0.0}
        except Exception as e:  # noqa: BLE001 — сбой брокера не должен ронять ботов; стоп сервера остаётся
            eng.note(f"стоп-ордера Alpaca: сбой {type(e).__name__}: {str(e)[:120]} — повторю через минуту")

    def text(self, sym: str, bot: str) -> str:
        rs = [r for r in self.reg.values() if r["sym"] == sym and r["bot"] == bot]
        if not rs:
            return ""
        return "🛡 Стоп-ордер у Alpaca: " + ", ".join(f"{abs(r['qty']):g} шт. по ${r['stop']:,.2f} ({r['tif'].upper()})"
                                                       for r in rs) + " — сработает и без нашего сервера"

    def table(self) -> str:
        if not self.reg:
            return ""
        return "🛡 Стоп-ордера у Alpaca: " + "; ".join(
            f"{r['sym']} {abs(r['qty']):g} шт. ${r['stop']:,.2f} ({r['bot']}, {r['tif'].upper()})"
            for r in sorted(self.reg.values(), key=lambda x: (x["sym"], x["bot"])))
