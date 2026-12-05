"""Боты падающего рынка на арене (03.12.2026, просьба Станислава: «на каждое движение рынка своя стратегия»).

Медвежий и падающий рынок у нас не отработан. Здесь пять новых капсул арены, каждая со своим стопом, под стоп-краном
и книгой режимов (семья «bear»: входит в падении, боковике и шоке, в росте молчит). Основной счёт они не трогают:
у каждой свой счёт арены $10 000, общих лимитов с основным нет, тяжёлых чтений файлов нет — только часовые свечи,
которые движок и так даёт. В основной идут только варианты, прошедшие паспорт стратегии и карточку.

1. rally_short   — шорт отскока к EMA20 в нисходящем тренде монеты (EMA20 < EMA100, цена под EMA100):
                   свеча дотянулась до EMA20 и закрылась ниже → шорт, стоп над максимумом 12 ч + 0,3 ATR, цель 2 риска.
2. retest_short  — шорт пробоя поддержки с ретестом: закрытие ниже минимума 48 ч → ждём до 12 ч возврата к уровню
                   снизу; свеча коснулась уровня и закрылась ниже → шорт, стоп уровень + 1 ATR, цель 2,5 риска.
3. (зеркальная сетка/лесенка в шорт уже есть: grid_short и лесенка в обе стороны — ниже 50-дневной средней шортит)
4. strong_weak   — сила против слабости в падении: раз в сутки при BTC ниже средней 7 дней — шорт 3 самых слабых
                   к BTC за 7 дней и лонг 1 самой сильной; стоп 3 ATR, держим до 72 ч.
5. alts_btc      — альты против BTC: корзина альтов за 72 ч отстала от BTC больше чем на 3% (растёт доминация) →
                   шорт 4 самых слабых альтов и лонг BTC на ту же сумму; стоп 3 ATR каждой ноги, 72 ч.
6. capit_bounce  — быстрый лонг отскока после капитуляции: RSI(2) < 5 и падение за 6 ч больше 3 ATR(1ч) →
                   лонг, тесный стоп под минимумом − 0,3 ATR, цель — EMA20 (не меньше 1 риска), стоп по времени 8 ч.
"""
from __future__ import annotations

import os

from . import pauses
from .arena import ARENA_NAMES, RiskBot, atr4


def ema(xs: list[float], n: int) -> float:
    if not xs:
        return 0.0
    k = 2 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e += k * (x - e)
    return e


def atr1(hist, n: int = 14) -> float:
    """Средний часовой диапазон (ATR по часовым свечам)."""
    if len(hist) < n + 1:
        return 0.0
    tr = [max(b.high, a.close) - min(b.low, a.close) for a, b in zip(hist[-n - 1:-1], hist[-n:])]
    return sum(tr) / n


def rsi2(closes: list[float]) -> float:
    """RSI(2) по Уайлдеру на последних свечах."""
    if len(closes) < 20:
        return 50.0
    up = dn = 0.0
    a = 1 / 2
    for p, c in zip(closes[-20:-1], closes[-19:]):
        ch = c - p
        up = (1 - a) * up + a * max(ch, 0.0)
        dn = (1 - a) * dn + a * max(-ch, 0.0)
    return 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)


def free_side(ctx, me: str, coin: str, side: int, shared: bool = False) -> bool:
    """04.12: монету можно взять в сторону side — другие рукава счёта не держат её во встречную сторону. Иначе мозг
    отклонит ногу («конфликт», Д-66) и нейтральная книга останется однобокой (03.12 sch_strong_weak: лонг NEAR —
    у ядра шорт NEAR). Нейтральная книга сама берёт следующую по рейтингу монету. Только рукава учебного кошелька
    (sch_*) — они на общем счёте основного; на арене у каждого бота свой счёт, встречные позиции там не мешают."""
    if not (shared or str(me).startswith("sch_")):     # shared — рукав ядра основного (общий счёт), 04.12
        return True
    acc = getattr(ctx, "account", None)
    sl = getattr(acc, "sleeves", None) or {}
    try:
        others = sum(s.pos(coin).qty for b, s in sl.items() if b != me)
    except Exception:  # noqa: BLE001 — нет счёта (тест, история): не мешаем
        return True
    return others * side >= 0


def crowded(ctx, me: str, coin: str, side: int) -> bool:
    """05.12 (вызовы №665/№666: нога пары $0 — «гэп-стресс SEI/NEAR [уровень C]», место монеты съело ядро в ту же
    сторону): монета уже стоит в сторону side у других рукавов общего счёта. Нейтральная книга кошелька ставит ногу
    туда, где её нет у ядра, — иначе нога добавляет в ту же толпу и упирается в потолок монеты. Только sch_*."""
    if not str(me).startswith("sch_"):
        return False
    sl = getattr(getattr(ctx, "account", None), "sleeves", None) or {}
    try:
        return sum(s.pos(coin).qty for b, s in sl.items() if b != me) * side > 0
    except Exception:  # noqa: BLE001
        return False


class BearBot(RiskBot):
    """Общая часть: держим позицию по стопу/тейку и стопу по времени, сигнал считаем раз в час."""
    hold_h = 48.0
    max_side_open = 4          # не больше 4 шортов (лонгов) сразу: в падении монеты связаны, это одна ставка

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            if not self.time_stop(coin, ctx, self.hold_h, bar.close):
                self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        sig = s.pop("sig", None)
        if not sig or not ctx.can_open or ctx.now < s.get("cool_until", 0):
            return
        d, stop, take, why = sig
        px = bar.close
        if (stop - px) * d >= 0 or (take - px) * d <= 0:      # цена уже за стопом или целью — сигнал устарел
            return
        if not free_side(ctx, self.name, coin, d):
            # 04.12 (вызов №623): рукав кошелька слал мозгу вход против позиции ядра по той же монете — мозг по закону
            # отказывал («конфликт»), надзор видел «простой 3 ч». Встречную монету не просим: капитал ждёт свободную.
            self.skipped_conflict = getattr(self, "skipped_conflict", 0) + 1
            return
        self.enter(coin, d, px, stop, take, ctx, why)

    def on_stop(self, coin, ctx, losses):
        if losses >= 2:                                         # 04.12: было «отдых сутки», теперь ≤ 1 мин
            self.st[coin]["cool_until"] = pauses.until(ctx.now)


class RallyShortBot(BearBot):
    """Шорт отскока к средней в нисходящем тренде монеты. Вариант rally_short50 (03.12, сверка с веткой фондов:
    на окнах подбора и свежем +0,6…+0,9%/мес): отскок к EMA50, монета ниже EMA200 и та снижается за сутки, BTC ниже
    EMA72 и ниже, чем сутки назад; стоп над максимумом 24 ч + 0,3 ATR (не ближе 0,4%), безубыток после 1 риска, 72 ч."""
    name = "rally_short"

    def __init__(self, coins, fast=20, slow=100, swing_h=12, rr=2.0, risk=0.01, hold_h=48.0,
                 btc_filter=False, slope_h=0, be_r=0.0, min_stop=0.0):
        super().__init__(coins)
        self.fast, self.slow, self.swing_h, self.rr, self.risk, self.hold_h = fast, slow, swing_h, rr, risk, hold_h
        self.btc_filter, self.slope_h, self.be_r, self.min_stop = btc_filter, slope_h, be_r, min_stop
        self.btc_down = False

    def on_hour(self, coin, hist, ctx):
        if coin == "BTC" and len(hist) > 300:
            cl = [b.close for b in hist[-300:]]
            self.btc_down = cl[-1] < ema(cl, 72) and cl[-1] < cl[-25]
        if len(hist) < self.slow * 3:
            return
        if self.btc_filter and not self.btc_down:
            return
        cl = [b.close for b in hist[-self.slow * 3:]]
        ef, es = ema(cl, self.fast), ema(cl, self.slow)
        b = hist[-1]
        a = atr1(hist) if not self.min_stop else atr4(hist)
        if not a or not (ef < es and b.close < es):
            return
        if self.slope_h and not es < ema(cl[:-self.slope_h], self.slow):   # длинная средняя сама снижается
            return
        touch = b.high >= ef * (0.998 if self.min_stop else 1.0)
        if touch and b.close < ef and b.close < b.open:                 # отскок к средней отбит медвежьей свечой
            stop = max(x.high for x in hist[-self.swing_h:]) + 0.3 * a
            stop = max(stop, b.close * (1 + self.min_stop))
            take = b.close - self.rr * (stop - b.close)
            self.st[coin]["sig"] = (-1, stop, take, f"шорт отскока: нисходящий тренд (EMA{self.fast} < EMA{self.slow}), "
                                                    f"цена дошла до EMA{self.fast} и закрылась ниже"
                                                    + (", BTC в падении" if self.btc_filter else ""))

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if self.be_r and ctx.account.sleeves[self.name].pos(coin).qty:
            if not self.time_stop(coin, ctx, self.hold_h, bar.close):
                self.manage(coin, bar, ctx, be_r=self.be_r)
            return
        super().on_bar(coin, bar, ctx)


class RetestShortBot(BearBot):
    name = "retest_short"

    def __init__(self, coins, look_h=48, wait_h=12, rr=2.5, risk=0.01, hold_h=48.0, stop_atr=1.0):
        super().__init__(coins)
        self.look, self.wait, self.rr, self.risk, self.hold_h = look_h, wait_h, rr, risk, hold_h
        self.stop_atr = stop_atr                    # стоп над уровнем в часовых ATR (03.12: 1 ATR выбивало за минуты)

    def on_hour(self, coin, hist, ctx):
        if len(hist) < self.look + 20:
            return
        s = self.st[coin]
        b = hist[-1]
        a = atr1(hist)
        if not a:
            return
        lvl = s.get("lvl")
        if lvl and ctx.now - s.get("lvl_t", 0) > self.wait * 3600:
            s.pop("lvl", None)
            lvl = None
        if lvl is None:
            sup = min(x.low for x in hist[-self.look - 3:-3])
            if b.close < sup * 0.997:                                   # пробой поддержки закрытием
                s["lvl"], s["lvl_t"] = sup, ctx.now
            return
        if b.high >= lvl * 0.998 and b.close < lvl:                     # ретест уровня снизу и отказ
            stop = lvl + self.stop_atr * a
            take = b.close - self.rr * (stop - b.close)
            s.pop("lvl", None)
            s["sig"] = (-1, stop, take, f"шорт ретеста: поддержка {lvl:.6g} пробита, цена вернулась к ней снизу и отбита")


class StrongWeakBot(BearBot):
    name = "strong_weak"

    # 04.12 (Станислав: «мы идём одной ставкой»): было 3 шорта на 1 лонг — книга на ¾ шорт рынка. Как у фондов
    # относительной стоимости — поровну ног: 2 лонга сильных против 2 шортов слабых.
    def __init__(self, coins, short_k=2, long_k=2, lookback_h=168, stop_atr=3.0, risk=0.005, hold_h=72.0):
        super().__init__(coins)
        self.sk, self.lk, self.lb, self.stop_atr, self.risk, self.hold_h = short_k, long_k, lookback_h, stop_atr, risk, hold_h
        self.rel: dict = {}
        self.btc_down = False
        self.day = -1

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s["atr"] = atr4(hist)
        if len(hist) > self.lb:
            self.rel[coin] = hist[-1].close / hist[-self.lb - 1].close - 1
        if coin == "BTC" and len(hist) >= self.lb:
            cl = [b.close for b in hist[-self.lb:]]
            self.btc_down = cl[-1] < sum(cl) / len(cl)
        day = int(ctx.now // 86400)
        if day == self.day or "BTC" not in self.rel or len(self.rel) < self.sk + self.lk + 3:
            return
        self.day = day
        if not self.btc_down:
            return
        b0 = self.rel["BTC"]
        ranked = sorted((c for c in self.rel if c != "BTC"), key=lambda c: self.rel[c] - b0)
        shorts = [c for c in ranked if free_side(ctx, self.name, c, -1)][:self.sk]
        longs = [c for c in reversed(ranked) if c not in shorts and free_side(ctx, self.name, c, 1)][:self.lk]
        for c in shorts:
            self._arm(c, -1, "слабейшая к BTC за 7 дней, BTC ниже средней недели")
        for c in longs:
            self._arm(c, 1, "сильнейшая к BTC за 7 дней — держит удар в падении")

    def _arm(self, c, d, why):
        st = self.st[c]
        a = st.get("atr")
        px = st.get("px")
        if a and px:
            st["sig"] = (d, px - d * self.stop_atr * a, px + d * 2 * self.stop_atr * a, f"сила против слабости: {why}")

    def on_bar(self, coin, bar, ctx):
        self.st[coin]["px"] = bar.close
        super().on_bar(coin, bar, ctx)


class AltsBtcBot(BearBot):
    name = "alts_btc"
    max_side_open = 0           # корзина: 4 шорта альтов — это одна ставка, размер уже поделён

    def __init__(self, coins, k=4, lookback_h=72, gap=0.03, stop_atr=3.0, risk=0.0025, hold_h=72.0):
        super().__init__(coins)
        self.k, self.lb, self.gap, self.stop_atr, self.risk, self.hold_h = k, lookback_h, gap, stop_atr, risk, hold_h
        self.rel: dict = {}
        self.day = -1

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s["atr"] = atr4(hist)
        if len(hist) > self.lb:
            self.rel[coin] = hist[-1].close / hist[-self.lb - 1].close - 1
        day = int(ctx.now // 86400)
        if day == self.day or "BTC" not in self.rel or len(self.rel) < self.k + 2:
            return
        self.day = day
        alts = [c for c in self.rel if c != "BTC"]
        basket = sum(self.rel[c] for c in alts) / len(alts)
        if basket - self.rel["BTC"] > -self.gap:                       # доминация не растёт — молчим
            return
        weak = sorted(alts, key=lambda c: self.rel[c])[:self.k]
        why = f"альты против BTC: корзина альтов за 3 дня {basket:+.1%}, BTC {self.rel['BTC']:+.1%}"
        for c in weak:
            self._arm(c, -1, why)
        self._arm("BTC", 1, why, mult=self.k)

    def _arm(self, c, d, why, mult=1):
        st = self.st[c]
        a, px = st.get("atr"), st.get("px")
        if a and px:
            st["sig"] = (d, px - d * self.stop_atr * a, px + d * 2 * self.stop_atr * a, why)
            st["rm"] = mult

    def on_bar(self, coin, bar, ctx):
        self.st[coin]["px"] = bar.close
        rm0 = self.__dict__.setdefault("_rm0", getattr(self, "risk_mult", 1))   # множитель учебного кошелька
        self.risk_mult = rm0 * (self.st[coin].get("rm", 1) if "sig" in self.st[coin] else 1)
        super().on_bar(coin, bar, ctx)
        self.risk_mult = rm0


class CapitulationBounceBot(BearBot):
    name = "capit_bounce"
    max_side_open = 3

    def __init__(self, coins, rsi_max=5.0, drop_atr=3.0, drop_h=6, risk=0.005, hold_h=8.0):
        super().__init__(coins)
        self.rsi_max, self.drop_atr, self.drop_h, self.risk, self.hold_h = rsi_max, drop_atr, drop_h, risk, hold_h

    def on_hour(self, coin, hist, ctx):
        if len(hist) < 60:
            return
        b = hist[-1]
        a = atr1(hist[:-self.drop_h]) or atr1(hist)
        cl = [x.close for x in hist[-60:]]
        top = max(x.high for x in hist[-self.drop_h - 1:])
        if not a or top - b.close < self.drop_atr * a or rsi2(cl) >= self.rsi_max:
            return
        stop = min(x.low for x in hist[-3:]) - 0.3 * a
        r = b.close - stop
        take = max(ema(cl, 20), b.close + r)
        self.st[coin]["sig"] = (1, stop, take, f"капитуляция: за {self.drop_h} ч −{(top - b.close) / a:.1f} ATR, "
                                               f"RSI(2) {rsi2(cl):.0f} — быстрый отскок, тесный стоп, {self.hold_h:g} ч")


DAY_FROM_4H = 6 ** 0.5                                 # дневной размах из 4-часового: корень из 6


class CtaTrendBot(BearBot):
    """03.12 «берём у лучших» (Станислав): трендследование фондов управляемых фьючерсов (CTA — AQR, Man AHL; Moskowitz,
    Ooi, Pedersen 2012 «Time series momentum») по всем монетам. Сигнал — ансамбль знаков доходности за 7, 20 и 50 дней
    (история бота 58 дней; у фондов 1–12 мес, у крипто-CTA быстрее). Размер — по волатильности: риск сделки фиксирован,
    стоп за 3 дневными диапазонами, значит позиция обратно пропорциональна волатильности монеты (vol targeting).
    Шорт, когда не меньше двух из трёх горизонтов вниз; выход — сигнал развернулся (ансамбль ≥ 0) или скользящий стоп
    (3 дневных диапазона за лучшей ценой). Пометка «гипотеза» до живой статистики (бэктест — только техосмотр)."""
    name = "cta_trend"
    hold_h = 24 * 30.0
    max_side_open = 6

    def __init__(self, coins, looks=(168, 480, 1200), stop_d=3.0, risk=0.005, side=-1, need=2 / 3):
        super().__init__(coins)
        self.looks, self.stop_d, self.risk, self.side = looks, stop_d, risk, side
        self.need = need        # 2/3 — все три горизонта согласны; 1/3 — большинство (в рынке почти всегда, как у CTA)
        self.long_only: set = set()   # 04.12: монеты, которые исполняются на Alpaca (спот, шорта нет) — venues.py

    def _topup(self, coin, d, sig, q, b, ctx):
        """05.12 аудитор (H7: медиана позиций тренда ядра — 4% цели; FIL $10, ETC $14, HBAR $14 при цели ~$1 000+):
        как у CTA-фондов (AHL, AQR — ежедневный ребаланс к цели по волатильности), позиция ядра, открытая старым
        размером, доводится до цели: полный сигнал в ту же сторону, позиция < CTA_TOPUP_MIN (50%) цели — докупка
        до цели по текущему стопу. Не чаще раза в CTA_TOPUP_H (4) ч на монету; законы сделки, капсулы, монеты, беты
        и гэп-стресса режет мозг, как всегда. Только ядро основного (risk от счёта); CTA_TOPUP=off — откат."""
        from .arena import trend_risk_account
        if not trend_risk_account(self) or os.getenv("CTA_TOPUP", "on").lower() in ("off", "no", "0"):
            return
        if not ctx.can_open or sig * d < self.need - 1e-9 or abs(sig) < 1 - 1e-9:
            return                                      # только полный сигнал (все горизонты в одну сторону)
        s = self.st[coin]
        if ctx.now - s.get("topup_t", 0) < float(os.getenv("CTA_TOPUP_H", "4") or 4) * 3600:
            return
        px, stop = b.close, s.get("stop")
        if not stop or (stop - px) * d >= 0:
            return
        target = self.size_usd(ctx, px, stop)
        have = abs(q) * px
        if target <= 0 or have >= float(os.getenv("CTA_TOPUP_MIN", "0.5") or 0.5) * target:
            return
        s["topup_t"] = ctx.now
        add = target - have
        if add <= 5:
            return
        ctx.account.fill(self.name, coin, d * add / px, px, False,
                         f"{ARENA_NAMES.get(self.name, self.name)}: довожу позицию до цели по волатильности "
                         f"(${have:,.0f} → ${target:,.0f}, сигнал {sig:+.2f}, стоп {stop:.6g}) — ребаланс CTA",
                         edge=abs(px - stop) / px)

    def _signal(self, hist):
        c = hist[-1].close
        return sum((1 if c > hist[-1 - n].close else -1) for n in self.looks) / len(self.looks)

    def on_hour(self, coin, hist, ctx):
        if len(hist) <= max(self.looks) + 1:
            return
        sig = self._signal(hist)
        # 03.12 (А-4, разбор «почему CTA почти не торгует»): дневной диапазон считался как 6 четырёхчасовых — это
        # сумма, а не размах: стоп BNB уходил на 46% от цены (сторож всё равно держит ≤15%), а размер по риску 1% —
        # $12–19 на позицию. Размах растёт как корень из времени (так считают волатильность CTA-фонды): × √6 ≈ 2,45.
        a = atr4(hist) * DAY_FROM_4H
        s = self.st[coin]
        b = hist[-1]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if q and "entry" in s:
            d = 1 if q > 0 else -1
            if sig * d <= 0:                            # тренд развернулся — выходим, как CTA при смене знака
                ctx.account.close(self.name, coin, b.close, f"{ARENA_NAMES[self.name]}: тренд развернулся "
                                                           f"(ансамбль {sig:+.2f})")
                self._flat(coin)
                return
            if a:
                trail = b.close - d * self.stop_d * a   # скользящий стоп: назад не отпускается
                if (trail > s["stop"]) if d > 0 else (trail < s["stop"]):
                    s["stop"] = trail
            self._topup(coin, d, sig, q, b, ctx)
            return
        d = self.side or (1 if sig > 0 else -1)        # side=0 — ядро: лонг и шорт, как у CTA
        if not a or sig * d < self.need - 1e-9:
            return
        if d < 0 and coin in getattr(self, "long_only", ()):
            return                                      # монета «только Alpaca»: в шорт её там не продать
        stop = b.close - d * self.stop_d * a
        take = b.close * (1 + d * 0.9)                  # цели нет: тренд держим до разворота (формально далеко)
        s["sig"] = (d, stop, take, f"тренд CTA: {'шорт' if d < 0 else 'лонг'}, ансамбль 7/20/50 дн {sig:+.2f}, "
                                   f"стоп {self.stop_d:g} дневных диапазона (размер по волатильности)")


def _named(b, name):
    b.name = name
    return b


BEAR_BOTS = {"rally_short": RallyShortBot,
             "rally_short50": lambda coins: _named(RallyShortBot(coins, fast=50, slow=200, swing_h=24, risk=0.005,
                                                                 hold_h=72.0, btc_filter=True, slope_h=24, be_r=1.0,
                                                                 min_stop=0.004), "rally_short50"), "retest_short": RetestShortBot,
             # 03.12 вечерний разбор: на арене 5 из 7 шортов ретеста выбило за 6–11 минут одним отскоком (стоп 1 ATR).
             # История 308 дней: стоп 1 ATR −4,5%, 1,5 ATR −2,3%, 2 ATR +0,1%, 3 ATR +2,8% при том же риске на сделку.
             "retest_short_w3": lambda coins: _named(RetestShortBot(coins, stop_atr=3.0), "retest_short_w3"),
             "strong_weak": StrongWeakBot,
             "alts_btc": AltsBtcBot, "capit_bounce": CapitulationBounceBot, "cta_trend": CtaTrendBot,
             # 04.12 П-036: у фондов депозит загружен, потому что тренд CTA в рынке всегда (лонг или шорт по каждому
             # рынку). cta_ls — как рукав ядра (лонг и шорт, риск 1%); cta_always — входит по большинству горизонтов
             # (2 из 3), значит почти всегда в позиции. Контроль — cta_ls. На основной — только карточкой.
             "cta_ls": lambda coins: _named(CtaTrendBot(coins, side=0, risk=0.01), "cta_ls"),
             "cta_always": lambda coins: _named(CtaTrendBot(coins, side=0, risk=0.01, need=1 / 3), "cta_always"),
             # 04.12 аудитор, п. 3 «дополняющий рукав»: тренд CTA на часовых горизонтах (12/24/48 ч = 48/96/192
             # 15-мин свечи) с решением на закрытии каждой 15-мин свечи (правило №12: наша скорость), лонг и шорт.
             # Стопы поминутные, как у всех. Учебный кошелёк: в рынке, когда у ядра нет сигнала.
             "cta15": lambda coins: _fast(_named(CtaTrendBot(coins, looks=(48, 96, 192), side=0, risk=0.01),
                                                 "cta15"), 15)}


def _fast(b, minutes):
    from .arena import fast_tf
    return fast_tf(b, minutes)
ARENA_NAMES.update({"rally_short": "Медведь: шорт отскока к EMA20",
                    "rally_short50": "Медведь: шорт отскока к EMA50 при падающем BTC", "retest_short": "Медведь: шорт ретеста поддержки",
                    "retest_short_w3": "Медведь: шорт ретеста, стоп 3 ATR",
                    "strong_weak": "Медведь: сила против слабости", "alts_btc": "Медведь: альты против BTC",
                    "capit_bounce": "Медведь: отскок после капитуляции",
                    "cta_trend": "Тренд CTA по всем монетам (шорт)",
                    "cta_ls": "Тренд CTA по всем монетам (лонг и шорт, как в ядре)",
                    "cta_always": "Тренд CTA всегда в рынке (большинство горизонтов)",
                    "cta15": "Тренд CTA 12/24/48 ч, решение на 15-мин свечах"})
