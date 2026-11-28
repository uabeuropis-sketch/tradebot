"""Четыре бота из исследования (/mnt/project-files/tradebot/research): грид 2%, медленный пробой,
безопасная лесенка, тренд EMA 4ч лонг/шорт. Каждый работает внутри своей полки капитала.

Внутри свечи цена идёт по пути open→low→high→close (растущая свеча) или open→high→low→close (падающая).
На минутных свечах это почти не влияет на результат; на часовых (бэктест) это осторожное допущение.
"""
from __future__ import annotations

from dataclasses import dataclass

from .market import Bar


@dataclass
class Ctx:
    account: object          # PaperAccount
    prices: dict             # coin -> последняя цена
    mult: float              # множитель размера (плечо с учётом тормоза)
    can_open: bool           # False на паузе: новые позиции не открываем, выходы работают
    now: int                 # unix-секунды


def path(bar: Bar):
    pts = [bar.open, bar.low, bar.high, bar.close] if bar.close >= bar.open else [bar.open, bar.high, bar.low, bar.close]
    return list(zip(pts[:-1], pts[1:]))


class Bot:
    name = "bot"

    def __init__(self, coins):
        self.coins = list(coins)
        self.st: dict = {c: {} for c in self.coins}

    def alloc(self, ctx: Ctx) -> float:
        eq = ctx.account.sleeves[self.name].equity(ctx.prices)
        return max(eq, 0.0) / len(self.coins)

    def on_bar(self, coin: str, bar: Bar, ctx: Ctx) -> None: ...

    def on_hour(self, coin: str, hist: list[Bar], ctx: Ctx) -> None: ...

    def close_all(self, ctx: Ctx, reason: str) -> None:
        for c in self.coins:
            if c in ctx.prices:
                ctx.account.close(self.name, c, ctx.prices[c], reason)
            self.st[c] = {}

    def to_dict(self):
        return self.st

    def load(self, d):
        for c in self.coins:
            if c in d:
                self.st[c] = d[c]


class GridBot(Bot):
    """Сетка 2%: покупка лота каждые −2%, продажа каждого лота на +2% от его цены. Только лонг."""
    name = "grid"

    def __init__(self, coins, step=0.02, levels=25):
        super().__init__(coins)
        self.step, self.levels = step, levels

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        acc = ctx.account
        if "nb" not in s:
            s.update(nb=bar.open * (1 - self.step), lots=[])
        lot_usd = self.alloc(ctx) * ctx.mult / self.levels
        for a, b in path(bar):
            if b < a:
                while ctx.can_open and s["nb"] >= b and len(s["lots"]) < self.levels and lot_usd > 1:
                    px = s["nb"]
                    q = lot_usd / px
                    acc.fill(self.name, coin, q, px, True,
                             f"сетка: цена {px:.6g} на шаг −{self.step:.0%} ниже, лот {len(s['lots']) + 1} из {self.levels}",
                             edge=self.step)
                    if acc.last_filled <= 0:
                        break                      # мозг отказал: ждём следующей свечи
                    s["lots"].append([px, acc.last_filled])
                    s["nb"] = px * (1 - self.step)
            else:
                keep = []
                for bp, q in s["lots"]:
                    tp = bp * (1 + self.step)
                    if tp <= b:
                        acc.fill(self.name, coin, -q, tp, True, "grid sell +2%")
                    else:
                        keep.append([bp, q])
                s["lots"] = keep
                if not keep:
                    s["nb"] = max(s["nb"], b * (1 - self.step))
                else:  # следующая покупка на шаг ниже самого низкого лота (как в исследовании)
                    s["nb"] = max(s["nb"], min(x[0] for x in keep) * (1 - self.step))


class BreakoutBot(Bot):
    """Медленный пробой: вход в лонг при пробое 5-дневного максимума, выход при пробое 2-дневного минимума."""
    name = "breakout"

    def __init__(self, coins, n_in=120, n_out=48):
        super().__init__(coins)
        self.n_in, self.n_out = n_in, n_out

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        if len(hist) >= self.n_in:
            s["hh"] = max(b.high for b in hist[-self.n_in:])
            s["ll"] = min(b.low for b in hist[-self.n_out:])

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if "hh" not in s:
            return
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        if q > 0 and bar.low < s["ll"]:
            acc.close(self.name, coin, min(s["ll"], bar.open), "breakout exit: 2-day low")
        elif q == 0 and ctx.can_open and bar.high > s["hh"]:
            px = max(s["hh"], bar.open)
            usd = self.alloc(ctx) * ctx.mult
            if usd > 1:
                acc.fill(self.name, coin, usd / px, px, False,
                         f"пробой: цена {px:.6g} выше максимума 5 дней {s['hh']:.6g}",
                         edge=max(s["hh"] - s["ll"], 0.0) / px)
                s["hh"] = float("inf")  # не входим повторно до пересчёта на закрытии часа


class LadderBot(Bot):
    """Безопасная лесенка: изолированно по монете, ≤5 доборов ×1.3 через 2.5%, тейк +0.8% от средней,
    стоп 6% ниже последнего добора, пауза монеты 48ч после стопа, вход только выше 50-дневной средней,
    общий номинал ≤ 3×equity×(плечо), дневной лимит потерь полки −5%."""
    name = "ladder"

    def __init__(self, coins, base=0.15, step=0.025, mult=1.3, nmax=5, tp=0.008, stop=0.06,
                 exp_cap=3.0, day_limit=0.05, cooldown_h=48, ma_hours=1200):
        super().__init__(coins)
        self.base, self.step, self.k_mult, self.nmax, self.tp, self.stop = base, step, mult, nmax, tp, stop
        self.exp_cap, self.day_limit, self.cool, self.ma_hours = exp_cap, day_limit, cooldown_h * 3600, ma_hours
        self.day = {"d": None, "start": None}

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        if len(hist) >= self.ma_hours:
            ma = sum(b.close for b in hist[-self.ma_hours:]) / self.ma_hours
            s["regime"] = hist[-1].close > ma
        else:
            s["regime"] = False

    def _day_ok(self, ctx):
        eq = ctx.account.sleeves[self.name].equity(ctx.prices)
        d = ctx.now // 86400
        if self.day["d"] != d:
            self.day = {"d": d, "start": eq}
        return eq >= self.day["start"] * (1 - self.day_limit)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        acc = ctx.account
        sl = acc.sleeves[self.name]
        p = sl.pos(coin)
        if p.qty == 0:
            s.pop("k", None)
            if not (ctx.can_open and s.get("regime") and ctx.now >= s.get("cool_until", 0) and self._day_ok(ctx)):
                s.pop("lim", None)
                return
            n0 = self.base * self.alloc(ctx) * ctx.mult
            if n0 <= 1 or sl.notional(ctx.prices) + n0 > self.exp_cap * ctx.mult * sl.equity(ctx.prices):
                s.pop("lim", None)
                return
            # v1.8: старт лимитной заявкой (мейкер) по цене закрытия прошлой минуты, а не по рынку.
            # Не исполнилась — переставляем на новую цену. Так вход дешевле в 2,5 раза и без проскальзывания.
            lim = s.get("lim")
            if not lim or bar.low > lim:
                s["lim"] = bar.close
                return
            px = lim
            s.pop("lim", None)
            acc.fill(self.name, coin, n0 / px, px, True,
                     f"лесенка: старт лимиткой, цена {px:.6g} выше 50-дневной средней", edge=self.tp)
            if acc.last_filled <= 0:
                return
            s.update(k=0, n0=acc.last_filled * px, next=px * (1 - self.step), last=px)
        for a, b in path(bar):
            if p.qty == 0:
                break
            if b < a:
                while s["k"] < self.nmax and not s.get("capped") and b <= s["next"]:
                    px = min(s["next"], a)       # если цена проскочила уровень, берём по рынку, а не по старому уровню
                    add = s["n0"] * self.k_mult ** (s["k"] + 1)
                    if sl.notional(ctx.prices) + add > self.exp_cap * ctx.mult * sl.equity(ctx.prices):
                        s["capped"] = True         # доборов больше не будет: стоп включается сразу
                        break
                    acc.fill(self.name, coin, add / px, px, True,
                             f"лесенка: добор {s['k'] + 1} из {self.nmax}, цена {px:.6g} на {self.step:.1%} ниже прошлой",
                             edge=self.tp + self.step)
                    if acc.last_filled <= 0:
                        s["capped"] = True         # мозг не дал добрать: стоп включается сразу
                        break
                    s["k"] += 1
                    s["last"] = px
                    s["next"] = px * (1 - self.step)
                stop_px = s["last"] * (1 - self.stop)
                if (s["k"] >= self.nmax or s.get("capped")) and b <= stop_px:
                    acc.close(self.name, coin, stop_px, f"лесенка: СТОП −{self.stop:.0%} от последнего добора")
                    s.clear()
                    s["cool_until"] = ctx.now + self.cool
                    break
            else:
                tp_px = p.avg * (1 + self.tp)
                if b >= tp_px:
                    acc.close(self.name, coin, tp_px, "ladder take +0.8%", maker=True)
                    cu = s.get("cool_until", 0)
                    regime = s.get("regime")
                    s.clear()
                    s.update(cool_until=cu, regime=regime)
                    break


class TrendBot(Bot):
    """Тренд EMA 20/50 на 4-часовых свечах, лонг и шорт, стоп 2 ATR от входа (до следующего разворота)."""
    name = "trend"

    def __init__(self, coins, fast=20, slow=50, atr_n=14, stop_atr=2.0, strong_atr=1.0, limit_wait=3600):
        super().__init__(coins)
        self.fast, self.slow, self.atr_n, self.stop_atr = fast, slow, atr_n, stop_atr
        self.strong_atr, self.limit_wait = strong_atr, limit_wait   # v1.8: когда входить по рынку; сколько ждать лимитку

    @staticmethod
    def _ema(xs, n):
        k = 2 / (n + 1)
        e = xs[0]
        for x in xs[1:]:
            e = x * k + e * (1 - k)
        return e

    def on_hour(self, coin, hist, ctx):
        if (hist[-1].t + 3600) % 14400:
            return  # пересчитываем только на закрытии 4-часовой свечи
        bars4 = []
        for i in range(len(hist) - 1, -1, -1):
            if hist[i].t % 14400 == 0 and i + 4 <= len(hist):
                chunk = hist[i:i + 4]
                bars4.append((max(b.high for b in chunk), min(b.low for b in chunk), chunk[-1].close))
        bars4.reverse()
        if len(bars4) < self.slow * 3:
            return
        closes = [b[2] for b in bars4[-self.slow * 6:]]
        sig = 1 if self._ema(closes, self.fast) > self._ema(closes, self.slow) else -1
        atr = sum(h - l for h, l, _ in bars4[-self.atr_n:]) / self.atr_n
        s = self.st[coin]
        acc = ctx.account
        px = hist[-1].close
        if s.get("sig") != sig:
            acc.close(self.name, coin, px, "trend reversal")
            s.pop("lim", None)
            s.pop("entry", None)
            s.update(sig=sig, stopped=False, atr=atr)
            if ctx.can_open:
                usd = self.alloc(ctx) * ctx.mult
                if usd > 1:
                    why = (f"тренд: EMA{self.fast} {'выше' if sig > 0 else 'ниже'} EMA{self.slow} на 4ч, "
                           f"{'лонг' if sig > 0 else 'шорт'}, стоп {self.stop_atr:g} ATR = {self.stop_atr * atr:.6g}")
                    edge = self.stop_atr * atr / px
                    move = (bars4[-1][2] - bars4[-2][2]) * sig if len(bars4) > 1 else 0.0
                    if move >= self.strong_atr * atr:
                        # сильное движение в нашу сторону: ждать отката дороже комиссии, входим по рынку сразу
                        entry = acc.fill(self.name, coin, sig * usd / px, px, False,
                                         why + f"; сильное движение {move / px:.1%} за 4ч, вход по рынку", edge=edge)
                        if acc.last_filled:
                            s["entry"] = entry
                    else:
                        # обычный сигнал: лимитная заявка по цене закрытия, ждём до часа, потом по рынку
                        s["lim"] = {"usd": usd, "px": px, "until": hist[-1].t + 3600 + self.limit_wait,
                                    "why": why, "edge": edge}
        else:
            s["atr"] = atr

    def _work_limit(self, coin, bar, ctx):
        s = self.st[coin]
        lim = s.get("lim")
        if not lim:
            return
        sig = s.get("sig", 0)
        touched = bar.high >= lim["px"] if sig < 0 else bar.low <= lim["px"]
        if not touched and bar.t + 60 < lim["until"]:
            return
        s.pop("lim")
        if not ctx.can_open:
            return
        px = lim["px"] if touched else bar.close
        why = lim["why"] + ("; лимитная заявка исполнена" if touched else "; лимитка не исполнилась за час, вход по рынку")
        entry = ctx.account.fill(self.name, coin, sig * lim["usd"] / px, px, touched, why, edge=lim["edge"])
        if ctx.account.last_filled:
            s["entry"] = entry

    def on_bar(self, coin, bar, ctx):
        self._work_limit(coin, bar, ctx)
        s = self.st[coin]
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        if not q or "entry" not in s:
            return
        d = self.stop_atr * s["atr"]
        if q > 0 and bar.low <= s["entry"] - d:
            acc.close(self.name, coin, min(bar.open, s["entry"] - d), "trend STOP")
            s["stopped"] = True
        elif q < 0 and bar.high >= s["entry"] + d:
            acc.close(self.name, coin, max(bar.open, s["entry"] + d), "trend STOP")
            s["stopped"] = True
