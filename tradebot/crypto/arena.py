"""Арена агрессивных ботов (идея 28.11.2026): каждый бот торгует на СВОЁМ бумажном счёте $10 000,
мозг одобряет каждую сделку, раз в неделю таблица «кто лучше». Основной портфель (4 бота) не трогается.

Принцип агрессии: большое движение берём плечом, но риск сделки ограничен стопом.
Размер позиции = риск_на_сделку × счёт / расстояние_до_стопа (не больше плеча × доля монеты).

Боты:
- pyramid  «Пирамида»: пробой 10-дневного диапазона по режиму рынка, докупка на каждом +1 ATR в плюсе (до 4 частей),
            общий стоп подтягивается за последней докупкой и никогда не отпускается.
- fastbo   «Быстрый пробой»: узкий 8-часовой коридор (≤ 4%), вход на пробое в любую сторону, стоп за серединой
            коридора, тейк 2 риска, после +1 риска стоп в безубыток; 3 стопа подряд → пауза монеты до конца суток.
- dca      «DCA-лесенка»: агрессивное усреднение (до 6 доборов ×1.5 через 1.5%), только по режиму рынка,
            общий стоп серии 6% за последним добором, стоп по времени 48 ч.
- flush    «Пролив»: цена за час ушла на ≥ 4% от экстремума → ставим на отскок, стоп за экстремумом +1%,
            тейк — возврат половины движения, стоп по времени 12 ч.
- coin     «Монетка» (контроль): направление случайное (по хэшу монеты и часа, воспроизводимо), те же стопы/тейки
            в ATR, что у сильных ботов. Бот, который за месяц не обогнал монетку, преимущества не имеет.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import replace

from .config import CryptoConfig
from .engine import NAMES, Engine
from .market import Bar
from .strategies import BREADTH, Bot, BreakoutBot, Ctx, GridBot, LadderBot, TrendBot, market_regime, path

ARENA_NAMES = {"pyramid": "Пирамида", "fastbo": "Быстрый пробой", "dca": "DCA-лесенка",
               "flush": "Пролив", "coin": "Монетка (контроль)", "pairs": "Пары (рыночно-нейтральные)"}


def atr4(hist: list[Bar], n: int = 14) -> float:
    """ATR по 4-часовым блокам последних часов (без пропусков считаем по 4 часа подряд)."""
    k = 4 * n
    if len(hist) < k:
        return 0.0
    hs = hist[-k:]
    rng = [max(b.high for b in hs[i:i + 4]) - min(b.low for b in hs[i:i + 4]) for i in range(0, k, 4)]
    return sum(rng) / n


class RiskBot(Bot):
    """Общая часть ботов арены: размер по риску, учёт стопа/тейка, безубыток, пауза после серии стопов."""
    risk = 0.01           # доля счёта бота, которую теряем, если сработал стоп
    # Защита прибыли (28.11.2026, просьба Станислава «фиксация прибыли должна быть всегда»), по умолчанию выкл.,
    # включается в тенях: trail_r — трейлинг-стоп на столько рисков за лучшей ценой (после хода на trail_r рисков);
    # stall_h — закрыть с прибылью, если нового экстремума нет stall_h часов и прибыль ≥ stall_min_r рисков.
    trail_r = 0.0
    stall_h = 0.0
    stall_min_r = 1.0
    # max_side_open — не больше стольких открытых позиций бота в одну сторону (0 = без ограничения).
    # 29.11: быстрый пробой и пробой 48/24 зашортили 10 монет в один час и все 10 вышли по стопу — это одна ставка ×10.
    max_side_open = 0

    def size_usd(self, ctx: Ctx, px: float, stop_px: float) -> float:
        eq = max(ctx.account.sleeves[self.name].equity(ctx.prices), 0.0)
        dist = abs(px - stop_px) / px
        if dist <= 0:
            return 0.0
        return min(self.risk * getattr(self, "risk_mult", 1.0) * eq / dist, self.alloc(ctx) * ctx.mult)

    def enter(self, coin, d, px, stop_px, take_px, ctx, why, maker=False, **extra):
        if self.max_side_open:
            same = sum(1 for p in ctx.account.sleeves[self.name].positions.values() if p.qty * d > 0)
            if same >= self.max_side_open:
                return False
        usd = self.size_usd(ctx, px, stop_px)
        if usd <= 5:
            return False
        acc = ctx.account
        fill = acc.fill(self.name, coin, d * usd / px, px, maker,
                        f"{why}; стоп {stop_px:.6g}, цель {take_px:.6g}, риск {self.risk:.0%} счёта",
                        edge=abs(take_px - px) / px)
        if not acc.last_filled:
            return False
        s = self.st[coin]
        s.update(d=d, entry=fill, stop=stop_px, take=take_px, t0=ctx.now, r=abs(fill - stop_px), best=fill, tbest=ctx.now,
                 **extra)
        return True

    def manage(self, coin, bar, ctx, be_r: float = 0.0) -> None:
        """Стоп/тейк внутри свечи (путь open→экстремумы→close, худший порядок для нас)."""
        s = self.st[coin]
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        if not q:
            if "entry" in s:
                self._flat(coin)
            return
        d = 1 if q > 0 else -1
        for a, b in path(bar):
            if (b < a) if d > 0 else (b > a):            # против нас
                if (b <= s["stop"]) if d > 0 else (b >= s["stop"]):
                    px = min(s["stop"], a) if d > 0 else max(s["stop"], a)
                    acc.close(self.name, coin, px, f"{ARENA_NAMES[self.name]}: СТОП" + (" (безубыток)" if s.get("be") else ""))
                    self._after_stop(coin, ctx, be=s.get("be", False))
                    return
            else:
                if s.get("take") and ((b >= s["take"]) if d > 0 else (b <= s["take"])):
                    acc.close(self.name, coin, s["take"], f"{ARENA_NAMES[self.name]}: ТЕЙК", maker=True)
                    self.st[coin] = {k: v for k, v in s.items() if k in ("losses", "cool_until", "day")}
                    self.st[coin]["losses"] = 0
                    return
                # 30.11: ход считаем только в нашу сторону (раньше abs: цена у стопа «против нас» тоже включала безубыток)
                if be_r and not s.get("be") and d * (b - s["entry"]) >= be_r * s["r"]:
                    s["be"] = True
                    s["stop"] = s["entry"] * (1 + d * 0.002)   # безубыток + комиссии
                best = s.get("best", s["entry"])
                if (b > best) if d > 0 else (b < best):        # новый лучший уровень в нашу сторону
                    s["best"], s["tbest"] = b, ctx.now
                    if self.trail_r and abs(b - s["entry"]) >= self.trail_r * s["r"]:
                        # трейлинг: стоп идёт за лучшей ценой на trail_r рисков и назад не отпускается
                        trail = b - d * self.trail_r * s["r"]
                        if (trail > s["stop"]) if d > 0 else (trail < s["stop"]):
                            s["stop"], s["trailing"] = trail, True
        # «движение остановилось»: в плюсе не меньше stall_min_r рисков, а нового экстремума нет stall_h часов
        if self.stall_h and s.get("tbest") and ctx.now - s["tbest"] >= self.stall_h * 3600:
            gain = (bar.close - s["entry"]) * d
            if gain >= self.stall_min_r * s["r"]:
                acc.close(self.name, coin, bar.close,
                          f"{ARENA_NAMES[self.name]}: фиксирую прибыль, движение остановилось "
                          f"{self.stall_h:g} ч (+{gain / s['r']:.1f} риска)", maker=False)
                self.st[coin] = {k: v for k, v in s.items() if k in ("losses", "cool_until", "day")}
                self.st[coin]["losses"] = 0

    def _flat(self, coin):
        s = self.st[coin]
        self.st[coin] = {k: v for k, v in s.items() if k in ("losses", "cool_until", "day")}

    def _after_stop(self, coin, ctx, be=False):
        s = self.st[coin]
        losses = 0 if be else s.get("losses", 0) + 1
        keep = {k: v for k, v in s.items() if k in ("cool_until",)}
        keep["losses"] = losses
        self.st[coin] = keep
        self.on_stop(coin, ctx, losses)

    def on_stop(self, coin, ctx, losses): ...

    def time_stop(self, coin, ctx, hours: float, px: float) -> bool:
        s = self.st[coin]
        if "t0" in s and ctx.account.sleeves[self.name].pos(coin).qty and ctx.now - s["t0"] >= hours * 3600:
            ctx.account.close(self.name, coin, px, f"{ARENA_NAMES[self.name]}: стоп по времени {hours:g} ч")
            self._flat(coin)
            return True
        return False


class PyramidBot(RiskBot):
    name = "pyramid"

    def __init__(self, coins, n=240, stop_atr=2.0, add_atr=1.0, units=4, risk=0.01):
        super().__init__(coins)
        self.n, self.stop_atr, self.add_atr, self.units, self.risk = n, stop_atr, add_atr, units, risk

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        if len(hist) < max(self.n, 1368):
            return
        s["hh"] = max(b.high for b in hist[-self.n:])
        s["ll"] = min(b.low for b in hist[-self.n:])
        s["atr"] = atr4(hist)
        s["reg"] = market_regime(hist)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if "atr" not in s or not s["atr"]:
            return
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        if q:
            d = 1 if q > 0 else -1
            nxt = s["last"] + d * self.add_atr * s["atr"]
            if s["n"] < self.units and ctx.can_open and ((bar.high >= nxt) if d > 0 else (bar.low <= nxt)):
                px = max(nxt, bar.open) if d > 0 else min(nxt, bar.open)
                new_stop = px - d * self.stop_atr * s["atr"]
                usd = min(self.size_usd(ctx, px, new_stop), self.alloc(ctx) * ctx.mult - abs(q) * px)
                if usd > 5:
                    acc.fill(self.name, coin, d * usd / px, px, False,
                             f"пирамида: докупка {s['n'] + 1} из {self.units}, позиция в плюсе на "
                             f"{self.add_atr:g} ATR, общий стоп подтянут до {new_stop:.6g}", edge=self.stop_atr * s["atr"] / px)
                    if acc.last_filled:
                        s["n"] += 1
                s["last"] = px
                s["stop"] = max(s["stop"], new_stop) if d > 0 else min(s["stop"], new_stop)
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        if not ctx.can_open:
            return
        reg = s.get("reg", 0)
        if reg > 0 and bar.high > s["hh"]:
            d, px = 1, max(s["hh"], bar.open)
        elif reg < 0 and bar.low < s["ll"]:
            d, px = -1, min(s["ll"], bar.open)
        else:
            return
        stop = px - d * self.stop_atr * s["atr"]
        why = f"пирамида: пробой 10-дневного {'максимума' if d > 0 else 'минимума'}, рынок {'растёт' if d > 0 else 'падает'}"
        if self.enter(coin, d, px, stop, 0.0, ctx, why, n=1, last=px):
            s["take"] = 0.0
        s["hh"], s["ll"] = float("inf"), 0.0      # повторный вход только после пересчёта на закрытии часа


class FastBreakoutBot(RiskBot):
    name = "fastbo"

    def __init__(self, coins, n=8, max_width=0.05, min_width=0.015, take_r=2.0, max_losses=3, risk=0.01, with_regime=True,
                 btc_gate=0):
        super().__init__(coins)
        self.with_regime = with_regime
        # 30.11 (разбор): btc_gate=−1 — входить только когда режим BTC «падает» и только в его сторону (шорт).
        # Тренажёр: быстрый пробой в плюсе лишь в режиме «BTC падает / шорт по тренду» (+0.11R, n 618).
        self.btc_gate = btc_gate
        self.n, self.max_w, self.min_w, self.take_r, self.max_losses, self.risk = n, max_width, min_width, take_r, max_losses, risk

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        if len(hist) < self.n:
            return
        hs = hist[-self.n:]
        hi, lo = max(b.high for b in hs), min(b.low for b in hs)
        mid = (hi + lo) / 2
        w = (hi - lo) / mid
        s["box"] = [hi, lo] if self.min_w <= w <= self.max_w else None
        s["reg"] = market_regime(hist) if self.with_regime else 0
        if self.btc_gate and coin == "BTC":
            self.btc_reg = market_regime(hist)        # режим BTC для всех монет бота (запаздывает не больше часа)
        day = ctx.now // 86400
        if s.get("day") != day:
            s["day"], s["losses"] = day, 0

    def on_stop(self, coin, ctx, losses):
        if losses >= self.max_losses:
            self.st[coin]["cool_until"] = (ctx.now // 86400 + 1) * 86400

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            self.manage(coin, bar, ctx, be_r=1.0)
            return
        if "entry" in s:
            self._flat(coin)
        box = s.get("box")
        if not box or not ctx.can_open or ctx.now < s.get("cool_until", 0):
            return
        hi, lo = box
        mid = (hi + lo) / 2
        reg = s.get("reg", 0)
        if self.btc_gate and getattr(self, "btc_reg", 0) * self.btc_gate <= 0:
            return                                   # BTC не в нужном режиме — новых входов нет
        if bar.high > hi and (reg >= 0 or not self.with_regime) and self.btc_gate >= 0:
            d, px = 1, max(hi, bar.open)
        elif bar.low < lo and (reg <= 0 or not self.with_regime) and self.btc_gate <= 0:
            d, px = -1, min(lo, bar.open)
        else:
            return
        stop = mid
        take = px + d * self.take_r * abs(px - stop)
        self.enter(coin, d, px, stop, take, ctx,
                   f"быстрый пробой {'вверх' if d > 0 else 'вниз'}: узкий коридор 8 ч "
                   f"{lo:.6g}–{hi:.6g} ({(hi - lo) / mid:.1%})")
        s["box"] = None


class DCABot(LadderBot):
    """Агрессивная лесенка: больше доборов, крупнее множитель, плюс стоп по времени. Защиты лесенки остаются."""
    name = "dca"

    def __init__(self, coins, hours=48.0, **kw):
        kw = {"base": 0.08, "step": 0.015, "mult": 1.5, "nmax": 6, "tp": 0.01, "stop": 0.06, **kw}
        super().__init__(coins, **kw)
        self.hours = hours

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if q and "t0" not in s:
            s["t0"] = ctx.now
        if q and ctx.now - s["t0"] >= self.hours * 3600:
            ctx.account.close(self.name, coin, bar.close, f"DCA-лесенка: стоп по времени {self.hours:g} ч")
            cu, reg, dr = s.get("cool_until", 0), s.get("regime"), s.get("dir")
            s.clear()
            s.update(cool_until=max(cu, ctx.now + self.cool), regime=reg, dir=dr)
            return
        super().on_bar(coin, bar, ctx)
        if not ctx.account.sleeves[self.name].pos(coin).qty:
            s.pop("t0", None)


class FlushBot(RiskBot):
    name = "flush"

    def __init__(self, coins, move=0.04, window=3600, hours=12.0, retrace=0.5, risk=0.01):
        super().__init__(coins)
        self.move, self.window, self.hours, self.retrace, self.risk = move, window, hours, retrace, risk

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        w = s.setdefault("w", [])
        w.append([bar.t, bar.high, bar.low])
        while w and w[0][0] <= bar.t - self.window:
            w.pop(0)
        if ctx.account.sleeves[self.name].pos(coin).qty:
            if not self.time_stop(coin, ctx, self.hours, bar.close):
                self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
            s["w"] = w
        if not ctx.can_open or ctx.now < s.get("cool_until", 0):
            return
        hi, lo = max(x[1] for x in w), min(x[2] for x in w)
        px = bar.close
        if px <= hi * (1 - self.move) and px <= lo * 1.01:          # пролив, цена у дна окна
            d, ext = 1, lo
        elif px >= lo * (1 + self.move) and px >= hi * 0.99:        # вынос вверх
            d, ext = -1, hi
        else:
            return
        stop = ext * (1 - d * 0.01)
        take = px + d * self.retrace * abs((hi if d > 0 else lo) - px)
        if self.enter(coin, d, px, stop, take, ctx,
                      f"пролив: цена за час {'упала' if d > 0 else 'взлетела'} на {abs(px / (hi if d > 0 else lo) - 1):.1%}, "
                      f"ставлю на отскок половины движения", maker=False):
            self.st[coin]["w"] = []
            self.st[coin]["cool_until"] = ctx.now + 3 * 3600


class CoinFlipBot(RiskBot):
    name = "coin"

    def __init__(self, coins, every_h=24, stop_atr=2.0, take_atr=3.0, risk=0.01):
        super().__init__(coins)
        self.every, self.stop_atr, self.take_atr, self.risk = every_h, stop_atr, take_atr, risk

    @staticmethod
    def _rnd(coin, hour) -> float:
        h = hashlib.sha256(f"{coin}:{hour}".encode()).digest()
        return int.from_bytes(h[:8], "big") / 2 ** 64

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s["atr"] = atr4(hist)
        hour = ctx.now // 3600
        s["go"] = s.get("go") or (s["atr"] > 0 and self._rnd(coin, hour) < 1 / self.every)
        s["dir"] = 1 if self._rnd(coin + "/d", hour) < 0.5 else -1

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        if not (s.get("go") and ctx.can_open and s.get("atr")):
            return
        s["go"] = False
        d, px, a = s["dir"], bar.close, s["atr"]
        self.enter(coin, d, px, px - d * self.stop_atr * a, px + d * self.take_atr * a, ctx,
                   f"монетка: случайный {'лонг' if d > 0 else 'шорт'} (контроль для сравнения)")


class PairsBot(RiskBot):
    """Рыночно-нейтральная книга (01.12, просьба Станислава «монеты не похожие на биткоин»): раз в every_h часов
    сравнивает монеты по ходу за lookback_h часов и берёт k самых сильных в лонг и k самых слабых в шорт на равные
    доллары (mode=+1 — продолжение силы; mode=−1 — возврат к среднему). Рынок целиком вверх или вниз почти не
    влияет: лонги и шорты гасят друг друга, зарабатываем только на разнице монет. Стоп каждой ноги stop от входа."""
    name = "pairs"

    def __init__(self, coins, k=3, lookback_h=168, every_h=24, stop=0.06, gross=1.0, mode=1):
        super().__init__(coins)
        self.k, self.lookback, self.every, self.stop, self.gross, self.mode = k, lookback_h, every_h, stop, gross, mode
        self.score: dict = {}
        self.last_hour = None
        self.last_rebal = None

    def on_hour(self, coin, hist, ctx):
        hour = ctx.now // 3600
        if self.last_hour is not None and hour != self.last_hour:
            self._rebalance(ctx, hour)
        self.last_hour = hour
        if len(hist) > self.lookback and hist[-1 - self.lookback].close > 0:
            self.score[coin] = (hour, hist[-1].close / hist[-1 - self.lookback].close - 1)

    def _rebalance(self, ctx, hour):
        if self.last_rebal is not None and hour - self.last_rebal < self.every:
            return
        fresh = {c: v for c, (h, v) in self.score.items() if hour - h <= 2 and c in ctx.prices}
        if len(fresh) < 2 * self.k + 2:
            return
        self.last_rebal = hour
        order = sorted(fresh, key=lambda c: fresh[c], reverse=self.mode > 0)
        want = {c: 1 for c in order[:self.k]}
        want.update({c: -1 for c in order[-self.k:]})
        acc = ctx.account
        sl = acc.sleeves[self.name]
        for c in list(sl.positions):
            q = sl.pos(c).qty
            if q and want.get(c, 0) * q <= 0:
                acc.close(self.name, c, ctx.prices[c], f"пары: {c} выпала из выбора (пересмотр раз в {self.every} ч)")
                if c in self.st:
                    self.st[c] = {}
        if not ctx.can_open:
            return
        eq = max(sl.equity(ctx.prices), 0.0)
        leg = eq * self.gross / (2 * self.k)
        what = "сильнейшие в лонг, слабейшие в шорт" if self.mode > 0 else "отставшие в лонг, ушедшие вперёд в шорт"
        for c, d in want.items():
            if sl.pos(c).qty or c not in self.st:
                continue
            px = ctx.prices[c]
            fill = acc.fill(self.name, c, d * leg / px, px, False,
                            f"пары ({what}): {c} {fresh[c]:+.1%} за {self.lookback // 24} дн; стоп {self.stop:.0%} от входа; "
                            f"вторая сторона книги гасит общий ход рынка", edge=self.stop)
            if acc.last_filled:
                self.st[c] = {"d": d, "entry": fill, "stop": fill * (1 - d * self.stop), "t0": ctx.now}

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if not q:
            if s:
                self.st[coin] = {}
            return
        stop = s.get("stop")
        if stop and ((bar.low <= stop) if q > 0 else (bar.high >= stop)):
            px = min(stop, bar.open) if q > 0 else max(stop, bar.open)
            ctx.account.close(self.name, coin, px, f"пары: СТОП ноги {coin} ({self.stop:.0%} от входа)")
            self.st[coin] = {}


ARENA_BOTS = {"pyramid": PyramidBot, "fastbo": FastBreakoutBot, "dca": DCABot, "flush": FlushBot, "coin": CoinFlipBot,
              "pairs": PairsBot}

# ---------- тени (v1.14) ----------
# Улучшение бота сначала работает «тенью» на арене рядом со старой версией, а не вместо неё:
# у тени свой счёт $10 000, те же цены и тот же мозг. Если база — основной бот (ladder, grid, breakout, trend),
# рядом сам запускается контроль «как сейчас» (orig_<база>) с таким же счётом, чтобы сравнение было честным.
# Вывод «тень лучше» делаем не раньше SHADOW_MIN_TRADES закрытых сделок у обоих. Добавлять тень — строкой в SHADOWS
# через PR (тесты → main → сервер сам ставит). ARENA_SHADOWS=off в .env выключает все тени.
MAIN_BOTS = {"ladder": LadderBot, "grid": GridBot, "breakout": BreakoutBot, "trend": TrendBot}
SHADOW_MIN_TRADES = 30
SHADOWS: dict[str, tuple[str, str, dict]] = {
    # "grid15": ("grid", "грид 1.5%", {"step": 0.015}),
    # 29.11.2026 защита прибыли (прогон 307 дней часовых свечей Coinbase, издержки полные):
    "flush_trail": ("flush", "пролив + трейлинг 1R", {"trail_r": 1.0}),            # +1.8%/мес против +0.4%
    "fastbo_trail": ("fastbo", "быстрый пробой + трейлинг 1R", {"trail_r": 1.0}),  # +2.6% против +1.9%
    "fastbo_stall": ("fastbo", "быстрый пробой + выход при остановке 6ч", {"stall_h": 6, "stall_min_r": 0.5}),  # +2.1%
    "pyramid_trail": ("pyramid", "пирамида + трейлинг 2R", {"trail_r": 2.0}),      # +0.05% против +1.7%: проверка, что тренду трейлинг вредит
    "coin_stall": ("coin", "монетка + выход при остановке 12ч", {"stall_h": 12, "stall_min_r": 0.5}),  # −2.7% против −3.8%
    # 29.11.2026 «больше сделок, тот же риск» (просьба Станислава): копии с другими параметрами, риск на сделку прежний.
    # Цель — собрать как можно больше сделок и сравнений за неделю, а не поднять ставку.
    "fastbo_n4": ("fastbo", "быстрый пробой 4ч", {"n": 4, "trail_r": 1.0}),
    "fastbo_n24": ("fastbo", "быстрый пробой 24ч", {"n": 24, "trail_r": 1.0}),
    "fastbo_take3": ("fastbo", "быстрый пробой, цель 3R", {"take_r": 3.0, "trail_r": 1.0}),
    # 30.11 гипотеза разбора: только шорты и только при падающем BTC. Год истории, 6 монет: по третям +3.5%, −2.9%,
    # +3.8%/мес, просадка −31% против −35% (исходный встал на тормоз). Не устойчиво — меряем вживую.
    # 1.12 после сделки А-8667: надзор мозга. Год истории, 6 монет: запрет доборов против ширины рынка лесенкам и сетке
    # НЕ помог (лесенка −2.0 против −1.9%/мес, сетка +4.9 против +5.9%) — меряем вживую на 34 монетах.
    # Безубыток тренду после 2 диапазонов на основном портфеле v2 не хуже ни в одном из 4 окон.
    "ladder_noadd": ("ladder", "лесенка без доборов против рынка", {"no_add_against": True}),
    "dca_noadd": ("dca", "DCA-лесенка без доборов против рынка", {"no_add_against": True}),
    "grid_noadd": ("grid", "сетка без доборов против рынка", {"no_add_against": True}),
    "trend_guard": ("trend", "тренд: после +2 диапазонов стоп в безубыток", {"guard_be": 2.0}),
    # 1.12 ведущий позиции (pilot.py, просьба Станислава «мозг ведёт сделку в процессе»): мозг закрывает по плану
    # сделки — безубыток после +1.5 диапазона, отмена тезиса (−1 и рынок против), застой 12 ч, отдача прибыли
    "trend_pilot": ("trend", "тренд, мозг ведёт по плану сделки", {"pilot": True}),
    "breakout_pilot": ("breakout", "пробой, мозг ведёт по плану сделки", {"pilot": True}),
    "grid_pilot": ("grid", "сетка, мозг ведёт по плану сделки", {"pilot": True}),
    "fastbo_pilot": ("fastbo", "быстрый пробой, мозг ведёт по плану сделки", {"pilot": True}),
    # 01.12 «не покупать на вершине»: живые сделки 29.11–01.12 — чем дальше монета ушла за сутки в сторону входа,
    # тем хуже (≥3 ATR: −$9…−16 на сделку, 51–66% в минус); на годе истории наоборот. Меряем вживую рядом с основой.
    "fastbo_nochase": ("fastbo", "быстрый пробой, не догонять после 3 ATR за сутки", {"no_chase_atr": 3.0, "trail_r": 1.0}),
    "trend_nochase": ("trend", "тренд, не догонять после 3 ATR за сутки", {"no_chase_atr": 3.0}),
    "breakout_nochase": ("breakout", "пробой, не догонять после 3 ATR за сутки", {"no_chase_atr": 3.0}),
    "dca_nochase": ("dca", "DCA-лесенка, не начинать после 3 ATR за сутки", {"no_chase_atr": 3.0}),
    # 01.12 «монеты не похожие на биткоин»: книга пар на возврат к среднему и лимит зависимости от BTC (бета)
    "pairs_rev": ("pairs", "пары: отставшие в лонг, ушедшие вперёд в шорт", {"mode": -1}),
    "grid_beta": ("grid", "сетка, лимит зависимости от BTC (бета ≤ 1 счёта)", {"beta_cap": 1.0}),
    "trend_beta": ("trend", "тренд, лимит зависимости от BTC (бета ≤ 1 счёта)", {"beta_cap": 1.0}),
    "breakout_beta": ("breakout", "пробой, лимит зависимости от BTC (бета ≤ 1 счёта)", {"beta_cap": 1.0}),
    "fastbo_beta": ("fastbo", "быстрый пробой, лимит зависимости от BTC (бета ≤ 1 счёта)", {"beta_cap": 1.0, "trail_r": 1.0}),
    "fastbo_btcdown": ("fastbo", "быстрый пробой только при падающем BTC + трейлинг 1R", {"btc_gate": -1, "trail_r": 1.0}),
    "flush3": ("flush", "пролив от 3%", {"move": 0.03, "trail_r": 1.0}),
    "flush6": ("flush", "пролив от 6%", {"move": 0.06, "trail_r": 1.0}),
    "pyramid120": ("pyramid", "пирамида 120ч", {"n": 120}),
    # 29.11 вечер проверено и НЕ добавлено: fastbo с max_side_open=3 — на 308 днях +0.5%/мес против +2.4% у исходного
    # (режет и плохие, и хорошие одновременные входы). Механизм max_side_open остаётся в RiskBot, по умолчанию выкл.
    "dca24": ("dca", "агрессивная лесенка, стоп по времени 24ч", {"hours": 24.0}),
    # копии основных ботов без запрета встречных позиций (на арене у каждого свой счёт); рядом сам встаёт контроль orig_<бот>
    "grid1": ("grid", "грид 1%", {"step": 0.01}),
    # 30.11 (Р-6, брифинг): основная сетка за сутки 642 раза «нет места: перекос» и почти не торгует.
    # Пара копий без режима — всегда лонг и всегда шорт; вместе это сетка в обе стороны. Сравниваем с orig_grid
    # (по режиму) и с основной сеткой (по режиму + запрет перекоса), чтобы измерить цену однобокости.
    "grid_long": ("grid", "сетка 2% всегда лонг (пара «в обе стороны»)", {"side": 1}),
    "grid_short": ("grid", "сетка 2% всегда шорт (пара «в обе стороны»)", {"side": -1}),
    "breakout_fast": ("breakout", "медленный пробой 48/24ч", {"n_in": 48, "n_out": 24}),
    "trend_fast": ("trend", "тренд EMA 10/30", {"fast": 10, "slow": 30}),
    "ladder_tight": ("ladder", "лесенка шаг 1.5%", {"step": 0.015}),
    # 1.12 (разбор 30.11): лесенка не добирает в импульс против себя (> 2 средних часовых диапазонов за 4 ч)
    "ladder_brake": ("ladder", "лесенка с тормозом доборов в импульс", {"add_brake": 2.0}),
    # 1.12 «цена ошибки — капля в море»: та же логика, но позиция не теряет больше 1% своего счёта (предохранитель)
    "ladder_cap": ("ladder", "лесенка с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    "grid_cap": ("grid", "сетка с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    "breakout_cap": ("breakout", "пробой с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    "trend_cap": ("trend", "тренд с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    # 1.12 сценарный риск-офис (A/B на 2 недели против orig_*): размер по худшим 5% из 2000 путей и советы раз в час
    "ladder_sc": ("ladder", "лесенка слушает сценарный риск-офис", {"scen_risk": True}),
    "grid_sc": ("grid", "сетка слушает сценарный риск-офис", {"scen_risk": True}),
    "breakout_sc": ("breakout", "пробой слушает сценарный риск-офис", {"scen_risk": True}),
    "trend_sc": ("trend", "тренд слушает сценарный риск-офис", {"scen_risk": True}),
    # 1.12 книга ситуаций: к позициям против движения — отработанная по истории реакция (situations.py)
    "ladder_situ": ("ladder", "лесенка по книге ситуаций", {"situ_react": True}),
    "grid_situ": ("grid", "сетка по книге ситуаций", {"situ_react": True}),
    "breakout_situ": ("breakout", "пробой по книге ситуаций", {"situ_react": True}),
    "trend_situ": ("trend", "тренд по книге ситуаций", {"situ_react": True}),
    # 1.12 риск-офис для заявок: размер от волатильности (дневное колебание позиции ≤ 0.5% счёта бота)
    "ladder_vol": ("ladder", "лесенка, размер от волатильности", {"vol_size": 0.005}),
    "grid_vol": ("grid", "сетка, размер от волатильности", {"vol_size": 0.005}),
    "breakout_vol": ("breakout", "пробой, размер от волатильности", {"vol_size": 0.005}),
    "trend_vol": ("trend", "тренд, размер от волатильности", {"vol_size": 0.005}),
    # 1.12 подтягивающийся стоп 3 часовых диапазона от лучшей цены (после +1 диапазона в плюс)
    "ladder_trail3": ("ladder", "лесенка с подтягивающимся стопом", {"trail_atr": 3.0}),
    "breakout_trail3": ("breakout", "пробой с подтягивающимся стопом", {"trail_atr": 3.0}),
    "trend_trail3": ("trend", "тренд с подтягивающимся стопом", {"trail_atr": 3.0}),
    # 1.12 связанные монеты: группа (связь ≥ 0.7) в одну сторону — не больше 2 обычных позиций по риску; контроль — orig_*
    "ladder_corr": ("ladder", "лесенка, лимит на связанные монеты", {"corr_units": 2.0}),
    "grid_corr": ("grid", "сетка, лимит на связанные монеты", {"corr_units": 2.0}),
    "breakout_corr": ("breakout", "пробой, лимит на связанные монеты", {"corr_units": 2.0}),
    "trend_corr": ("trend", "тренд, лимит на связанные монеты", {"corr_units": 2.0}),
    # 1.12 справка мозгу (advisor.py): перед входом мозг спрашивает Центр обучения о похожих сделках
    # (сторона × режим рынка × тип входа): «против» — размер ×0.5, «сильно против» — отказ. Контроль — orig_*
    "ladder_kb": ("ladder", "лесенка, мозг слушает Центр обучения", {"learn_gate": True}),
    "grid_kb": ("grid", "сетка, мозг слушает Центр обучения", {"learn_gate": True}),
    "breakout_kb": ("breakout", "пробой, мозг слушает Центр обучения", {"learn_gate": True}),
    "trend_kb": ("trend", "тренд, мозг слушает Центр обучения", {"learn_gate": True}),
    # и полный поток, как договорились 1.12: оба отчёта — обучение и риск-офис (сценарии, книга ситуаций) — сразу
    "ladder_brain": ("ladder", "лесенка, мозг с двумя отчётами", {"learn_gate": True, "risk_gate": True,
                                                                   "scen_risk": True, "situ_react": True}),
    "grid_brain": ("grid", "сетка, мозг с двумя отчётами", {"learn_gate": True, "risk_gate": True,
                                                             "scen_risk": True, "situ_react": True}),
    "breakout_brain": ("breakout", "пробой, мозг с двумя отчётами", {"learn_gate": True, "risk_gate": True,
                                                                      "scen_risk": True, "situ_react": True}),
    "trend_brain": ("trend", "тренд, мозг с двумя отчётами", {"learn_gate": True, "risk_gate": True,
                                                               "scen_risk": True, "situ_react": True}),
}
# 29.11.2026 «больше сделок» (просьба Станислава): быстрые копии на 15- и 5-минутных свечах. Бот тот же, но его
# «часовая» логика получает 15-минутную (5-минутную) историю вместо часовой. Риск на сделку прежний. В базе знаний
# у них своя метка («fastbo·15м»), чтобы быстрые сделки не смешивались с обычными. Комиссии те же — проверяем,
# не съедают ли они микросделки (прошлый опыт Станислава: 100–200 сделок в день).
SHADOWS.update({
    "fastbo_m15": ("fastbo", "быстрый пробой на 15-мин свечах", {"tf_min": 15, "n": 8, "min_width": 0.004,
                                                                  "max_width": 0.02, "trail_r": 1.0}),
    "fastbo_m5": ("fastbo", "быстрый пробой на 5-мин свечах", {"tf_min": 5, "n": 12, "min_width": 0.003,
                                                                "max_width": 0.015, "trail_r": 1.0}),
    "coin_m15": ("coin", "монетка на 15-мин свечах (контроль быстрых)", {"tf_min": 15, "every_h": 6}),
    "flush_m15": ("flush", "пролив 2% за 15 минут", {"window": 900, "move": 0.02, "hours": 3.0, "trail_r": 1.0}),
})
SHADOW_BASE: dict[str, str] = {}     # тень или контроль -> с кем сравнивать
DESK_BASE: dict[str, str] = {}       # быстрые копии -> своя метка в базе знаний («fastbo·15м»)
FAST_HIST = 2000                     # сколько быстрых свечей держать в памяти бота


def fast_tf(b, minutes: int):
    """Перевести бота на свечи minutes минут: его on_hour зовётся на закрытии каждой такой свечи
    с историей этих свечей, а на закрытии часа ничего не делает. Стопы (on_bar) работают по минутам как раньше."""
    sec = minutes * 60
    orig_hour, orig_bar = b.on_hour, b.on_bar
    buf: dict[str, list] = {}

    def on_bar(coin, bar, ctx):
        h = buf.setdefault(coin, [[], None])
        start = bar.t - bar.t % sec
        cur = h[1]
        if cur is not None and cur.t != start:        # пропущены минуты на стыке: закрываем прошлую свечу
            h[0].append(cur)
            del h[0][:-FAST_HIST]
            cur = None
            orig_hour(coin, h[0], ctx)
        cur = Bar(start, bar.open, bar.high, bar.low, bar.close) if cur is None else \
            Bar(cur.t, cur.open, max(cur.high, bar.high), min(cur.low, bar.low), bar.close)
        h[1] = cur
        orig_bar(coin, bar, ctx)
        if (bar.t + 60) % sec == 0:                   # быстрая свеча закрылась
            h[0].append(cur)
            del h[0][:-FAST_HIST]
            h[1] = None
            orig_hour(coin, h[0], ctx)

    b.on_bar = on_bar
    b.on_hour = lambda coin, hist, ctx: None
    b.tf_min = minutes
    b._fast_buf = buf
    return b


def seed_fast(b, coin: str, bars: list) -> None:
    """1.12: история быстрых свечей сразу после перезапуска (иначе 15-мин копии сутки «разгоняются» вслепую).
    bars — закрытые свечи своего таймфрейма с биржи, по возрастанию времени."""
    buf = getattr(b, "_fast_buf", None)
    if buf is None or not bars:
        return
    h = buf.setdefault(coin, [[], None])
    have = {x.t for x in h[0]}
    merged = sorted([x for x in bars if x.t not in have] + h[0], key=lambda x: x.t)
    h[0][:] = merged[-FAST_HIST:]


# 01.12 «единая система» (Станислав: «все боты — по новой модели, старые версии только тенями»): копии основных
# ботов v2 (сетка, тренд, пробой) и их контроли orig_* на арене слушают общий отдел режима рынка, как основной счёт.
# Раньше у них desk=None — они торговали по-старому (свой режим), и сравнение «копия против основного» было нечестным.
# Старые версии остаются только тенями: v1_<бот> (свой режим, как до 01.12), лесенка и DCA (в v2 выключены).
# Их сделки пишутся в базу знаний с меткой «<бот>·v1» и не попадают в справку мозгу основного счёта.
V2_BASES = ("grid", "trend", "breakout")
V1_BASES = ("ladder", "dca")


def arena_v2() -> bool:
    return os.getenv("ARENA_V2", "on").lower() not in ("off", "no", "0")


def _v2_desk(b, base: str, kw: dict) -> None:
    if arena_v2() and base in V2_BASES and "side" not in kw and getattr(b, "desk", None) is None:
        b.desk = 0                                   # слушает отдел режима рынка (engine ставит текущую сторону)


def register_shadow(name: str, base: str, label: str, kw: dict | None = None) -> None:
    kw = dict(kw or {})
    cls = ARENA_BOTS.get(base) or MAIN_BOTS[base]

    import inspect
    params = inspect.signature(cls.__init__).parameters if isinstance(cls, type) else {}
    attrs = {k: kw.pop(k) for k in list(kw) if isinstance(cls, type) and k not in params}   # trail_r, stall_h…

    tf = int(attrs.pop("tf_min", 0) or 0)

    v1 = name.startswith("v1_")

    def make(coins, _n=name, _cls=cls, _kw=kw, _attrs=attrs, _tf=tf, _v1=v1):
        b = _cls(coins, **_kw)
        b.name = _n
        for k, v in _attrs.items():
            setattr(b, k, v)
        if not _v1:
            _v2_desk(b, base, _kw)
        return fast_tf(b, _tf) if _tf else b
    make.base = base
    if tf:
        DESK_BASE[name] = f"{base}·{tf}м"
    if v1 or base in V1_BASES:
        DESK_BASE[name] = f"{base}·v1"                # старое поколение — своя метка, справку основному не портит
    ARENA_BOTS[name] = make
    ARENA_NAMES[name] = (f"Тень v1 · {label}" if v1 or base in V1_BASES else f"Тень · {label}")
    if base in MAIN_BOTS:
        ctrl = f"orig_{base}"
        if ctrl not in ARENA_BOTS:
            def make_ctrl(coins, _n=ctrl, _cls=cls, _b=base):
                b = _cls(coins)
                b.name = _n
                _v2_desk(b, _b, {})
                return b
            make_ctrl.base = base
            ARENA_BOTS[ctrl] = make_ctrl
            ARENA_NAMES[ctrl] = (f"Контроль · {NAMES[base]} как на основном (v2)" if base in V2_BASES and arena_v2()
                                 else f"Тень v1 · {NAMES[base]} как было (контроль)")
            if base in V1_BASES:
                DESK_BASE[ctrl] = f"{base}·v1"
        SHADOW_BASE[name] = ctrl
    else:
        SHADOW_BASE[name] = base


# 01.12 «старые версии — тенями»: сетка, тренд и пробой ровно как до v2 (свой режим, без отдела режима рынка)
SHADOWS.update({
    "v1_grid": ("grid", "сетка как до 01.12 (свой режим, без отдела режима рынка)", {}),
    "v1_trend": ("trend", "тренд как до 01.12 (свой режим, без отдела режима рынка)", {}),
    "v1_breakout": ("breakout", "пробой как до 01.12 (свой режим, без отдела режима рынка)", {}),
})

for _n, (_b, _l, _kw) in SHADOWS.items():
    register_shadow(_n, _b, _l, _kw)


# 1.12.2026 (разбор дня): копии, которые уже дали ответ и дальше только тратят данные на шум. Код остаётся
# (тесты, повторный запуск), с арены они снимаются; их бумажные позиции при перезапуске просто не загружаются.
# fastbo_m5: 578 сделок за 2,5 дня, комиссии $582 при убытке $775 — на комиссиях Coinbase 5-мин пробой не живёт.
# fastbo_take3/_trail/_stall/_n4: варианты выхода быстрого пробоя шли нос в нос (−15…−17%), хуже «Монетки»;
# оставляем исходный (контроль), «только при падающем BTC» и 24-часовой. ARENA_RETIRED в settings.env меняет список.
RETIRED_DEFAULT = "fastbo_m5,fastbo_take3,fastbo_trail,fastbo_stall,fastbo_n4"


def retired() -> set[str]:
    return {x.strip() for x in os.getenv("ARENA_RETIRED", RETIRED_DEFAULT).split(",") if x.strip()}


# ---------- 1.12.2026 «Адаптивный портфель» на четырёх скоростях (разбор дня 30.11) ----------
# 30.11 все боты стояли в шортах на росте: сторона бралась из 50-дневного режима, а быстрый переворот тренда мозг
# заблокировал. Здесь проверяем принцип «не угадываем, а подстраиваемся» вживую и параллельно на 4 скоростях:
# свечи 1, 5, 15 и 60 минут. В каждой группе: лесенка, сетка и пробой с быстрым режимом (средняя 72 свечи + наклон
# за 24 свечи своего таймфрейма) и закрытием позиции против рынка сразу при развороте режима, плюс «страховщик» —
# встречная позиция по BTC на половину перекоса группы, когда BTC резко пошёл против группы. Комиссии Coinbase
# те же, что везде: данные покажут, какая скорость окупается. Сравнение с основным и с контролями orig_* —
# в ежедневном отчёте (adapt_lines).
ADAPT_TF = (1, 5, 15, 60)
ADAPT_REG = tuple(int(x) for x in os.getenv("ARENA_ADAPT_REG", "72,24").split(","))
ADAPT_FLIP = os.getenv("ARENA_ADAPT_FLIP", "on").lower() not in ("off", "no", "0")
ADAPT_GROUPS: dict[int, list[str]] = {}


class HedgeBot(Bot):
    """Страховщик группы: смотрит на общий перекос (лонг минус шорт) ботов своей группы и на BTC. Если BTC за
    window_min минут ушёл против перекоса на thr — открывает встречную позицию по BTC на share перекоса (не больше
    своего счёта × плечо). Выход: BTC откатился на половину порога от входа (стоп), прошло hold_h часов, или перекос
    группы исчез. Ставка не на направление, а на то, чтобы пережить рывок против всей группы."""
    name = "hedge"

    def __init__(self, coins=None, group=(), window_min=240, thr=0.03, share=0.5, hold_h=24.0, tf=None):
        super().__init__(["BTC"])
        self.group, self.window, self.thr, self.share, self.hold = list(group), int(window_min), thr, share, hold_h
        self.px: list = []
        self.tf = tf                    # скорость группы: страховщик считает режим BTC-лидера для ширины рынка
        self.btc: list = []             # закрытия BTC по свечам своей скорости

    def on_hour(self, coin, hist, ctx):
        # часовая скорость: режим BTC сразу по часовой истории движка (без разгона после перезапуска)
        if coin == "BTC" and self.tf == 60:
            BREADTH.setdefault(60, {"coins": {}, "btc": 0})["btc"] = market_regime(hist, *ADAPT_REG)

    def _btc_regime(self, bar) -> None:
        """Режим BTC на свечах своей скорости (средняя 72 + наклон 24) → в корзину ширины рынка группы."""
        if self.tf is None or self.tf == 60:
            return
        sec = self.tf * 60
        if (bar.t + 60) % sec:
            return
        self.btc.append(bar.close)
        ma_n, sl_n = ADAPT_REG
        del self.btc[:-(ma_n + sl_n + 1)]
        if len(self.btc) < ma_n + sl_n:
            return
        ma = sum(self.btc[-ma_n:]) / ma_n
        ma_prev = sum(self.btc[-ma_n - sl_n:-sl_n]) / ma_n
        c = self.btc[-1]
        reg = 1 if c > ma and ma >= ma_prev else (-1 if c < ma and ma <= ma_prev else 0)
        BREADTH.setdefault(self.tf, {"coins": {}, "btc": 0})["btc"] = reg

    def group_net(self, ctx) -> float:
        sl = ctx.account.sleeves
        return sum(sl[b].pos(c).qty * ctx.prices.get(c, 0.0)
                   for b in self.group if b in sl for c in list(sl[b].positions))

    def guard_stop(self, coin, qty):
        s = self.st.get("BTC", {})
        return s.get("stop") if qty else None

    def on_bar(self, coin, bar, ctx):
        if coin != "BTC":
            return
        self._btc_regime(bar)
        self.px.append((bar.t, bar.close))
        while self.px and self.px[0][0] < bar.t - self.window * 60:
            self.px.pop(0)
        s = self.st.setdefault("BTC", {})
        acc = ctx.account
        q = acc.sleeves[self.name].pos("BTC").qty
        net = self.group_net(ctx)
        if q:
            d = 1 if q > 0 else -1
            hit = bar.low <= s["stop"] if d > 0 else bar.high >= s["stop"]
            if hit:
                acc.close(self.name, "BTC", s["stop"], "страховщик: рывок выдохся, снимаю страховку")
            elif bar.t >= s.get("until", 0):
                acc.close(self.name, "BTC", bar.close, f"страховщик: прошло {self.hold:g} ч, снимаю страховку")
            elif net * d >= 0:
                acc.close(self.name, "BTC", bar.close, "страховщик: перекос группы исчез, страховка не нужна")
            else:
                return
            s.clear()
            return
        if not ctx.can_open or len(self.px) < 2 or abs(net) < 1:
            return
        move = bar.close / self.px[0][1] - 1
        d = 1 if net < 0 else -1                    # страхуемся в сторону, противоположную перекосу
        if move * d < self.thr:
            return
        usd = min(self.share * abs(net), self.alloc(ctx) * ctx.mult)
        if usd <= 5:
            return
        acc.fill(self.name, "BTC", d * usd / bar.close, bar.close, False,
                 f"страховщик: BTC {move:+.1%} за {self.window} мин против перекоса группы ${net:,.0f}, "
                 f"встречная позиция на {self.share:.0%}", edge=self.thr)
        if acc.last_filled:
            s.update(stop=bar.close * (1 - d * self.thr / 2), until=bar.t + int(self.hold * 3600))
            self.px.clear()


def _register_adapt() -> None:
    for tf in ADAPT_TF:
        names = []
        sfx = f"a{tf}"
        for base in ("ladder", "grid", "breakout"):
            n = f"{base}_{sfx}"
            cls = MAIN_BOTS[base]

            def make(coins, _n=n, _cls=cls, _tf=tf):
                b = _cls(coins, two_sided=True)
                b.name = _n
                b.reg_fast = ADAPT_REG
                b.flip_close = ADAPT_FLIP
                b.breadth_key = _tf
                return fast_tf(b, _tf) if _tf != 60 else b
            make.base = base
            ARENA_BOTS[n] = make
            ARENA_NAMES[n] = f"Адаптив {tf}м · {NAMES[base]}"
            if tf != 60:
                DESK_BASE[n] = f"{base}·адаптив {tf}м"
            names.append(n)
        h = f"hedge_{sfx}"
        win = 4 * tf
        thr = round(0.03 * (win / 240) ** 0.5, 4)

        def make_h(coins, _g=tuple(names), _w=win, _t=thr, _n=h, _tf=tf):
            b = HedgeBot(group=_g, window_min=_w, thr=_t, tf=_tf)
            b.name = _n
            return b
        make_h.base = "hedge"
        ARENA_BOTS[h] = make_h
        ARENA_NAMES[h] = f"Адаптив {tf}м · страховщик (BTC {thr:.1%} за {win} мин)"
        ADAPT_GROUPS[tf] = names + [h]


_register_adapt()


def adapt_names() -> list[str]:
    if os.getenv("ARENA_ADAPT", "on").lower() in ("off", "no", "0"):
        return []
    return [n for tf in ADAPT_TF for n in ADAPT_GROUPS.get(tf, [])]


def shadow_names() -> list[str]:
    if os.getenv("ARENA_SHADOWS", "on").lower() in ("off", "no", "0"):
        return []
    off = retired()
    out = []
    for n, base in SHADOW_BASE.items():
        if n in off:
            continue
        out += [x for x in (base, n) if x not in out]
    return out


# 29.11.2026 (просьба Станислава «расширь монетный фонд гораздо больше»): 28 монет сверх основных 6, итого 34;
# 01.12 ещё 15 малосвязанных с BTC — до 49.
# Только крупные ликвидные монеты Coinbase с парой к USD и непрерывными часовыми свечами; мемкоины-однодневки не берём.
# Монета, которой нет на бирже, при запуске пропускается (run_crypto.py), сбой одной монеты не останавливает остальные.
ARENA_EXTRA_DEFAULT = ("XRP,ADA,AVAX,LINK,LTC,SUI,"            # с 28.11
                       "DOT,BCH,NEAR,APT,UNI,AAVE,ATOM,ARB,OP,FIL,ICP,ETC,HBAR,XLM,INJ,TIA,RENDER,ALGO,CRV,SHIB,SEI,FET,"
                       # 01.12 «монеты не похожие на биткоин»: связь с BTC за 90 дней 0.09–0.60 (у ETH 0.89, SOL 0.86),
                       # оборот от $6 млн в сутки. Каких нет на Coinbase — сервер пропустит при запуске.
                       "TRX,XMR,QNT,SKY,PAXG,JASMY,COMP,GRT,KAS,STX,DASH,ZEC,POL,XTZ,HYPE,ONDO")


# ---------- 01.12.2026 «Дежурство»: простаивающий бот не держит депозит без дела ----------
# Просьба Станислава: «на обучении работать должен весь депозит; рынок падает — работаем на падение, растёт — на рост».
# Бот арены, у которого нет позиций STANDBY_H часов (ждёт свой редкий сигнал), берёт дежурные позиции по стороне
# рынка (быстрый режим BTC, ADAPT_REG) на STANDBY_COINS: риск 1% его счёта на каждую, стоп 3%, цель 6%, безубыток
# после +3%. Рынок повернул — дежурная позиция закрывается, через час открывается в новую сторону. Пока позиция
# дежурная, её монета изъята у бота (его правила её не трогают); после закрытия монета возвращается боту.
# Не дежурят: контроли (монетка, orig_*), пары (их пересмотр закрыл бы чужие позиции) и страховщики.
# Сделки дежурства подписаны «дежурство», их видно отдельно в журнале. ARENA_STANDBY=off выключает.
STANDBY_H = float(os.getenv("ARENA_STANDBY_H", "6"))
STANDBY_COINS = [c.strip().upper() for c in os.getenv("ARENA_STANDBY_COINS", "BTC,ETH,SOL").split(",") if c.strip()]
STANDBY_RISK, STANDBY_STOP, STANDBY_TAKE = 0.01, 0.03, 0.06


def standby_on() -> bool:
    return os.getenv("ARENA_STANDBY", "on").lower() not in ("off", "no", "0")


class ArenaEngine(Engine):
    """Тот же движок и мозг, но: у каждого бота свой счёт, нет ребаланса, нет запрета встречных позиций
    между ботами (это разные счета), тормоз у каждого бота свой (−50% от своего пика → закрыть и пауза)."""

    def __init__(self, cfg: CryptoConfig | None = None, persist: bool = True, bots: list[str] | None = None,
                 capital_each: float = 10_000):
        cfg = cfg or CryptoConfig()
        names = bots or [b.strip() for b in os.getenv("ARENA_BOTS", ",".join(ARENA_BOTS)).split(",") if b.strip()]
        self.arena_names = [n for n in names if n in ARENA_BOTS]
        self.arena_names += [n for n in shadow_names() if n not in self.arena_names]   # тени всегда рядом
        self.arena_names += [n for n in adapt_names() if n not in self.arena_names]    # адаптивный портфель (1.12)
        for c in ("orig_ladder", "orig_grid", "orig_breakout"):                         # его честные контроли
            if adapt_names() and c in ARENA_BOTS and c not in self.arena_names:
                self.arena_names.append(c)
        if not bots:                              # снятые с арены копии (retired) не запускаем и из общего списка
            off = retired()
            self.arena_names = [n for n in self.arena_names if n not in off]
        from . import council                     # копии, которые завёл совет (council.py), и его правила «урезать»
        if persist and os.getenv("COUNCIL", "on").lower() not in ("off", "no", "0"):
            self.arena_names += [n for n in council.register_copies(cfg.state_dir / "arena") if n not in self.arena_names]
            self.learn_rules = council.rule_lookup(council.load_state(cfg.state_dir / "arena"))
        else:
            self.learn_rules = {}
        # Больше монет только на арене (основной портфель не трогаем): ликвидные крупные монеты Coinbase, не мемкоины-однодневки.
        extra = [c.strip().upper() for c in os.getenv("ARENA_EXTRA_COINS", ARENA_EXTRA_DEFAULT).split(",") if c.strip()]
        coins = list(dict.fromkeys(list(cfg.coins) + extra))
        tcoins = list(dict.fromkeys(list(cfg.trend_coins) + extra))
        cfg = replace(cfg, coins=coins, trend_coins=tcoins, paper_capital=capital_each * len(self.arena_names), no_conflict=False,
                      state_dir=cfg.state_dir / "arena", rebalance_days=10 ** 6,
                      weights={n: 1.0 for n in self.arena_names})
        cfg.leverage = min(float(os.getenv("ARENA_LEVERAGE", cfg.leverage)), cfg.max_leverage)
        self.capital_each = capital_each
        self.names = ARENA_NAMES
        self.bot_peak: dict[str, float] = {}
        self.loss_cap_sleeve = True                 # предохранитель позиции считает от своих $10 000 бота
        self.bot_stop_dd = float(os.getenv("ARENA_BOT_STOP_DD", "0.35"))   # тормоз бота: всё закрыть и пауза
        self.bot_half_dd = float(os.getenv("ARENA_BOT_HALF_DD", "0.20"))   # защита прибыли: риск вдвое
        self.bot_base = {n: getattr(ARENA_BOTS[n], "base", n) for n in self.arena_names}   # для лимитов мозга
        self.desk_base = {n: DESK_BASE[n] for n in self.arena_names if n in DESK_BASE}     # метка быстрых в базе знаний
        super().__init__(cfg, persist)
        self.adapt = False                          # 01.12: адаптация основного портфеля на арене не действует (orig_* — «как было»)
        self.account.levels_fn = self._levels       # стоп и цель на картинке сделки в Telegram (В-2)
        self.standby: dict[str, dict] = {}          # бот -> {монета: дежурная позиция}
        self.flat_since: dict[str, float] = {}      # бот -> с какого момента без позиций

    def _levels(self, bot: str, coin: str) -> dict:
        sb = self.standby.get(bot, {}).get(coin)
        if sb:
            return {"stop": sb["stop"], "target": sb["take"]}
        b = next((x for x in self.bots if x.name == bot), None)
        st = getattr(b, "st", {}).get(coin, {}) if b else {}
        out = {}
        if st.get("stop"):
            out["stop"] = float(st["stop"])
        if st.get("take"):
            out["target"] = float(st["take"])
        return out

    def _target_weights(self) -> dict:
        return {n: 1 / len(self.arena_names) for n in self.arena_names}

    def _make_bots(self) -> list:
        coins = sorted(set(self.cfg.coins) | set(self.cfg.trend_coins))
        out = []
        for n in self.arena_names:
            base = getattr(ARENA_BOTS[n], "base", None)      # тени основных ботов торгуют их же монетами
            cs = self.cfg.trend_coins if base == "trend" else self.cfg.coins if base in MAIN_BOTS else coins
            out.append(ARENA_BOTS[n](list(cs)))
        return out

    # ---------- дежурство (01.12) ----------
    def _standby_ok(self, b) -> bool:
        n = b.name
        return not (n == "coin" or n.startswith("orig_") or isinstance(b, (PairsBot, HedgeBot, CoinFlipBot))
                    or getattr(ARENA_BOTS.get(n), "base", None) in ("pairs", "hedge", "coin"))

    def _sb_release(self, b, coin: str) -> None:
        self.standby.get(b.name, {}).pop(coin, None)
        if coin not in b.coins:
            b.coins.append(coin)
        if isinstance(getattr(b, "st", None), dict):
            b.st[coin] = {}

    def _sb_close(self, b, coin: str, px: float, why: str) -> None:
        self.account.close(b.name, coin, px, f"дежурство: {why}")
        self._sb_release(b, coin)

    def on_bar(self, coin: str, bar: Bar, seconds: int) -> None:
        super().on_bar(coin, bar, seconds)
        if not self.standby:
            return
        with self.lock:
            for b in self.bots:
                sb = self.standby.get(b.name, {}).get(coin)
                if not sb:
                    continue
                q = self.account.sleeves[b.name].pos(coin).qty
                if not q:                                 # закрыл кто-то другой (мозг, предохранитель, сторож)
                    self._sb_release(b, coin)
                    continue
                d = sb["d"]
                for x, y in path(bar):
                    if (y <= sb["stop"]) if d > 0 else (y >= sb["stop"]):
                        px = min(sb["stop"], x) if d > 0 else max(sb["stop"], x)
                        self._sb_close(b, coin, px, "СТОП" + (" (безубыток)" if sb.get("be") else ""))
                        break
                    if (y >= sb["take"]) if d > 0 else (y <= sb["take"]):
                        self._sb_close(b, coin, sb["take"], "ЦЕЛЬ")
                        break
                    if not sb.get("be") and d * (y / sb["entry"] - 1) >= STANDBY_STOP:
                        sb["be"], sb["stop"] = True, sb["entry"] * (1 + d * 0.002)
                        b.st[coin] = {"stop": sb["stop"]}

    def end_of_slice(self, hours: float) -> None:
        super().end_of_slice(hours)
        if self.now % 3600 == 0 and standby_on():
            with self.lock:
                try:
                    self._standby_hour()
                except Exception as e:  # noqa: BLE001 — дежурство не должно мешать торговле
                    print(f"standby error: {type(e).__name__}: {e}", flush=True)

    def _standby_hour(self) -> None:
        """Раз в час: развернуть дежурные позиции против рынка, открыть дежурство ботам, которые простаивают."""
        h = self.hist.get("BTC") or []
        side = market_regime(h, *ADAPT_REG) if len(h) > ADAPT_REG[0] + ADAPT_REG[1] else 0
        first = not self.flat_since and not self.standby   # первый запуск: кто без позиций — простаивал и раньше
        acc, p = self.account, self.prices
        opened = 0
        for b in self.bots:
            if not self._standby_ok(b) or b.name not in acc.sleeves:
                continue
            sl = acc.sleeves[b.name]
            mine = self.standby.setdefault(b.name, {})
            for c in list(mine):
                if not sl.pos(c).qty:
                    self._sb_release(b, c)
                elif side and side != mine[c]["d"] and c in p:
                    self._sb_close(b, c, p[c], "рынок повернул, закрываю против рынка (через час — в новую сторону)")
            own = [c for c, x in sl.positions.items() if x.qty and c not in mine]
            if own or b.name in self.bot_paused:
                self.flat_since.pop(b.name, None)     # бот работает сам или на паузе — дежурство не нужно
                continue
            if mine:
                continue
            fs = self.flat_since.setdefault(b.name, self.now - (STANDBY_H * 3600 if first else 0))
            if not side or self.now - fs < STANDBY_H * 3600:
                continue
            ctx = self._ctx(b.name)
            if not ctx.can_open:
                continue
            eq = max(sl.equity(p), 0.0)
            legs = [c for c in STANDBY_COINS if c in b.coins and c in p and not sl.pos(c).qty]
            for c in legs:
                px = p[c]
                usd = min(STANDBY_RISK * getattr(b, "risk_mult", 1.0) * eq / STANDBY_STOP,
                          eq * self.mult / max(len(STANDBY_COINS), 1))
                if usd <= 5:
                    continue
                what = "рост" if side > 0 else "падение"
                fill = acc.fill(b.name, c, side * usd / px, px, False,
                                f"дежурство: бот без позиций {(self.now - fs) / 3600:.0f} ч, рынок на {what} — "
                                f"работаю по стороне рынка; стоп {STANDBY_STOP:.0%}, цель {STANDBY_TAKE:.0%}, "
                                f"риск {STANDBY_RISK:.0%} счёта", edge=STANDBY_TAKE)
                if not acc.last_filled:
                    continue
                mine[c] = {"d": side, "entry": fill, "stop": fill * (1 - side * STANDBY_STOP),
                           "take": fill * (1 + side * STANDBY_TAKE), "t0": self.now}
                b.coins.remove(c)                     # правила бота дежурную позицию не трогают
                b.st[c] = {"stop": mine[c]["stop"]}   # стоп виден сторожу (guard_stop) и золотому правилу
                opened += 1
        if opened:
            self.events.append(f"🛎 Арена, дежурство: открыто {opened} позиций по стороне рынка "
                               f"({'рост' if side > 0 else 'падение'}) у ботов, которые простаивали {STANDBY_H:g}+ ч.")

    def standby_line(self) -> str:
        n = {b: len(m) for b, m in self.standby.items() if m}
        if not n:
            return ""
        return f"🛎 Дежурство: {len(n)} простаивающих ботов работают по стороне рынка, позиций {sum(n.values())}"

    def _brake(self, dd: float) -> None:
        p = self.prices
        for b, s in self.account.sleeves.items():
            eq = s.equity(p)
            self.bot_peak[b] = max(self.bot_peak.get(b, self.capital_each), eq)
            if b in self.bot_paused:
                continue
            bdd = eq / self.bot_peak[b] - 1
            for bot in self.bots:
                if bot.name == b:
                    half = bdd <= -self.bot_half_dd
                    if half != (getattr(bot, "risk_mult", 1.0) < 1):
                        self.events.append(f"🏟⚠️ «{ARENA_NAMES[b]}»: {bdd:.0%} от своего пика, риск сделок урезан вдвое"
                                           if half else f"🏟✅ «{ARENA_NAMES[b]}» восстановился, риск снова полный")
                    bot.risk_mult = 0.5 if half else 1.0
            if bdd <= -self.bot_stop_dd:
                for bot in self.bots:
                    if bot.name == b:
                        bot.close_all(self._ctx(), f"арена: тормоз бота −{self.bot_stop_dd:.0%}")
                self.bot_paused[b] = f"тормоз: {bdd:.0%} от своего пика"
                self.events.append(f"🏟🛑 Арена: «{ARENA_NAMES[b]}» потерял {bdd:.0%} от своего пика. "
                                   f"Позиции закрыты, бот на паузе. Разберу, что пошло не так.")

    def to_dict(self):
        d = super().to_dict()
        d["arena"] = {"bot_peak": self.bot_peak,
                      "risk_mult": {b.name: getattr(b, "risk_mult", 1.0) for b in self.bots},
                      "adapt_base": getattr(self, "adapt_base", {}),
                      "standby": self.standby, "flat_since": self.flat_since}
        return d

    def load(self) -> bool:
        ok = super().load()
        if ok:
            import json
            a = json.loads((self.cfg.state_dir / "state.json").read_text()).get("arena", {})
            self.bot_peak = {k: float(v) for k, v in a.get("bot_peak", {}).items()}
            self.adapt_base = {k: float(v) for k, v in a.get("adapt_base", {}).items()}
            self.flat_since = {k: float(v) for k, v in a.get("flat_since", {}).items()}
            self.standby = {}
            byname = {b.name: b for b in self.bots}
            for bn, mine in a.get("standby", {}).items():
                b = byname.get(bn)
                if b is None:
                    continue
                for c, sb in mine.items():
                    self.standby.setdefault(bn, {})[c] = sb
                    if c in b.coins:                  # монета дежурной позиции снова изъята у бота
                        b.coins.remove(c)
            for b in self.bots:
                b.risk_mult = float(a.get("risk_mult", {}).get(b.name, 1.0))
            # 29.11: пауза «слишком частые заявки» была из-за лимита на 5 монет при 12 монетах (ошибка, исправлена) — снимаем
            for b, why in list(self.bot_paused.items()):
                if "слишком частые" in why:
                    del self.bot_paused[b]
                    self.events.append(f"▶️ Арена: снял паузу с «{b}» — её поставил старый лимит заявок, рассчитанный на 5 монет.")
        return ok

    def _bot_month_check(self) -> None:
        pass                                      # у арены вместо этого свой тормоз на каждого бота

    def rebalance(self) -> str:
        return "арена: без ребаланса"

    def report(self, daily=False) -> str:
        return self.table("🏟 Арена за день" if daily else "🏟 Арена")

    def weekly_review(self) -> str:
        return self.table("🏟 Арена: итоги недели", week=True)

    def table(self, title="🏟 Арена", week=False) -> str:
        with self.lock:
            p = self.prices
            rows = []
            for b, s in self.account.sleeves.items():
                eq = s.equity(p)
                n = s.wins + s.losses
                dd = eq / max(self.bot_peak.get(b, self.capital_each), 1) - 1
                txt = f"{ARENA_NAMES[b]}: ${eq:,.0f} ({eq / self.capital_each - 1:+.1%}), просадка {dd:.0%}"
                txt += f", сделок {n}, в плюсе {s.wins / n:.0%}" if n else ", сделок пока нет"
                rows.append((eq, b, txt))
            rows.sort(key=lambda x: -x[0])
            coin_eq = self.account.sleeves["coin"].equity(p) if "coin" in self.account.sleeves else None
            lines = [f"{title} (БУМАГА, у каждого бота свой счёт ${self.capital_each:,.0f})"]
            for i, (eq, b, r) in enumerate(rows, 1):
                mark = ""
                if coin_eq is not None and b != "coin":
                    mark = " ✅ лучше монетки" if eq > coin_eq else " ❌ хуже монетки"
                pz = f" ⏸ {self.bot_paused[b]}" if b in self.bot_paused else ""
                lines.append(f"{i}. {r}{mark}{pz}")
            sbl = self.standby_line()
            if sbl:
                lines += ["", sbl]
            ad = self.adapt_lines()
            if ad:
                lines += ["", *ad]
            sh = self.shadow_lines()
            if sh:
                lines += ["", "👥 Тени против старых версий:", *sh]
            return "\n".join(lines)

    def adapt_lines(self) -> list[str]:
        """Адаптивный портфель (1.12): каждая скорость как группа против контролей «как сейчас» и основного счёта.
        Доходность группы = сумма счетов группы против суммы их стартовых денег."""
        sl, p = self.account.sleeves, self.prices

        def grp(names):
            names = [n for n in names if n in sl]
            if not names:
                return None
            eq = sum(sl[n].equity(p) for n in names)
            n_tr = sum(sl[n].wins + sl[n].losses for n in names)
            fees = sum(sl[n].fees for n in names)
            return eq / (self.capital_each * len(names)) - 1, n_tr, fees
        out = []
        # честное сравнение: контроли и основной счёт меряем с того же момента, когда запущен адаптив
        base = self.__dict__.setdefault("adapt_base", {})
        ctrl_names = [n for n in ("orig_ladder", "orig_grid", "orig_breakout") if n in sl]
        main = getattr(self, "main", None)
        now_ctrl = sum(sl[n].equity(p) for n in ctrl_names) if ctrl_names else None
        now_main = None
        if main is not None:
            try:
                now_main = main.account.equity(main.prices)
            except Exception:  # noqa: BLE001
                now_main = None
        if now_ctrl and "ctrl" not in base:
            base["ctrl"] = now_ctrl
        if now_main and "main" not in base:
            base["main"] = now_main
        ctrl = (now_ctrl / base["ctrl"] - 1,) if now_ctrl and base.get("ctrl") else None
        mret = now_main / base["main"] - 1 if now_main and base.get("main") else None
        for tf in ADAPT_TF:
            g = grp(ADAPT_GROUPS.get(tf, []))
            if g is None:
                continue
            r, n_tr, fees = g
            vs = f"; контроль «как сейчас» {ctrl[0]:+.1%}" if ctrl else ""
            out.append(f"• {tf} мин: {r:+.1%}, сделок {n_tr}, комиссии ${fees:,.0f}{vs}")
        if not out:
            return []
        head = "🔄 Адаптивный портфель (быстрый режим + ширина рынка + страховщик), доход группы с запуска:"
        tail = [f"Основной счёт за то же время: {mret:+.1%}"] if mret is not None else []
        return [head, *out, *tail]

    def shadow_lines(self) -> list[str]:
        """Тень против своей базы: разница в $ и хватает ли сделок для вывода."""
        p = self.prices
        sl = self.account.sleeves
        out = []
        for n, base in SHADOW_BASE.items():
            if n not in sl or base not in sl:
                continue
            a, b = sl[n], sl[base]
            diff = a.equity(p) - b.equity(p)
            na, nb = a.wins + a.losses, b.wins + b.losses
            k = min(na, nb)
            verdict = (("✅ тень лучше, можно переносить в основного бота" if diff > 0 else "❌ тень не лучше, оставляем как есть")
                       if k >= SHADOW_MIN_TRADES else f"⏳ рано судить: сделок {k} из {SHADOW_MIN_TRADES}")
            out.append(f"{ARENA_NAMES[n]} vs {ARENA_NAMES[base]}: {diff:+,.0f}$ · {verdict}")
        return out
