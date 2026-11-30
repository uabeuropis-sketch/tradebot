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
import threading
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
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


def default_bots() -> list[Bot]:
    return [SideAvgBot("sideavg_2x", "Усреднение 2x", 2.0), SideAvgBot("sideavg_1x", "Усреднение 1x", 1.0),
            ORBBot("orb_4x", "Пробой утра 4x", 4.0), ORBBot("orb_2x", "Пробой утра 2x", 2.0)]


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
        self.paused = ""
        self.summary_day = ""
        self.lock = threading.Lock()

    # --- состояние ---
    @property
    def path(self) -> Path:
        return self.state_dir / "state.json"

    def start(self) -> str:
        self.acct = self.api.account()
        loaded = self.load()
        self.split()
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
        if self.sleeves and flat and eq > 0 and abs(cap / eq - 1) > 0.10:
            self.events.append(f"ℹ️ Акции: счёт Alpaca теперь ${eq:,.0f} (у ботов было ${cap:,.0f}), позиций нет, делю заново.")
            self.sleeves = {}
        share = 1.0 / max(len(self.bots), 1)
        for b in self.bots:
            if b.name not in self.sleeves:
                self.sleeves[b.name] = Sleeve(round(eq * share, 2))

    def to_dict(self) -> dict:
        return {"sleeves": {k: s.to_dict() for k, s in self.sleeves.items()}, "day": self.day,
                "day_start": self.day_start, "paused": self.paused, "summary_day": self.summary_day,
                "bot_day": {b.name: b.day for b in self.bots},
                "orb": {b.name: {"ranges": b.ranges, "done": sorted(b.done)} for b in self.bots if isinstance(b, ORBBot)},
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
        self.paused, self.summary_day = d.get("paused", ""), d.get("summary_day", "")
        for b in self.bots:
            b.day = d.get("bot_day", {}).get(b.name, "")
            if isinstance(b, ORBBot) and b.name in d.get("orb", {}):
                o = d["orb"][b.name]
                b.ranges = {k: tuple(v) for k, v in o.get("ranges", {}).items()}
                b.done = set(o.get("done", []))
        return True

    def reconcile(self) -> None:
        """Сумма позиций ботов должна совпадать со счётом Alpaca. Расхождение не правим сами, а сообщаем."""
        want: dict[str, float] = {}
        for s in self.sleeves.values():
            for sym, p in s.pos.items():
                want[sym] = want.get(sym, 0) + p["qty"]
        have = self.api.positions()
        diff = {k: (want.get(k, 0), have.get(k, 0)) for k in set(want) | set(have) if abs(want.get(k, 0) - have.get(k, 0)) > 1e-6}
        if diff:
            self.events.append("⚠️ Акции: позиции ботов не совпадают со счётом Alpaca: " +
                               ", ".join(f"{k} у ботов {w:g}, на счёте {h:g}" for k, (w, h) in sorted(diff.items())))

    # --- помощники для ботов ---
    def note(self, text: str) -> None:
        if text not in self.notes_seen:
            self.notes_seen.add(text)
            self.events.append("ℹ️ " + text)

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

    def trade(self, bot: Bot, sym: str, dq: float, why: str, **extra) -> bool:
        dq = round(dq, 3)
        if dq == 0:
            return False
        s = self.sleeves[bot.name]
        opening = sym not in s.pos or (s.pos[sym]["qty"] > 0) == (dq > 0)
        if opening and (self.paused or s.paused):
            return False                                    # выходы не блокируются никогда, входы — на паузе
        done, px = self.api.market_order(sym, dq, bot.name)
        if done == 0:
            self.events.append(f"⚠️ Акции · {bot.label}: заявка {sym} {dq:+g} не исполнена")
            return False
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
        return True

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

    def step(self, now: float | None = None) -> None:
        with self.lock:
            self.clock = self.api.clock()
            now = now or self.clock["now"]
            if not self.clock["open"]:
                self.after_close(now)
                self.save()
                return
            self.acct = self.api.account()
            syms = sorted({x for b in self.bots for x in b.symbols} | {x for s in self.sleeves.values() for x in s.pos})
            self.prices.update(self.api.last_prices(syms))
            today = ny(now).strftime("%Y-%m-%d")
            if self.day != today:
                self.split()
                self.day, self.day_start = today, self.total()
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
                    self.events.append(f"⚠️ Акции · {b.label}: ошибка {type(e).__name__}: {e}")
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
        return head + "\n" + "\n".join(rows)
