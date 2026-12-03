"""Проверенные на истории лонги для учебного кошелька (03.12, Станислав выбрал «доработать сегодня»: мозгу —
стратегии, проверенные на истории, а не гипотезы).

Проверка базы трейдера (kb/proof.py, Binance 1h 01.2020–10.2026, 20 монет, комиссия 0,08% за круг) нашла две связки,
которые держатся в обеих половинах истории ВНУТРИ полки «сильный рост» (up_strong) и даже при тейкере 0,12%:

1. pullback_rsi2 — откат в тренде по RSI(2): монета выше EMA 200 ч, RSI(2) < 10 → лонг; выход RSI(2) > 70 или
   закрытие выше SMA 5; стоп 2 ATR(24); не дольше 48 ч. В полке: 5 368 сделок, PF 1,5, половины +0,33% / +0,17%.
2. trend_pullback — тренд с откатом к EMA 20: монета выше EMA 72 > EMA 240, свеча коснулась EMA 20 и закрылась выше →
   лонг; выход закрытием ниже EMA 72; стоп 2,5 ATR(24); не дольше 7 дней. В полке: 4 078 сделок, PF 1,26.

Полка «сильный рост» — как в распознавателе базы: BTC выше EMA 72 > EMA 240 и за неделю больше +8%. Вне её боты
не входят (без полки обе стратегии на истории около нуля). Стоп у каждой позиции — свой, плюс золотой.
"""
from __future__ import annotations

from .arena import ARENA_NAMES, RiskBot
from .bear import ema


def atr24(hist) -> float:
    if len(hist) < 26:
        return 0.0
    tr = [max(b.high, a.close) - min(b.low, a.close) for a, b in zip(hist[-25:-1], hist[-24:])]
    return sum(tr) / 24


def rsi2(cl: list[float]) -> float:
    """RSI(2) по Уайлдеру, как в kb/proof.py."""
    g = l_ = 0.0
    for i, (a, b) in enumerate(zip(cl[:-1], cl[1:])):
        d = b - a
        if i < 2:
            g += max(d, 0) / 2
            l_ += max(-d, 0) / 2
        else:
            g = (g + max(d, 0)) / 2
            l_ = (l_ + max(-d, 0)) / 2
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


class BullBot(RiskBot):
    """Общая часть: полка «сильный рост» по BTC, вход по сигналу часа, свой выход по закрытию, стоп по ATR."""
    hold_h = 48.0
    stop_atr = 2.0
    risk = 0.005
    max_side_open = 4          # в росте монеты связаны — это одна ставка, не больше 4 лонгов сразу

    def __init__(self, coins):
        super().__init__(coins)
        self.up_strong = False

    def _btc(self, hist):
        if len(hist) < 300:
            return
        cl = [b.close for b in hist[-600:]]
        e72, e240 = ema(cl, 72), ema(cl, 240)
        self.up_strong = cl[-1] > e72 > e240 and cl[-1] / cl[-169] - 1 > 0.08

    def signal(self, hist) -> bool:
        return False

    def exit_now(self, hist) -> bool:
        return False

    def on_hour(self, coin, hist, ctx):
        if coin == "BTC":
            self._btc(hist)
        s = self.st[coin]
        if len(hist) < 300:
            return
        if ctx.account.sleeves[self.name].pos(coin).qty:
            s["exit"] = self.exit_now(hist)
            return
        if self.up_strong and self.signal(hist):
            a = atr24(hist)
            if a:
                s["sig"] = (hist[-1].close - self.stop_atr * a, self.why(hist))

    def why(self, hist) -> str:
        return ""

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            if s.pop("exit", False):
                ctx.account.close(self.name, coin, bar.close, f"{ARENA_NAMES.get(self.name, self.name)}: выход по правилу")
                self._flat(coin)
                return
            if not self.time_stop(coin, ctx, self.hold_h, bar.close):
                self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        sig = s.pop("sig", None)
        if not sig or not ctx.can_open or ctx.now < s.get("cool_until", 0):
            return
        stop, why = sig
        px = bar.close
        if stop >= px:
            return
        self.enter(coin, 1, px, stop, px * 10, ctx, why)       # цели нет: выход по правилу, стопу или времени

    def on_stop(self, coin, ctx, losses):
        if losses >= 2:
            self.st[coin]["cool_until"] = ctx.now + 24 * 3600


class PullbackRsi2Bot(BullBot):
    name = "pullback_rsi2"
    hold_h, stop_atr = 48.0, 2.0

    def signal(self, hist):
        cl = [b.close for b in hist[-600:]]
        return cl[-1] > ema(cl, 200) and rsi2(cl[-40:]) < 10

    def exit_now(self, hist):
        cl = [b.close for b in hist[-40:]]
        return rsi2(cl) > 70 or cl[-1] > sum(cl[-5:]) / 5

    def why(self, hist):
        return "сильный рост (BTC выше EMA 72/240, неделя > +8%): откат монеты, RSI(2) < 10 над EMA 200 — покупаю откат"


class TrendPullbackBot(BullBot):
    name = "trend_pullback"
    hold_h, stop_atr = 168.0, 2.5

    def signal(self, hist):
        cl = [b.close for b in hist[-600:]]
        e20, e72, e240 = ema(cl, 20), ema(cl, 72), ema(cl, 240)
        b = hist[-1]
        return b.close > e72 > e240 and b.low <= e20 < b.close

    def exit_now(self, hist):
        cl = [b.close for b in hist[-300:]]
        return cl[-1] < ema(cl, 72)

    def why(self, hist):
        return "сильный рост: монета в тренде (EMA 72 > EMA 240), откат коснулся EMA 20 и закрылся выше — вход по тренду"


BULL_BOTS = {"pullback_rsi2": PullbackRsi2Bot, "trend_pullback": TrendPullbackBot}
ARENA_NAMES.update({"pullback_rsi2": "Рост: откат RSI(2) в сильном росте", "trend_pullback": "Рост: откат к EMA 20 в тренде"})
