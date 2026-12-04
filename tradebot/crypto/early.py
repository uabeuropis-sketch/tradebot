"""Ранний вход: пробная позиция на первом развороте и добор на подтверждении (04.12, Станислав: «мы заходим на
5-й свече хода, у самого дна, и нас выбивает отскоком; раньше заходить — увидел, что рынок развернулся, сразу входи»).

Замер 04.12 по арене 01–04.12: тренд, пробой и CTA входили в 89% суточного хода (73% входов в последней пятой хода),
через ~21 ч после его начала, когда ход уже прошёл 5,8%. Причина в устройстве сигналов: EMA20/50 на 4-часовых,
канал Дончиана на закрытии часа, подтверждение режима 6–24 ч. Всё это запаздывает по построению, а не из-за скорости кода.

Как у фондов («scale-in»): пробная позиция (starter) на первом сигнале, остальное на подтверждении. Если сигнал
ложный, убыток — половина риска. Только по направлению хода монеты (против рынка мозг всё равно не пустит), на 15-мин
свечах. 5-мин пробой арены 30.11 не пережил комиссий (578 сделок за 2,5 дня), поэтому 15 минут и не больше одного
входа на монету за 4 ч.

Правило (тренд вниз, зеркально вверх):
  * ход монеты вниз: EMA21 < EMA48 на 15-мин и цена под EMA48 (≈ 12 ч);
  * откат вверх против хода ≥ 1,5 ATR(15м) за последние 3 ч, его вершина не старше 2 ч — разворот свежий;
  * первая свеча разворота: закрытие ниже минимума прошлой свечи и ниже EMA9 → ШОРТ на половину риска (0,25% счёта);
  * не вдогонку: от вершины отката прошло ≤ 2,5 ATR, иначе вход поздний и пропускается;
  * стоп над вершиной отката + 0,3 ATR (не ближе 0,4%), добор второй половины, когда цена ушла за минимум
    сигнальной свечи на 0,5 ATR. Стоп общий; после хода 1,5 риска стоп идёт за ценой;
  * выход: закрытие обратно за EMA21 или стоп по времени 24 ч.
"""
from __future__ import annotations

from .arena import ARENA_NAMES
from .bear import ema
from .kbbots import KbBot, atr


class EarlyTurnBot(KbBot):
    name, fam, tf, need, hold_h = "early_turn", "trend", 1, 60, 24.0
    risk = 0.005
    trail_r = 1.5
    max_side_open = 3
    starter = 0.5                      # доля риска на первом сигнале
    # 04.12 разбор Центра (Т-785, Т-815): 10 из 10 в минус за утро, все — шорты в режиме «шок» против отскока BTC.
    # Как у лучших: вход по откату только по тренду старшего ТФ, в шок не входим. Мандат: рост — лонг, падение — шорт;
    # боковик и шок — без входов (выходы не трогаем). Режим неизвестен — решает книга режимов.
    mandate = {"up": {1}, "down": {-1}}
    rally_atr, late_atr, fresh_bars, gap_s = 1.5, 2.5, 8, 4 * 3600

    def __init__(self, coins):
        super().__init__(coins)
        self._k = 1.0

    def size_usd(self, ctx, px, stop_px):
        return super().size_usd(ctx, px, stop_px) * self._k

    def signal(self, coin, bars, hist, ctx):
        s = self.st[coin]
        if ctx.now - s.get("last_sig", 0) < self.gap_s:
            return None
        cl = [b.close for b in bars]
        e9, e21, e48 = ema(cl[-40:], 9), ema(cl[-60:], 21), ema(cl[-60:], 48)
        a = atr(bars, 14)
        b, p = bars[-1], bars[-2]
        if not a:
            return None
        for d in (-1, 1):
            if d == -1 and not (e21 < e48 and b.close < e48):
                continue
            if d == 1 and not (e21 > e48 and b.close > e48):
                continue
            w = bars[-12:]
            if d == -1:
                i = max(range(len(w)), key=lambda k: w[k].high)
                pre = bars[-24:len(bars) - 12 + i + 1]          # свечи до вершины отката (включая её)
                ext, base = w[i].high, min(z.low for z in pre)
                rally = ext - base
                trig = b.close < p.low and b.close < e9
                gone = ext - b.close
            else:
                i = min(range(len(w)), key=lambda k: w[k].low)
                pre = bars[-24:len(bars) - 12 + i + 1]
                ext, base = w[i].low, max(z.high for z in pre)
                rally = base - ext
                trig = b.close > p.high and b.close > e9
                gone = b.close - ext
            fresh = len(w) - 1 - i <= self.fresh_bars
            if rally >= self.rally_atr * a and fresh and trig and 0 < gone <= max(self.late_atr * a, 0.6 * rally):
                stop = ext - d * 0.3 * a
                if abs(stop / b.close - 1) < 0.004:
                    stop = b.close * (1 - d * 0.004)
                s.update(last_sig=ctx.now, conf=(b.low if d == -1 else b.high) + d * 0.5 * a, add=True)
                return (d, stop, b.close * (1 + d * 0.9),
                        f"ранний вход: откат {rally / a:.1f} ATR против хода закончился, первая свеча разворота "
                        f"({len(w) - 1 - i} свечей 15м после вершины отката), пробная половина риска")
        return None

    def exit(self, bars, d, s):
        e21 = ema([b.close for b in bars][-60:], 21)
        if (bars[-1].close - e21) * d < 0 and len(bars) > 2:
            return "закрытие обратно за EMA21 (15м) — разворот не подтвердился"
        # шум режем быстро: пробная позиция 3 свечи (45 мин) не дала хода хотя бы на 0,3 риска — выходим
        n = sum(1 for b in bars if b.t >= s.get("t0", 1e18))
        if s.get("add") and n >= 3 and (bars[-1].close - s["entry"]) * d < 0.3 * s.get("r", 0):
            return "пробная позиция 45 мин без хода — шум, выходим малым убытком"
        return ""

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        had = ctx.account.sleeves[self.name].pos(coin).qty
        if not had and s.get("sig"):
            self._k = self.starter
            try:
                super().on_bar(coin, bar, ctx)
            finally:
                self._k = 1.0
            return
        super().on_bar(coin, bar, ctx)
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if q and s.get("add") and "entry" in s and "conf" in s:
            d = 1 if q > 0 else -1
            if (bar.close - s["conf"]) * d > 0 and (s["stop"] - bar.close) * d < 0:
                self._k = 1 - self.starter
                try:
                    usd = self.size_usd(ctx, bar.close, s["stop"])
                finally:
                    self._k = 1.0
                s["add"] = False
                if usd > 5:
                    ctx.account.fill(self.name, coin, d * usd / bar.close, bar.close, False,
                                     f"{ARENA_NAMES.get(self.name, self.name)}: добор на подтверждении (ход пошёл), "
                                     f"стоп общий {s['stop']:.6g}", edge=abs(s.get("take", bar.close) - bar.close) / bar.close)


ARENA_NAMES.update({"early_turn": "Ранний вход на развороте отката (15м)"})
