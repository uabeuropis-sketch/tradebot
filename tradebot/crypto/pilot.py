"""Ведущий позиции и критик — специалисты мозга (просьба Станислава 01.12.2026: «не просто открыли сделку, потом
ничего не происходит, она закрывается ботом, и мы такие — хоп, минус; мозг должен вести сделку в процессе»).

1. План сделки при открытии. Каждая новая позиция получает план, как у трейдера фонда в тикете сделки:
   почему вошли (тезис бота), на что смотрим, что говорит критик (что может пойти не так), и заранее
   «если X — делаем Y» в ценах:
     • ход в нашу сторону ≥ BE_ATR диапазонов → стоп в безубыток (вход + комиссии);
     • ход против нас ≥ CUT_ATR диапазона И рынок против (ширина рынка или режим) → тезис отменён, закрыть;
     • STALL_H часов без хода хотя бы на 0,5 диапазона и позиция в минусе → застой, закрыть;
     • была в плюсе ≥ GIVE_ATR диапазонов и вернулась к +0,5 → отдаёт прибыль, закрыть.
   Диапазон — средний часовой ход монеты за 14 часов (ATR) на момент входа.
2. Ведение по плану каждую минуту. Сработавшее условие записывается с ценой («сработало X → делаю Y»).
   • Копии арены с флагом pilot (`*_pilot`) ДЕЙСТВУЮТ: закрывают позицию по плану.
   • Основной счёт и остальные боты — В ТЕНИ: мозг пишет, что сделал бы, а когда бот сам закроет позицию,
     считает, помогло бы действие или навредило (в $). Так за дни, а не недели, видно, стоит ли давать
     мозгу это право на основном. Включение на основном — `PILOT_MAIN=on` по «да» Станислава (это правило выхода).
   Стоп бота, лимиты мозга и дневной стоп — последний рубеж, они работают как раньше. Мозг только снижает риск:
   закрывает раньше бота, никогда не отодвигает стоп и не добирает.
3. Критик (скептик) ищет доводы ПРОТИВ входа: отделы против, догоняем уже прошедшее движение, высокая
   волатильность (стоп выбьет шумом), рынок не в нашу сторону. Его возражения входят в план, а сам он — седьмой
   голос в споре отделов, правоту которого мозг потом проверяет.

Журналы: <state>/pilot_log.csv (события и итог каждого «сделал бы»), plans.json (открытые планы).
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path

BE_ATR = 1.5
CUT_ATR = 1.0
STALL_H = 12
STALL_MIN_ATR = 0.5
GIVE_ATR, GIVE_BACK_TO = 2.0, 0.5
CHASE_ATR, CHASE_H = 2.0, 6
HIGH_VOL = 0.012
LOG_HEAD = ["time_utc", "plan", "bot", "coin", "side", "event", "price", "acted", "value_usd", "note"]


def _on(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "false")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t or 0, timezone.utc).isoformat(timespec="minutes")


def atr_of(eng, coin: str) -> float:
    h = list(eng.hist.get(coin) or [])[-14:]
    return sum(b.high - b.low for b in h) / len(h) if len(h) >= 5 else 0.0


# ---------------- критик ----------------
def critic(eng, coin: str, sign: int, price: float, votes: list | None = None) -> list[str]:
    """Доводы против входа. Пустой список — возражений нет."""
    out = []
    against = [d for d, v, _ in (votes or []) if v < 0 and d != "критик"]
    if against:
        out.append("против: " + ", ".join(against))
    a = atr_of(eng, coin)
    h = list(eng.hist.get(coin) or [])
    if a and len(h) >= CHASE_H:
        run = (price - h[-CHASE_H].open) * sign
        if run >= CHASE_ATR * a:
            out.append(f"догоняем: монета уже прошла {run / a:.1f} диапазона за {CHASE_H} ч в нашу сторону")
    if a and price and a / price > HIGH_VOL:
        out.append(f"высокая волатильность {a / price:.1%}/ч — стоп может выбить шумом")
    return out


def critic_vote(objections: list[str]) -> tuple[int, str]:
    if not objections:
        return 1, "возражений нет"
    if len(objections) >= 2:
        return -1, "; ".join(objections)
    return 0, objections[0]


# ---------------- план ----------------
def make_plan(eng, did: str, bot: str, coin: str, sign: int, price: float, reason: str,
              objections: list[str], act: bool) -> dict:
    a = atr_of(eng, coin) or price * 0.01
    return {"id": did, "bot": bot, "coin": coin, "side": sign, "entry": price, "atr": a, "opened": eng.now or 0,
            "reason": (reason or "")[:200], "critic": objections, "best": 0.0, "fired": {}, "act": act,
            "be": price * (1 + sign * 0.002)}


def plan_text(p: dict) -> str:
    s, e, a = p["side"], p["entry"], p["atr"]
    side = "лонг" if s > 0 else "шорт"
    lines = [f"📋 План сделки {p['id']}: {p['bot']} {side} {p['coin']} по {e:.6g} "
             f"(1 диапазон = {a / e:.2%})" + ("" if p["act"] else " — веду в тени: пишу, что сделал бы"),
             f"   почему: {p['reason'] or 'сигнал бота'}",
             "   критик: " + ("; ".join(p["critic"]) if p["critic"] else "возражений нет"),
             "   смотрим: ход в диапазонах, ширину рынка, режим, время в позиции",
             f"   если {e + s * BE_ATR * a:.6g} (+{BE_ATR:g} диап.) — стоп в безубыток {p['be']:.6g}",
             f"   если {e - s * CUT_ATR * a:.6g} (−{CUT_ATR:g} диап.) и рынок против — закрыть",
             f"   если {STALL_H} ч без хода и в минусе — закрыть; если была +{GIVE_ATR:g} и вернулась к +{GIVE_BACK_TO:g} — закрыть",
             "   последний рубеж — стоп бота и лимиты мозга"]
    return "\n".join(lines)


class Pilot:
    def __init__(self, state_dir: Path | None, persist: bool = False):
        self.dir = Path(state_dir) if state_dir else None
        self.persist = persist and self.dir is not None
        self.plans: dict[str, dict] = {}
        self.stats = {"acted": 0, "shadow": 0, "helped": 0, "hurt": 0, "value": 0.0}
        if self.persist:
            try:
                d = json.loads((self.dir / "plans.json").read_text())
                self.plans, self.stats = d.get("plans", {}), {**self.stats, **d.get("stats", {})}
            except (OSError, ValueError):
                pass

    @staticmethod
    def key(bot, coin) -> str:
        return f"{bot}|{coin}"

    def save(self) -> None:
        if not self.persist:
            return
        try:
            tmp = self.dir / "plans.tmp"
            tmp.write_text(json.dumps({"plans": self.plans, "stats": self.stats}, ensure_ascii=False))
            tmp.replace(self.dir / "plans.json")
        except OSError as e:
            print(f"plans.json write failed: {e}", flush=True)

    def log(self, now, p, event, price, acted, value="", note=""):
        if not self.persist:
            return
        f = self.dir / "pilot_log.csv"
        try:
            new = not f.exists()
            with f.open("a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(LOG_HEAD)
                w.writerow([_iso(now), p["id"], p["bot"], p["coin"], "лонг" if p["side"] > 0 else "шорт", event,
                            f"{price:.6g}", "да" if acted else "тень", value if value == "" else f"{value:.2f}", note])
        except OSError as e:
            print(f"pilot_log write failed: {e}", flush=True)

    # вызывает мозг, когда одобрил вход в новую позицию
    def open(self, eng, did, bot, coin, sign, price, reason, objections) -> dict:
        bobj = next((b for b in getattr(eng, "bots", []) if b.name == bot), None)
        main_act = not hasattr(eng, "arena_names") and _on("PILOT_MAIN", "off")
        act = bool(getattr(bobj, "pilot", False)) or main_act
        p = make_plan(eng, did, bot, coin, sign, price, reason, objections, act)
        self.plans[self.key(bot, coin)] = p
        self.log(eng.now, p, "план", price, act, note="; ".join(objections))
        if eng.persist and not hasattr(eng, "arena_names"):
            eng.events.append(plan_text(p))
        self.save()
        return p

    def _market_against(self, eng, sign) -> str:
        side = 0
        why = ""
        try:
            side, why = eng.brain._breadth()
        except Exception:  # noqa: BLE001
            pass
        if side and side * sign < 0:
            return f"ширина рынка против: {why}"
        desk = getattr(getattr(eng, "desk", None), "state", 0) if getattr(eng, "v2", False) else getattr(eng, "mkt", 0)
        if desk and desk * sign < 0:
            return "режим рынка против"
        return ""

    def on_bar(self, eng, coin: str, bar) -> None:
        """Каждая минута: ведём все планы по этой монете."""
        changed = False
        for k, p in list(self.plans.items()):
            if p["coin"] != coin:
                continue
            sl = eng.account.sleeves.get(p["bot"])
            pos = sl.pos(coin) if sl else None
            s, e, a = p["side"], p["entry"], p["atr"] or 1e-12
            if not pos or not pos.qty or (pos.qty > 0) != (s > 0):
                self._finish(eng, p, bar.close)
                del self.plans[k]
                changed = True
                continue
            p["qty"] = pos.qty
            fav = (bar.high - e) * s if s > 0 else (e - bar.low)
            p["best"] = max(p["best"], fav / a)
            now_g = (bar.close - e) * s / a
            age_h = ((eng.now or 0) - p["opened"]) / 3600
            fire = None
            if "безубыток" not in p["fired"] and p["best"] >= BE_ATR:
                p["fired"]["безубыток"] = {"price": bar.close, "t": eng.now}
                self.log(eng.now, p, "безубыток", bar.close, p["act"], note=f"ход +{p['best']:.1f} диап.")
                changed = True
            if "безубыток" in p["fired"] and (bar.close - p["be"]) * s <= 0:
                fire = ("стоп в безубыток", f"была в плюсе +{p['best']:.1f} диап., вернулась к входу")
            elif (bar.close - e) * s <= -CUT_ATR * a:
                why = self._market_against(eng, s)
                if why:
                    fire = ("тезис отменён", f"−{CUT_ATR:g} диап. и {why}")
            if fire is None and age_h >= STALL_H and p["best"] < STALL_MIN_ATR and now_g < 0:
                fire = ("застой", f"{age_h:.0f} ч без хода, в минусе")
            if fire is None and p["best"] >= GIVE_ATR and now_g <= GIVE_BACK_TO:
                fire = ("отдаёт прибыль", f"была +{p['best']:.1f} диап., сейчас {now_g:+.1f}")
            if fire is None or fire[0] in p["fired"]:
                continue
            p["fired"][fire[0]] = {"price": bar.close, "t": eng.now, "qty": pos.qty}
            changed = True
            if p["act"]:
                eng.account.close(p["bot"], coin, bar.close, f"мозг по плану {p['id']}: {fire[0]} — {fire[1]}")
                bobj = next((b for b in eng.bots if b.name == p["bot"]), None)
                if isinstance(getattr(bobj, "st", None), dict):
                    bobj.st[coin] = {}
                self.stats["acted"] += 1
                self.log(eng.now, p, fire[0], bar.close, True, note=fire[1])
                if eng.persist and not hasattr(eng, "arena_names"):
                    eng.events.append(f"🧭 Мозг закрыл {p['bot']} {coin} по плану {p['id']}: {fire[0]} — {fire[1]}.")
                del self.plans[k]
            else:
                self.stats["shadow"] += 1
                self.log(eng.now, p, fire[0], bar.close, False, note=fire[1])
                if eng.persist and not hasattr(eng, "arena_names"):
                    eng.events.append(f"🧭 План {p['id']} ({p['bot']} {coin}): сработало «{fire[0]}» — {fire[1]}. "
                                      f"Закрыл бы по {bar.close:.6g}; пока веду в тени, итог сравню, когда бот закроет сам.")
        if changed:
            self.save()

    def _finish(self, eng, p: dict, px: float) -> None:
        """Бот закрыл позицию сам: считаем, помогли бы теневые действия мозга (в $)."""
        for ev, f in p["fired"].items():
            if ev == "безубыток" or "qty" not in f:
                continue
            v = (f["price"] - px) * f["qty"]          # закрыть по цене плана вместо цены бота: + = сберегли бы
            self.stats["value"] = round(self.stats["value"] + v, 2)
            self.stats["helped" if v > 0 else "hurt"] += 1
            self.log(eng.now, p, f"итог: {ev}", px, False, v, "помогло бы" if v > 0 else "навредило бы")

    def text(self, label: str = "") -> str:
        st = self.stats
        n = st["helped"] + st["hurt"]
        return (f"🧭 Ведущий позиции{label}: открытых планов {len(self.plans)}, действовал {st['acted']} раз, "
                f"в тени сработал {st['shadow']} раз" + (f"; проверено {n}: помогло бы {st['helped']}, "
                f"навредило бы {st['hurt']}, итог {st['value']:+,.0f}$" if n else "") + ".")
