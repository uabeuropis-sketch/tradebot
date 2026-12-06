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
import math
import os
import time
from dataclasses import replace

from . import ddbasis, pauses
from .config import CryptoConfig
from .engine import NAMES, Engine
from . import regime_book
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



def _take_text(px: float, take_px: float) -> str:
    """04.12 (Т-828): у тренда CTA цели нет, а формальная «цель» стоит на −90% (bear.CtaTrendBot). Числом в плане
    она сбивала мозг («цель на порядок ниже цены — ошибка расчёта») — пишем словами."""
    if px > 0 and abs(take_px - px) / px >= 0.5:
        return "цели нет (держим тренд до разворота)"
    return f"цель {take_px:.6g}"



HALF_EXIT = float(os.getenv("ARENA_BOT_HALF_EXIT", "0.75"))   # выход из «риск вдвое» — на ¾ порога (−15% при −20%)


def half_state(was_half: bool, dd: float, half_dd: float) -> bool:
    """Т-987 (05.12): бот на пороге −20% от пика мигал «урезан вдвое» ↔ «восстановился» каждую сделку — одно сообщение
    в группу 4 раза за час. Порог без зазора (тот же класс, что Т-727 у мозга). Вход в «вдвое» на −half_dd,
    выход — только когда просадка стала меньше HALF_EXIT × half_dd. Ужесточение: вдвое держится дольше."""
    if was_half:
        return dd <= -half_dd * HALF_EXIT
    return dd <= -half_dd

def trend_risk_account(bot) -> bool:
    """Рукав ЯДРА трендовой семьи (cta, pyramid) меряет риск сделки от капитала счёта (05.12, TREND_RISK_ACCOUNT)."""
    if getattr(bot, "school", False) or os.getenv("TREND_RISK_ACCOUNT", "on").lower() in ("off", "no", "0"):
        return False
    return getattr(bot, "family", "") == "trend" and getattr(bot, "name", "") in ("cta", "pyramid")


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
        # 04.12 таргет загрузки (loadtarget.py): рукав ядра, который торгует, считает размер от капитала × load_k
        eq = max(ctx.account.sleeves[self.name].equity(ctx.prices), 0.0) * float(getattr(self, "load_k", 1.0) or 1.0)
        if getattr(self, "school", False):    # 03.12 учебный кошелёк: риск сделки — доля кошелька (паспорт: ≤1%)
            from . import toolkit
            eq = toolkit.base(self.name, ctx.account, ctx.prices) or eq
        dist = abs(px - stop_px) / px
        if dist <= 0:
            return 0.0
        if trend_risk_account(self):
            # 05.12 (Станислав 18:36 UTC: «тренд торговал копейками… по мерке фондов около $2 200 на монету»): у CTA
            # фондов (AHL, AQR) риск позиции — доля NAV всего счёта, а не рукава; рукав ядра CTA ($1 134) с риском
            # 1% рукава давал заявки по $20. Теперь риск = risk × learning.trade_k × капитал СЧЁТА ÷ стоп; место на
            # монету ≤ TREND_COIN_CAP (30%) счёта. Законы (≤1,5% на сделку, доля капсулы в риск-бюджете, гэп-стресс,
            # плечо, золотой стоп) режет мозг, как всегда. TREND_RISK_ACCOUNT=off — как было (риск от рукава).
            from . import learning
            acc_eq = max(float(ctx.account.equity(ctx.prices) or 0.0), 0.0)
            r = min(self.risk * getattr(self, "risk_mult", 1.0) * learning.trade_k(), 0.01 * learning.trade_k())
            return min(r * acc_eq / dist, acc_eq * float(os.getenv("TREND_COIN_CAP", "0.3") or 0.3))
        cap = self.alloc(ctx) * ctx.mult
        if getattr(self, "school", False):
            # 04.12 аудитор (правило №11): место на монету кошелька (кошелёк / слоты ≈ $167) ниже порога ноги
            # нейтральной книги ($200) — рукав не открылся бы никогда. Риск сделки держит первая часть min().
            from .codex import neutral_min_leg
            cap = max(cap, neutral_min_leg(self.name))
        return min(self.risk * getattr(self, "risk_mult", 1.0) * eq / dist, cap)

    def enter(self, coin, d, px, stop_px, take_px, ctx, why, maker=False, **extra):
        if self.max_side_open:
            same = sum(1 for p in ctx.account.sleeves[self.name].positions.values() if p.qty * d > 0)
            if same >= self.max_side_open:
                return False
        usd = self.size_usd(ctx, px, stop_px)
        if usd <= 5:
            return False
        from .codex import neutral_min_leg
        nm = neutral_min_leg(self.name)
        if usd < nm:
            # 05.12 10:45 NY (нейтраль ядра 0 после 540: relval с капиталом $759 при риске 0,5% и стопе 3 ATR давал ногу
            # ~$60 < $200 и молча не слал ничего — ни сделки, ни отказа). Как у ног кошелька (size_usd, 04.12 аудитор):
            # нога поднимается до порога, если её риск до стопа ≤ закона сделки от всего счёта (1% × режим обучения)
            # и в пределах места рукава. Иначе — не шлём (комиссии съедят мелкую ногу).
            from . import learning
            tot = ctx.account.equity(ctx.prices) if hasattr(ctx.account, "equity") else 0.0
            dist = abs(px - stop_px) / px if px else 0.0
            law = 0.01 * learning.trade_k() * tot
            legs = 2 * int(getattr(self, "k", 0) or 0)       # книга пар: место — капитал рукава на число ног
            sl_eq = max(ctx.account.sleeves[self.name].equity(ctx.prices), 0.0)
            room = max(self.alloc(ctx), sl_eq / legs if legs else 0.0) * ctx.mult
            if nm * dist <= law and nm <= room:
                usd = nm
            else:
                return False
        acc = ctx.account
        fill = acc.fill(self.name, coin, d * usd / px, px, maker,
                        f"{why}; стоп {stop_px:.6g}, {_take_text(px, take_px)}, риск {self.risk * 100:g}% счёта",
                        edge=abs(take_px - px) / px)
        if not acc.last_filled:
            return False
        s = self.st[coin]
        s.update(d=d, entry=fill, stop=stop_px, take=take_px, t0=ctx.now, r=abs(fill - stop_px), best=fill, tbest=ctx.now,
                 **extra)
        return True

    def manage(self, coin, bar, ctx, be_r: float = 0.0, part_r: float = 0.0) -> None:
        """Стоп/тейк внутри свечи (путь open→экстремумы→close, худший порядок для нас).
        part_r (05.12, охотники разведки): на +part_r рисков забрать половину лимиткой, остаток — безубыток и трейлинг."""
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
                if part_r and not s.get("part") and d * (b - s["entry"]) >= part_r * s["r"]:
                    tp = s["entry"] + d * part_r * s["r"]
                    acc.fill(self.name, coin, -q / 2, tp, True,
                             f"{ARENA_NAMES.get(self.name, self.name)}: забираю половину на +{part_r:g}R, остаток — безубыток")
                    s["part"], s["be"] = True, True
                    s["stop"] = s["entry"] * (1 + d * 0.002)
                    q = acc.sleeves[self.name].pos(coin).qty
                    if not q:
                        self._flat(coin)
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

    @staticmethod
    def add_k(n: int, d: int, new_stop: float, avg: float) -> tuple[float, float, str]:
        """Размер доливки (05.12 Станислав 08:17–08:20 UTC: «зафиксировать прибыль и тогда увеличивать доливки»).
        PYR_ADD_MODE: equal — каждая часть с равным риском (классика «черепах»); down — убывающие (1, ½, ⅓…, Livermore);
        up — растущие ×(1 + PYR_ADD_STEP·(n−1)) начиная со 2-й доливки, ТОЛЬКО на защищённой прибыли: общий стоп
        сразу не хуже средней цены всей позиции (безубыток), а риск самой доливки — не больше закона сделки (law_usd)."""
        mode = os.getenv("PYR_ADD_MODE", "up").strip().lower()
        if mode == "down":
            return 1.0 / (n + 1), new_stop, ", доливка убывающая"
        if mode == "up" and n >= 2:
            be = max(new_stop, avg) if d > 0 else min(new_stop, avg)
            k = 1.0 + float(os.getenv("PYR_ADD_STEP", "0.5") or 0.5) * (n - 1)
            return k, be, f", доливка ×{k:g} на защищённой прибыли (стоп ≥ безубытка всей позиции)"
        return 1.0, new_stop, ""

    def law_usd(self, ctx, px: float, stop_px: float) -> float:
        """Закон сделки: риск одной части ≤ 1% капитала рукава (в режиме обучения на демо — ×learning.trade_k)."""
        from . import learning
        eq = max(ctx.account.sleeves[self.name].equity(ctx.prices), 0.0)
        dist = abs(px - stop_px) / px
        return 0.01 * learning.trade_k() * eq / dist if dist > 0 else 0.0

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
                k, new_stop, how = self.add_k(s["n"], d, new_stop, acc.sleeves[self.name].pos(coin).avg)
                usd = min(self.size_usd(ctx, px, new_stop) * k, self.alloc(ctx) * ctx.mult - abs(q) * px,
                          self.law_usd(ctx, px, new_stop))
                if usd > 5:
                    acc.fill(self.name, coin, d * usd / px, px, False,
                             f"пирамида: докупка {s['n'] + 1} из {self.units}, позиция в плюсе на "
                             f"{self.add_atr:g} ATR, общий стоп подтянут до {new_stop:.6g}{how}", edge=self.stop_atr * s["atr"] / px)
                    if acc.last_filled:
                        s["n"] += 1
                s["last"] = px
                s["stop"] = max(s["stop"], new_stop) if d > 0 else min(s["stop"], new_stop)
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        reg = s.get("reg", 0)
        if reg > 0 and bar.high > s["hh"]:
            d, px = 1, max(s["hh"], bar.open)
        elif reg < 0 and bar.low < s["ll"]:
            d, px = -1, min(s["ll"], bar.open)
        else:
            return
        if not ctx.can_open:
            # 05.12 аудитор: пирамида ядра — 0 позиций за весь обвал, ни одной заявки мозгу. Пробой, не ставший
            # заявкой, теперь виден в состоянии (state.json → bots.pyramid.<монета>.miss): кто его съел до мозга
            s["miss"] = [int(ctx.now), "пробой есть, входы закрыты движком (can_open: пауза, место, книга режимов)"]
            return
        stop = px - d * self.stop_atr * s["atr"]
        why = f"пирамида: пробой 10-дневного {'максимума' if d > 0 else 'минимума'}, рынок {'растёт' if d > 0 else 'падает'}"
        if self.enter(coin, d, px, stop, 0.0, ctx, why, n=1, last=px):
            s["take"] = 0.0
        elif not ctx.account.sleeves[self.name].pos(coin).qty:
            s["miss"] = [int(ctx.now), f"пробой есть, заявка не ушла: размер ${self.size_usd(ctx, px, stop):,.0f} "
                                       f"(≤ $5 или лимит позиций на сторону)"]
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
            self.st[coin]["cool_until"] = pauses.until(ctx.now)   # 04.12: было «до конца суток»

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
        # 05.12 аудитор (чекап ТР1 06:00 NY: sch_flush BTC выбило стопом через минуту, ZEC — тоже в обвале): стоп стоял
        # на фиксированном 1% за экстремумом окна — в шоке часовой диапазон 4–5%, и 1% — это шум, а не отмена идеи.
        # Как у фондов: запас стопа от волатильности — не меньше FLUSH_STOP_RANGE (0,25) диапазона окна. Риск в деньгах
        # тот же: размер = риск ÷ расстояние до стопа (RiskBot.size_usd), шире стоп — меньше позиция.
        buf = max(0.01, float(os.getenv("FLUSH_STOP_RANGE", "0.25")) * (hi - lo) / ext) if ext > 0 else 0.01
        stop = ext * (1 - d * buf)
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


# ---------- капсулы по образцу фондов (01.12.2026, сверка с фондами; docs/PODS_RU.md) ----------
def _ema_last(xs, n):
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e += k * (x - e)
    return e


def _rsi(xs, n=14):
    if len(xs) <= n:
        return 50.0
    g = l_ = 0.0
    for a, b in zip(xs[-n - 1:-1], xs[-n:]):
        d = b - a
        g, l_ = g + max(d, 0), l_ + max(-d, 0)
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


class EnsembleBot(RiskBot):
    """Капсула «много слабых сигналов» (Renaissance, Two Sigma): ни один признак не решает сам; вход, когда большинство
    из 5 независимых признаков согласны. Признаки: тренд EMA 20/50 (1ч), импульс 24 ч, RSI 14 (возврат к среднему,
    голосует против крайностей), пробой 48 ч, BTC за 24 ч. Счёт −5…+5, вход при |счёт| ≥ need, стоп 2 ATR (4ч),
    цель 3 ATR, трейлинг 1R; выход, если счёт развернулся. Риск 1% счёта капсулы."""
    name = "ensemble"

    def __init__(self, coins, need=3, stop_atr=2.0, take_atr=3.0, risk=0.01):
        super().__init__(coins)
        self.need, self.stop_atr, self.take_atr, self.risk = need, stop_atr, take_atr, risk
        self.trail_r = 1.0
        self.btc24 = 0.0

    def score(self, hist, btc24: float) -> int:
        cl = [b.close for b in hist[-200:]]
        if len(cl) < 60:
            return 0
        v = [1 if _ema_last(cl, 20) > _ema_last(cl, 50) else -1,
             1 if cl[-1] > cl[-25] else -1]
        r = _rsi(cl)
        v.append(1 if r < 30 else (-1 if r > 70 else 0))
        hi, lo = max(b.high for b in hist[-49:-1]), min(b.low for b in hist[-49:-1])
        v.append(1 if cl[-1] > hi else (-1 if cl[-1] < lo else 0))
        v.append(1 if btc24 > 0.01 else (-1 if btc24 < -0.01 else 0))
        return sum(v)

    def on_hour(self, coin, hist, ctx):
        if coin == "BTC" and len(hist) > 25:
            self.btc24 = hist[-1].close / hist[-25].close - 1
        s = self.st[coin]
        s["atr"] = atr4(hist)
        s["sc"] = self.score(hist, self.btc24)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        sc = s.get("sc", 0)
        if q:
            if sc * (1 if q > 0 else -1) <= -self.need:      # большинство признаков против позиции
                ctx.account.close(self.name, coin, bar.close, f"{ARENA_NAMES[self.name]}: признаки развернулись ({sc:+d})")
                self._flat(coin)
                return
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        a = s.get("atr")
        if not (ctx.can_open and a and abs(sc) >= self.need):
            return
        d, px = (1 if sc > 0 else -1), bar.close
        self.enter(coin, d, px, px - d * self.stop_atr * a, px + d * self.take_atr * a, ctx,
                   f"ансамбль: {abs(sc)} из 5 признаков за {'лонг' if d > 0 else 'шорт'}")
        s["sc"] = 0                                       # до следующего часа не входим повторно


class RelValBot(RiskBot):
    """Капсула «относительная стоимость» (D. E. Shaw, статистический арбитраж): раз в сутки монеты ранжируются по
    ходу за 7 дней относительно BTC; лонг 2 самых сильных, шорт 2 самых слабых — портфель почти без ставки на рынок.
    Стоп 3 ATR, выход через 72 ч или при следующей перестановке, если монета выпала из краёв."""
    name = "relval"

    def __init__(self, coins, k=2, lookback_h=168, hold_h=72.0, stop_atr=3.0, risk=0.005):
        super().__init__(coins)
        self.k, self.lb, self.hold, self.stop_atr, self.risk = k, lookback_h, hold_h, stop_atr, risk
        self.rel: dict = {}
        self.want: dict = {}
        self.day = -1

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s["atr"] = atr4(hist)
        if len(hist) > self.lb:
            self.rel[coin] = hist[-1].close / hist[-self.lb - 1].close - 1
        day = int(ctx.now // 86400)
        # 05.12 H6 (паритет риска): пустая книга (ноги не открылись, стопы выбили, мозг отказал) не ждёт новых суток —
        # рейтинг пересчитывается через час, как у PairsBot (правило №11). Живые ноги ведём до суточной перестановки.
        empty = not any(p.qty for p in ctx.account.sleeves[self.name].positions.values()) \
            if self.name in ctx.account.sleeves else False
        retry = empty and self.day != -1 and ctx.now - getattr(self, "t_rank", 0) >= 3600
        if (day != self.day or retry) and len(self.rel) >= 2 * self.k + 2 and "BTC" in self.rel:
            self.day = day
            self.t_rank = ctx.now
            if retry:
                for st in self.st.values():
                    st.pop("done_day", None)
            b = self.rel["BTC"]
            ranked = sorted((c for c in self.rel if c != "BTC"), key=lambda c: self.rel[c] - b)
            from .bear import free_side       # 04.12: не брать монету, которую другой рукав держит во встречную сторону
            shr = getattr(self, "shared", False)
            sh = [c for c in ranked if free_side(ctx, self.name, c, -1, shr)][:self.k]
            lg = [c for c in reversed(ranked) if c not in sh and free_side(ctx, self.name, c, 1, shr)][:self.k]
            # 04.12 чекап 09:00 NY (Т-803, Т-807): в падении лонг-ноги заняты встречными шортами других рукавов —
            # книга становилась голым шортом. Нейтральная книга — только парами: ног каждой стороны поровну.
            n = min(len(sh), len(lg))
            sh, lg = sh[:n], lg[:n]
            self.want = {c: -1 for c in sh}
            self.want.update({c: 1 for c in lg})

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        w = self.want.get(coin, 0)
        if q:
            # 03.12 А-3: после перезапуска рейтинг ещё не пересчитан (self.day == -1) — ноги не закрываем как
            # «вышедшие из краёв» (03.12 00:54 relval закрыл ATOM и VVV через 53 мин после входа), ведём по стопу
            if self.day != -1 and w * (1 if q > 0 else -1) <= 0:
                ctx.account.close(self.name, coin, bar.close, f"{ARENA_NAMES[self.name]}: монета вышла из краёв рейтинга")
                self._flat(coin)
                return
            if self.time_stop(coin, ctx, self.hold, bar.close):
                return
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        a = s.get("atr")
        if not (w and ctx.can_open and a) or s.get("done_day") == self.day:
            return
        px = bar.close
        if self.enter(coin, w, px, px - w * self.stop_atr * a, px + w * 3 * self.stop_atr * a, ctx,
                      f"относительная стоимость: {'сильнейшая' if w > 0 else 'слабейшая'} из монет за 7 дней (ход к BTC)"):
            s["done_day"] = self.day


# 01.12: ансамбль (EnsembleBot) на годе истории −4…−17%/мес при любых порогах — страховочную проверку не прошёл
# (validate.py: катастрофа хуже −5%/мес), на арену не пускаем; класс остаётся для ученика с весами признаков.


RANGE_STOPS = 3.0        # мозг не ставит золотой стоп ближе 3 часовых диапазонов — так и считаем риск ноги
BOOK_RISK_SHARE = 0.85   # книга пар занимает не больше 85% бюджета риска бота (2% капитала до стопов)


# 06.12 критик PR 576: отдых получает только монета, которую мозг не пустил из-за неё самой. Отказ по размеру
# («нога пары $121 < $200»), пыль ниже тикета и пустая причина от монеты не зависят — иначе пересмотры положили бы
# на час всю нейтральную вселенную.
_SIZE_REFUSALS = ("нога нейтральной пары",)


def _leg_refused_by_coin(why: str) -> bool:
    w = (why or "").strip()
    return bool(w) and not w.startswith(_SIZE_REFUSALS)


class PairsBot(RiskBot):
    """Рыночно-нейтральная книга (01.12, просьба Станислава «монеты не похожие на биткоин»): раз в every_h часов
    сравнивает монеты по ходу за lookback_h часов и берёт k самых сильных в лонг и k самых слабых в шорт на равные
    доллары (mode=+1 — продолжение силы; mode=−1 — возврат к среднему). Рынок целиком вверх или вниз почти не
    влияет: лонги и шорты гасят друг друга, зарабатываем только на разнице монет. Стоп каждой ноги stop от входа."""
    name = "pairs"

    def __init__(self, coins, k=3, lookback_h=168, every_h=24, stop=0.06, gross=1.0, mode=1, beta_neutral=False):
        super().__init__(coins)
        self.k, self.lookback, self.every, self.stop, self.gross, self.mode = k, lookback_h, every_h, stop, gross, mode
        # 04.12 (как у маркет-нейтральных фондов): нейтральность по риску, а не по долларам — нога ∝ 1/бета к BTC,
        # тогда бета-доллары лонгов и шортов равны и общий ход рынка гасится и для «бешеных» монет
        self.beta_neutral = beta_neutral
        self.beta: dict = {}
        self._btc: list = []
        self.score: dict = {}
        self.rng: dict = {}                    # средний часовой диапазон монеты за сутки, доля цены
        self.last_hour = None
        self.last_rebal = None

    def on_hour(self, coin, hist, ctx):
        hour = ctx.now // 3600
        tail = [b for b in hist[-24:] if b.close > 0]
        if tail:
            self.rng[coin] = sum((b.high - b.low) / b.close for b in tail) / len(tail)
        if self.last_rebal is None:
            # 01.12: после перезапуска (сервер обновляется из main до 6 раз в час) счётчик часов терялся, и бот,
            # ждавший смены часа внутри одного процесса, не торговал ни разу. Время пересмотра берём из открытых ног.
            t0 = [s.get("t0") for s in self.st.values() if s and s.get("t0")]
            if t0:
                self.last_rebal = max(t0) // 3600
        if self.last_rebal is not None and hour - self.last_rebal < self.every:
            # 04.12 аудитор (правило №11): пустая книга (не открылась, ноги ниже порога, мозг отказал, остались одни
            # пылинки) пересмотр не ждёт сутки (every_h) — пробует снова через час. Пыль живой ногой не считается.
            from .paper import is_live
            if not any(is_live(p, ctx.prices.get(c) or p.avg) for c, p in ctx.account.sleeves[self.name].positions.items()):
                self.last_rebal = hour - self.every
        if len(hist) > self.lookback and hist[-1 - self.lookback].close > 0:
            self.score[coin] = (hour, hist[-1].close / hist[-1 - self.lookback].close - 1)
        if self.beta_neutral and len(hist) > self.lookback:
            r = [math.log(hist[i].close / hist[i - 1].close) for i in range(len(hist) - self.lookback, len(hist))
                 if hist[i - 1].close > 0 and hist[i].close > 0]
            if coin == "BTC":
                self._btc = r
            elif self._btc and len(r) == len(self._btc) and len(r) > 24:
                mb = sum(self._btc) / len(r)
                ma = sum(r) / len(r)
                var = sum((x - mb) ** 2 for x in self._btc)
                cov = sum((a - ma) * (b - mb) for a, b in zip(r, self._btc))
                if var > 0:
                    self.beta[coin] = min(max(cov / var, 0.3), 3.0)
        # 04.12 (А-3): пересмотр пробовали только на первой монете нового часа — после ежечасного перезапуска сервера
        # оценок других монет ещё не было, пересмотр откладывался, и pairs не пересматривал книгу с 02.12 19:00 (>30 ч).
        # Теперь пробуем на каждой монете, пока пересмотр не сделан (повтор держит every_h).
        if self.last_rebal is None or hour - self.last_rebal >= self.every:
            self._rebalance(ctx, hour)
        self.last_hour = hour

    def dist(self, coin: str) -> float:
        """Дистанция стопа ноги. 05.12 Р-23 (игла ALGO −13% выбила pairs и pairs_bn): у копий со stop_atr стоп — от
        хода монеты (stop_atr средних часовых диапазонов за сутки, 3–15%), размер ноги ужимается под тот же риск."""
        k = getattr(self, "stop_atr", 0.0)
        r = self.rng.get(coin, 0.0)
        if k and r > 0:
            return min(max(k * r, 0.03), 0.15)
        return self.stop

    def _legs(self, want: dict, eq: float, k: int) -> dict:
        """Ноги книги: равные доллары (или равные бета-доллары), ужатые так, чтобы сумма стопов всех ног влезла в 85%
        бюджета риска бота. Сумма, а не чистый риск: пара может проиграть обеими ногами (расхождение), и линия паузы
        бота 2% (Р-9) считается по сумме стопов — её ослабление только по «да» Станислава."""
        if not want:
            return {}
        legs = {c: eq * self.gross / (2 * k) for c in want}
        if self.beta_neutral:
            # нога_i = G / Σ(1/β) / β_i: бета-доллары каждой ноги равны, сумма ног — прежний валовой размер
            inv = {c: 1 / self.beta.get(c, 1.0) for c in want}
            tot = sum(inv.values()) or 1.0
            legs = {c: eq * self.gross * inv[c] / tot for c in want}
        # 04.12 (сервер 03:00 UTC): 6 ног по $1,4–2,6 тыс. не влезали в риск бота до золотых стопов (2% капитала, стоп
        # не ближе 3 часовых диапазонов) — книга сама ужата в 85% бюджета риска, ноги идут попеременно лонг/шорт.
        risk = sum(legs[c] * max(self.dist(c), RANGE_STOPS * self.rng.get(c, 0.0)) for c in want)
        from . import learning                 # 05.12 обучение на демо: книга риска ×2, как pilot.book_risk
        room = BOOK_RISK_SHARE * 0.02 * learning.nonbase_k() * eq
        if risk > room > 0:
            legs = {c: v * room / risk for c, v in legs.items()}
        return legs

    def _rebalance(self, ctx, hour):
        if self.last_rebal is not None and hour - self.last_rebal < self.every:
            return
        fresh = {c: v for c, (h, v) in self.score.items() if hour - h <= 2 and c in ctx.prices}
        # 80% монет с оценкой (у новой монеты без 7 дней истории оценки нет — она не должна держать пересмотр всей книги)
        need = max(2 * self.k + 2, int(0.8 * sum(1 for c in self.score if c in ctx.prices)))
        if len(fresh) < need:
            return                                 # монеты часа ещё подходят; пересмотр на следующей
        order = sorted(fresh, key=lambda c: fresh[c], reverse=self.mode > 0)
        from .bear import crowded, free_side  # 04.12: в учебном кошельке не брать монету, занятую ядром во встречную
        # 05.12: и сначала монеты, где ядро не стоит в ту же сторону (иначе нога упирается в гэп-стресс монеты, $0)
        # 05.12 (чекапы: sch_pairs_rev NEAR 7 откатов за час, −$2 комиссиями): нога, которую мозг не пустил и из-за которой
        # пара откатилась, час не предлагается — пересмотр берёт следующую по рейтингу монету (перелив), а не повтор
        ref = {c: t for c, t in self.__dict__.setdefault("_refused", {}).items() if t > ctx.now}
        self._refused = ref
        order = [c for c in order if c not in ref]
        lg0 = [c for c in order if free_side(ctx, self.name, c, 1)]
        lg = ([c for c in lg0 if not crowded(ctx, self.name, c, 1)] + [c for c in lg0 if crowded(ctx, self.name, c, 1)])[:self.k]
        sh0 = [c for c in reversed(order) if c not in lg and free_side(ctx, self.name, c, -1)]
        sh = ([c for c in sh0 if not crowded(ctx, self.name, c, -1)] + [c for c in sh0 if crowded(ctx, self.name, c, -1)])[:self.k]
        want = {c: 1 for c in lg}
        want.update({c: -1 for c in sh})
        acc = ctx.account
        sl = acc.sleeves[self.name]
        for c in list(sl.positions):
            q = sl.pos(c).qty
            if q and want.get(c, 0) * q <= 0:
                acc.close(self.name, c, ctx.prices[c], f"пары: {c} выпала из выбора (пересмотр раз в {self.every} ч)")
                if c in self.st:
                    self.st[c] = {}
        if not ctx.can_open:
            # 01.12: раньше пересмотр помечался сделанным и при закрытых входах — бот ждал ещё сутки и стоял без дела
            if self.last_hour != hour:
                print(f"{self.name}: входы закрыты (пауза/лимит арены), пересмотр повторю через час", flush=True)
            return
        self.last_rebal = hour
        eq = max(sl.equity(ctx.prices), 0.0)
        if getattr(self, "school", False):
            # 04.12 (neutral_share 0 после PR 463): в учебном кошельке размер — от кошелька, как у всех учебных рукавов
            # (Strategy.alloc, RiskBot.size_usd), а не от капитала рукава: у нейтральных рукавов было $6–72, ноги
            # выходили $0,2–3,6 и не проходили порог ноги. Риск держат законы кошелька и счёта (pilot.risk_room).
            from . import toolkit
            eq = toolkit.base(self.name, acc, ctx.prices) or eq
        from .codex import neutral_min_leg
        mn = neutral_min_leg(self.name)
        # 04.12: при малом бюджете риска (кошелёк $2 тыс., 2% до стопов) 3 пары по $190 не проходили порог ноги $200 —
        # книга не открывалась вовсе. Как у фондов: меньше пар, но ноги достаточного размера (k → k−1 → … → 1).
        for kk in range(self.k, 0, -1):
            wk = {c: d for c, d in want.items() if c in lg[:kk] or c in sh[:kk]}
            legs = self._legs(wk, eq, kk)
            if not legs or not mn or min(legs.values()) >= mn:
                break
        want = wk
        lg_ok, sh_ok = [c for c in want if want[c] > 0], [c for c in want if want[c] < 0]
        seq = [c for pair in zip(lg_ok, sh_ok) for c in pair] + lg_ok[len(sh_ok):] + sh_ok[len(lg_ok):]
        what = "сильнейшие в лонг, слабейшие в шорт" if self.mode > 0 else "отставшие в лонг, ушедшие вперёд в шорт"
        # 04.12 аудитор: потолки риска судят ногу пары вместе с остальными ногами этого пересмотра (riskdial.pair_extras),
        # иначе первая нога (шорт BTC) несёт всю бету и упирается в VaR, а гасящая её вторая до проверки не доходит
        self.plan_legs = {c: (want[c] * legs[c], self.stop) for c in seq
                          if not sl.pos(c).qty and c in self.st and c in legs}
        self._tried_no = []
        try:
            opened = self._open_legs(ctx, seq, want, legs, sl, acc, fresh, what)
        finally:
            self.plan_legs = {}
        # критик 05.12: потолки VaR судили ногу вместе с парой — значит, пара входит целиком или не входит. Вошла
        # одна сторона (вторую отклонили) — откатываем вошедшие ноги этого пересмотра сразу, а не через час сироты
        sides = {1 if (sl.pos(c).qty or 0) > 0 else -1 for c in opened if sl.pos(c).qty}
        if opened and len(sides) < 2:
            cool = float(os.getenv("PAIR_REFUSED_S", "3600") or 0)
            for c in self.__dict__.get("_tried_no", []):
                if cool > 0:
                    self._refused[c] = ctx.now + cool      # нога, которую не пустил мозг, — час не предлагаем
            for c in opened:
                if sl.pos(c).qty:
                    acc.close(self.name, c, ctx.prices[c], "пары: вторая сторона не вошла — откат ноги, пара целиком или никак")
                    self._flat(c)

    # отдых отклонённых ног переживает перезапуск (сервер обновляется до 6 раз в час; после перезапуска пересмотр сразу)
    def to_dict(self):
        return {**self.st, "_refused": dict(self.__dict__.get("_refused") or {})}

    def load(self, d):
        super().load(d)
        self._refused = {c: float(t) for c, t in ((d or {}).get("_refused") or {}).items()}

    def _open_legs(self, ctx, seq, want, legs, sl, acc, fresh, what) -> list:
        opened = []
        for c in seq:
            d = want[c]
            if sl.pos(c).qty or c not in self.st:
                continue
            self.plan_legs.pop(c, None)              # эта нога сейчас подаётся заявкой — не считаем её дважды
            px = ctx.prices[c]
            leg = legs[c]
            from .codex import neutral_min_leg
            if leg < neutral_min_leg(self.name):   # 04.12: ноги $4–40 отдавали всё комиссиям — такую книгу не открываем
                break
            dd = self.dist(c)
            fill = acc.fill(self.name, c, d * leg / px, px, False,
                            f"пары ({what}): {c} {fresh[c]:+.1%} за {self.lookback // 24} дн; стоп {dd:.1%} от входа; "
                            f"вторая сторона книги гасит общий ход рынка", edge=dd)
            if acc.last_filled:
                self.st[c] = {"d": d, "entry": fill, "stop": fill * (1 - d * dd), "t0": ctx.now, "dist": dd}
                opened.append(c)
            elif _leg_refused_by_coin(getattr(acc, "last_why", "")):
                self.__dict__.setdefault("_tried_no", []).append(c)   # мозг не пустил ногу из-за самой монеты
        return opened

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
            ctx.account.close(self.name, coin, px, f"пары: СТОП ноги {coin} ({s.get('dist', self.stop):.1%} от входа)")
            self.st[coin] = {}



class RatioGridBot(PairsBot):
    """04.12 (Станислав: «сетке найти другую работу»; аудитор, закон №2: «сетка на ETH/BTC»). Сетка не на цене монеты,
    а на отношении ETH/BTC: общий ход рынка (в том числе шок у BTC) гасится, остаётся только расхождение двух монет.
    Как у фондов относительной стоимости (D. E. Shaw, Millennium-подов «пары», мейкеры кросс-пар): z-оценка отношения
    за lookback_h часов; при |z| ≥ k открыт k-й лот (до levels), ETH дорогой к BTC — шорт ETH + лонг BTC на равные
    доллары, дешёвый — наоборот. Лот k закрывается, когда отношение вернулось на шаг (|z| ≤ k−1). Последний лот не
    закрывается на средней: дальше прибыль ведёт скольжение (устав У6) — выход, когда z отдал trail шага от лучшего.
    Стоп пары: |z| ≥ stop_z или нога −leg_stop от входа (закрываются ОБЕ ноги — голой ноги не бывает), по времени
    max_h часов; после стопа новый вход — когда сигнал взведён заново (отношение прошло среднюю), пауз по часам нет.
    Книга ужата под 85% бюджета риска бота до стопов ног, как у pairs. Входы — мейкером.
    Год истории (часовые свечи, комиссии): 2 уровня +$162 (+0,13%/мес на $10 тыс. при книге ≤ $2,1 тыс. на ногу),
    3 уровня +$66, окно 72 ч +$7 — преимущество маленькое, но плюс во всех вариантах; судья — живая арена."""
    name = "pairs_ethbtc"

    def __init__(self, coins, a="ETH", b="BTC", lookback_h=168, levels=2, stop_z=4.0, leg_stop=0.08, trail=0.5,
                 min_step=0.006, max_h=168):
        super().__init__([a, b])
        self.a, self.b = a, b
        self.lookback, self.levels, self.stop_z, self.leg_stop = lookback_h, levels, stop_z, leg_stop
        self.trail, self.min_step, self.max_h = trail, min_step, max_h
        self.cl: dict = {a: {}, b: {}}
        self.book: dict = {}       # {"d": сторона ETH, "units": [(z входа, qty_a, qty_b)], "t0", "best"}
        self.cool_until = 0
        self.rearm = False         # после стопа новый вход — только когда сигнал сработает заново (|z| < 1, потом ≥ 1)
        self.last_z = None

    def _after_stop(self, ctx):
        # закон 03–04.12: пауз по часам нет (pauses.py, ≤ 1 мин); повтор держит сам сигнал — взвод заново через среднюю
        self.cool_until = pauses.until(ctx.now)
        self.rearm = True

    # 04.12: сервер перезапускается до 6 раз в час — книга лотов и пауза после стопа должны переживать перезапуск
    def to_dict(self):
        return {"st": self.st, "book": self.book, "cool": self.cool_until, "rearm": self.rearm}

    def load(self, d):
        d = d or {}
        for c in self.coins:
            if c in (d.get("st") or {}):
                self.st[c] = d["st"][c]
        self.book = dict(d.get("book") or {})
        if self.book.get("units"):
            self.book["units"] = [tuple(u) for u in self.book["units"]]
        self.cool_until = d.get("cool", 0)
        self.rearm = bool(d.get("rearm"))

    def zscore(self):
        ca, cb = self.cl[self.a], self.cl[self.b]
        ts = sorted(set(ca) & set(cb))[-(self.lookback + 1):]
        if len(ts) < max(48, self.lookback // 2):
            return None
        x = [math.log(ca[t] / cb[t]) for t in ts]
        m = sum(x) / len(x)
        sd = (sum((v - m) ** 2 for v in x) / (len(x) - 1)) ** 0.5
        sd = max(sd, self.min_step)           # шаг сетки не меньше min_step: иначе комиссия четырёх ног съест шаг
        return (x[-1] - m) / sd

    def on_hour(self, coin, hist, ctx):
        if coin not in self.cl:
            return
        cl = self.cl[coin]
        for bar in hist[-(self.lookback + 2):]:
            if bar.close > 0:
                cl[bar.t] = bar.close
        for t in sorted(cl)[:-(self.lookback + 48)]:
            cl.pop(t, None)
        if coin != self.b and coin != self.a:
            return
        ta, tb = max(self.cl[self.a] or [0]), max(self.cl[self.b] or [0])
        if ta != tb or not ta:
            return                                         # вторая монета этого часа ещё не пришла
        z = self.zscore()
        self.last_z = z
        if z is None or self.a not in ctx.prices or self.b not in ctx.prices:
            return
        self._step(z, ctx)

    def _qty(self, ctx):
        acc = ctx.account
        sl = acc.sleeves[self.name]
        return sl.pos(self.a).qty, sl.pos(self.b).qty

    def _close_all(self, ctx, why, px=None):
        acc = ctx.account
        for c in (self.a, self.b):
            if acc.sleeves[self.name].pos(c).qty:
                acc.close(self.name, c, (px or {}).get(c, ctx.prices[c]), why)
            self.st[c] = {}
        self.book = {}

    def _close_unit(self, ctx, why):
        u = self.book["units"].pop()
        acc = ctx.account
        qa, qb = self._qty(ctx)
        for c, q, held in ((self.a, u[1], qa), (self.b, u[2], qb)):
            q = q if abs(q) <= abs(held) else held
            if q:
                acc.fill(self.name, c, -q, ctx.prices[c], True, why)
        if not self.book["units"]:
            self._close_all(ctx, why)

    def _step(self, z, ctx):
        qa, qb = self._qty(ctx)
        if self.book and not (qa or qb):
            self.book = {}                                 # ноги закрыл стоп/мозг — книга пуста
        if self.book:
            d = self.book["d"]
            dev = -d * z                                   # насколько отношение ещё против нас (в шагах)
            hours = (ctx.now - self.book["t0"]) / 3600
            if dev >= self.stop_z:
                self._after_stop(ctx)
                return self._close_all(ctx, f"ETH/BTC: СТОП пары — отношение ушло на {dev:.1f} шага от средней")
            if hours >= self.max_h:
                return self._close_all(ctx, f"ETH/BTC: стоп по времени {self.max_h} ч — отношение не вернулось")
            n = len(self.book["units"])
            if n > 1 and dev <= n - 1:
                return self._close_unit(ctx, f"ETH/BTC: лот {n} закрыт — отношение вернулось на шаг (z {z:+.2f})")
            if n == 1 and dev <= 0:
                best = min(self.book.get("best", 0.0), dev)
                self.book["best"] = best
                if dev >= best + self.trail or dev <= -self.stop_z:
                    return self._close_all(ctx, f"ETH/BTC: прибыль за средней отдана на {self.trail} шага — "
                                                f"скольжение закрыло пару (z {z:+.2f})")
                return
            if n < self.levels and dev >= n + 1 and ctx.can_open:
                self._open_unit(d, z, ctx)
            return
        if self.rearm and abs(z) < 1:
            self.rearm = False                                 # отношение вернулось к средней — сигнал взведён заново
        if self.rearm or ctx.now < self.cool_until or not ctx.can_open or abs(z) < 1 or abs(z) >= self.stop_z - 1:
            return
        self._open_unit(-1 if z > 0 else 1, z, ctx)

    def _open_unit(self, d, z, ctx):
        acc = ctx.account
        sl = acc.sleeves[self.name]
        eq = max(sl.equity(ctx.prices), 0.0)
        # все лоты обеих ног до их стопов — не больше 85% бюджета риска бота (2% счёта), как у pairs
        unit = BOOK_RISK_SHARE * 0.02 * eq / (self.leg_stop * 2 * self.levels)
        pa, pb = ctx.prices[self.a], ctx.prices[self.b]
        k = len(self.book.get("units", [])) + 1
        why = (f"сетка ETH/BTC, лот {k}/{self.levels}: отношение {'дороже' if z > 0 else 'дешевле'} средней 7 дн. на "
               f"{abs(z):.1f} шага — {'шорт' if d < 0 else 'лонг'} ETH + {'лонг' if d < 0 else 'шорт'} BTC на равные "
               f"доллары; общий ход рынка гасится")
        fa = acc.fill(self.name, self.a, d * unit / pa, pa, True, why, edge=self.leg_stop)
        if not acc.last_filled:
            return
        qa = acc.last_filled                               # мозг мог урезать первую ногу — вторая ровно в доллары
        fb = acc.fill(self.name, self.b, -qa * fa / pb, pb, True, why, edge=self.leg_stop)
        if not acc.last_filled:
            acc.close(self.name, self.a, pa, "ETH/BTC: вторую ногу не пустили — первую закрываю, голой ноги не держим")
            return
        qb = -qa * fa / pb
        if not self.book:
            self.book = {"d": d, "units": [], "t0": ctx.now, "best": 0.0}
        self.book["units"].append((z, qa, qb))
        for c, f, s in ((self.a, fa, d), (self.b, fb, -d)):
            st = self.st.setdefault(c, {})
            if not st.get("entry"):
                st.update({"d": s, "entry": f, "stop": f * (1 - s * self.leg_stop), "t0": ctx.now})

    def on_bar(self, coin, bar, ctx):
        s = self.st.get(coin) or {}
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if not q:
            if s:
                self.st[coin] = {}
            return
        stop = s.get("stop")
        if stop and ((bar.low <= stop) if q > 0 else (bar.high >= stop)):
            px = min(stop, bar.open) if q > 0 else max(stop, bar.open)
            self._after_stop(ctx)
            self._close_all(ctx, f"ETH/BTC: СТОП ноги {coin} ({self.leg_stop:.0%} от входа) — закрыты обе ноги",
                            px={coin: px})


class ScalpBot(RiskBot):
    """Капсула «скальпинг» (01.12, опыт Станислава: 100–200 микросделок в день на 5 монетах). Работает на 5-минутных
    свечах (fast_tf). В сторону 4-часового движения (EMA 48 пятиминуток) ставит ЛИМИТКУ у края часового диапазона:
    лонг — у нижней четверти, шорт — у верхней. Лимитка исполнена, только если цена прошла СКВОЗЬ неё (FILL_PEN, как
    в строгой проверке), и живёт 15 минут. Цель +take, стоп −stop, через hold_min минут без цели — выход по рынку.
    Комиссии честные (лимитка входа и цели — мейкер, стоп и выход по времени — тейкер). Риск 0,5% счёта капсулы."""
    name = "scalp"
    COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE")
    # 02.12 (надзор): 4 лонга альтов по ~$3,9 тыс. выбило одним ходом рынка (−$63; ночью то же −$200) — это одна
    # ставка ×4. Монеты капсулы связаны с BTC, поэтому в одну сторону не больше 2 позиций: риск ≤ 1% капсулы.
    max_side_open = 2

    def __init__(self, coins, take=0.004, stop=0.003, hold_min=30, ttl_min=15, pen=0.0005, risk=0.005):
        super().__init__([c for c in coins if c in self.COINS] or list(coins)[:5])
        self.take, self.stop, self.hold, self.ttl, self.pen, self.risk = take, stop, hold_min * 60, ttl_min * 60, pen, risk

    def on_hour(self, coin, hist, ctx):                    # здесь «час» = закрытая 5-минутная свеча (fast_tf)
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty or len(hist) < 60:
            return
        cl = [b.close for b in hist[-150:]]
        ema = _ema_last(cl, 48)
        slope = cl[-1] - _ema_last(cl[:-12], 48)
        hi, lo = max(b.high for b in hist[-12:]), min(b.low for b in hist[-12:])
        if hi <= lo or (hi - lo) / lo < 2 * self.take:      # диапазон уже цели x2 — скальпу негде взять ход
            s.pop("order", None)
            return
        if cl[-1] > ema and slope > 0:
            d, lvl = 1, lo + 0.25 * (hi - lo)
        elif cl[-1] < ema and slope < 0:
            d, lvl = -1, hi - 0.25 * (hi - lo)
        else:
            s.pop("order", None)
            return
        if ctx.can_open:
            s["order"] = {"d": d, "px": lvl, "until": ctx.now + self.ttl}

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        acc = ctx.account
        q = acc.sleeves[self.name].pos(coin).qty
        if q:
            if ctx.now - s.get("t0", ctx.now) >= self.hold:
                acc.close(self.name, coin, bar.close, f"{ARENA_NAMES[self.name]}: {self.hold // 60} мин без цели — выход")
                self._flat(coin)
                return
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        o = s.get("order")
        if not o:
            return
        if ctx.now > o["until"] or not ctx.can_open:
            s.pop("order", None)
            return
        d, px = o["d"], o["px"]
        if (bar.low < px * (1 - self.pen)) if d > 0 else (bar.high > px * (1 + self.pen)):
            s.pop("order", None)
            self.enter(coin, d, px, px * (1 - d * self.stop), px * (1 + d * self.take), ctx,
                       f"скальп: лимитка у {'нижнего' if d > 0 else 'верхнего'} края часового диапазона по ходу 4 ч",
                       maker=True)


class CarryBot(Bot):
    """Капсула «арбитраж фандинга» (01.12, одобрено Станиславом): покупаем монету на споте и столько же продаём во
    фьючерс Hyperliquid. Цена монеты на итог почти не влияет (ноги гасят друг друга), а каждый час шорт получает
    фандинг, пока лонги платят. Книга виртуальная (обе ноги в состоянии бота, не в позициях счёта), потому что
    бумажный счёт не умеет держать лонг и шорт одной монеты и начисляет плоский фандинг; здесь — РЕАЛЬНЫЙ фандинг
    монеты каждый час (crowd.py ← derivs.hyperliquid), комиссии 4 ног (вход и выход, спот и фьючерс), риск — разворот
    фандинга. Правила: вход, когда средний фандинг за 72 ч ≥ ENTER годовых (не меньше 48 замеров); выход, когда за 24 ч
    средний < EXIT или текущий отрицательный; не больше max_n монет, каждая — lev × счёт / max_n номинала.
    В прогонах истории молчит (нет исторического фандинга по монетам) — проверка только вживую."""
    name = "carry"

    def __init__(self, coins, enter=0.15, exit_=0.05, lev=2.0, max_n=5, fee=0.0004):
        super().__init__(coins)
        self.enter_th, self.exit_th, self.lev, self.max_n, self.fee = enter, exit_, lev, max_n, fee
        self.book: dict = {}          # монета → {"usd": номинал одной ноги, "t0": время, "got": получено фандинга}
        self.last_h = None
        self.live = False
        self.cool: dict = {}

    def on_hour(self, coin, hist, ctx):
        h = int(ctx.now // 3600)
        if h == self.last_h:
            return
        self.last_h = h
        from . import crowd
        if self.live:
            crowd.refresh(ctx.now)
        acc = ctx.account
        sl = acc.sleeves[self.name]
        for c, b in list(self.book.items()):                 # 1) начисляем фандинг за час, закрываем погасшие
            f1 = crowd.funding_1h(c)
            if f1 is not None:
                inc = b["usd"] * f1                           # шорт получает (f1 > 0) или платит (f1 < 0)
                sl.funding -= inc
                b["got"] += inc
            avg24, n24 = crowd.funding_avg(c, ctx.now, 24)
            if (f1 is not None and f1 < 0 and (avg24 or 0) < 0) or (avg24 is not None and n24 >= 12 and avg24 < self.exit_th):
                fee = 2 * b["usd"] * self.fee
                sl.fees += fee
                net = b["got"] - b["fee_in"] - fee
                sl.wins += net > 0
                sl.losses += net <= 0
                acc._log(self.name, c, 0, ctx.prices.get(c, 0), fee, net,
                         f"арбитраж фандинга: выход, фандинг за сутки {0 if avg24 is None else avg24:+.0%} годовых; "
                         f"получено ${b['got']:.2f}, комиссии ${b['fee_in'] + fee:.2f}")
                del self.book[c]
                self.cool[c] = pauses.until(ctx.now)          # 04.12: было сутки; вход и так только по устойчивому фандингу
        if not ctx.can_open:
            return
        eq = max(sl.equity(ctx.prices), 0.0)
        cands = []
        for c in self.coins:                                  # 2) новые входы по самому высокому устойчивому фандингу
            if c in self.book or self.cool.get(c, 0) > ctx.now:
                continue
            avg72, n72 = crowd.funding_avg(c, ctx.now, 72)
            f1 = crowd.funding_1h(c)
            if (avg72 is not None and n72 >= 48 and avg72 >= self.enter_th and f1 is not None
                    and f1 * 8760 >= self.enter_th):                 # и сейчас фандинг не ниже порога
                cands.append((avg72, c))
        for avg72, c in sorted(cands, reverse=True)[: self.max_n - len(self.book)]:
            usd = eq * self.lev / self.max_n
            fee = 2 * usd * self.fee
            sl.fees += fee
            self.book[c] = {"usd": usd, "t0": ctx.now, "got": 0.0, "fee_in": fee}
            acc._log(self.name, c, 0, ctx.prices.get(c, 0), fee, 0.0,
                     f"арбитраж фандинга: спот лонг + фьючерс шорт по ${usd:,.0f}, фандинг за 3 дня {avg72:+.0%} годовых")

    def on_bar(self, coin, bar, ctx):
        return

    def to_dict(self):
        return {"book": self.book, "cool": self.cool}

    def load(self, d):
        self.book = dict((d or {}).get("book") or {})
        self.cool = dict((d or {}).get("cool") or {})


class RotationBot(RiskBot):
    """Капсула «недельная ротация по силе» (01.12, одобрено): раз в неделю берём top самых сильных монет за lookback
    (21 день) и держим неделю — ТОЛЬКО когда BTC в росте (выше средних 10 и 50 дней). В падении и боковике — кэш.
    Стоп каждой монеты 2 ATR (4ч); монета, выпавшая из лидеров на пересмотре, закрывается. Риск 1% капсулы на монету."""
    name = "rotation"

    def __init__(self, coins, top=4, lookback_h=504, every_h=168, stop_atr=2.0, risk=0.01):
        super().__init__(coins)
        self.top, self.lb, self.every, self.stop_atr, self.risk = top, lookback_h, every_h, stop_atr, risk
        self.mom: dict = {}
        self.btc_up = False
        self.last_rebal = None
        self.want: set = set()

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s["atr"] = atr4(hist)
        if len(hist) > self.lb and hist[-self.lb - 1].close > 0:
            self.mom[coin] = hist[-1].close / hist[-self.lb - 1].close - 1
        if coin == "BTC" and len(hist) > 1200:
            cl = [b.close for b in hist[-1200:]]
            self.btc_up = cl[-1] > sum(cl[-240:]) / 240 and cl[-1] > sum(cl) / len(cl)
        h = int(ctx.now // 3600)
        if self.last_rebal is None or h - self.last_rebal >= self.every:
            if len(self.mom) >= self.top * 2:
                self.last_rebal = h
                order = sorted(self.mom, key=lambda c: self.mom[c], reverse=True)
                self.want = set(order[: self.top]) if self.btc_up else set()

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if q:
            if coin not in self.want:
                ctx.account.close(self.name, coin, bar.close, f"{ARENA_NAMES[self.name]}: выпала из лидеров недели"
                                  + ("" if self.btc_up else " / BTC не в росте — в кэш"))
                self._flat(coin)
                return
            self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        a = s.get("atr")
        if coin in self.want and ctx.can_open and a and s.get("wk") != self.last_rebal:
            px = bar.close
            if self.enter(coin, 1, px, px - self.stop_atr * a, px + 6 * self.stop_atr * a, ctx,
                          f"ротация: в лидерах за 3 недели ({self.mom.get(coin, 0):+.0%}), BTC в росте"):
                self.st[coin]["wk"] = self.last_rebal


class SqueezeBot(RiskBot):
    """Капсула «пробой после сжатия» (01.12, одобрено; улучшение быстрого пробоя): входим, только когда ширина
    диапазона 20 ч — в нижних 10% за 10 дней (рынок «сжался»), и цена выходит из этого узкого диапазона.
    Сторона — только по BTC (выше/ниже средней 3 дня); стоп — другая сторона сжатия (не дальше 2 ATR), цель 3R,
    безубыток после 1R. Риск 0,75% капсулы."""
    name = "squeeze"

    def __init__(self, coins, n=20, look=240, pct=0.10, risk=0.0075):
        super().__init__(coins)
        self.n, self.look, self.pct, self.risk = n, look, pct, risk
        self.btc_side = 0

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        if coin == "BTC" and len(hist) > 80:
            cl = [b.close for b in hist[-80:]]
            self.btc_side = 1 if cl[-1] > _ema_last(cl, 72) else -1
        s.pop("box", None)
        if len(hist) < self.look + self.n:
            return
        widths = []
        for i in range(len(hist) - self.look - 1, len(hist), 4):      # без последней свечи: пробой — это выход из коробки
            w = hist[i - self.n:i]
            hi, lo = max(b.high for b in w), min(b.low for b in w)
            widths.append((hi - lo) / lo if lo else 0)
        cur = widths[-1]
        if cur <= sorted(widths)[max(0, int(len(widths) * self.pct) - 1)]:
            w = hist[-self.n - 1:-1]
            s["box"] = (max(b.high for b in w), min(b.low for b in w))
            s["atr"] = atr4(hist)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            self.manage(coin, bar, ctx, be_r=1.0)
            return
        if "entry" in s:
            self._flat(coin)
        box, a, d = s.get("box"), s.get("atr"), self.btc_side
        if not (box and a and d and ctx.can_open):
            return
        hi, lo = box
        px = bar.close
        if (d > 0 and px > hi) or (d < 0 and px < lo):
            stop = lo if d > 0 else hi
            if abs(px - stop) > 2 * a:
                stop = px - d * 2 * a
            r = abs(px - stop)
            if self.enter(coin, d, px, stop, px + d * 3 * r, ctx,
                          f"пробой после сжатия: диапазон 20 ч в нижних 10% за 10 дней, выход {'вверх' if d > 0 else 'вниз'} по BTC"):
                self.st[coin].pop("box", None)


class BasisBot(Bot):
    """Капсула «базис квартальных фьючерсов» (01.12, одобрено): покупаем BTC/ETH на споте и продаём срочный фьючерс
    Deribit дороже; к экспирации цены сходятся, разницу забираем. Книга виртуальная, как у арбитража фандинга:
    каждый час переоценка по реальному базису (derivs.deribit_futures), комиссии 4 ног по тейкеру 0,05%.
    Вход: ближайший фьючерс сроком 7–120 дней с базисом ≥ ENTER годовых; выход — экспирация (≤1 дня) или базис < EXIT.
    В прогонах истории молчит (нет истории базиса) — проверка только вживую."""
    name = "basis"

    def __init__(self, coins, enter=0.08, exit_=0.02, lev=2.0, fee=0.0005):
        super().__init__(coins)
        self.enter_th, self.exit_th, self.lev, self.fee = enter, exit_, lev, fee
        self.book: dict = {}
        self.last_h = None
        self.live = False
        self.fetch = None            # для тестов: функция (валюта) -> список фьючерсов

    def _futs(self, cur):
        if self.fetch:
            return self.fetch(cur)
        if not self.live:
            return []
        from . import crowd, derivs
        out = derivs.deribit_futures(cur)
        crowd.archive("basis", [{"currency": cur, **x} for x in out], time.time())
        return out

    def on_hour(self, coin, hist, ctx):
        h = int(ctx.now // 3600)
        if h == self.last_h:
            return
        self.last_h = h
        acc = ctx.account
        sl = acc.sleeves[self.name]
        for cur in ("BTC", "ETH"):
            futs = self._futs(cur)
            b = self.book.get(cur)
            if b:
                f = next((x for x in futs if x["instrument"] == b["inst"]), None)
                if f is None and futs:
                    continue
                now_b = f["basis"] if f else b["last"]
                gain = b["usd"] * (b["last"] - now_b)            # базис сжался — заработали
                sl.realized += gain
                b["got"] += gain
                b["last"] = now_b
                if (f is None or f["days"] <= 1) or (f["basis_ann"] < self.exit_th):
                    fee = 2 * b["usd"] * self.fee
                    sl.fees += fee
                    net = b["got"] - b["fee_in"] - fee
                    sl.wins += net > 0
                    sl.losses += net <= 0
                    acc._log(self.name, cur, 0, ctx.prices.get(cur, 0), fee, net,
                             f"базис: выход {b['inst']}, итог ${net:.2f} после комиссий")
                    del self.book[cur]
                continue
            if not ctx.can_open:
                continue
            ok = [x for x in futs if 7 <= x["days"] <= 120 and x["basis_ann"] >= self.enter_th]
            if ok:
                f = ok[0]
                usd = max(sl.equity(ctx.prices), 0.0) * self.lev / 2
                fee = 2 * usd * self.fee
                sl.fees += fee
                self.book[cur] = {"inst": f["instrument"], "usd": usd, "last": f["basis"], "got": 0.0, "fee_in": fee}
                acc._log(self.name, cur, 0, ctx.prices.get(cur, 0), fee, 0.0,
                         f"базис: спот лонг + {f['instrument']} шорт по ${usd:,.0f}, базис {f['basis_ann']:.1%} годовых, "
                         f"{f['days']:.0f} дн до экспирации")

    def on_bar(self, coin, bar, ctx):
        return

    def to_dict(self):
        return {"book": self.book}

    def load(self, d):
        self.book = dict((d or {}).get("book") or {})


class EdgeBot(RiskBot):
    """02.12 «край коридора» (Станислав: «депозит должен работать, сделки укрупнённые, новые боты под рынок»).
    Как торгует трейдер в боковике: коридор 7 дней (ширина ≤ 15%, ход за 7 дней ≤ 4%) → лонг в нижней четверти,
    шорт в верхней; стоп за краем коридора на 1 четырёхчасовой диапазон, цель — середина коридора, стоп по времени
    48 ч. Размер от риска 1% счёта бота — крупно, но риск сделки по азбуке. В тренде (коридора нет) не входит.
    Фильтр BTC в боковике не режет его (range_exempt, как у *_range), ширина рынка, законы и стопы — как у всех.
    История 311 дней, 5 монет, 4x: −0,18%/мес, 216 сделок, 55% в плюс, просадка −9% (сетки на тех же свечах −0,3…−0,6%) —
    не вредит, преимущества не видно; судья — живая арена."""
    name = "edge"
    range_exempt = True

    def __init__(self, coins, hours=168, max_width=0.15, max_move=0.04, zone=0.25, hold_h=48.0, risk=0.01):
        super().__init__(coins)
        self.hours, self.max_width, self.max_move, self.zone, self.hold_h, self.risk = hours, max_width, max_move, zone, hold_h, risk
        self.desk = 0

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s.pop("box", None)
        if len(hist) < self.hours + 1:
            return
        hs = hist[-self.hours:]
        hi, lo = max(b.high for b in hs), min(b.low for b in hs)
        move = abs(hist[-1].close / hist[-self.hours - 1].close - 1)
        if lo <= 0 or (hi - lo) / lo > self.max_width or move > self.max_move:
            return
        s["box"] = [hi, lo, atr4(hist)]

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            if not self.time_stop(coin, ctx, self.hold_h, bar.close):
                self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        box = s.get("box")
        if not box or not ctx.can_open or ctx.now < s.get("cool_until", 0):
            return
        hi, lo, a = box
        px = bar.close
        place = (px - lo) / (hi - lo) if hi > lo else 0.5
        if place <= self.zone:
            d, stop = 1, lo - (a or (hi - lo) * 0.1)
        elif place >= 1 - self.zone:
            d, stop = -1, hi + (a or (hi - lo) * 0.1)
        else:
            return
        take = (hi + lo) / 2
        if self.enter(coin, d, px, stop, take, ctx,
                      f"край коридора 7 дн. {lo:.6g}–{hi:.6g}: цена у {'дна' if d > 0 else 'потолка'} "
                      f"({place:.0%} коридора), {'лонг' if d > 0 else 'шорт'} к середине", maker=True):
            self.st[coin]["cool_until"] = ctx.now + 4 * 3600

    def on_stop(self, coin, ctx, losses):
        self.st[coin]["cool_until"] = pauses.until(ctx.now)   # 04.12: было 12 ч


ARENA_BOTS = {"pyramid": PyramidBot, "fastbo": FastBreakoutBot, "dca": DCABot, "flush": FlushBot, "coin": CoinFlipBot,
              "pairs": PairsBot, "relval": RelValBot}
ARENA_NAMES.update({"ensemble": "Ансамбль слабых сигналов", "relval": "Относительная стоимость", "scalp": "Скальпинг 5 мин", "carry": "Арбитраж фандинга", "rotation": "Ротация по силе", "squeeze": "Пробой после сжатия", "basis": "Базис фьючерсов"})
ARENA_BOTS["scalp"] = lambda coins: fast_tf(ScalpBot(coins), 5)
ARENA_BOTS["pairs_ethbtc"] = RatioGridBot          # 04.12 сетка на отношении ETH/BTC (закон №2 аудитора)
ARENA_NAMES["pairs_ethbtc"] = "Сетка на отношении ETH/BTC"


def _scalp_copy(name: str, label: str, trail_r: float, take: float, hold_min: int):
    """04.12 пул ботов, устав У6 для скальпа: цель не потолок, прибыль ведёт скользящий стоп (trail_r рисков за пиком).
    Исходный scalp за 7 дн.: 15 своих сделок −$39 (+$15,6 / −$13,8, 40% в плюс) — цель 0,4% обрезает редкие длинные
    ходы, которыми скальп по ходу 4 ч должен окупать стопы. Контроль — scalp."""
    ARENA_NAMES[name] = label

    def make(coins):
        b = ScalpBot(coins, take=take, hold_min=hold_min)
        b.name, b.trail_r = name, trail_r
        return fast_tf(b, 5)
    ARENA_BOTS[name] = make


_scalp_copy("scalp_trail", "Скальп 5 мин, скольжение 0,15% за пиком", 0.5, 0.012, 60)
_scalp_copy("scalp_trail1", "Скальп 5 мин, скольжение 0,3% за пиком", 1.0, 0.02, 90)
ARENA_BOTS["carry"] = CarryBot
ARENA_BOTS["rotation"] = RotationBot
ARENA_BOTS["edge"] = EdgeBot
ARENA_NAMES["edge"] = "Край коридора"
# 01.12: пробой после сжатия на 10 мес истории −3,7…−6,4%/мес при любых порогах — страховку не прошёл, на арену не пускаем
ARENA_BOTS["basis"] = BasisBot      # fast_tf объявлен ниже, вызов — при запуске арены
# 03.12 боты падающего рынка (bear.py): своя семья «bear» в книге режимов, свой счёт, стоп у каждой позиции
from .bear import BEAR_BOTS  # noqa: E402  (bear.py берёт RiskBot отсюда, поэтому импорт после классов)
ARENA_BOTS.update(BEAR_BOTS)
# 03.12 А-8: 20 ботов стратегий базы трейдера без своего бота (kbbots.py) — живой статус по режимам в kb/live.py
from .kbbots import KB_BOTS  # noqa: E402
ARENA_BOTS.update(KB_BOTS)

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
    # 02.12 (ветка надзора, вызов №107): при фильтре BTC против стороны 2+ ч сетка закрывает лоты и идёт по рынку
    # 02.12 (надзор, Т-249..257): шорт-лоты сетки основного трижды за 4 ч доходили до +2 диапазонов, цели 2% не брали
    # и закрывались у +0,4. Копия: цель лота — меньшее из шага 2% и 2 часовых диапазонов. Контроль — orig_grid
    # 02.12 аудит торговли основного (92% отказов, загрузка 21%): в боковике фильтр BTC режет у сетки и лесенки
    # покупку у нижнего края и шорт у верхнего. Копии без этого фильтра в боковике (ширина рынка, законы, стопы — как
    # у всех). Контроль — grid_noadd / ladder_noadd. Итог 8.12, на основной — только по «да» Станислава.
    "grid_range": ("grid", "сетка: в боковике обе стороны, без фильтра BTC", {"range_exempt": True}),
    "ladder_range": ("ladder", "лесенка: в боковике от обоих краёв, без фильтра BTC", {"range_exempt": True}),
    # 02.12 загрузка основного 21% (Станислав выбрал «сначала на арене»): стартовый лот крупнее. Год истории: 5 уровней
    # ≈ 10 уровням в 5 окнах из 7, в свежем окне хуже (+1,2 против +3,3%/мес). Контроль — grid_l10 (как основной).
    "grid_l10": ("grid", "сетка как основной v2: 10 уровней, первый лот у рынка (контроль к grid_l5)",
                 {"levels": 10, "first_step": 0.0}),
    "grid_l5": ("grid", "сетка 5 уровней, первый лот у рынка (лот вдвое крупнее основного)", {"levels": 5, "first_step": 0.0}),
    # 04.12 мера мозга в $ (PR 313): закон С-5 на основном 02.12 закрыл входы сетке (72 отказа) и лесенке, а на арене —
    # 1 000+ отказов, часть упущенных шортов давала +2,5…+4%. Решение: на основном С-5 остаётся, на арене 7 дней (до 11.12)
    # копии без С-5 (все остальные законы, стопы и риск — как у всех). Контроль — grid_l10 и orig_ladder. Итог в $.
    "grid_noc5": ("grid", "сетка как основной v2 без закона С-5 (контроль grid_l10)", {"levels": 10, "first_step": 0.0}),
    "ladder_noc5": ("ladder", "лесенка без закона С-5 (контроль orig_ladder)", {}),
    # 02.12 торговый чекап Центра: в боковике сетка основного шортила LINK у дна коридора (сторона по силе за 3 дня).
    # Копия: сторона по месту в коридоре 7 дней — ниже середины лонг, выше шорт. История 311 дней: −0,57%/мес против
    # −0,33% у grid_l10 (grid_l5 −0,43%) — на истории хуже, меряем вживую.
    "grid_edge": ("grid", "сетка 10 уровней: в боковике сторона по месту в коридоре 7 дней",
                  {"levels": 10, "first_step": 0.0, "range_mode": "edge"}),
    "grid_tpatr": ("grid", "сетка: цель лота — меньшее из 2% и 2 часовых диапазонов", {"tp_atr": 2.0}),
    "grid_flip": ("grid", "сетка-разворот: фильтр BTC против стороны 2 ч — закрыть лоты и сменить сторону",
                  {"mkt_flip_h": 2.0}),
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
    # 01.12 фильтр толпы по фандингу (решение Станислава, crowd.py): копии рядом с контрольными orig_* / fastbo
    "trend_crowd": ("trend", "тренд, фильтр толпы по фандингу", {"crowd_filter": True}),
    "breakout_crowd": ("breakout", "пробой, фильтр толпы по фандингу", {"crowd_filter": True}),
    "grid_crowd": ("grid", "сетка, фильтр толпы по фандингу", {"crowd_filter": True}),
    "fastbo_crowd": ("fastbo", "быстрый пробой, фильтр толпы по фандингу", {"crowd_filter": True, "trail_r": 1.0}),
    "dca_nochase": ("dca", "DCA-лесенка, не начинать после 3 ATR за сутки", {"no_chase_atr": 3.0}),
    # 01.12 «монеты не похожие на биткоин»: книга пар на возврат к среднему и лимит зависимости от BTC (бета)
    "pairs_rev": ("pairs", "пары: отставшие в лонг, ушедшие вперёд в шорт", {"mode": -1}),
    # 04.12 (ветка данных, «как у лучших»: D. E. Shaw / Two Sigma меряют нейтральность бетой, а не долларами)
    "pairs_bn": ("pairs", "пары, нейтральные по бете к BTC (нога ∝ 1/бета)", {"beta_neutral": True}),
    # 05.12 Р-23 (вечернее совещание 04.12): стоп ноги от хода монеты, а не фиксированные 6% — двойники pairs/pairs_bn
    "pairs_atr": ("pairs", "пары, стоп ноги от хода монеты (6 часовых диапазонов, 3–15%)", {"stop_atr": 6.0}),
    "pairs_bn_atr": ("pairs", "пары по бете, стоп ноги от хода монеты (6 часовых диапазонов, 3–15%)",
                     {"beta_neutral": True, "stop_atr": 6.0}),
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
    # 01.12 полный чекап: в боковике сетка v2 брала сторону по 50-дневному режиму каждой монеты — все 10 монет в одну
    # сторону, мозг упирался в лимит перекоса (312 отказов за 01.12). Копия: сторона по своей монете к EMA 3 дня.
    "grid_rslow": ("grid", "сетка v2 до 01.12: в боковике сторона по медленному режиму монеты (контроль к нейтральной)",
                   {"range_mode": "slow"}),
    "grid_rfast": ("grid", "сетка v2: в боковике сторона по своей монете к EMA 3 дня", {"range_mode": "fast"}),
    "trend_rangehalf": ("trend", "тренд v2: в боковике новые входы вполовину (как Man AHL: размер от силы тренда)",
                        {"range_half": True}),
    "trend_withmkt": ("trend", "тренд v2: в боковике вход только по ходу рынка за 3 дня («рынок решает»)",
                      {"range_mode": "market"}),
    "trend_rangeoff": ("trend", "тренд v2: в боковике новых входов нет", {"range_off": True}),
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
    # 02.12 (Р-9): тормоз — лучшая лесенка суток (157/6, +$208); место близнецов отдано вариантам тормоза
    "ladder_brake15": ("ladder", "лесенка, тормоз доборов чувствительнее (1,5 диапазона)", {"add_brake": 1.5}),
    "ladder_brake3": ("ladder", "лесенка, тормоз доборов мягче (3 диапазона)", {"add_brake": 3.0}),
    "ladder_brake_tight": ("ladder", "лесенка шаг 1,5% с тормозом доборов", {"add_brake": 2.0, "step": 0.015}),
    # 03.12 разбор 9:07: контроли orig_* освобождены от стоп-крана, а все копии под ним. На году истории копия БЕЗ
    # единого изменения дала +2% против +17% у контроля: сравнение «копия против контроля» мерило стоп-кран, а не
    # правило копии. Честный двойник — тот же бот без изменений, но под стоп-краном, как все копии; вердикт копии —
    # против двойника (*_same), контроль остаётся «как на основном».
    "ladder_same": ("ladder", "лесенка без изменений под стоп-краном (двойник контроля)", {}),
    "grid_same": ("grid", "сетка без изменений под стоп-краном (двойник контроля)", {}),
    # 1.12 «цена ошибки — капля в море»: та же логика, но позиция не теряет больше 1% своего счёта (предохранитель)
    "ladder_cap": ("ladder", "лесенка с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    "grid_cap": ("grid", "сетка с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    "breakout_cap": ("breakout", "пробой с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    "trend_cap": ("trend", "тренд с предохранителем 1% на позицию", {"loss_cap": 0.01}),
    # 02.12 (надзор, вызов №124): «был плюс — не забрали часть» 43 раза за 7 дней (−$1 670); на истории 400 сделок
    # «половина на +1 ATR» дала +$1 622 (лучше в 139, хуже в 22). Контроль — orig_trend
    "trend_part": ("trend", "тренд: половина на +1 ATR, остаток со стопом в безубыток", {"part_atr": 1.0}),
    # 1.12 сценарный риск-офис (A/B на 2 недели против orig_*): размер по худшим 5% из 2000 путей и советы раз в час
    "ladder_sc": ("ladder", "лесенка слушает сценарный риск-офис", {"scen_risk": True}),
    # 03.12 вызов №270 (разбор причин: «цена сразу пошла против» 19 раз за 7 дней): вход только после закрытого часа
    # в сторону сделки. Контроль — ladder. Решение через 72 ч по живому итогу (validate.py).
    "ladder_confirm": ("ladder", "лесенка ждёт подтверждения: закрытый час в сторону сделки", {"confirm_hour": True}),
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
    # 04.12 разбор Центра: у ladder_vol потолок 0,5% счёта ≈ $1 250 на монету, а лот лесенки $130 (макс. $217) —
    # потолок не срабатывает ни разу, копия совпадает с ladder_situ до цента (719 сделок). Копия, где он режет доборы:
    "ladder_vol1": ("ladder", "лесенка, размер от волатильности 0,1% счёта (потолок режет доборы)", {"vol_size": 0.001}),
    "grid_vol": ("grid", "сетка, размер от волатильности", {"vol_size": 0.005}),
    "breakout_vol": ("breakout", "пробой, размер от волатильности", {"vol_size": 0.005}),
    "trend_vol": ("trend", "тренд, размер от волатильности", {"vol_size": 0.005}),
    # 03.12 Б-3 (план «до фондов»): паритет риска как у CTA — размер обратно пропорционален дневной волатильности
    # монеты (рамки ×0,5…×2, средний размер корзины прежний). trend_vol/breakout_vol выше только урезают сверху;
    # здесь спокойные монеты получают больше. Контроль — orig_trend / orig_breakout; на основной — только карточкой.
    "trend_vp": ("trend", "тренд, паритет риска по волатильности (как CTA)", {"vol_parity": 2.0}),
    "breakout_vp": ("breakout", "пробой, паритет риска по волатильности (как CTA)", {"vol_parity": 2.0}),
    # 03.12 сверка с фондами: AHL/Winton берут бо́льшую из короткой и длинной волатильности; «черепахи» размеряют
    # пробой по расстоянию до стопа (риск 1% рукава на сделку). Отдельные копии — текущий двойник trend_vp не трогаем.
    "trend_vpf": ("trend", "тренд, паритет риска, волатильность = бо́льшая из 3 и 14 дней (как AHL)",
                  {"vol_parity": 2.0, "vp_fast": True}),
    # «середина» (Станислав 03.12: «пессимист дело говорит»): в крипте монеты падают вместе, поэтому паритет — только
    # вместе с лимитом на связанные монеты (группа в одну сторону ≤ 2 обычных позиций по риску)
    "trend_vpc": ("trend", "тренд, паритет риска (3/14 дней) + лимит на связанные монеты",
                  {"vol_parity": 2.0, "vp_fast": True, "corr_units": 2.0}),
    # 04.12 П-036 (история: стоп 4,5 часовых диапазона — просадка −15,6 → −7,6% IS, доход +1,55 → +2,14 IS, +3,51 → +2,03
    # OOS; 3 диапазона — −10,0%, +1,10/+3,41): широкий золотой стоп, общий риск бота тот же 2%. Контроль — orig_*.
    "trend_w3": ("trend", "тренд, стоп не ближе 3 часовых диапазонов", {"gold_min_atr": 3.0}),
    "trend_w45": ("trend", "тренд, стоп не ближе 4,5 часовых диапазонов", {"gold_min_atr": 4.5}),
    "breakout_w45": ("breakout", "пробой, стоп не ближе 4,5 часовых диапазонов", {"gold_min_atr": 4.5}),
    "grid_w45": ("grid", "сетка, стоп не ближе 4,5 часовых диапазонов", {"gold_min_atr": 4.5}),
    # 04.12 общая модель (docs/MODEL_RU.md): сетка реже и крупнее — шаг 4%, стоп не ближе 4,5 диапазона, ход ≥5× издержек.
    # История поверх main (стоп 3, риск 2%): лучше в живой неделе и окнах W2–W4, хуже на свежем окне OOS — проверяем
    # вживую. Контроль — orig_grid и копии v2. На основной — только карточкой с плюсом здесь.
    "grid_model": ("grid", "МОДЕЛЬ: сетка шаг 4%, стоп ≥4,5 диапазона, ход ≥5× издержек",
                   {"step": 0.04, "gold_min_atr": 4.5, "fee_edge": 5.0}),
    # 04.12 динамичные лимиты (riskdial.py, «да» Станислава на три слоя): размер от уверенности ×0,5…×2 (свой тренд
    # монеты, BTC, точность режима, разведка) + защита капсулы от просадки. Контроль — orig_*; основной поднимает
    # размер ×>1 на основном (RISK_CONV=on) — только по живому плюсу своего двойника (riskdial.twin_proof, ≥30 сделок).
    "trend_dial": ("trend", "тренд, размер от уверенности ×0,5…×2 и защита от просадки", {"risk_dial": True}),
    "breakout_dial": ("breakout", "пробой, размер от уверенности ×0,5…×2 и защита от просадки", {"risk_dial": True}),
    "grid_dial": ("grid", "сетка, слабая уверенность ×0,5…0,65 и защита от просадки", {"risk_dial": True}),
    "breakout_risk": ("breakout", "пробой, размер по расстоянию до стопа, риск 1% рукава (как «черепахи»)",
                      {"risk_stop": 0.01}),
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
    # 04.12 пул ботов, устав У6 «прибыль скользит» (charter.py, docs/BOT_POOL_RU.md, просьба Станислава): тренд на
    # арене — средний плюс $2,7 против среднего минуса $65 (безубыток режет хвост). Как у CTA: стоп за пиком 3 ATR
    # (люстра), разворот по EMA20 часа сжимает до 1,5 ATR, без раннего безубытка. Контроль — orig_trend и trend_brain.
    "trend_chand": ("trend", "тренд: люстра 3 ATR за пиком, разворот — 1,5 ATR", {"chand_atr": 3.0, "chand_tight": 1.5}),
    # 04.12 вечерний разбор, гипотеза ученика: trend_brain убыточен при ATR часа >1,2% (живые сделки 01–04.12: выше
    # порога 47 сделок −140$, ниже — 44 сделки +681$, минус выше порога в обеих половинах). Контроль — trend_brain.
    # 05.12 Р-24 (вечернее совещание 04.12): шорт монеты сильнее BTC на 20%+ за сутки — размером ×0,5
    # 05.12 Р-26 (брифинг 5.12): сетка в шоке у BTC не стоит на неспокойной монете, а торгует размером ×0,5
    "grid_shock50": ("grid", "сетка: в шоке у BTC торгует и неспокойные монеты размером ×0,5 (шаг от хода монеты)",
                     {"shock_half": True}),
    "grid_r24": ("grid", "сетка: шорт монеты сильнее BTC на 20%+ за сутки — размер ×0,5", {"r24_gap": 0.20}),
    "trend_r24": ("trend", "тренд: шорт монеты сильнее BTC на 20%+ за сутки — размер ×0,5", {"r24_gap": 0.20}),
    "trend_brain_calm": ("trend", "тренд, мозг с двумя отчётами, без входов при ATR часа выше 1,2%",
                         {"learn_gate": True, "risk_gate": True, "scen_risk": True, "situ_react": True,
                          "calm_atr": 0.012}),
    # 04.12 правило 12 (docs/SPEED_HYBRIDS_RU.md): двойники скорости, контроль — обычный «trend» арены (без раннего
    # входа). retry1h — несостоявшийся вход повторяем каждый час (история: тренд ×5, но у основного забирает место
    # пробоя — проверяем вживую отдельно).
    "trend_early": ("trend", "тренд: ранний вход половиной на формирующейся 4ч свече, добор на подтверждении",
                    {"early_frac": 0.5}),
    "trend_retry1h": ("trend", "тренд: повтор несостоявшегося входа каждый час", {"retry_1h": True}),
    # пункт 2 аудитора (04.12): узкий стоп тренду целиком — только двойником (история: стоп 1,5 диапазона −15,6%
    # просадки против −8,7%; вживую 01–03.12 23 из 23). В ядро — по honest.py после ≥15 сделок не хуже.
    "trend_tight": ("trend", "тренд, узкий стоп ≈ 1,5 часовых диапазона, золотой не ближе 1", {"stop_atr": 0.75,
                                                                                            "gold_min_atr": 1.0}),
    "trend_early_tight": ("trend", "тренд: ранний вход половиной с узким стопом 1,5 часовых диапазона до подтверждения",
                          {"early_frac": 0.5, "early_stop_h": 1.5}),
    "trend_brain_chand": ("trend", "тренд, мозг с двумя отчётами + люстра 3→1,5 ATR",
                          {"learn_gate": True, "risk_gate": True, "scen_risk": True, "situ_react": True,
                           "chand_atr": 3.0, "chand_tight": 1.5}),
    # лесенка: цель 0,8% не закрывает, а включает скольжение за пиком с отдачей 0,4% (не меньше половины цели).
    # Контроль — ladder_same и ladder_brain.
    "ladder_tptrail": ("ladder", "лесенка: цель → скольжение за пиком (отдача 0,4%)", {"tp_trail": 0.004}),
    "ladder_brain_tptrail": ("ladder", "лесенка, мозг с двумя отчётами + цель → скольжение",
                             {"learn_gate": True, "risk_gate": True, "scen_risk": True, "situ_react": True,
                              "tp_trail": 0.004}),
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
    # 01.12 капсулы по образцу фондов (docs/PODS_RU.md): Man AHL / Winton — медленный тренд с размером от волатильности;
    # Jane Street / Wintermute без стакана не повторить: узкая сетка провалила страховочную проверку (см. ниже).
    "ahl_trend": ("trend", "медленный тренд EMA 30/100 на 4ч, размер от волатильности (как Man AHL)",
                  {"fast": 30, "slow": 100, "vol_size": 0.005}),
    # узкая сетка 0,6% «как маркет-мейкер» на годе истории −28%/мес (тренд съедает запас) — на арену не пущена.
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
V1_BASES: tuple = ()     # 02.12: лесенка и DCA вошли в v2 (книга режимов: возврат к среднему в боковике), меток «v1» у них нет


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
            ARENA_NAMES[ctrl] = (f"Контроль · {NAMES[base]} как на основном (v2)"
                                 if (base in V2_BASES or base == "ladder") and arena_v2()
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
# 02.12 ревизия стратегий (Станислав: «заходить с профессиональных стратегий, а не тестить детскую чушь»), живые
# цифры арены 28.11–01.12: вся семья быстрого пробоя (8-часовой коридор на альткоинах) — от −$347 до −$1 807 на копию,
# 12–43% сделок в плюс, комиссии съедают всё: у профессионалов внутридневной пробой без фильтра объёма не живёт —
# снимаем семью целиком. trend_fast (36 сделок, 0 в плюс, −$2 271) и breakout_fast (18, 0 в плюс, −$1 175) — быстрые
# копии на 1-часовом режиме, пила; адаптивные пробои breakout_a1/a5/a15 (0–18% в плюс); dca24 (−$101 при +$547 у
# базовой DCA); pyramid120 (4 сделки, 0 в плюс); лишние «монетки» (контроль один — coin).
# 04.12 отдел гибридов: четыре наших бота проверены на году истории по каждому режиму и стороне (24 клетки) —
# минус во всех клетках, назначения, где они живут, нет: stop_hunt_reclaim −3833R, news_confirm −571R,
# btc_lead_alts −320R, session_handoff −677R (тейкер 0,12%). В базе остаются «опровергнутыми».
# squeeze_ride остаётся: на истории нет фандинга, его вход вживую другой.
RETIRED_HYBRIDS = "stop_hunt_reclaim,news_confirm,btc_lead_alts,session_handoff,"
RETIRED_DEFAULT = (RETIRED_HYBRIDS + "fastbo_m5,fastbo_take3,fastbo_trail,fastbo_stall,fastbo_n4,"
                   "fastbo,fastbo_m15,fastbo_btcdown,fastbo_n24,fastbo_nochase,fastbo_beta,fastbo_pilot,"
                   "trend_fast,breakout_fast,breakout_a1,breakout_a5,breakout_a15,dca24,pyramid120,"
                   "coin_stall,coin_m15,fastbo_crowd,"
                   "v1_grid,v1_trend,v1_breakout,"    # 02.12: v1 — только ночной двойник (twins.py)
                   # 02.12 (Р-9): близнецы — за сутки результат до цента как у оставленной копии того же семейства
                   "trend_situ,trend_trail3,trend_kb,trend_beta,trend_sc,"
                   "breakout_situ,breakout_trail3,breakout_kb,breakout_sc,"
                   "grid_situ,grid_vol,ladder_trail3")   # 04.12: ladder_cap вернули — живые данные для конвейера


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
                       # 03.12: TRX, XMR, KAS убраны — на Coinbase у них нет свечей (HTTPError при каждом запуске)
                       "QNT,SKY,PAXG,JASMY,COMP,GRT,STX,DASH,ZEC,POL,XTZ,HYPE,ONDO")
# 04.12 (Станислав: «давай фьючерсы, золото и нефть»): не-крипто перпы Bybit — золото, серебро, нефть, валюта, индексы
# (tradfi.py). Только арена; ARENA_TRADFI=off выключает.
from . import tradfi as _tradfi  # noqa: E402
if _tradfi.coins():
    ARENA_EXTRA_DEFAULT += "," + ",".join(_tradfi.coins())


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
STANDBY_FAMILIES = ("trend", "breakout", "momentum")
# 04.12 (разбор суток): дежурство дало −3 367$ из −4 853$ арены — 14+ копий тренда/пробоя/пирамиды держали ОДИН шорт
# BTC/ETH/SOL и ловили стоп 3% по 5 раз за сутки (12, 13, 15, 20, 21 ч UTC). Одна ставка — один лимит:
# не больше STANDBY_MAX_COIN дежурных позиций на монету на всю арену (остальные — в запасе, вернутся, когда место
# освободится). После стопа дежурства — не таймер (правило 03.12 «никаких суток и часов»), а условие: в ту же сторону
# дежурство возвращается, когда цена снова прошла вход выбитой позиции по стороне рынка (ход подтвердился);
# сторона рынка сменилась — условие снято.
STANDBY_MAX_COIN = int(os.getenv("ARENA_STANDBY_MAX_COIN", "2"))
# 04.12: дежурные сделки 01.12 22:03 у ботов, которым дежурство запрещено с 02.12 (Р-9): итог $, комиссии $, число убытков.
# Посчитано по журналу арены (последнее закрытие каждой ноги — то, что осталось в счёте после отката перезапуска).
DUTY_0112 = {"carry": (-117.63, 9.9462, 3), "basis": (-117.63, 9.9462, 3), "relval": (-117.60, 9.9437, 3),
             "scalp": (-117.63, 9.9462, 3), "flush": (-117.41, 9.9276, 3), "flush3": (-117.54, 9.9379, 3),
             "flush6": (-117.45, 9.9314, 3), "flush_m15": (-116.18, 9.9601, 3), "flush_trail": (-117.88, 9.9682, 3),
             "grid_a1": (-116.06, 9.9500, 3), "grid_rslow": (-116.03, 9.9470, 3)}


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
        if persist:                               # Mercury 2.0: монеты, которые поставил отдел разведки (scout.py)
            from . import scout
            extra += [c for c in scout.arena_coins(cfg.state_dir) if c not in extra]
        coins = list(dict.fromkeys(list(cfg.coins) + extra))
        tcoins = list(dict.fromkeys(list(cfg.trend_coins) + extra))
        cfg = replace(cfg, coins=coins, trend_coins=tcoins, paper_capital=capital_each * len(self.arena_names), no_conflict=False,
                      state_dir=cfg.state_dir / "arena", rebalance_days=10 ** 6,
                      weights={n: 1.0 for n in self.arena_names})
        cfg.leverage = min(float(os.getenv("ARENA_LEVERAGE", cfg.leverage)), cfg.max_leverage)
        self.capital_each = capital_each
        self.names = ARENA_NAMES
        self.bot_peak: dict[str, float] = {}
        self.brake_meta: dict[str, dict] = {}       # 04.12 бот на тормозе -> {"desk": режим при паузе, "t": время}
        self.comeback: dict[str, float] = {}        # 04.12 вернулся с тормоза: риск вдвое, пока капитал ниже цели
        self.loss_cap_sleeve = True                 # предохранитель позиции считает от своих $10 000 бота
        self.bot_stop_dd = float(os.getenv("ARENA_BOT_STOP_DD", "0.35"))   # тормоз бота: всё закрыть и пауза
        self.bot_half_dd = float(os.getenv("ARENA_BOT_HALF_DD", "0.20"))   # защита прибыли: риск вдвое
        self.bot_base = {n: getattr(ARENA_BOTS[n], "base", n) for n in self.arena_names}   # для лимитов мозга
        self.desk_base = {n: DESK_BASE[n] for n in self.arena_names if n in DESK_BASE}     # метка быстрых в базе знаний
        super().__init__(cfg, persist)
        for b in self.bots:                         # капсулы на живых данных (фандинг) ходят в сеть только в живом цикле
            if hasattr(b, "live"):
                b.live = bool(persist)
        self.adapt = False                          # 01.12: адаптация основного портфеля на арене не действует (orig_* — «как было»)
        self.account.levels_fn = self._levels       # стоп и цель на картинке сделки в Telegram (В-2)
        self.standby: dict[str, dict] = {}          # бот -> {монета: дежурная позиция}
        self.sb_cool: dict[str, dict] = {}          # монета -> {"d", "entry"} выбитого дежурства (04.12)
        self.flat_since: dict[str, float] = {}      # бот -> с какого момента без позиций

    def _pods_hour(self) -> None:
        # 02.12 ошибка: этот метод назывался end_of_slice, а ниже (#111, дежурство) появился второй end_of_slice —
        # Python оставил только второй, и платформа капсул с 01.12 ни разу не считалась. Теперь зовётся из него.
        # 01.12 многостратегийная платформа (pods.py): раз в час мозг платформы выбирает капсулы по режиму рынка,
        # распределитель даёт доли, виртуальный счёт платформы копит результат. Ничего не торгует сам.
        if self.now % 3600 or os.getenv("PODS", "on").lower() in ("off", "no", "0"):
            return
        try:
            from .pods import Platform
            if getattr(self, "pods", None) is None:
                self.pods = Platform(self.cfg.state_dir)
            with self.lock:
                eq = {b: s.equity(self.prices) for b, s in self.account.sleeves.items()}
                hist = {c: list(v) for c, v in self.hist.items()}
            tr = {b: sl.wins + sl.losses for b, sl in self.account.sleeves.items()}
            self.events += self.pods.tick(self.now, hist, list(self.cfg.coins), eq, set(self.bot_paused), tr)
        except Exception as e:  # noqa: BLE001 — платформа не должна мешать арене
            print(f"pods tick error: {type(e).__name__}: {e}", flush=True)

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
        if getattr(b, "no_standby", False):    # 03.12 А-8: боты стратегий базы меряют свою стратегию, без дежурства
            return False
        if n == "coin" or n.startswith("orig_") or isinstance(b, (PairsBot, HedgeBot, CoinFlipBot)) \
                or getattr(ARENA_BOTS.get(n), "base", None) in ("pairs", "hedge", "coin"):
            return False
        # 02.12 (Р-9): дежурство — сделка «по стороне рынка», она только для направленных семей. Нейтральные
        # (carry, basis, relval…), сетка и лесенка в направленный лонг не превращаются: 01.12 в 22:03 17 разных
        # ботов открыли одни и те же лонги BTC/ETH/SOL по $3 335 и стали близнецами (−$247 у каждого).
        if regime_book.on() and regime_book.family(b) not in STANDBY_FAMILIES:
            return False
        return True

    def _sb_release(self, b, coin: str) -> None:
        self.standby.get(b.name, {}).pop(coin, None)
        if coin not in b.coins:
            b.coins.append(coin)
        if isinstance(getattr(b, "st", None), dict):
            b.st[coin] = {}

    def _sb_room(self, coin: str, side: int) -> bool:
        """04.12: дежурство — одна ставка на монету: не больше STANDBY_MAX_COIN позиций на арену; после стопа в ту же
        сторону — только когда цена снова прошла вход выбитой позиции (ход подтвердился), без таймеров."""
        cool, px = self.sb_cool.get(coin), self.prices.get(coin)
        if cool:
            if cool["d"] == side and px and side * (px / cool["entry"] - 1) <= 0:
                return False
            self.sb_cool.pop(coin, None)
        return sum(1 for m in self.standby.values() if coin in m) < STANDBY_MAX_COIN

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
                    if not sb.get("be") and sb["d"] * (bar.close / sb["entry"] - 1) < 0:
                        self.sb_cool[coin] = {"d": sb["d"], "entry": sb["entry"]}   # закрыт в минус сторожем — тоже стоп
                    self._sb_release(b, coin)
                    continue
                d = sb["d"]
                for x, y in path(bar):
                    if (y <= sb["stop"]) if d > 0 else (y >= sb["stop"]):
                        px = min(sb["stop"], x) if d > 0 else max(sb["stop"], x)
                        self._sb_close(b, coin, px, "СТОП" + (" (безубыток)" if sb.get("be") else ""))
                        if not sb.get("be"):
                            self.sb_cool[coin] = {"d": d, "entry": sb["entry"]}
                        break
                    if (y >= sb["take"]) if d > 0 else (y <= sb["take"]):
                        self._sb_close(b, coin, sb["take"], "ЦЕЛЬ")
                        break
                    if not sb.get("be") and d * (y / sb["entry"] - 1) >= STANDBY_STOP:
                        sb["be"], sb["stop"] = True, sb["entry"] * (1 + d * 0.002)
                        b.st[coin] = {"stop": sb["stop"]}

    def end_of_slice(self, hours: float) -> None:
        super().end_of_slice(hours)
        self._pods_hour()
        if getattr(self, "_hour_now", False):
            with self.lock:
                try:
                    self._grid_flip_hour()
                except Exception as e:  # noqa: BLE001 — разворот копии сетки не должен мешать торговле
                    print(f"grid flip error: {type(e).__name__}: {e}", flush=True)
        if getattr(self, "_hour_now", False) and standby_on():
            with self.lock:
                try:
                    self._standby_hour()
                except Exception as e:  # noqa: BLE001 — дежурство не должно мешать торговле
                    print(f"standby error: {type(e).__name__}: {e}", flush=True)

    def _grid_flip_hour(self) -> None:
        """02.12 копия grid_flip (идея ветки надзора, вызов №107): основная сетка меняет сторону, только когда лотов нет,
        поэтому на развороте BTC держит лонги и просит одни доборы, а их режет фильтр «против рынка» (#121) — 3 ч без
        входов. Копия: фильтр BTC против стороны сетки держится flip_h часов — лоты закрываются, сетка идёт по
        разрешённой стороне, пока фильтр стоит. Сравниваем с базовой сеткой по ожиданию на сделку."""
        acc, p = self.account, self.prices
        for b in self.bots:
            fh = getattr(b, "mkt_flip_h", 0)
            if not fh or not isinstance(b, GridBot) or b.name not in acc.sleeves:
                continue
            for c in b.coins:
                s = b.st.setdefault(c, {})
                bside = self.brain._btc_side(c)[0]
                s["mkt_d"] = bside
                q = acc.sleeves[b.name].pos(c).qty
                d = 1 if q > 0 else -1 if q < 0 else 0
                if not (bside and d and d != bside):
                    s.pop("against_since", None)
                    continue
                t0 = s.setdefault("against_since", self.now)
                if self.now - t0 >= fh * 3600 and c in p:
                    acc.close(b.name, c, p[c], f"сетка-разворот: BTC против стороны сетки {fh:g}+ ч, "
                                               f"лоты закрыты, дальше — {'лонг' if bside > 0 else 'шорт'}")
                    s["lots"], s["want"] = [], bside
                    s.pop("nb", None)
                    s.pop("against_since", None)

    def _standby_hour(self) -> None:
        """Раз в час: развернуть дежурные позиции против рынка, открыть дежурство ботам, которые простаивают."""
        h = self.hist.get("BTC") or []
        side = market_regime(h, *ADAPT_REG) if len(h) > ADAPT_REG[0] + ADAPT_REG[1] else 0
        first = not self.flat_since and not self.standby   # первый запуск: кто без позиций — простаивал и раньше
        acc, p = self.account, self.prices
        opened = 0
        # 04.12 (ветка пула): мест на монету мало — первым дежурит бот с меньшим числом закрытых сделок, чтобы
        # двойники устава (до 30 сделок на вердикт) набирали выборку, а не старые копии забирали места навсегда
        order = sorted(self.bots, key=lambda x: (acc.sleeves[x.name].wins + acc.sleeves[x.name].losses)
                       if x.name in acc.sleeves else 0)
        for b in order:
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
            legs = [c for c in STANDBY_COINS if c in b.coins and c in p and not sl.pos(c).qty and self._sb_room(c, side)]
            for c in legs:
                px = p[c]
                usd = min(STANDBY_RISK * getattr(b, "risk_mult", 1.0) * eq / STANDBY_STOP,
                          eq * self.mult / max(len(STANDBY_COINS), 1))
                if usd <= 5:
                    continue
                if regime_book.refuse(self, b.name, c, side * usd / px):
                    continue                          # 02.12 (Р-9): мозг выключил бота по книге/плану — это не простой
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

    def _desk_now(self) -> int | None:
        """Режим рынка, который слушают копии арены (основной отдел режима, без него — свой)."""
        main = getattr(self, "main", None)
        d = getattr(main, "desk", None) if main is not None and getattr(main, "v2", False) else None
        d = d if d is not None and getattr(d, "t", None) is not None else getattr(self, "desk", None)
        return getattr(d, "state", None) if d is not None and getattr(d, "t", None) is not None else None

    def _brake_lift(self, b: str, eq: float) -> bool:
        """04.12 (аудитор, карта конфликтов №8; «паузы — условиями», «нет плохих ботов, есть плохое назначение»):
        тормоз снимается не человеком и не таймером, а сменой назначения — рынок перешёл в другой режим, чем при
        тормозе. Бот возвращается с пиком от текущего капитала и риском вдвое, пока не заработает +2,5%
        (как стоп-кран капсул). Второй тормоз в том же режиме держит паузу до следующей смены режима."""
        why = str(self.bot_paused.get(b, ""))
        if not why.startswith("тормоз:"):
            return False
        meta = self.brake_meta.get(b)
        now_d = self._desk_now()
        if meta is None:                            # пауза до 04.12 без метки — запоминаем режим сейчас
            self.brake_meta[b] = {"desk": now_d, "t": float(self.now or 0)}
            return False
        if now_d is None or meta.get("desk") is None or now_d == meta["desk"]:
            return False
        del self.bot_paused[b]
        self.brake_meta.pop(b, None)
        self.bot_peak[b] = eq
        self.comeback[b] = eq * 1.025
        rn = {1: "рост", -1: "падение", 0: "боковик"}
        self.events.append(f"🏟🔁 Арена: «{ARENA_NAMES.get(b, b)}» снова в работе — режим рынка сменился "
                           f"({rn.get(meta['desk'], meta['desk'])} → {rn.get(now_d, now_d)}), новое назначение; "
                           "риск вдвое, пока не заработает +2,5%")
        return True

    def _brake(self, dd: float) -> None:
        p = self.prices
        for b, s in self.account.sleeves.items():
            eq = s.equity(p)
            # 05.12 ddbasis: у трендовых пик — закрытый капитал, откат открытой прибыли не тормоз
            self.bot_peak[b] = max(self.bot_peak.get(b, self.capital_each),
                                   ddbasis.peak_value(b, s, p, next((x for x in self.bots if x.name == b), None)))
            if b in self.bot_paused and not self._brake_lift(b, eq):
                continue
            if b in self.comeback and eq >= self.comeback[b]:
                self.comeback.pop(b)
            bdd = eq / self.bot_peak[b] - 1
            for bot in self.bots:
                if bot.name == b:
                    was_half = getattr(bot, "risk_mult", 1.0) < 1
                    half = half_state(was_half, bdd, self.bot_half_dd) or b in self.comeback
                    if half != was_half:
                        self.events.append(f"🏟⚠️ «{ARENA_NAMES[b]}»: {bdd:.0%} от своего пика, риск сделок урезан вдвое"
                                           if half else f"🏟✅ «{ARENA_NAMES[b]}» восстановился, риск снова полный")
                    bot.risk_mult = 0.5 if half else 1.0
            if bdd <= -self.bot_stop_dd:
                for bot in self.bots:
                    if bot.name == b:
                        bot.close_all(self._ctx(), f"арена: тормоз бота −{self.bot_stop_dd:.0%}")
                self.bot_paused[b] = f"тормоз: {bdd:.0%} от своего пика"
                self.brake_meta[b] = {"desk": self._desk_now(), "t": float(self.now or 0)}
                self.comeback.pop(b, None)
                self.events.append(f"🏟🛑 Арена: «{ARENA_NAMES[b]}» потерял {bdd:.0%} от своего пика. "
                                   f"Позиции закрыты, бот на паузе до смены режима рынка (новое назначение).")

    def to_dict(self):
        d = super().to_dict()
        d["arena"] = {"bot_peak": self.bot_peak, "brake_meta": self.brake_meta, "comeback": self.comeback,
                      "risk_mult": {b.name: getattr(b, "risk_mult", 1.0) for b in self.bots},
                      "adapt_base": getattr(self, "adapt_base", {}),
                      "standby": self.standby, "flat_since": self.flat_since, "sb_cool": self.sb_cool,
                      "duty_fix_0112": bool(self.__dict__.get("duty_fix_0112"))}
        return d

    def load(self) -> bool:
        ok = super().load()
        if ok:
            import json
            a = json.loads((self.cfg.state_dir / "state.json").read_text()).get("arena", {})
            self.bot_peak = {k: float(v) for k, v in a.get("bot_peak", {}).items()}
            self.brake_meta = {k: v for k, v in (a.get("brake_meta") or {}).items() if isinstance(v, dict)}
            self.comeback = {k: float(v) for k, v in (a.get("comeback") or {}).items()}
            self.adapt_base = {k: float(v) for k, v in a.get("adapt_base", {}).items()}
            self.flat_since = {k: float(v) for k, v in a.get("flat_since", {}).items()}
            self.sb_cool = {k: v for k, v in a.get("sb_cool", {}).items() if isinstance(v, dict)}
            self.duty_fix_0112 = bool(a.get("duty_fix_0112"))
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

    def fix_duty_0112(self) -> list[str]:
        """04.12 (ошибка М-учёт): 01.12 в 22:03 дежурство открыло одинаковые лонги BTC/ETH/SOL по $3 335 и ботам, которым
        дежурство с 02.12 запрещено (Р-9: нейтральные, сетка, откат, скальп). Три стопа 01–02.12 (−$117,6 и $9,9
        комиссий у каждого) так и сидели в их итоге: carry и basis без единой своей сделки показывали −$127,6 до цента,
        и мерка нейтральных книг была ложной. Разово вычитаем эти сделки из итога рукава и пишем строку-поправку в
        журнал (кол-во 0, комиссия и итог с обратным знаком) — сверка с журналом сходится. Отметка — в состоянии."""
        if self.__dict__.get("duty_fix_0112") or not self.persist:
            return []
        acc, out = self.account, []
        for b, (pnl, fee, n) in DUTY_0112.items():
            s = acc.sleeves.get(b)
            if s is None or s.losses < n:
                continue
            fun, slip = 0.0, 0.0
            if s.wins + s.losses == n and not any(x.qty for x in s.positions.values()):
                pnl, fee, fun, slip = s.realized, s.fees, s.funding, s.slip_usd   # своих сделок нет — рукав с нуля
            s.realized -= pnl
            s.fees -= fee
            s.funding -= fun
            s.slip_usd -= slip
            s.losses -= n
            acc._log(b, "BTC", 0.0, 0.0, -fee, -pnl, "поправка 04.12: дежурство 01.12 22:03 (лонги BTC/ETH/SOL) — "
                                                     "не сделки этой стратегии, вычтены из итога (Р-9)")
            self.bot_peak[b] = max(self.bot_peak.get(b, self.capital_each), s.equity(self.prices))
            out.append(f"{b} {-(pnl - fee - fun):+.2f}$")
        self.duty_fix_0112 = True
        if out:
            self.events.append("🧾 Арена, поправка учёта: из итога убраны дежурные сделки 01.12, запрещённые этим ботам "
                               "с 02.12 (Р-9): " + ", ".join(out))
        return out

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


# 04.12 ранний вход (early.py): пробная половина риска на первом развороте отката, добор на подтверждении, 15-мин свечи
from .early import EarlyTurnBot  # noqa: E402
from . import regime_book as _rb_early  # noqa: E402
ARENA_BOTS["early_turn"] = lambda coins: fast_tf(EarlyTurnBot(coins), 15)
_rb_early.FAMILY_BY_CLASS.setdefault("EarlyTurnBot", "trend")
