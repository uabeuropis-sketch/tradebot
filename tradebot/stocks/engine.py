"""Боты на акциях, бумажный счёт Alpaca (разрешено Станиславом 29.11.2026: шорты и плечо, только бумага).

Один счёт Alpaca делится на виртуальные счета ботов (как арена в крипте): у каждого свой капитал, сделки,
пик и тормоз. Заявки настоящие, но на бумажном счёте Alpaca. Живой счёт код не открывает (см. api.py).

Боты (копии одной идеи под разное плечо, чтобы видеть, где плечо помогает, а где убивает):
- sideavg_2x / sideavg_1x — «боковое усреднение» (идея Сергея): коридор 40 дней, покупка в нижней четверти,
  до 3 входов при падении, выход на середине коридора, стоп при пробое коридора вниз. Решение за 15 минут до закрытия.
  2x — максимум Alpaca на ночь.
- orb_4x / orb_2x — пробой диапазона первых 15 минут на QQQ и SPY, лонг и шорт, стоп за противоположной границей,
  безубыток с +1 риска, трейлинг 1 риск, выход при остановке 45 мин, всё закрыто в 15:55. 4x — максимум Alpaca днём.

Защита (правила CLAUDE.md, п.3): риск на сделку ≤ 1% счёта бота; бот −15% от пика → закрыть и пауза (вручную);
день −3% по всем ботам акций → всё закрыть и пауза (вручную). Плюс потолок плеча бота и покупательной силы счёта.
"""
from __future__ import annotations

import csv
import math
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ..desk.gate import Ask, Gatekeeper
from ..desk.review import TradeReview
from ..desk.spec import STOCKS
from . import earnings
from .api import parse_occ
from .stops import BrokerStops

NY = ZoneInfo("America/New_York")
# контрольные боты: мозг их позиции не ведёт (только тени) — чтобы честно мерить, сколько даёт ведение мозгом
BRAIN_CONTROL = {x.strip() for x in os.getenv("STOCK_BRAIN_CONTROL", "sideavg_1x,rsi2_1x").split(",") if x.strip()}
SIDE_UNIVERSE = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "JPM", "V", "MA", "UNH", "HD", "PG",
                 "KO", "PEP", "COST", "XOM", "JNJ", "WMT", "LLY"]
ORB_SYMBOLS = ["QQQ", "SPY"]
CHARTS = os.getenv("TRADE_CHARTS", "on").lower() not in ("off", "no", "0")   # карточка закрытой сделки
MAX_LEV = 4.0                     # потолок Alpaca днём; на ночь 2x


def ny(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, NY)


def mins(ts: float) -> int:
    """Минуты от полуночи по Нью-Йорку."""
    d = ny(ts)
    return d.hour * 60 + d.minute


class Sleeve:
    def __init__(self, capital: float):
        self.capital = capital
        self.realized = 0.0
        self.pos: dict[str, dict] = {}       # sym -> {qty (со знаком), avg, ...данные бота}
        self.peak = capital
        self.paused = ""
        self.trades = 0
        self.wins = 0
        self.results: list[float] = []      # итоги последних закрытых сделок ($) — для мозга (серия убытков)
        self.day_eq = capital               # счёт бота на начало дня — для лимита «бот за день ≤ 2%»

    def equity(self, prices: dict[str, float]) -> float:
        return self.capital + self.realized + sum(p["qty"] * (prices.get(s, p["avg"]) - p["avg"])
                                                  for s, p in self.pos.items())

    def exposure(self, prices: dict[str, float]) -> float:
        return sum(abs(p["qty"]) * prices.get(s, p["avg"]) for s, p in self.pos.items())

    def apply(self, sym: str, dq: float, px: float) -> float:
        """Учёт исполнения. Возвращает реализованный результат (при сокращении позиции)."""
        p = self.pos.get(sym)
        if p is None or p["qty"] == 0:
            self.pos[sym] = p = {"qty": 0, "avg": px}
        q = p["qty"]
        if q == 0 or (q > 0) == (dq > 0):
            nq = q + dq
            p["avg"] = (p["avg"] * abs(q) + px * abs(dq)) / abs(nq)
            p["qty"] = nq
            return 0.0
        if abs(dq) > abs(q) + 1e-9:
            raise ValueError("переворот позиции одной заявкой не допускается")
        pnl = (px - p["avg"]) * abs(dq) * (1 if q > 0 else -1)
        self.realized += pnl
        p["qty"] = round(q + dq, 6)
        if abs(p["qty"]) < 1e-9:
            del self.pos[sym]
            self.trades += 1
            self.wins += pnl > 0
            self.results = (list(getattr(self, "results", [])) + [round(pnl, 2)])[-10:]
        return pnl

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "Sleeve":
        s = cls(d["capital"])
        s.__dict__.update(d)
        return s


class Bot:
    name = ""
    label = ""
    lev = 1.0
    fractional = False          # дробные акции Alpaca разрешает только в лонг
    overnight = True            # позиционный бот (держит через ночь); внутридневные ставят False
    pilot = False               # пилот 01.12: учебный бот, вывод после 30 сделок
    symbols: list[str] = []

    def __init__(self, name: str, label: str, lev: float):
        self.name, self.label, self.lev = name, label, min(lev, MAX_LEV)
        self.day = ""

    def tick(self, eng: "StockEngine", now: float) -> None:  # pragma: no cover — переопределяется
        raise NotImplementedError


class SideAvgBot(Bot):
    """Боковое усреднение: N=40, зона 0.25, шаг 0.25 ширины, 3 входа, 10 мест, выход на середине, стоп ниже коридора."""
    N, zone, step, K, slots = 40, 0.25, 0.25, 3, 10
    fractional = True

    def __init__(self, name, label, lev, symbols=None):
        super().__init__(name, label, min(lev, 2.0))           # на ночь Alpaca даёт не больше 2x
        self.symbols = list(symbols or SIDE_UNIVERSE)

    def corridor(self, bars: list[tuple], today: str) -> tuple[float, float] | None:
        past = [b for b in bars if ny(b[0]).strftime("%Y-%m-%d") < today][-self.N:]
        if len(past) < self.N:
            return None
        return max(b[2] for b in past), min(b[3] for b in past)

    def tick(self, eng, now):
        today = ny(now).strftime("%Y-%m-%d")
        close_m = mins(eng.clock["next_close"])
        if self.day == today or not (close_m - 15 <= mins(now) <= close_m - 3):
            return
        self.day = today
        s = eng.sleeves[self.name]
        bars = eng.api.daily_bars(self.symbols, days=80)
        px = eng.api.last_prices(self.symbols)
        eng.prices.update(px)
        E = s.equity(eng.prices)
        unit = E * self.lev / self.slots / self.K
        for sym, p in list(s.pos.items()):
            c = px.get(sym)
            if not c:
                continue
            if c >= p["M"]:
                eng.trade(self, sym, -p["qty"], f"цена дошла до середины коридора ${p['M']:.2f}, фиксирую")
            elif c < p["L"]:
                eng.trade(self, sym, -p["qty"], f"пробой коридора вниз (ниже ${p['L']:.2f}), стоп")
            elif p["n"] < self.K and c <= p["last"] * (1 - self.step * (p["H"] - p["L"]) / p["M"]):
                q = eng.size(self, sym, c, p["L"], unit, have=p["qty"])
                if q > 0:
                    eng.trade(self, sym, q, f"добор {p['n'] + 1}/{self.K}: цена упала ещё на шаг", n=p["n"] + 1, last=c)
        free = self.slots - len(s.pos)
        cands = []
        for sym in self.symbols:
            if sym in s.pos or sym not in px or sym not in bars:
                continue
            cr = self.corridor(bars[sym], today)
            if not cr:
                continue
            H, L = cr
            c = px[sym]
            if L <= c <= L + self.zone * (H - L):
                cands.append(((H + L) / 2 / c, sym, H, L))
        for _, sym, H, L in sorted(cands, reverse=True)[:max(free, 0)]:
            c = px[sym]
            q = eng.size(self, sym, c, L, unit)
            if q > 0:
                eng.trade(self, sym, q, f"вход 1/{self.K}: цена в нижней четверти коридора ${L:.2f}–${H:.2f}",
                          H=H, L=L, M=(H + L) / 2, n=1, last=c, stop=L)


class ORBBot(Bot):
    """Пробой диапазона первых 15 минут (9:30–9:45 по Нью-Йорку), лонг и шорт, один вход на бумагу в день."""
    or_min, last_entry, flat_at = 15, 11 * 60 + 30, 15 * 60 + 55
    min_width, max_width = 0.0015, 0.02
    be_r, trail_r, stall_min, stall_r = 1.0, 1.0, 45, 0.5
    overnight = False

    def __init__(self, name, label, lev, symbols=None):
        super().__init__(name, label, lev)
        self.symbols = list(symbols or ORB_SYMBOLS)
        self.ranges: dict[str, tuple] = {}
        self.done: set[str] = set()

    def tick(self, eng, now):
        today = ny(now).strftime("%Y-%m-%d")
        if self.day != today:
            self.day, self.ranges, self.done = today, {}, set()
        m = mins(now)
        open_m = 9 * 60 + 30
        s = eng.sleeves[self.name]
        px = eng.prices
        for sym, p in list(s.pos.items()):
            self.manage(eng, sym, p, px.get(sym), now, m)
        if m < open_m + self.or_min or m > self.last_entry:
            return
        for sym in self.symbols:
            if sym in self.done or sym in s.pos:
                continue
            if sym not in self.ranges:
                d0 = ny(now).replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
                bars = eng.api.minute_bars([sym], d0, d0 + self.or_min * 60).get(sym, [])
                if len(bars) < self.or_min * 0.6:
                    continue
                self.ranges[sym] = (max(b[2] for b in bars), min(b[3] for b in bars))
            hi, lo = self.ranges[sym]
            c = px.get(sym)
            if not c:
                continue
            w = (hi - lo) / c
            if not (self.min_width <= w <= self.max_width):
                self.done.add(sym)
                eng.note(f"{self.label}: {sym} диапазон {w:.2%} вне рамок, сегодня без входа")
                continue
            d = 1 if c > hi else -1 if c < lo else 0
            if not d:
                continue
            if d < 0 and not eng.acct.get("shorting", True):
                self.done.add(sym)
                continue
            if not eng.can_daytrade():
                self.done.add(sym)
                eng.note(f"{self.label}: {sym} пропуск, лимит дневных сделок (правило PDT, счёт меньше $25 000)")
                continue
            stop = lo if d > 0 else hi
            q = eng.size(self, sym, c, stop, None)
            if q > 0 and eng.trade(self, sym, d * q, f"пробой {'вверх' if d > 0 else 'вниз'} диапазона "
                                   f"${lo:.2f}–${hi:.2f}, стоп ${stop:.2f}", stop=stop, r=abs(c - stop),
                                   best=c, tbest=now, entry=c, day=today):
                self.done.add(sym)

    def manage(self, eng, sym, p, c, now, m):
        if not c:
            return
        d = 1 if p["qty"] > 0 else -1
        if m >= self.flat_at or p.get("day", self.day) != self.day:
            eng.trade(self, sym, -p["qty"], "конец дня, позиции на ночь не держу")
            return
        if (c - p["stop"]) * d <= 0:
            eng.trade(self, sym, -p["qty"], f"стоп ${p['stop']:.2f}" + (" (подтянутый)" if p.get("trailing") else ""))
            return
        r = p["r"]
        if (c - p["best"]) * d > 0:
            p["best"], p["tbest"] = c, now
        gain = (p["best"] - p["entry"]) * d
        new = p["stop"]
        if gain >= self.be_r * r:
            if (p["entry"] - new) * d > 0:
                new = p["entry"]
        if gain >= self.trail_r * r:
            t = p["best"] - d * self.trail_r * r
            if (t - new) * d > 0:
                new = t
        if new != p["stop"]:
            p["stop"], p["trailing"] = new, True
        if now - p["tbest"] >= self.stall_min * 60 and (c - p["entry"]) * d >= self.stall_r * r:
            eng.trade(self, sym, -p["qty"], f"движение встало {self.stall_min} мин, фиксирую прибыль")


# ---------------- пилоты 01.12.2026 (да Станислава: «подготовь и запусти пилотные стратегии на акциях») ----------------
def _closes(bars):
    return [b[4] for b in bars]


def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def rsi(xs, n=2):
    if len(xs) <= n:
        return None
    up = dn = 0.0
    for a, b in zip(xs[-n - 1:], xs[-n:]):
        up += max(b - a, 0)
        dn += max(a - b, 0)
    return 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)


def atr(bars, n=14):
    if len(bars) <= n:
        return None
    tr = [max(b[2] - b[3], abs(b[2] - a[4]), abs(b[3] - a[4])) for a, b in zip(bars[-n - 1:], bars[-n:])]
    return sum(tr) / n


# Пул RSI-2 с 04.12 (да Станислава 03.12, разведка scripts/stock_pool_scan.py): не ручной список, а правило —
# оборот ≥ $1,5 млрд в день и ATR 1,5–7% (на 02.12 прошли 38 бумаг; NVDA и AMD добавлены — их пропустит/пустит фильтр ATR).
# На истории: та же средняя сделка (+0,49% за 3 года), сигналов в 2,5 раза больше. Пересчёт пула — раз в месяц тем же сканом.
RSI2_UNIVERSE = ["SPY", "QQQ", "IWM", "DIA", "XLK", "SMH", "XLF", "XLV", "XLE", "EEM", "EFA", "GLD",
                 "AAPL", "MSFT", "NVDA", "AMD", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "PLTR", "NFLX", "ORCL", "CRM",
                 "JPM", "BAC", "GS", "V", "MA", "BRK.B", "UNH", "LLY", "JNJ", "HD", "COST", "WMT", "KO", "XOM", "CAT"]
# Отрасль бумаги — не больше 2 позиций на отрасль (в распродажу сигналы приходят пачкой и ходят как одна бумага).
SECTOR = {"SPY": "индекс", "QQQ": "индекс", "IWM": "индекс", "DIA": "индекс", "EEM": "мир", "EFA": "мир", "GLD": "золото",
          "XLK": "техи", "SMH": "техи", "AAPL": "техи", "MSFT": "техи", "NVDA": "техи", "AMD": "техи", "AVGO": "техи",
          "ORCL": "техи", "CRM": "техи", "PLTR": "техи", "GOOGL": "связь", "META": "связь", "NFLX": "связь",
          "AMZN": "потреб", "TSLA": "потреб", "HD": "потреб", "COST": "быт", "WMT": "быт", "KO": "быт",
          "XLF": "финансы", "JPM": "финансы", "BAC": "финансы", "GS": "финансы", "V": "финансы", "MA": "финансы",
          "BRK.B": "финансы", "XLV": "здоровье", "UNH": "здоровье", "LLY": "здоровье", "JNJ": "здоровье",
          "XLE": "энергия", "XOM": "энергия", "CAT": "промышл"}
# Почти одна и та же бумага (корреляция за год 0,88–0,97): одновременно держим только одну из группы.
CLUSTER = {"SPY", "QQQ", "DIA", "XLK", "SMH"}
MACRO_UNIVERSE = ["SPY", "QQQ", "EFA", "EEM", "GLD", "SLV", "TLT", "IEF", "UUP", "USO", "DBA", "XLE"]


class CloseWindowBot(Bot):
    """Общее для позиционных ботов: решение раз в день за 15–3 минуты до закрытия, стоп проверяется каждую минуту."""

    def close_window(self, eng, now) -> bool:
        today = ny(now).strftime("%Y-%m-%d")
        close_m = mins(eng.clock["next_close"])
        if self.day == today or not (close_m - 15 <= mins(now) <= close_m - 3):
            return False
        self.day = today
        return True

    def guard(self, eng, now) -> None:
        for sym, p in list(eng.sleeves[self.name].pos.items()):
            c, st = eng.prices.get(sym), p.get("stop")
            if c and st and ((p["qty"] > 0 and c <= st) or (p["qty"] < 0 and c >= st)):   # у шорта стоп выше цены
                eng.trade(self, sym, -p["qty"], f"стоп ${st:.2f}")


class RSI2Bot(CloseWindowBot):
    """Пилот «Откат в тренде» (RSI-2, Коннорс): покупка, когда бумага выше 200-дневной средней, а RSI(2) < 10;
    выход, когда цена закрылась выше 5-дневной средней или через 5 дней; аварийный стоп 2.5 ATR. Только лонг.
    На истории (research, 28.11): 2x +1.5%/мес, просадка −20% — лучшая из проверенных идей на акциях."""
    slots, rsi_in, hold_days, stop_atr = 5, 10.0, 5, 2.5
    atr_min, atr_max, per_sector = 0.015, 0.07, 2     # правило пула: ATR 1,5–7% цены (выше — гэпы мимо стопа)
    fractional = True
    pilot = True

    def __init__(self, name, label, lev, symbols=None):
        super().__init__(name, label, min(lev, 2.0))
        self.symbols = list(symbols or RSI2_UNIVERSE)

    def tick(self, eng, now):
        self.guard(eng, now)
        if not self.close_window(eng, now):
            return
        s = eng.sleeves[self.name]
        bars = eng.api.daily_bars(self.symbols, days=320)
        px = eng.api.last_prices(self.symbols)
        eng.prices.update(px)
        today = ny(now).strftime("%Y-%m-%d")
        for sym, p in list(s.pos.items()):
            c = px.get(sym)
            cl = _closes([b for b in bars.get(sym, []) if ny(b[0]).strftime("%Y-%m-%d") < today]) + ([c] if c else [])
            m5 = sma(cl, 5)
            p["days"] = p.get("days", 0) + 1
            if c and m5 and c > m5:
                eng.trade(self, sym, -p["qty"], f"цена ${c:.2f} выше 5-дневной средней ${m5:.2f}, откат отыгран")
            elif p["days"] >= self.hold_days:
                eng.trade(self, sym, -p["qty"], f"{self.hold_days} дней без отскока, выход по времени")
        E = s.equity(eng.prices)
        cands = []
        for sym in self.symbols:
            if sym in s.pos or sym not in px:
                continue
            past = [b for b in bars.get(sym, []) if ny(b[0]).strftime("%Y-%m-%d") < today]
            cl = _closes(past) + [px[sym]]
            m200, r, a = sma(cl, 200), rsi(cl, 2), atr(past)
            if m200 and r is not None and a and px[sym] > m200 and r < self.rsi_in \
                    and self.atr_min <= a / px[sym] <= self.atr_max:
                cands.append((r, sym, a))
        free = max(self.slots - len(s.pos), 0)
        held = list(s.pos)
        for r, sym, a in sorted(cands):
            if free <= 0:
                break
            sec = SECTOR.get(sym, sym)
            if sum(SECTOR.get(h, h) == sec for h in held) >= self.per_sector:
                continue
            if sym in CLUSTER and any(h in CLUSTER for h in held):
                continue
            c = px[sym]
            stop = c - self.stop_atr * a
            q = eng.size(self, sym, c, stop, E * self.lev / self.slots)
            if q > 0 and eng.trade(self, sym, q, f"откат в тренде: RSI(2) {r:.0f} < {self.rsi_in:.0f}, цена выше 200-дневной средней",
                                   stop=stop, days=0):
                held.append(sym)
                free -= 1


class MacroRotationBot(CloseWindowBot):
    """Пилот «Ротация фондов» (диверсификация от BTC): акции, золото, серебро, облигации, доллар, нефть, зерно.
    Раз в неделю (пятница, перед закрытием) держим 3 фонда с лучшим ходом за 3 месяца, но только тех, что выше своей
    100-дневной средней; остальное — в деньгах. Аварийный стоп 3 ATR. Только лонг, без плеча."""
    top, look, trend_n, stop_atr = 3, 63, 100, 3.0
    fractional = True
    pilot = True

    def __init__(self, name, label, lev, symbols=None):
        super().__init__(name, label, min(lev, 1.0))
        self.symbols = list(symbols or MACRO_UNIVERSE)
        self.week = ""

    def tick(self, eng, now):
        self.guard(eng, now)
        d = ny(now)
        week = d.strftime("%G-%V")
        if self.week == week or d.weekday() != 4 or not self.close_window(eng, now):
            return
        self.week = week
        s = eng.sleeves[self.name]
        bars = eng.api.daily_bars(self.symbols, days=200)
        px = eng.api.last_prices(self.symbols)
        eng.prices.update(px)
        today = d.strftime("%Y-%m-%d")
        score = {}
        for sym in self.symbols:
            past = [b for b in bars.get(sym, []) if ny(b[0]).strftime("%Y-%m-%d") < today]
            cl = _closes(past) + ([px[sym]] if sym in px else [])
            if len(cl) > self.look and sym in px and (m := sma(cl, self.trend_n)) and px[sym] > m:
                score[sym] = (cl[-1] / cl[-1 - self.look] - 1, atr(past))
        keep = [k for k, v in sorted(score.items(), key=lambda kv: -kv[1][0]) if v[0] > 0][:self.top]
        for sym, p in list(s.pos.items()):
            if sym not in keep:
                eng.trade(self, sym, -p["qty"], "выпал из тройки лучших фондов (или ниже 100-дневной средней)")
        E = s.equity(eng.prices)
        for sym in keep:
            if sym in s.pos:
                continue
            c, a = px[sym], score[sym][1] or px[sym] * 0.02
            q = eng.size(self, sym, c, c - self.stop_atr * a, E * self.lev / self.top)
            if q > 0:
                eng.trade(self, sym, q, f"ротация: {sym} в тройке лучших, ход за 3 мес {score[sym][0]:+.1%}",
                          stop=c - self.stop_atr * a)
        if not keep:
            eng.note(f"{self.label}: ни один фонд не в тренде — неделя в деньгах")


class StockPairsBot(CloseWindowBot):
    """Пары акций (04.12, Станислав: «мы идём одной ставкой» → диверсификация идеями, а не тикерами; бумага Alpaca).
    Как у фондов статистического арбитража (D. E. Shaw, Renaissance; учебник Gatev–Goetzmann–Rouwenhorst):
    две бумаги одной отрасли ходят вместе; когда отношение цен ушло на 2 сигмы от средней за 60 дней — лонг дешёвой,
    шорт дорогой на равные доллары. Ставка не на рынок, а на схождение: рынок падает — шорт отбивает лонг.
    Выход: спред вернулся (|z| ≤ 0,5), разошёлся дальше 4 сигм (связь сломалась), 10 дней без схождения.
    Стоп у КАЖДОЙ ноги (3 ATR, у шорта — выше цены); нога закрылась (стоп, мозг, брокер) — вторую сразу закрываем:
    голая нога — это снова ставка на рынок. Связь пары проверяется: корреляция дневных ходов за 60 дней ≥ 0,6.
    Начало малое: 10% счёта, 3 пары, плечо 1x, шорты — целыми акциями; бумаги, которые держат другие боты, не берём
    (на одном счёте Alpaca встречные позиции гасятся, а дробные шорты запрещены)."""
    look, z_in, z_out, z_break, hold_days, stop_atr, slots, min_corr = 60, 2.0, 0.5, 4.0, 10, 3.0, 3, 0.6
    share = 0.10
    pilot = True
    PAIRS = [("KO", "PEP"), ("V", "MA"), ("JPM", "BAC"), ("GS", "MS"), ("XOM", "CVX"), ("HD", "LOW"),
             ("GOOGL", "META"), ("AAPL", "MSFT"), ("WMT", "COST"), ("NVDA", "AMD"), ("UNH", "ELV"), ("CAT", "DE")]

    def __init__(self, name, label, lev=1.0, pairs=None):
        super().__init__(name, label, min(lev, 1.0))
        self.pairs = [tuple(p) for p in (pairs or self.PAIRS)]
        self.symbols = sorted({x for p in self.pairs for x in p})

    def guard(self, eng, now) -> None:
        s = eng.sleeves[self.name]
        for sym, p in list(s.pos.items()):
            c, st = eng.prices.get(sym), p.get("stop")
            if c and st and ((p["qty"] > 0 and c <= st) or (p["qty"] < 0 and c >= st)):
                eng.trade(self, sym, -p["qty"], f"стоп ноги {'лонг' if p['qty'] > 0 else 'шорт'} ${st:.2f}")
        for sym, p in list(s.pos.items()):
            mate = p.get("mate")
            if mate and mate not in s.pos:
                eng.trade(self, sym, -p["qty"], f"вторая нога пары ({mate}) закрыта — голую ногу не держим: "
                                                f"это уже ставка на рынок, а не на пару")

    @staticmethod
    def _series(bars, today):
        return {ny(b[0]).strftime("%Y-%m-%d"): b[4] for b in bars if ny(b[0]).strftime("%Y-%m-%d") < today}

    def stats(self, ser: dict, px: dict, a: str, b: str):
        """z отношения цен (лог) к средней за look дней и корреляция дневных ходов; None — данных мало."""
        if a not in px or b not in px:
            return None
        days = sorted(set(ser.get(a, {})) & set(ser.get(b, {})))[-self.look:]
        if len(days) < self.look:
            return None
        ca = [ser[a][d] for d in days] + [px[a]]
        cb = [ser[b][d] for d in days] + [px[b]]
        r = [math.log(x / y) for x, y in zip(ca, cb)]
        hist = r[:-1]
        m = sum(hist) / len(hist)
        sd = (sum((x - m) ** 2 for x in hist) / len(hist)) ** 0.5
        ra = [ca[i] / ca[i - 1] - 1 for i in range(1, len(ca) - 1)]
        rb = [cb[i] / cb[i - 1] - 1 for i in range(1, len(cb) - 1)]
        ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
        cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
        va, vb = sum((x - ma) ** 2 for x in ra), sum((y - mb) ** 2 for y in rb)
        if sd <= 0 or va <= 0 or vb <= 0:
            return None
        return (r[-1] - m) / sd, cov / (va * vb) ** 0.5

    def close_pair(self, eng, s, legs, why) -> None:
        for x in legs:
            p = s.pos.get(x)
            if p:
                eng.trade(self, x, -p["qty"], why)

    def tick(self, eng, now):
        self.guard(eng, now)
        if not self.close_window(eng, now):
            return
        s = eng.sleeves[self.name]
        bars = eng.api.daily_bars(self.symbols, days=self.look * 2 + 10)
        px = eng.api.last_prices(self.symbols)
        eng.prices.update(px)
        today = ny(now).strftime("%Y-%m-%d")
        ser = {sym: self._series(bars.get(sym, []), today) for sym in self.symbols}
        books: dict[str, list[str]] = {}
        for sym, p in s.pos.items():
            if p.get("pair"):
                books.setdefault(p["pair"], []).append(sym)
        for key, legs in books.items():
            a, b = key.split("/")
            st = self.stats(ser, px, a, b)
            days = max(s.pos[x].get("days", 0) for x in legs) + 1
            for x in legs:
                s.pos[x]["days"] = days
            z = st[0] if st else None
            if z is not None and abs(z) <= self.z_out:
                self.close_pair(eng, s, legs, f"пара {key}: спред сошёлся (z {z:+.1f}) — прибыль от схождения")
            elif z is not None and abs(z) >= self.z_break:
                self.close_pair(eng, s, legs, f"пара {key}: спред разошёлся до z {z:+.1f} — связь сломалась, выходим")
            elif days >= self.hold_days:
                self.close_pair(eng, s, legs, f"пара {key}: {days} дней без схождения — выход по времени")
        free = self.slots - len([k for k, v in books.items() if all(x in s.pos for x in v)])
        if free <= 0:
            return
        busy = {x for k, sl in eng.sleeves.items() if k != self.name for x in sl.pos}
        cands = []
        for a, b in self.pairs:
            if {a, b} & (set(s.pos) | busy):
                continue
            st = self.stats(ser, px, a, b)
            if st and st[1] >= self.min_corr and self.z_in <= abs(st[0]) < self.z_break:
                cands.append((-abs(st[0]), a, b, st[0], st[1]))
        E = s.equity(eng.prices)
        for _, a, b, z, corr in sorted(cands)[:free]:
            self.open_pair(eng, s, E, a, b, z, corr, bars, today, px)

    def open_pair(self, eng, s, E, a, b, z, corr, bars, today, px) -> bool:
        lo, hi = (b, a) if z > 0 else (a, b)          # z > 0: a дорога относительно b → шорт a, лонг b
        past = {x: [k for k in bars.get(x, []) if ny(k[0]).strftime("%Y-%m-%d") < today] for x in (lo, hi)}
        al, ah = atr(past[lo]), atr(past[hi])
        if not al or not ah:
            return False
        cl, ch = px[lo], px[hi]
        stop_l, stop_h = cl - self.stop_atr * al, ch + self.stop_atr * ah
        usd = E * self.lev / (2 * self.slots)
        dollars = min(eng.size(self, lo, cl, stop_l, usd) * cl, eng.size(self, hi, ch, stop_h, usd) * ch)
        ql, qh = int(dollars / cl), int(dollars / ch)
        key = f"{a}/{b}"
        if ql < 1 or qh < 1 or abs(ql * cl - qh * ch) > 0.25 * max(ql * cl, qh * ch):
            eng.note(f"{self.label}: пара {key} — не выровнять доллары ног целыми акциями при счёте ${E:,.0f}")
            return False
        why = f"пара {key}: спред z {z:+.1f} (вход от ±{self.z_in:g}), связь {corr:.2f}; "
        if not eng.trade(self, lo, ql, why + f"лонг дешёвой {lo}, шорт дорогой {hi}", stop=stop_l, mate=hi, pair=key, days=0):
            return False
        if not eng.trade(self, hi, -qh, why + f"шорт дорогой {hi}, лонг дешёвой {lo}", stop=stop_h, mate=lo, pair=key, days=0):
            self.close_pair(eng, s, [lo], f"пара {key}: шорт {hi} не открылся — одну ногу не держим")
            return False
        pl, ph = s.pos.get(lo), s.pos.get(hi)                  # мозг мог урезать одну ногу — выравниваем доллары
        if pl and ph:
            dl, dh = pl["qty"] * cl, -ph["qty"] * ch
            if dl > dh * 1.25 and int((dl - dh) / cl) >= 1:
                eng.trade(self, lo, -int((dl - dh) / cl), f"пара {key}: выравниваю доллары ног после урезки мозгом")
            elif dh > dl * 1.25 and int((dh - dl) / ch) >= 1:
                eng.trade(self, hi, int((dh - dl) / ch), f"пара {key}: выравниваю доллары ног после урезки мозгом")
        return True


# 04.12 тренд по ETF всех классов (Станислав: «уйти от зависимости от биткоина», «взять лучшее у лучших»):
# акции США и мира, облигации, золото, серебро, нефть, газ, зерно, доллар, евро, иена, сектора, недвижимость.
ETF_TREND_UNIVERSE = ["SPY", "QQQ", "IWM", "EFA", "EEM", "EWJ", "FXI", "TLT", "IEF", "HYG", "GLD", "SLV", "USO",
                      "UNG", "DBA", "UUP", "FXE", "FXY", "XLE", "XLU", "XLV", "VNQ"]


class EtfTrendBot(CloseWindowBot):
    """Тренд по ETF всех классов в обе стороны (04.12) — как у CTA (Man AHL, AQR, Winton; Moskowitz–Ooi–Pedersen
    «Time Series Momentum», 2012): у каждого рынка — свой знак тренда по ходу за 1, 3, 6 и 12 месяцев (голос каждого
    окна ±1, среднее ≥ 0,5 — лонг, ≤ −0,5 — шорт, между — в деньгах). Размер — обратно волатильности (каждый рынок
    приносит одинаковый риск), общий номинал ≤ lev × счёт бота, на рынок ≤ 25% счёта бота и риск до стопа ≤ 1%.
    Стоп 3 ATR (у шорта выше цены), пересмотр раз в день с 10:00 NY (не перед закрытием: счёт загружен с утра).
    Знак сменился или ушёл в ноль — выход. Связь с BTC почти нулевая, в кризисы CTA обычно в плюсе («кризисная
    альфа»). Бумаги, которые держат другие боты, в шорт не берём (на одном счёте Alpaca встречные позиции гасятся)."""
    looks, stop_atr, vol_n, max_w, start_m = (21, 63, 126, 252), 3.0, 60, 0.25, 10 * 60
    share = 0.30
    pilot = True

    def __init__(self, name, label, lev=1.5, symbols=None):
        super().__init__(name, label, min(lev, 2.0))           # на ночь Alpaca даёт не больше 2x
        self.symbols = list(symbols or ETF_TREND_UNIVERSE)

    def window(self, eng, now) -> bool:
        today = ny(now).strftime("%Y-%m-%d")
        close_m = mins(eng.clock["next_close"])
        if self.day == today or not (self.start_m <= mins(now) <= close_m - 5):
            return False
        self.day = today
        return True

    def signal(self, cl: list[float]) -> float | None:
        if len(cl) <= max(self.looks):
            return None
        return sum((1 if cl[-1] > cl[-1 - n] else -1) for n in self.looks) / len(self.looks)

    @staticmethod
    def vol(cl: list[float], n: int) -> float | None:
        r = [cl[i] / cl[i - 1] - 1 for i in range(len(cl) - n, len(cl)) if i > 0]
        if len(r) < 20:
            return None
        m = sum(r) / len(r)
        return (sum((x - m) ** 2 for x in r) / len(r)) ** 0.5 or None

    def tick(self, eng, now):
        self.guard(eng, now)
        if not self.window(eng, now):
            return
        s = eng.sleeves[self.name]
        bars = eng.api.daily_bars(self.symbols, days=400)
        px = eng.api.last_prices(self.symbols)
        eng.prices.update(px)
        today = ny(now).strftime("%Y-%m-%d")
        want: dict[str, tuple[int, float, float, list]] = {}
        for sym in self.symbols:
            past = [b for b in bars.get(sym, []) if ny(b[0]).strftime("%Y-%m-%d") < today]
            cl = _closes(past)
            sg, v = self.signal(cl), self.vol(cl, self.vol_n)
            if sg is None or not v or sym not in px:
                continue
            side = 1 if sg >= 0.5 else -1 if sg <= -0.5 else 0
            want[sym] = (side, sg, v, past)
        for sym, p in list(s.pos.items()):                    # знак сменился или ушёл в ноль — выход
            w = want.get(sym)
            side = 1 if p["qty"] > 0 else -1
            if w is None or w[0] != side:
                why = "тренд развернулся" if w and w[0] == -side else "тренд пропал (окна разошлись)"
                eng.trade(self, sym, -p["qty"], f"{why}: голос окон 1/3/6/12 мес {w[1]:+.2f}" if w else why)
        busy = {x for k, sl in eng.sleeves.items() if k != self.name for x in sl.pos}
        act = {k: w for k, w in want.items() if w[0] and k not in s.pos and not (w[0] < 0 and k in busy)}
        if not act:
            return
        E = s.equity(eng.prices)
        inv = {k: 1 / w[2] for k, w in want.items() if w[0]}
        tot = sum(inv.values()) or 1.0
        for sym, (side, sg, v, past) in sorted(act.items(), key=lambda kv: -abs(kv[1][1])):
            c, a = px[sym], atr(past) or px[sym] * 0.02
            stop = c - side * self.stop_atr * a
            usd = min(E * self.lev * inv[sym] / tot, E * self.max_w)
            q = eng.size(self, sym, c, stop, usd)
            if q >= 1:
                eng.trade(self, sym, side * q, f"тренд CTA: голос окон 1/3/6/12 мес {sg:+.2f} → "
                                               f"{'лонг' if side > 0 else 'шорт'}, вес по волатильности "
                                               f"{v * 252 ** 0.5:.0%} годовых", stop=stop, days=0)


class LastHalfHourBot(Bot):
    """Наш гибрид «утро → последние полчаса» (04.12, отдел гибридов, docs/HYBRIDS_RU.md; бумага Alpaca).
    Как у фондов: внутридневной моментум рынка (Gao, Han, Li, Zhou, JFE 2018 — ход SPY от вчерашнего закрытия до 10:00
    предсказывает ход последних 30 минут; Baltussen, Da, Lammers, Martens, JFE 2021 — то же на 60+ фьючерсах, причина —
    хеджирование гаммы дилерами и ребаланс плечевых ETF к закрытию). Фонды держат это в больших книгах исполнения; мы
    берём чистый сигнал кодом: ночной ход (его заранее видно по перпам SPY/QQQ на Bybit) + первые полчаса.
    Правило: в 15:30 NY ход «вчерашнее закрытие → 10:00» по модулю ≥ 0,25% и цена сейчас не против него (с 10:00 не
    отыграли больше половины) → вход по ходу в одну бумагу из SPY/QQQ (где ход сильнее), стоп max(0,3%, половина хода),
    выход в 15:58 (на ночь не держим). Доля 5% счёта, плечо 2x, риск ≤ 1% доли — пилот, судим по ≥ 30 сделкам.
    Пессимист: преимущество — единицы б.п.; в тихие дни его съедает спред, поэтому порог 0,25% и только самые ликвидные
    фонды; ход мог быть уже отыгран к 15:30 (фильтр «не против»)."""
    share = 0.05
    pilot = True
    overnight = False
    MIN_MOVE, MIN_STOP, ENTER_M, FLAT_M = 0.0025, 0.003, 15 * 60 + 30, 15 * 60 + 58

    def __init__(self, name="last30", label="Утро → последние полчаса", lev=2.0, symbols=None):
        super().__init__(name, label, min(lev, 2.0))
        self.symbols = list(symbols or ["SPY", "QQQ"])
        self.done = ""

    def signal(self, eng, now) -> tuple | None:
        """(ход утра, бумага, цена сейчас) лучшей из бумаг или None."""
        d0 = ny(now).replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
        today = ny(now).strftime("%Y-%m-%d")
        daily = eng.api.daily_bars(self.symbols, days=10)
        mb = eng.api.minute_bars(self.symbols, d0 + 25 * 60, d0 + 31 * 60)
        px = eng.api.last_prices(self.symbols)
        eng.prices.update(px)
        best = None
        held = {x for k, sl in eng.sleeves.items() if k != self.name for x in sl.pos}
        for sym in self.symbols:
            if sym in held:          # на одном счёте Alpaca встречные позиции разных ботов гасятся — бумагу другого не берём
                continue
            prev = [b for b in daily.get(sym, []) if ny(b[0]).strftime("%Y-%m-%d") < today]
            bars, c = mb.get(sym, []), px.get(sym)
            if not prev or not bars or not c:
                continue
            pc, p10 = prev[-1][4], bars[-1][4]
            r1 = p10 / pc - 1
            if abs(r1) < self.MIN_MOVE or (c - p10) * (1 if r1 > 0 else -1) < -abs(p10 - pc) / 2:
                continue
            if best is None or abs(r1) > abs(best[0]):
                best = (r1, sym, c)
        return best

    def tick(self, eng, now):
        s = eng.sleeves[self.name]
        m = mins(now)
        today = ny(now).strftime("%Y-%m-%d")
        for sym, p in list(s.pos.items()):
            c = eng.prices.get(sym)
            if m >= self.FLAT_M or p.get("day") != today:
                eng.trade(self, sym, -p["qty"], "последние полчаса отыграны, на ночь не держу")
            elif c and ((p["qty"] > 0 and c <= p["stop"]) or (p["qty"] < 0 and c >= p["stop"])):
                eng.trade(self, sym, -p["qty"], f"стоп ${p['stop']:.2f}")
        if self.done == today or not (self.ENTER_M <= m < self.ENTER_M + 10) or s.pos:
            return
        self.done = today
        sig = self.signal(eng, now)
        if not sig:
            eng.note(f"{self.label}: ход утра меньше {self.MIN_MOVE:.2%} или отыгран — сегодня без входа")
            return
        r1, sym, c = sig
        d = 1 if r1 > 0 else -1
        if d < 0 and not eng.acct.get("shorting", True):
            return
        if not eng.can_daytrade():
            eng.note(f"{self.label}: пропуск, лимит дневных сделок (PDT)")
            return
        stop = c * (1 - d * max(self.MIN_STOP, abs(r1) / 2))
        q = eng.size(self, sym, c, stop, None)
        if q > 0:
            eng.trade(self, sym, d * q, f"ход утра {r1:+.2%} (вчерашнее закрытие → 10:00) → "
                                        f"{'лонг' if d > 0 else 'шорт'} на последние полчаса", stop=stop, day=today)


def _hybrid_bots() -> list[Bot]:
    """Гибриды отдела гибридов на акциях (04.12, docs/HYBRIDS_RU.md). STOCK_HYBRIDS=off — выключить."""
    if os.getenv("STOCK_HYBRIDS", "on").lower() in ("off", "no", "0"):
        return []
    return [LastHalfHourBot()]


# 04.12 Т-824 (класс «постоянный отказ брокера»): ответ Alpaca, который не изменится при повторе. Не сбой каждые
# 10 мин, а свойство бумаги — запомнить (no_short.json) и не слать. Новый постоянный отказ — строка сюда.
PERMANENT_REFUSALS = (
    (r'asset \\?"([A-Z.]+)\\?" cannot be sold short', "шорт"),
    (r'asset \\?"([A-Z.]+)\\?" is not (?:active|tradable)', "любая сделка"),
)


def permanent_refusal(e: Exception) -> tuple[str, str]:
    """(тикер, что нельзя) для постоянного отказа брокера, иначе ("", "")."""
    for pat, what in PERMANENT_REFUSALS:
        m = re.search(pat, str(e))
        if m:
            return m.group(1), what
    return "", ""


def unshortable(e: Exception) -> str:
    sym, what = permanent_refusal(e)
    return sym if what == "шорт" else ""


def default_bots() -> list[Bot]:
    """С 04.12 (да Станислава 03.12): 5 ботов с деньгами. Пробой утра на SPY/QQQ снят с денег — за 60 дней −20,8R и
    −15,9R, вживую −$132; его измеряет тенью ночная проверка на истории (orb_study.py). Вернуть: STOCK_ORB=on."""
    orb = [ORBBot("orb_4x", "Пробой утра 4x", 4.0), ORBBot("orb_2x", "Пробой утра 2x", 2.0)] \
        if os.getenv("STOCK_ORB", "off").lower() in ("on", "yes", "1") else []
    return [SideAvgBot("sideavg_2x", "Усреднение 2x", 2.0), SideAvgBot("sideavg_1x", "Усреднение 1x", 1.0)] + orb + [
            RSI2Bot("rsi2_1x", "Откат в тренде 1x", 1.0), RSI2Bot("rsi2_2x", "Откат в тренде 2x", 2.0),
            MacroRotationBot("macro_rot", "Ротация фондов", 1.0)] + _pair_bots() + _trend_bots() + _hybrid_bots() + _option_bots()


def _trend_bots() -> list[Bot]:
    """Тренд CTA по ETF (04.12): 30% счёта акций, плечо 1,5x. STOCK_ETF_TREND=off — выключить."""
    if os.getenv("STOCK_ETF_TREND", "on").lower() in ("off", "no", "0"):
        return []
    return [EtfTrendBot("etf_trend", "Тренд CTA по ETF", 1.5)]


def _pair_bots() -> list[Bot]:
    """Пары акций (04.12): лонг одной + шорт другой в одной отрасли, 10% счёта. STOCK_PAIRS=off — выключить."""
    if os.getenv("STOCK_PAIRS", "on").lower() in ("off", "no", "0"):
        return []
    return [StockPairsBot("pairs_stk", "Пары акций", 1.0)]


def _option_bots() -> list[Bot]:
    """Капсула продажи опционов (01.12, «да» Станислава; только бумага). STOCK_OPTIONS=on — включить (ждёт «да» Станислава: правило 2 CLAUDE.md)."""
    if os.getenv("STOCK_OPTIONS", "off").lower() in ("off", "no", "0", ""):
        return []
    from .options import WheelBot
    return [WheelBot()]


class StockEngine:
    risk_per_trade = 0.01
    bot_stop_dd = 0.15
    day_stop = 0.03

    def __init__(self, api, state_dir: Path, bots: list[Bot] | None = None, persist: bool = True):
        self.api = api
        self.state_dir = Path(state_dir)
        self.persist = persist
        self.bots = bots or default_bots()
        names = os.getenv("STOCK_BOTS", "").strip()
        if names:
            keep = {x.strip() for x in names.split(",")}
            self.bots = [b for b in self.bots if b.name in keep]
        self.sleeves: dict[str, Sleeve] = {}
        self.prices: dict[str, float] = {}
        self.events: list[str] = []
        self.charts: list[dict] = []        # закрытые сделки для карточки с графиком (рисует run_crypto, вне замка)
        self.notes_seen: set[str] = set()
        self.acct: dict = {}
        self.clock: dict = {}
        self.day = ""
        self.day_start = 0.0
        self.account_id = ""                 # id счёта Alpaca, на котором ведутся позиции (03.12)
        self.paused = ""
        self.summary_day = ""
        self.ctx: dict[str, dict] = {}     # контекст дня по бумаге: вчерашнее закрытие, тренд, ATR дня в %
        # общий каркас (docs/MARKETS_RU.md): мозг-привратник с номером решения и разбор/тени/цена ошибки каждой сделки
        sd = self.state_dir if persist else None
        self.gate = Gatekeeper(STOCKS, sd, "АК")
        self.review = TradeReview(sd, "stocks", STOCKS.bench, "САК")
        self.lock = threading.Lock()
        self.no_short: set[str] = self._load_no_short()  # 04.12 Т-824: бумаги, которые Alpaca не даёт в шорт
        self.stops = BrokerStops(self)      # 03.12: настоящий стоп-ордер у Alpaca на каждую позицию (stocks/stops.py)

    # --- состояние ---
    @property
    def path(self) -> Path:
        return self.state_dir / "state.json"

    def start(self) -> str:
        self.acct = self.api.account()
        loaded = self.load()
        self.resumed = bool(loaded)
        self.split()
        self.stops.sync()                   # сработавшие, пока сервер лежал, стопы — записать; недостающие — поставить
        self.reconcile()
        self.save()
        a = self.acct
        pdt = "без ограничений" if a["pdt"] or a["equity"] >= 25_000 else f"лимит 3 за 5 дней, использовано {a['daytrades']}"
        return (f"📈 Акции (бумага Alpaca) {'продолжаю' if loaded else 'запущены'}: счёт ${a['equity']:,.0f}, "
                f"покупательная сила ${a['buying_power']:,.0f}, шорты {'да' if a['shorting'] else 'нет'}, "
                f"дневные сделки: {pdt}.\n" + self.table())

    def split(self) -> None:
        """Делим счёт Alpaca поровну между ботами. Если счёт сбросили на другую сумму (например, до $25 000
        ради правила PDT), а позиций нет, делим заново."""
        eq = self.acct["equity"]
        flat = all(not s.pos for s in self.sleeves.values())
        cap = sum(s.capital + s.realized for s in self.sleeves.values())
        fixed = {b.name: float(b.share) for b in self.bots if getattr(b, "share", None)}   # малая доля (пары 04.12)
        if fixed and len(fixed) == len(self.bots) and sum(fixed.values()) > 0:
            cap /= sum(fixed.values())                       # только боты с малой долей: счёт делится не целиком
        acc = self.acct.get("id") or ""
        if acc and self.account_id and acc != self.account_id:
            # 03.12: боты переехали на другой счёт Alpaca (STOCKS_ALPACA_ACCOUNT) — позиции и стоп-ордера старого
            # счёта к новому не относятся: лист чистый (старые позиции остаются на старом счёте со своими стопами)
            self.events.append(f"ℹ️ Акции: другой счёт Alpaca (${eq:,.0f}) — позиции и стоп-ордера прежнего счёта "
                               "здесь не ведём, делю новый счёт заново.")
            self.sleeves, self.stops.reg, self.day_start = {}, {}, 0.0
            self.review.plans = {}
            self.review._persist()
            flat, cap = True, 0.0
        if acc:
            self.account_id = acc
        if self.sleeves and not flat and eq > 0 and abs(cap / eq - 1) > 0.10:
            try:
                broker_flat = not self.api.positions()
            except Exception:  # noqa: BLE001
                broker_flat = False
            if broker_flat:      # счёт сбросили в кабинете Alpaca (например, на $100 000): позиций там больше нет
                self.events.append(f"ℹ️ Акции: счёт Alpaca сброшен (${eq:,.0f}), позиций на счёте нет — "
                                   "позиции ботов списаны, делю счёт заново. Результаты считаются с чистого листа.")
                self.review.plans = {}
                self.review._persist()
                self.stops.reg = {}             # 03.12: стоп-ордера прежнего счёта на новом не ищем
                flat = True
        if self.sleeves and flat and eq > 0 and abs(cap / eq - 1) > 0.10:
            self.events.append(f"ℹ️ Акции: счёт Alpaca теперь ${eq:,.0f} (у ботов было ${cap:,.0f}), позиций нет, делю заново.")
            self.sleeves = {}
            self.day_start = 0.0                 # дневной лимит — от нового счёта, а не от старого
        names = {b.name for b in self.bots}
        gone = [k for k, v in self.sleeves.items() if k not in names and not v.pos]
        for k in gone:                       # бот снят (например, пробой утра 04.12): пустой счёт бота убираем
            del self.sleeves[k]
        if gone and eq > 0 and all(not s.pos for s in self.sleeves.values()):
            self.events.append("ℹ️ Акции: сняты боты " + ", ".join(gone) + f", позиций нет — делю ${eq:,.0f} заново "
                               f"на {len(self.bots)} ботов.")
            self.sleeves = {}
        rest = max(len(self.bots) - len(fixed), 1)
        share = max(1.0 - sum(fixed.values()), 0.0) / rest if len(fixed) < len(self.bots) else 0.0
        new = [b for b in self.bots if b.name not in self.sleeves]
        if new and self.sleeves and all(not s.pos for s in self.sleeves.values()) and eq > 0:
            # 04.12: новый бот при пустых счетах — делим заново, чтобы сумма счетов ботов = счёт Alpaca
            # (иначе дневной лимит −3% считался бы от раздутой суммы)
            self.sleeves = {}
            new = list(self.bots)
        for b in new:
            self.sleeves[b.name] = Sleeve(round(eq * fixed.get(b.name, share), 2))
        if new and len(new) < len(self.bots):
            self.events.append("ℹ️ Акции: новые боты " + ", ".join(
                f"{b.label} ${eq * fixed.get(b.name, share):,.0f}" for b in new)
                               + " виртуального счёта (часть счёта Alpaca).")

    def to_dict(self) -> dict:
        return {"sleeves": {k: s.to_dict() for k, s in self.sleeves.items()}, "day": self.day,
                "account_id": self.account_id,
                "day_start": self.day_start, "paused": self.paused, "summary_day": self.summary_day,
                "bot_day": {b.name: b.day for b in self.bots},
                "orb": {b.name: {"ranges": b.ranges, "done": sorted(b.done)} for b in self.bots if isinstance(b, ORBBot)},
                "bot_state": {b.name: b.state() for b in self.bots if hasattr(b, "state")},
                "broker_stops": self.stops.reg,
                "saved": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def save(self) -> None:
        if not self.persist:
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1))
        tmp.replace(self.path)

    def load(self) -> bool:
        if not (self.persist and self.path.exists()):
            return False
        d = json.loads(self.path.read_text())
        self.sleeves = {k: Sleeve.from_dict(v) for k, v in d.get("sleeves", {}).items()}
        self.day, self.day_start = d.get("day", ""), d.get("day_start", 0.0)
        self.account_id = d.get("account_id", "")
        self.paused, self.summary_day = d.get("paused", ""), d.get("summary_day", "")
        self.stops.reg = dict(d.get("broker_stops", {}))
        for b in self.bots:
            b.day = d.get("bot_day", {}).get(b.name, "")
            if isinstance(b, ORBBot) and b.name in d.get("orb", {}):
                o = d["orb"][b.name]
                b.ranges = {k: tuple(v) for k, v in o.get("ranges", {}).items()}
                b.done = set(o.get("done", []))
            if hasattr(b, "restore") and b.name in d.get("bot_state", {}):
                b.restore(d["bot_state"][b.name])
        return True

    def reconcile(self) -> None:
        """Сумма позиций ботов должна совпадать со счётом Alpaca. Расхождение не правим сами, а сообщаем."""
        want: dict[str, float] = {}
        for s in self.sleeves.values():
            for sym, p in s.pos.items():
                q = p["qty"] / 100 if parse_occ(sym) else p["qty"]     # опционы у ботов в акциях, на счёте в контрактах
                want[sym] = want.get(sym, 0) + q
        have = self.api.positions()
        diff = {k: (want.get(k, 0), have.get(k, 0)) for k in set(want) | set(have) if abs(want.get(k, 0) - have.get(k, 0)) > 1e-6}
        if diff:
            self.events.append("⚠️ Акции: позиции ботов не совпадают со счётом Alpaca: " +
                               ", ".join(f"{k} у ботов {w:g}, на счёте {h:g}" for k, (w, h) in sorted(diff.items())))

    # --- контекст дня и мозг ---
    def load_context(self, syms) -> None:
        """Раз в день: вчерашнее закрытие (для «рынок за день»), тренд бумаги (цена к 20-дневной средней)
        и ATR дня в % — единица хода для плана и разбора. Сбой данных не мешает торговле."""
        try:
            bars = self.api.daily_bars(sorted(set(syms)), days=45)
        except Exception as e:  # noqa: BLE001
            self.note(f"контекст дня не загрузился: {type(e).__name__}")
            return
        today = ny(self.clock.get("now") or datetime.now().timestamp()).strftime("%Y-%m-%d")
        for sym, bb in bars.items():
            past = [b for b in bb if ny(b[0]).strftime("%Y-%m-%d") < today]
            if len(past) < 21:
                continue
            cl = [b[4] for b in past]
            m20 = sum(cl[-20:]) / 20
            tr = [max(b[2] - b[3], abs(b[2] - a[4]), abs(b[3] - a[4])) for a, b in zip(past[-15:], past[-14:])]
            self.ctx[sym] = {"prev": cl[-1], "trend": 1 if cl[-1] > m20 * 1.01 else -1 if cl[-1] < m20 * 0.99 else 0,
                             "atr_pct": sum(tr) / len(tr) / cl[-1]}

    def day_change(self, sym: str) -> float | None:
        prev, c = (self.ctx.get(sym) or {}).get("prev"), self.prices.get(sym)
        return c / prev - 1 if prev and c else None

    def ask(self, bot: "Bot", sym: str, dq: float, extra: dict, now: float):
        s = self.sleeves[bot.name]
        px = self.prices.get(sym) or 0.0
        a = self.acct
        left = None if (a.get("pdt") or a.get("equity", 0) >= 25_000) else max(3 - int(a.get("daytrades", 0)), 0)
        return self.gate.decide(Ask(
            bot=bot.name, symbol=sym, side=1 if dq > 0 else -1, price=px, stop=float(extra.get("stop") or px),
            now=now, overnight=bot.overnight, equity=s.equity(self.prices), peak=s.peak,
            day_pnl=s.equity(self.prices) - getattr(s, "day_eq", s.capital), recent=list(getattr(s, "results", [])),
            bench_day=self.day_change(STOCKS.bench), trend=(self.ctx.get(sym) or {}).get("trend", 0),
            min_from_open=mins(now) - (9 * 60 + 30), earnings_days=earnings.days_to(sym, now), daytrades_left=left,
            target=extra.get("M")))

    # --- помощники для ботов ---
    def note(self, text: str) -> None:
        """Справка в группу — один раз в сутки UTC. 04.12 (Т-851): «рынок неспокоен — новых продаж нет» ушло в группу
        4 раза за час: память «уже сказал» жила в процессе, а сервер перезапускается до 6 раз в час. Теперь она на диске."""
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        f = self.state_dir / "notes_seen.json"
        if getattr(self, "_notes_day", None) != day:
            self._notes_day, self.notes_seen = day, set()
            if self.persist:
                try:
                    d = json.loads(f.read_text())
                    if d.get("day") == day:
                        self.notes_seen = set(d.get("texts") or [])
                except (OSError, ValueError, AttributeError):
                    pass
        if text in self.notes_seen:
            return
        self.notes_seen.add(text)
        self.events.append("ℹ️ " + text)
        if self.persist:
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps({"day": day, "texts": sorted(self.notes_seen)}, ensure_ascii=False))
            except OSError as e:
                print(f"notes_seen write failed: {e}", flush=True)

    def can_daytrade(self) -> bool:
        a = self.acct
        return a.get("pdt") or a.get("equity", 0) >= 25_000 or a.get("daytrades", 0) < 3

    def size(self, bot: Bot, sym: str, px: float, stop: float, usd: float | None, have: float = 0) -> float:
        """Сколько акций: риск до стопа ≤ 1% счёта бота (вся позиция с учётом уже купленного),
        не больше usd, плечо бота и 95% покупательной силы счёта."""
        s = self.sleeves[bot.name]
        E = s.equity(self.prices)
        risk_ps = abs(px - stop)
        if E <= 0 or px <= 0 or risk_ps <= 0:
            return 0
        q = self.risk_per_trade * E / risk_ps - abs(have)
        if usd is not None:
            q = min(q, usd / px)
        q = min(q, (bot.lev * E - s.exposure(self.prices)) / px)
        q = min(q, 0.95 * self.acct.get("buying_power", 0) / px)
        if bot.fractional:
            return max(math.floor(q * 1000) / 1000, 0.0)
        return max(int(q), 0)

    def _no_short_path(self) -> Path:
        return self.state_dir / "no_short.json"

    def _load_no_short(self) -> set[str]:
        try:
            return set(json.loads(self._no_short_path().read_text()))
        except (OSError, ValueError, TypeError):
            return set()

    def _save_no_short(self) -> None:
        if not self.persist:
            return
        try:
            self._no_short_path().write_text(json.dumps(sorted(self.no_short)))
        except OSError:
            pass

    def trade(self, bot: Bot, sym: str, dq: float, why: str, **extra) -> bool:
        dq = round(dq, 3)
        if dq == 0:
            return False
        s = self.sleeves[bot.name]
        opening = sym not in s.pos or (s.pos[sym]["qty"] > 0) == (dq > 0)
        if opening and (self.paused or s.paused):
            return False                                    # выходы не блокируются никогда, входы — на паузе
        now = self.clock.get("now") or datetime.now(timezone.utc).timestamp()
        decision = None
        if opening:                                         # мозг — только на вход; выходы он не трогает никогда
            decision = self.ask(bot, sym, dq, extra, now)
            if not decision.ok:
                self.note(f"{bot.label}: {sym} — " + decision.text().replace("\n", " "))
                return False
            if decision.mult < 1:
                q = abs(dq) * decision.mult
                q = math.floor(q * 1000) / 1000 if bot.fractional and dq > 0 else int(q)
                if q <= 0:
                    self.note(f"{bot.label}: {sym} — урезано до нуля ({decision.id})")
                    return False
                dq = q if dq > 0 else -q
        stock = not parse_occ(sym)
        if opening and stock and ("*" + sym in self.no_short or (dq < 0 and sym in self.no_short)):
            self.note(f"{bot.label}: {sym} — Alpaca не даёт эту сделку (постоянный отказ), пропуск")
            return False
        if stock and self.stops.enabled:                    # стоп-ордер у брокера снять до нашей заявки (stops.py)
            had = s.pos.get(sym, {}).get("qty", 0)
            try:
                self.stops.before_trade(sym)
            except Exception as e:  # noqa: BLE001 — выход всё равно пробуем: Alpaca сама не даст продать лишнее
                self.note(f"стоп-ордер {sym} не снялся перед заявкой: {type(e).__name__}: {str(e)[:100]}")
            q_now = s.pos.get(sym, {}).get("qty", 0)
            if q_now != had:                                # стоп у брокера успел сработать
                if opening:
                    if had:                                 # добор к позиции, которую уже закрыл стоп — не добираем
                        return False
                elif not q_now:
                    return True                             # позицию уже закрыл стоп брокера — второй продажи нет
                else:
                    dq = max(dq, -q_now) if q_now > 0 else min(dq, -q_now)
        if parse_occ(sym):                                  # опцион: dq в акциях (контракт = 100), лимитная заявка
            n, px = self.api.option_order(sym, int(round(dq / 100)), float(extra.pop("limit", self.prices.get(sym, 0))),
                                          bot.name)
            done = n * 100
        else:
            done, px = self.api.market_order(sym, dq, bot.name)
        if done == 0:
            self.events.append(f"⚠️ Акции · {bot.label}: заявка {sym} {dq:+g} не исполнена")
            if stock:
                self.stops.sync({sym})
            return False
        self._record(bot, sym, done, px, why, opening, decision, extra, now)
        if stock:
            self.stops.sync({sym})                          # стоп-ордер на новую позицию / остаток — сразу
            if opening and sym in s.pos and (t := self.stops.text(sym, bot.name)):
                self.events.append(f"Акции · {bot.label} · {sym}: {t}")
        return True

    def book_stop_fill(self, bot_name: str, sym: str, dq: float, px: float, why: str) -> None:
        """Исполнение стоп-ордера у брокера (не нашей рыночной заявкой): записать боту как обычное закрытие."""
        bot = next((b for b in self.bots if b.name == bot_name), None)
        s = self.sleeves.get(bot_name)
        p = s.pos.get(sym) if s else None
        if bot is None or not p:
            self.events.append(f"⚠️ Акции: стоп-ордер {sym} {dq:+g} по ${px:,.2f} исполнен, а позиции {bot_name} "
                               "уже нет — сверь счёт Alpaca")
            return
        dq = max(dq, -p["qty"]) if p["qty"] > 0 else min(dq, -p["qty"])
        now = self.clock.get("now") or datetime.now(timezone.utc).timestamp()
        self._record(bot, sym, round(dq, 6), px, why, False, None, {}, now)

    def _record(self, bot: Bot, sym: str, done: float, px: float, why: str, opening: bool, decision, extra: dict,
                now: float) -> None:
        s = self.sleeves[bot.name]
        prev = dict(s.pos.get(sym) or {})
        pnl = s.apply(sym, done, px)
        fill = {"time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "price": f"{px:.4f}",
                "usd": f"{abs(done) * px:.2f}", "fee": "0", "reason": why}
        if opening:
            fill["action"] = "открыта" if not prev else "добор"
        else:
            fill.update(action="закрыта" if sym not in s.pos else "частично", result_usd=f"{pnl:.2f}",
                        avg_entry=f"{prev.get('avg', 0):.4f}")
        fills = list(prev.get("fills", [])) + [fill]
        if sym in s.pos:
            s.pos[sym].update(extra)
            s.pos[sym]["fills"] = fills[-20:]
        self.prices[sym] = px
        side = ("купил" if done > 0 else "продал") if opening else ("закрыл лонг" if done < 0 else "закрыл шорт")
        if opening and done < 0:
            side = "шорт"
        msg = f"{'🟢' if opening else ('✅' if pnl > 0 else '🔴')} Акции · {bot.label}: {side} {abs(done):g} {sym} по ${px:,.2f}"
        if not opening:
            msg += f", итог {pnl:+,.2f}$"
        text = f"{msg}\n{why}"
        try:
            if opening and not prev:
                unit = float(extra["r"]) / px if extra.get("r") else (self.ctx.get(sym) or {}).get("atr_pct", 0.02)
                cx = {"trend": (self.ctx.get(sym) or {}).get("trend", 0), "sym_day": self.day_change(sym),
                      "bench_day": self.day_change(STOCKS.bench)}
                text += "\n" + decision.text() + "\n" + self.review.open(
                    bot.name, sym, 1 if done > 0 else -1, px, float(extra.get("stop") or extra.get("L") or 0), now,
                    decision, unit, target=extra.get("M"), ctx=cx, managed=bot.name not in BRAIN_CONTROL)
            elif opening and decision is not None:
                text += f"\n🧠 {decision.id}: {decision.verdict}"
            elif sym not in s.pos:
                text += self.review.close(bot.name, sym, fills, pnl, px, now, s.equity(self.prices) - pnl,
                                          sum(x.equity(self.prices) for x in self.sleeves.values()) - pnl)
        except Exception as e:  # noqa: BLE001 — разбор не должен мешать торговле
            print(f"stock desk error: {type(e).__name__}: {e}", flush=True)
        if sym not in s.pos and not opening and CHARTS:
            self.charts.append({"coin": sym, "fills": fills, "side": "шорт" if done > 0 else "лонг",
                                "stop": prev.get("stop"), "text": text,
                                "title": f"Акции · {bot.label} · {sym} {'шорт' if done > 0 else 'лонг'}"})
        else:
            self.events.append(text)
        self.journal(bot, sym, done, px, pnl, why)
        try:
            self.acct = self.api.account()
        except Exception:  # noqa: BLE001
            pass

    def journal(self, bot, sym, q, px, pnl, why) -> None:
        if not self.persist:
            return
        f = self.state_dir / "trades.csv"
        new = not f.exists()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with f.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "bot", "symbol", "qty", "price", "pnl", "reason"])
            w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), bot.name, sym, q, f"{px:.4f}",
                        f"{pnl:.2f}", why])

    # --- главный шаг, раз в минуту ---
    def total(self) -> float:
        return sum(s.equity(self.prices) for s in self.sleeves.values())

    def close_bot(self, bot: Bot, why: str) -> None:
        for sym, p in list(self.sleeves[bot.name].pos.items()):
            self.trade(bot, sym, -p["qty"], why)

    def _epoch_snap(self, now: float) -> None:
        from . import epoch
        if epoch.start_ts() is None or not self.persist:
            return
        try:
            d = epoch.read(self.state_dir)
            if d and d.get("epoch_ts") == epoch.start_ts():
                return
            acct = self.api.account()
            eq = float(acct.get("equity")) if acct.get("equity") is not None else None
            got = epoch.snap(self.state_dir, now, eq, {n: s.equity(self.prices) for n, s in self.sleeves.items()})
            if got:
                self.events.append(f"📍 Акции: отсечка новой версии, счёт ${eq or got['total']:,.0f} — результат считаем от него.")
        except Exception as e:  # noqa: BLE001 — снимок не должен останавливать торговлю
            print(f"stocks epoch: {type(e).__name__}: {e}", flush=True)

    def step(self, now: float | None = None) -> None:
        with self.lock:
            self.clock = self.api.clock()
            now = now or self.clock["now"]
            self._epoch_snap(now)                   # 04.12: отсечка новой версии (stocks/epoch.py), разово
            if not self.clock["open"]:
                self.stops.sync()                   # ночью: сработавшее записать, GTC проверить, DAY — на завтра
                self.after_close(now)
                self.save()
                return
            self.acct = self.api.account()
            syms = sorted(({x for b in self.bots for x in b.symbols} | {x for s in self.sleeves.values() for x in s.pos})
                          - {x for s in self.sleeves.values() for x in s.pos if parse_occ(x)})   # опционы — котировки отдельно
            self.prices.update(self.api.last_prices(syms))
            today = ny(now).strftime("%Y-%m-%d")
            if self.day != today:
                self.split()
                self.day, self.day_start = today, self.total()
                for sl in self.sleeves.values():
                    sl.day_eq = sl.equity(self.prices)
                self.load_context(syms + ["SPY"])
            self.stops.sync()                       # стоп-ордера у брокера: исполненные записать, пропавшие поставить
            # мозг ведёт каждую открытую позицию: его стоп (безубыток, скользящий) — команда, бот исполняет
            for o in self.review.track(self.prices, now):
                b = next((x for x in self.bots if x.name == o["bot"]), None)
                p = self.sleeves[o["bot"]].pos.get(o["symbol"]) if b else None
                if b and p:
                    self.trade(b, o["symbol"], -p["qty"], o["why"])
                elif b is None or p is None:
                    self.review.plans.pop(TradeReview.key(o["bot"], o["symbol"]), None)
            for b in self.bots:
                s = self.sleeves[b.name]
                E = s.equity(self.prices)
                s.peak = max(s.peak, E)
                if not s.paused and E <= s.peak * (1 - self.bot_stop_dd):
                    s.paused = f"просадка {E / s.peak - 1:.1%} от пика ${s.peak:,.0f}"
                    self.events.append(f"🛑 Акции · {b.label}: {s.paused}. Закрываю и ставлю на паузу, запуск вручную.")
                    self.close_bot(b, "тормоз бота −15%")
            if not self.paused and self.day_start and self.total() <= self.day_start * (1 - self.day_stop):
                self.paused = f"убыток дня {self.total() / self.day_start - 1:.1%}"
                self.events.append(f"🛑 Акции: {self.paused} по всем ботам. Закрываю всё, пауза до ручного запуска.")
                for b in self.bots:
                    self.close_bot(b, "дневной лимит −3%")
            for b in self.bots:
                try:
                    b.tick(self, now)
                except Exception as e:  # noqa: BLE001 — один бот не должен ронять остальных
                    sym, what = permanent_refusal(e)
                    if sym:                         # Т-824: не сбой, а свойство бумаги — запомнить и больше не слать
                        self.no_short.add(sym if what == "шорт" else "*" + sym)
                        self._save_no_short()
                        self.note(f"{b.label}: {sym} — у Alpaca нельзя: {what}. Больше не пробую")
                        continue
                    self.events.append(f"⚠️ Акции · {b.label}: ошибка {type(e).__name__}: {e}")
            self.stops.sync()                       # стоп сдвинулся (безубыток, скользящий) — ордер за ним
            self.save()

    def after_close(self, now: float) -> None:
        today = ny(now).strftime("%Y-%m-%d")
        if self.day == today and self.summary_day != today:
            self.summary_day = today
            self.events.append("📊 Акции: итог дня\n" + self.table())

    def resume(self, name: str = "") -> str:
        if not name:
            was, self.paused = self.paused, ""
            self.day_start = self.total()
            self.save()
            return "▶️ Акции снова работают." if was else "Акции и так работают."
        s = self.sleeves.get(name)
        if not s:
            return f"Бота {name} нет."
        was, s.paused = s.paused, ""
        s.peak = s.equity(self.prices)
        self.save()
        return f"▶️ {name} снова работает, просадка считается заново." if was else f"{name} и так работает."

    def roster_rows(self) -> list[dict]:
        """Для общей описи ботов (crypto/roster.py, /roster): каждый бот акций и звенья каркаса, которые у него работают."""
        out = []
        for b in self.bots:
            base = b.name.split("_")[0]
            s = self.sleeves.get(b.name)
            out.append({"bot": b.name, "name": b.label, "base": base,
                        "role": "эксперимент" if b.pilot else "боевой (бумага)", "owner": "Отдел акций",
                        "paused": bool(s and s.paused) or bool(self.paused), "desk": False, "brain": True,
                        "advice": False, "cooldown": True, "day_stop": True,
                        "protect": ["be_r", "trail_r"] if isinstance(b, ORBBot) else ["тень безубытка"],
                        "review": True, "influence": "свой счёт Alpaca (бумага)"})
        return out

    def table(self) -> str:
        rows = []
        for b in self.bots:
            s = self.sleeves.get(b.name)
            if not s:
                continue
            E = s.equity(self.prices)
            pos = ", ".join(f"{k} {p['qty']:+g}" for k, p in s.pos.items()) or "нет позиций"
            rows.append(f"{b.label}: ${E:,.0f} ({E / s.capital - 1:+.1%}), сделок {s.trades}, "
                        f"плюсовых {s.wins}{', ПАУЗА: ' + s.paused if s.paused else ''}; {pos}")
        head = f"Всего ${self.total():,.0f}" + (f", ПАУЗА: {self.paused}" if self.paused else "")
        plans = self.review.text_open() if self.review.plans else ""
        guard = self.stops.table()
        return (head + "\n" + "\n".join(rows) + (f"\n📋 Ведение позиций (мозг):\n{plans}" if plans else "")
                + (f"\n{guard}" if guard else ""))
