"""Виртуальные сделки по отказам мозга (больше данных без риска, просьба Станислава 29.11.2026).

Мозг отклоняет много заявок (комиссия съест прибыль, встречная позиция другого бота, нет места в лимитах, слишком
часто). Каждый такой отказ — несыгранная сделка, по которой можно учиться: мы «открываем» её виртуально по цене
заявки и через 24 часа смотрим, что было бы: стоп 2 ATR (сработал, если цена дошла), иначе итог по цене через сутки,
минус комиссия входа и выхода. Так:
  * данных для обучения становится в разы больше (отказов больше, чем сделок), и все они помечены «виртуальная»;
  * мозг-контролёр тренируется: по каждой причине отказа видно, спасал ли отказ от убытка или резал прибыль.
    Если по причине «нет места» виртуальные сделки в среднем прибыльны — довод пересмотреть лимит (только через совет).
Журнал: <state_dir>/virtual.csv (открытые и закрытые), в brain.db таблица virtual, /desks и доклад совету.
Ничего не торгует: деньги и позиции ботов не трогает.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

HEADER = ["time_utc", "bot", "coin", "side", "price", "reason", "atr_pct", "status", "result_pct", "right"]
HOURS = 24
STOP_ATR = 2.0
COST = 0.0025          # вход + выход с проскальзыванием, доля
MAX_OPEN = 3000
SKIP = ("портфель на паузе", "бот на паузе", "нет свежих цен", "цена заявки", "счёт", "заблокирована")


def reason_key(why: str) -> str:
    return (why or "").split(":")[0].split(" (")[0].strip()[:60]


class VirtualBook:
    def __init__(self, state_dir: Path, persist: bool = True):
        self.path = Path(state_dir) / "virtual.csv"
        self.persist = persist
        self.rows: list[dict] = []
        self.seen: dict[tuple, int] = {}
        self.last_save = 0                      # 01.12: новые строки сохраняем сразу (раньше — только при закрытии)
        if persist:
            try:
                with self.path.open(newline="") as fh:
                    self.rows = list(csv.DictReader(fh))
            except OSError:
                self.rows = []

    def add(self, now: int, bot: str, coin: str, qty: float, price: float, why: str, atr=None) -> bool:
        """Отказ мозга → виртуальная сделка (одна на бот × монету × сторону в час, причины-сбои не берём)."""
        if not price or any(why.startswith(s) for s in SKIP):
            return False
        side = "лонг" if qty > 0 else "шорт"
        k = (bot, coin, side)
        if now - self.seen.get(k, -10 ** 12) < 3600:
            return False
        n_open = self.__dict__.get("_n_open")
        if n_open is None:                      # 03.12 скорость: счёт открытых раз, дальше — счётчиком (не 20 000 строк
            n_open = self._n_open = sum(1 for r in self.rows if r["status"] == "открыта")   # на каждый отказ мозга)
        if n_open >= MAX_OPEN:
            return False
        self._n_open = n_open + 1
        self.seen[k] = now
        if callable(atr):
            atr = atr()
        self.rows.append({"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                          "bot": bot, "coin": coin, "side": side, "price": f"{price:.8g}", "reason": reason_key(why),
                          "atr_pct": f"{atr or 0.01:.5f}", "status": "открыта", "result_pct": "", "right": ""})
        # Аудит 01.12: строки жили только в памяти до первого закрытия (через 24 ч), а сервер перезапускается
        # при каждом обновлении чаще раза в сутки — виртуальные сделки терялись, virtual.csv так и не появился.
        if now - self.last_save >= 300:
            self.save()
            self.last_save = now
        return True

    def tick(self, hist: dict, now: int) -> int:
        """Раз в час: закрыть виртуальные сделки, которым прошли сутки. Возвращает сколько закрыто."""
        done = 0
        self._n_open = None                     # статусы меняются — счётчик открытых пересчитается при следующем add
        for r in self.rows:
            if r["status"] != "открыта":
                continue
            try:
                t0 = int(datetime.fromisoformat(r["time_utc"]).timestamp())
            except ValueError:
                r["status"] = "ошибка"
                continue
            if now < t0 + HOURS * 3600:
                continue
            bars = [b for b in hist.get(r["coin"], []) if t0 < b.t <= t0 + HOURS * 3600]
            if not bars:
                r["status"] = "нет свечей"
                continue
            px, atr = float(r["price"]), float(r["atr_pct"]) or 0.01
            sgn = 1 if r["side"] == "лонг" else -1
            stop = px * (1 - sgn * STOP_ATR * atr)
            res = sgn * (bars[-1].close / px - 1)
            for b in bars:
                if (sgn > 0 and b.low <= stop) or (sgn < 0 and b.high >= stop):
                    res = -STOP_ATR * atr
                    break
            res -= COST
            r.update(status="закрыта", result_pct=f"{res:.5f}", right="да" if res <= 0 else "нет")
            done += 1
        if done or len(self.rows) > 20000:
            self.rows = self.rows[-20000:]
            self.save()
        return done

    def save(self) -> None:
        if not self.persist:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            with tmp.open("w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=HEADER)
                w.writeheader()
                w.writerows(self.rows)
            tmp.replace(self.path)
        except OSError as e:
            print(f"virtual.csv write failed: {e}", flush=True)


def stats(rows: list[dict]) -> list[dict]:
    """По причинам отказа: сколько проверено, доля верных отказов, средний итог несыгранной сделки."""
    by: dict[str, list[float]] = {}
    for r in rows:
        if r.get("status") == "закрыта":
            by.setdefault(r["reason"], []).append(float(r["result_pct"]))
    out = []
    for k, v in by.items():
        right = sum(1 for x in v if x <= 0)
        out.append({"reason": k, "n": len(v), "right_share": round(right / len(v), 3),
                    "avg_pct": round(sum(v) / len(v), 5), "verdict": (
                        "отказ спасает" if len(v) >= 30 and sum(v) / len(v) < 0 else
                        "отказ режет прибыль — проверить" if len(v) >= 30 and sum(v) / len(v) > 0.002 else "копим")})
    out.sort(key=lambda e: -e["n"])
    return out


def load(state_dir: Path) -> list[dict]:
    try:
        with (Path(state_dir) / "virtual.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def text(rows: list[dict], label: str = "") -> str:
    st = stats(rows)
    n_open = sum(1 for r in rows if r.get("status") == "открыта")
    if not st:
        return f"Виртуальные сделки по отказам мозга{label}: открыто {n_open}, проверенных пока нет (сутки на проверку)."
    return (f"Виртуальные сделки по отказам мозга{label}: открыто {n_open}. " + "; ".join(
        f"«{e['reason']}» — {e['n']} шт., отказ верный в {e['right_share']:.0%}, несыгранная сделка в среднем "
        f"{e['avg_pct']:+.2%} ({e['verdict']})" for e in st[:5]))
