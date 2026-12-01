"""Капсула продажи опционов «Колесо» (01.12.2026, «да» Станислава на новые источники дохода; только бумага Alpaca).

Только с покрытием, без голых продаж:
  1. Пут с полным покрытием кэшем: продаём пут 7–16 дней, дельта 0.20–0.30 (вероятность назначения ~20–30%),
     на страйк × 100 держим деньги капсулы. Получаем премию.
  2. Если пут назначили (купили 100 акций по страйку) — продаём на них покрытый колл 7–16 дней, дельта 0.20–0.30,
     страйк не ниже нашей цены покупки. Отозвали акции — круг начинается заново.
Инструкция мозгу (она же правила капсулы):
  • входить только при спокойном рынке: реализованная волатильность SPY за 20 дней ≤ 21% годовых
    (≈ VIX ниже 25 — индекс VIX в бесплатных данных Alpaca не приходит, это честная замена);
  • не продавать, если отчётность компании выпадает до экспирации (+1 день): earnings.py;
  • стоп (золотое правило): опцион подорожал до 3× премии → откупаем; акции капсулы ниже цены покупки на 15% →
    откупаем колл и продаём акции;
  • фиксация: опцион подешевел до 50% премии → откупаем, премия заработана;
  • цена дошла до страйка пута раньше чем за 3 дня до экспирации → откупаем (на следующем шаге — новый пут дальше);
  • признак поломки: убыток капсулы за месяц больше собранных за месяц премий → капсула на паузу (запуск вручную).
Свой лимит: свой виртуальный счёт; сумма страйков проданных путов × 100 + акции ≤ счёта капсулы (без плеча).
Каждая продажа проходит мозг-привратник (номер решения), каждая закрытая позиция — разбор и цена ошибки.
"""
from __future__ import annotations

from datetime import date, datetime

from . import earnings
from .api import parse_occ
from .engine import NY, Bot, _closes, ny

WHEEL_UNIVERSE = ["XLF", "KO", "PFE", "BAC", "T", "CSCO", "INTC", "F", "XLE", "IWM", "SLV", "VZ", "WFC", "KRE"]
CALM_RV = 0.21
DELTA_MIN, DELTA_MAX, DTE_MIN, DTE_MAX = 0.20, 0.30, 7, 16
TP, STOP_X, STOCK_STOP = 0.5, 3.0, 0.15
MAX_POS, MIN_BID = 4, 0.10


def realized_vol(closes: list[float], n: int = 20) -> float | None:
    if len(closes) <= n:
        return None
    r = [b / a - 1 for a, b in zip(closes[-n - 1:], closes[-n:])]
    m = sum(r) / n
    return (sum((x - m) ** 2 for x in r) / (n - 1)) ** 0.5 * 252 ** 0.5


def _dte(exp: str, today: date) -> int:
    return (date.fromisoformat(exp) - today).days


class WheelBot(Bot):
    every_s = 300
    pilot = True

    def __init__(self, name="opt_wheel", label="Продажа опционов (колесо)", lev=1.0, symbols=None):
        super().__init__(name, label, 1.0)                    # без плеча: всё покрыто деньгами капсулы
        self.symbols = list(symbols or WHEEL_UNIVERSE)
        self.last_t = 0.0
        self.rested: dict[str, str] = {}                     # бумага → день, когда закрыли по ней опцион (до завтра не трогаем)
        self.calm_day, self.calm, self.rv = "", False, None
        self.month, self.month_prem, self.month_pnl = "", 0.0, 0.0

    def state(self) -> dict:
        return {"month": self.month, "month_prem": self.month_prem, "month_start": getattr(self, "month_start", 0.0)}

    def restore(self, d: dict) -> None:
        self.month, self.month_prem, self.month_start = d.get("month", ""), d.get("month_prem", 0.0), d.get("month_start", 0.0)

    # ---------- помощники ----------
    def _book(self, eng, sym, dq, px, why):
        """Учёт без заявки: экспирация, назначение, отзыв акций (это делает биржа, не мы)."""
        s = eng.sleeves[self.name]
        prev = dict(s.pos.get(sym) or {})
        pnl = s.apply(sym, dq, px)
        eng.journal(self, sym, dq, px, pnl, why)
        msg = f"{'✅' if pnl > 0 else ('🔴' if pnl < 0 else 'ℹ️')} Акции · {self.label}: {why}" + (f", итог {pnl:+,.2f}$" if pnl else "")
        if sym not in s.pos and prev:
            try:
                msg += eng.review.close(self.name, sym, list(prev.get("fills", [])) + [
                    {"time_utc": datetime.now().astimezone().isoformat(timespec="seconds"), "price": f"{px:.4f}",
                     "usd": f"{abs(dq) * px:.2f}", "action": "закрыта", "reason": why}], pnl, px,
                    eng.clock.get("now") or 0, s.equity(eng.prices) - pnl, eng.total() - pnl)
            except Exception as e:  # noqa: BLE001
                print(f"wheel review: {type(e).__name__}: {e}", flush=True)
        eng.events.append(msg)
        return pnl

    def _calm(self, eng, today):
        if self.calm_day == today:
            return self.calm
        self.calm_day = today
        bars = eng.api.daily_bars(["SPY"], days=60).get("SPY", [])
        self.rv = realized_vol(_closes([b for b in bars if ny(b[0]).strftime("%Y-%m-%d") < today]))
        self.calm = self.rv is not None and self.rv <= CALM_RV
        if not self.calm:
            eng.note(f"{self.label}: рынок неспокоен (волатильность SPY {self.rv or 0:.0%} > {CALM_RV:.0%}) — новых продаж нет")
        return self.calm

    def _pick(self, chain, kind, min_strike=0.0):
        best = None
        for o in chain:
            d = abs(o.get("delta") or 0)
            if (o["kind"] != kind or not (DELTA_MIN <= d <= DELTA_MAX) or o["bid"] < MIN_BID
                    or o["strike"] < min_strike):
                continue
            if best is None or abs(d - 0.25) < abs(abs(best["delta"]) - 0.25):
                best = o
        return best

    def _sell(self, eng, o, why, now, today):
        mid = round((o["bid"] + o["ask"]) / 2, 2)
        eng.prices[o["symbol"]] = mid
        stop = round(mid * STOP_X, 2)
        ok = eng.trade(self, o["symbol"], -100, why, limit=mid, stop=stop, r=mid * 0.5, premium=mid,
                       strike=o["strike"], exp=o["exp"], kind=o["kind"], underlying=parse_occ(o["symbol"])["underlying"])
        if ok:
            p = eng.sleeves[self.name].pos.get(o["symbol"]) or {}
            self.month_prem += abs(p.get("qty", 0)) * p.get("avg", mid)
        return ok

    # ---------- шаг ----------
    def tick(self, eng, now):
        m = ny(now).hour * 60 + ny(now).minute
        if not (10 * 60 <= m <= 15 * 60 + 45) or now - self.last_t < self.every_s:
            return
        self.last_t = now
        today_d = ny(now).date()
        today = today_d.isoformat()
        s = eng.sleeves[self.name]
        if self.month != today[:7]:
            self.month, self.month_prem, self.month_pnl = today[:7], 0.0, 0.0
            self.month_start = s.realized
        self.month_pnl = s.realized - getattr(self, "month_start", s.realized)
        opts = {k: p for k, p in s.pos.items() if parse_occ(k)}
        # 1) котировки опционов
        if opts:
            for k, (b, a) in eng.api.option_quotes(list(opts)).items():
                if a > 0:
                    eng.prices[k] = (b + a) / 2
        # 2) экспирация, назначение, отзыв
        broker = eng.api.positions()
        mine = {}
        for sl in eng.sleeves.values():
            for k, p in sl.pos.items():
                if not parse_occ(k):
                    mine[k] = mine.get(k, 0) + p["qty"]
        for k, p in list(opts.items()):
            o = parse_occ(k)
            if o["exp"] >= today or k in broker:
                continue
            n = round(abs(p["qty"]) / 100)
            extra = broker.get(o["underlying"], 0) - mine.get(o["underlying"], 0)
            self._book(eng, k, -p["qty"], 0.0, f"{k}: экспирация, премия наша")
            if o["kind"] == "put" and extra >= 100 * n - 1e-6:
                self._book(eng, o["underlying"], 100 * n, o["strike"], f"назначение пута: купили {100 * n} {o['underlying']} по ${o['strike']:.2f}")
                s.pos[o["underlying"]].update(stop=o["strike"] * (1 - STOCK_STOP))
            elif o["kind"] == "call" and extra <= -100 * n + 1e-6 and s.pos.get(o["underlying"]):
                self._book(eng, o["underlying"], -100 * n, o["strike"], f"колл исполнен: акции {o['underlying']} отозваны по ${o['strike']:.2f}")
        opts = {k: p for k, p in s.pos.items() if parse_occ(k)}
        # 3) ведение проданных опционов
        for k, p in opts.items():
            o, c = parse_occ(k), eng.prices.get(k)
            if not c:
                continue
            prem = p.get("premium") or p["avg"]
            u = eng.prices.get(o["underlying"])
            self.rested.setdefault(o["underlying"], "")
            if c <= prem * TP:
                eng.trade(self, k, -p["qty"], f"опцион подешевел до {c / prem:.0%} премии — фиксирую", limit=round(c + 0.01, 2))
            elif c >= prem * STOP_X:
                eng.trade(self, k, -p["qty"], f"стоп: опцион вырос до {c / prem:.1f}× премии", limit=round(c * 1.05, 2))
            elif o["kind"] == "put" and u and u <= o["strike"] and _dte(o["exp"], today_d) > 3:
                eng.trade(self, k, -p["qty"], f"{o['underlying']} ${u:.2f} дошла до страйка ${o['strike']:.2f} за "
                          f"{_dte(o['exp'], today_d)} дн. до экспирации — откупаю", limit=round(c * 1.05, 2))
        for k in opts:
            if k not in s.pos:                                  # закрыли сегодня — новая продажа только завтра
                self.rested[parse_occ(k)["underlying"]] = today
        # 4) акции капсулы: стоп и покрытые коллы
        calls_on = {parse_occ(k)["underlying"] for k in s.pos if parse_occ(k) and parse_occ(k)["kind"] == "call"}
        for sym, p in list(s.pos.items()):
            if parse_occ(sym):
                continue
            c = eng.prices.get(sym)
            if c and c <= p["avg"] * (1 - STOCK_STOP):
                for k in [k for k in s.pos if parse_occ(k) and parse_occ(k)["underlying"] == sym]:
                    eng.trade(self, k, -s.pos[k]["qty"], "стоп акций: откупаю колл", limit=round(eng.prices.get(k, 0) * 1.1 + 0.05, 2))
                eng.trade(self, sym, -p["qty"], f"стоп: {sym} на {c / p['avg'] - 1:.0%} ниже цены покупки")
            elif sym not in calls_on and p["qty"] >= 100 and self._calm(eng, today):
                ed = earnings.days_to(sym, now)
                chain = eng.api.option_chain(sym, "call", DTE_MIN, DTE_MAX)
                o = self._pick(chain, "call", min_strike=p["avg"])
                if o and (ed is None or ed > _dte(o["exp"], today_d) + 1):
                    self._sell(eng, o, f"покрытый колл на {sym}: страйк ${o['strike']:.2f}, {o['exp']}, дельта {o['delta']:.2f}", now, today)
        # 5) признак поломки
        if not s.paused and self.month_prem > 0 and self.month_pnl < -self.month_prem:
            s.paused = f"убыток месяца {self.month_pnl:+,.0f}$ больше премий {self.month_prem:,.0f}$"
            eng.events.append(f"🛑 Акции · {self.label}: {s.paused}. Капсула на паузе, запуск вручную.")
        # 6) новые путы
        if s.paused or eng.paused or not self._calm(eng, today):
            return
        held = {parse_occ(k)["underlying"] if parse_occ(k) else k for k in s.pos}
        if len(held) >= MAX_POS:
            return
        E = s.equity(eng.prices)
        used = sum(parse_occ(k)["strike"] * abs(p["qty"]) for k, p in s.pos.items()
                   if parse_occ(k) and parse_occ(k)["kind"] == "put")
        used += sum(abs(p["qty"]) * eng.prices.get(k, p["avg"]) for k, p in s.pos.items() if not parse_occ(k))
        free = E - used
        for u in self.symbols:
            if u in held or len(held) >= MAX_POS or self.rested.get(u) == today:
                continue
            px = eng.prices.get(u)
            if not px or px * 100 * 0.95 > free:
                continue
            chain = eng.api.option_chain(u, "put", DTE_MIN, DTE_MAX)
            o = self._pick(chain, "put")
            if not o or o["strike"] * 100 > free:
                continue
            ed = earnings.days_to(u, now)
            if ed is not None and ed <= _dte(o["exp"], today_d) + 1:
                eng.note(f"{self.label}: {u} — отчётность до экспирации, пут не продаю")
                continue
            if self._sell(eng, o, f"пут с покрытием: {u} страйк ${o['strike']:.2f}, {o['exp']}, дельта {o['delta']:.2f}, "
                          f"залог ${o['strike'] * 100:,.0f}; волатильность SPY {self.rv:.0%}", now, today):
                held.add(u)
                free -= o["strike"] * 100
