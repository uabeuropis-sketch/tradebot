"""Боты арены для стратегий базы трейдера без своего бота (А-8 плана «до фондов», 03.12.2026).

Станислав: «набор стратегий под режим привести в соответствие с фондами… расширить это всё». У фондов тысячи
стратегий под режимы; у нас в базе 132, а живые цифры были только у 23 (у остальных бота не было). Здесь — 20 ботов
по правилам из карточек базы (`kb/strategies.py`: вход, выход, стоп, размер). Имя бота = id стратегии базы, поэтому
живой статус (`kb/live.py`) сразу видит их сделки по режимам.

Только арена: свой счёт $10 000 у каждого, риск сделки 0,5% (как в карточках), стоп у каждой позиции, стоп по
времени, книга режимов по семье (возврат к среднему, тренд, пробой, медведь), мозг и стоп-кран арены как у всех.
Основной счёт не трогают. В основной — только через паспорт стратегии и карточку (docs/STRATEGY_PROCESS_RU.md).
Обе стороны там, где правило симметрично: мозг всё равно не пустит вход против рынка.
"""
from __future__ import annotations

import math

from .arena import ARENA_NAMES, atr4
from .bear import BearBot, atr1, ema, rsi2
from .market import Bar


# ------------------------------------------------------------------ помощники
def agg(hist: list, tf: int) -> list:
    """Часовые свечи → свечи tf часов (группы по tf с конца; вызывать на закрытии блока)."""
    if tf <= 1:
        return hist
    n = len(hist) // tf * tf
    hs = hist[len(hist) - n:]
    return [Bar(hs[i].t, hs[i].open, max(b.high for b in hs[i:i + tf]), min(b.low for b in hs[i:i + tf]),
                hs[i + tf - 1].close) for i in range(0, n, tf)]


def closed(hist: list, tf: int) -> bool:
    """Последняя часовая свеча закрывает блок tf часов (по UTC)."""
    return tf <= 1 or (hist[-1].t + 3600) % (tf * 3600) == 0


def atr(bars: list, n: int = 14) -> float:
    if len(bars) < n + 1:
        return 0.0
    return sum(max(b.high, a.close) - min(b.low, a.close) for a, b in zip(bars[-n - 1:-1], bars[-n:])) / n


def sma(xs: list, n: int) -> float:
    return sum(xs[-n:]) / n


def sd(xs: list, n: int) -> float:
    m = sma(xs, n)
    return math.sqrt(sum((x - m) ** 2 for x in xs[-n:]) / n)


def wma(xs: list, n: int) -> float:
    w = range(1, n + 1)
    return sum(a * b for a, b in zip(xs[-n:], w)) / sum(w)


def hma_series(xs: list, n: int, k: int = 3) -> list:
    """Последние k значений Hull MA: WMA(2·WMA(n/2) − WMA(n), √n)."""
    h, m = n // 2, int(math.sqrt(n))
    raw = [2 * wma(xs[:i], h) - wma(xs[:i], n) for i in range(len(xs) - m - k + 2, len(xs) + 1)]
    return [wma(raw[:j], m) for j in range(m, len(raw) + 1)][-k:]


def adx(bars: list, n: int = 14) -> tuple[float, float, float]:
    """(ADX, +DI, −DI) по Уайлдеру."""
    if len(bars) < 3 * n:
        return 0.0, 0.0, 0.0
    tr_s = pd_s = md_s = 0.0
    dx = []
    for i, (a, b) in enumerate(zip(bars[-3 * n - 1:-1], bars[-3 * n:])):
        tr = max(b.high, a.close) - min(b.low, a.close)
        up, dn = b.high - a.high, a.low - b.low
        pdm = up if up > dn and up > 0 else 0.0
        mdm = dn if dn > up and dn > 0 else 0.0
        if i < n:
            tr_s += tr
            pd_s += pdm
            md_s += mdm
            continue
        tr_s += tr - tr_s / n
        pd_s += pdm - pd_s / n
        md_s += mdm - md_s / n
        pdi, mdi = 100 * pd_s / tr_s if tr_s else 0, 100 * md_s / tr_s if tr_s else 0
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0)
    a = sum(dx[:n]) / n if len(dx) >= n else 0.0
    for x in dx[n:]:
        a = (a * (n - 1) + x) / n
    return a, pdi, mdi


def supertrend_dir(bars: list, n: int = 10, k: float = 3.0) -> list:
    """Направление супертренда (+1/−1) по всем свечам."""
    out, up_b, dn_b, d = [], 0.0, 0.0, 1
    for i in range(len(bars)):
        if i < n + 1:
            out.append(0)
            continue
        a = atr(bars[:i + 1], n)
        b = bars[i]
        mid = (b.high + b.low) / 2
        ub, lb = mid + k * a, mid - k * a
        pc = bars[i - 1].close
        up_b = ub if (not up_b or ub < up_b or pc > up_b) else up_b
        dn_b = lb if (not dn_b or lb > dn_b or pc < dn_b) else dn_b
        if d > 0 and b.close < dn_b:
            d = -1
        elif d < 0 and b.close > up_b:
            d = 1
        out.append(d)
    return out


def far(px: float, d: int) -> float:
    return px * (1 + d * 0.9)                      # цели нет: выход по правилу стратегии


# ------------------------------------------------------------------ основа
class KbBot(BearBot):
    """Бот стратегии базы: сигнал раз в tf часов, выход по своему правилу, стоп и стоп по времени — как у медведей."""
    name = "kb"
    fam = "meanrev"
    tf = 1
    need = 220
    hold_h = 48.0
    max_side_open = 4
    risk = 0.005
    no_standby = True                              # без «дежурства»: живой итог — только по сигналам стратегии
    # мандат по режиму (04.12, ветка гибридов): режим отдела → разрешённые стороны входа; None — все режимы книги.
    # Ставится по разбору года истории по режимам (docs/HYBRIDS_RU.md); только сужает входы, выходы не трогает.
    mandate: dict | None = None

    def __init__(self, coins):
        super().__init__(coins)
        self.family = self.fam                     # семья книги режимов (regime_book.family читает атрибут)

    def signal(self, coin, bars, hist, ctx):       # → (d, stop, take, why) | None
        return None

    def exit(self, bars, d, s) -> str:             # → причина выхода | ""
        return ""

    def on_hour(self, coin, hist, ctx):
        if not hist or not closed(hist, self.tf):
            return
        self._hist = hist
        bars = agg(hist[-(self.need + 1) * self.tf:], self.tf)
        s = self.st[coin]
        q = ctx.account.sleeves[self.name].pos(coin).qty
        if q and "entry" in s:
            why = self.exit(bars, 1 if q > 0 else -1, s)
            if why:
                ctx.account.close(self.name, coin, bars[-1].close, f"{ARENA_NAMES[self.name]}: {why}")
                self._flat(coin)
            return
        if len(bars) < self.need:
            return
        sig = self.signal(coin, bars, hist, ctx)
        if sig and self.allowed(ctx, sig[0], coin, hist):
            s["sig"] = sig

    def allowed(self, ctx, d: int, coin: str | None = None, hist=None) -> bool:
        """Мандат по режиму: вход только в режимах и сторонах, где стратегия доказала плюс. Режим неизвестен — пускаем
        (решает книга режимов и мозг); шок — не входим, если шока нет в мандате."""
        if not self.mandate:
            return True
        try:
            from . import regime_book
            key = regime_book.regime_for(ctx, coin, hist)     # 04.12: у TradFi — режим своего рынка
        except Exception:  # noqa: BLE001
            return True
        if not key:
            return True
        return d in self.mandate.get(key, ())


# ------------------------------------------------------------------ возврат к среднему
class Rsi2Bot(KbBot):
    """Коннорс RSI(2): выше EMA200 и RSI(2) < 10 — лонг; зеркально ниже EMA200 и RSI(2) > 90 — шорт. Стоп 1,5 ATR."""
    name, fam, need = "rsi2_crypto", "meanrev", 600

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        e200, r, a, c = ema(cl[-600:], 200), rsi2(cl), atr1(bars), cl[-1]
        if not a:
            return None
        if c > e200 and r < 10:
            return 1, c - 1.5 * a, far(c, 1), f"RSI(2) {r:.0f} < 10 над EMA200 — откат в росте"
        if c < e200 and r > 90:
            return -1, c + 1.5 * a, far(c, -1), f"RSI(2) {r:.0f} > 90 под EMA200 — отскок в падении"
        return None

    def exit(self, bars, d, s):
        cl = [b.close for b in bars]
        r, e5 = rsi2(cl), ema(cl[-30:], 5)
        if (d > 0 and (r > 70 or cl[-1] > e5)) or (d < 0 and (r < 30 or cl[-1] < e5)):
            return f"выход по правилу: RSI(2) {r:.0f} / EMA5"
        return ""


class BollFadeBot(KbBot):
    """Полосы Боллинджера: закрытие за полосой 2σ и следующая свеча обратно внутрь → к средней SMA20."""
    name, fam, need, hold_h = "boll_fade", "meanrev", 30, 24.0

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        m0, s0 = sma(cl[:-1], 20), sd(cl[:-1], 20)
        m1, s1 = sma(cl, 20), sd(cl, 20)
        a, p, b = atr1(bars), bars[-2], bars[-1]
        if not a or not s0:
            return None
        if p.close < m0 - 2 * s0 and b.close > m1 - 2 * s1 and b.close < m1:
            return 1, min(p.low, b.low) - 0.3 * a, m1, "закрытие под полосой 2σ и возврат внутрь"
        if p.close > m0 + 2 * s0 and b.close < m1 + 2 * s1 and b.close > m1:
            return -1, max(p.high, b.high) + 0.3 * a, m1, "закрытие над полосой 2σ и возврат внутрь"
        return None


class ZScoreBot(KbBot):
    """z-оценка к средней 48 ч: < −2 — лонг, > +2 — шорт; цель — средняя, стоп — z ±3,5, 48 ч."""
    name, fam, need, hold_h = "zscore", "meanrev", 60, 48.0

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        m, s_ = sma(cl, 48), sd(cl, 48)
        if not s_:
            return None
        z = (cl[-1] - m) / s_
        if z < -2:
            return 1, m - 3.5 * s_, m, f"z {z:+.1f} к средней 48 ч"
        if z > 2:
            return -1, m + 3.5 * s_, m, f"z {z:+.1f} к средней 48 ч"
        return None


class IbsBot(KbBot):
    """IBS дня: закрытие в нижних 20% диапазона дня при цене выше средней 20 дней — лонг (зеркально — шорт);
    выход — закрытие дня в другой половине диапазона; стоп 1,5 дневного ATR."""
    name, fam, tf, need, hold_h = "ibs", "meanrev", 24, 22, 72.0

    def signal(self, coin, bars, hist, ctx):
        b, cl = bars[-1], [x.close for x in bars]
        rng = b.high - b.low
        a = atr(bars, 14)
        if not rng or not a:
            return None
        ibs, m = (b.close - b.low) / rng, sma(cl, 20)
        if ibs < 0.2 and b.close > m:
            return 1, b.close - 1.5 * a, far(b.close, 1), f"IBS {ibs:.2f}: закрытие дня у минимума над средней 20 дн"
        if ibs > 0.8 and b.close < m:
            return -1, b.close + 1.5 * a, far(b.close, -1), f"IBS {ibs:.2f}: закрытие дня у максимума под средней 20 дн"
        return None

    def exit(self, bars, d, s):
        b = bars[-1]
        rng = b.high - b.low
        ibs = (b.close - b.low) / rng if rng else 0.5
        return f"IBS дня {ibs:.2f} — закрытие в другой половине" if (ibs > 0.5) == (d > 0) else ""


class KeltnerFadeBot(KbBot):
    """Канал Кельтнера: закрытие за каналом EMA20 ± 2 ATR и возврат внутрь → к средней."""
    name, fam, need, hold_h = "keltner_fade", "meanrev", 70, 24.0

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        e0, e1, a = ema(cl[-60:-1], 20), ema(cl[-60:], 20), atr1(bars)
        p, b = bars[-2], bars[-1]
        if not a:
            return None
        if p.close < e0 - 2 * a and e1 - 2 * a < b.close < e1:
            return 1, min(p.low, b.low) - 0.3 * a, e1, "закрытие под каналом Кельтнера и возврат"
        if p.close > e0 + 2 * a and e1 < b.close < e1 + 2 * a:
            return -1, max(p.high, b.high) + 0.3 * a, e1, "закрытие над каналом Кельтнера и возврат"
        return None


class TurtleSoupBot(KbBot):
    """«Черепаший суп» (Рашке): новый минимум 20 свечей, и в течение 1–2 свечей цена снова выше прежнего минимума →
    лонг (зеркально для максимума); стоп за новым экстремумом, цель — середина диапазона."""
    name, fam, need, hold_h = "turtle_soup", "meanrev", 30, 24.0

    def signal(self, coin, bars, hist, ctx):
        a = atr1(bars)
        if not a:
            return None
        b = bars[-1]
        for k in (2, 3):                                     # пробой был 1–2 свечи назад
            ref = bars[-k - 20:-k]
            lo, hi = min(x.low for x in ref), max(x.high for x in ref)
            pb = bars[-k:]
            mid = (lo + hi) / 2
            nlo, nhi = min(x.low for x in pb), max(x.high for x in pb)
            if nlo < lo and b.close > lo and b.close < mid:
                return 1, nlo - 0.2 * a, mid, "ложный пробой минимума 20 свечей — возврат внутрь"
            if nhi > hi and b.close < hi and b.close > mid:
                return -1, nhi + 0.2 * a, mid, "ложный пробой максимума 20 свечей — возврат внутрь"
        return None


class HolyGrailBot(KbBot):
    """«Святой Грааль» (Рашке), 4 ч: ADX > 30, откат к EMA20 и свеча обратно по тренду; стоп за EMA20 + 0,5 ATR,
    цель — прежний экстремум."""
    name, fam, tf, need, hold_h = "holy_grail", "trend", 4, 60, 96.0

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        e, a = ema(cl[-60:], 20), atr(bars, 14)
        x, pdi, mdi = adx(bars)
        b = bars[-1]
        if x < 30 or not a:
            return None
        hi, lo = max(z.high for z in bars[-20:]), min(z.low for z in bars[-20:])
        if pdi > mdi and b.low <= e < b.close and hi > b.close:
            return 1, e - 0.5 * a, hi, f"ADX {x:.0f}: откат к EMA20 в росте и свеча вверх"
        if mdi > pdi and b.high >= e > b.close and lo < b.close:
            return -1, e + 0.5 * a, lo, f"ADX {x:.0f}: откат к EMA20 в падении и свеча вниз"
        return None


class ShortTermRevBot(KbBot):
    """Краткосрочный разворот: раз в сутки купить 3 худших за неделю и продать 3 лучших; неделя, стоп 3 ATR(4ч)."""
    name, fam, need, hold_h = "short_term_rev", "meanrev", 1, 168.0
    max_side_open = 3

    def __init__(self, coins):
        super().__init__(coins)
        self.rel: dict = {}
        self.day = -1

    def on_hour(self, coin, hist, ctx):
        s = self.st[coin]
        s["atr"] = atr4(hist)
        if len(hist) > 169:
            self.rel[coin] = hist[-1].close / hist[-169].close - 1
        day = int(ctx.now // 86400)
        if day == self.day or len(self.rel) < 10:
            return
        self.day = day
        ranked = sorted(self.rel, key=self.rel.get)
        for c, d in [(c, 1) for c in ranked[:3]] + [(c, -1) for c in ranked[-3:]]:
            st = self.st[c]
            a, px = st.get("atr"), st.get("px")
            if a and px:
                st["sig"] = (d, px - d * 3 * a, far(px, d),
                             f"разворот недели: {'худшая' if d > 0 else 'лучшая'} за 7 дней ({self.rel[c]:+.1%})")

    def on_bar(self, coin, bar, ctx):
        self.st[coin]["px"] = bar.close
        super().on_bar(coin, bar, ctx)


# ------------------------------------------------------------------ тренд
class MaCrossBot(KbBot):
    """Пересечение средних EMA20/EMA50 на 4 ч: вход по пересечению, выход по обратному, стоп 3 ATR."""
    name, fam, tf, need, hold_h = "ma_cross", "trend", 4, 160, 24 * 20.0

    def _x(self, bars):
        cl = [b.close for b in bars]
        return ema(cl[-150:], 20) - ema(cl[-150:], 50), ema(cl[-151:-1], 20) - ema(cl[-151:-1], 50)

    def signal(self, coin, bars, hist, ctx):
        now, prev = self._x(bars)
        a, c = atr(bars, 14), bars[-1].close
        if a and now > 0 >= prev:
            return 1, c - 3 * a, far(c, 1), "EMA20 пересекла EMA50 вверх (4 ч)"
        if a and now < 0 <= prev:
            return -1, c + 3 * a, far(c, -1), "EMA20 пересекла EMA50 вниз (4 ч)"
        return None

    def exit(self, bars, d, s):
        now, _ = self._x(bars)
        return "обратное пересечение EMA20/EMA50" if now * d < 0 else ""


class TurtleBot(KbBot):
    """Черепахи (Деннис): пробой максимума/минимума 20 свечей 4 ч, выход — обратный пробой 10, стоп 2 ATR."""
    name, fam, tf, need, hold_h = "turtle", "trend", 4, 40, 24 * 20.0

    def signal(self, coin, bars, hist, ctx):
        b, a = bars[-1], atr(bars, 20)
        hi, lo = max(x.high for x in bars[-21:-1]), min(x.low for x in bars[-21:-1])
        if a and b.close > hi:
            return 1, b.close - 2 * a, far(b.close, 1), "пробой максимума 20 свечей (4 ч)"
        if a and b.close < lo:
            return -1, b.close + 2 * a, far(b.close, -1), "пробой минимума 20 свечей (4 ч)"
        return None

    def exit(self, bars, d, s):
        b = bars[-1]
        lo, hi = min(x.low for x in bars[-11:-1]), max(x.high for x in bars[-11:-1])
        return "обратный пробой 10 свечей" if (d > 0 and b.close < lo) or (d < 0 and b.close > hi) else ""


class SupertrendBot(KbBot):
    """Супертренд (10, 3) на 4 ч по направлению старшего тренда (EMA200 4 ч): вход при смене цвета, выход — обратная
    смена, стоп — линия индикатора (3 ATR)."""
    name, fam, tf, need, hold_h = "supertrend", "trend", 4, 210, 24 * 20.0

    def signal(self, coin, bars, hist, ctx):
        dirs = supertrend_dir(bars[-80:])
        cl = [b.close for b in bars]
        e200, a, c = ema(cl, 200), atr(bars, 10), cl[-1]
        if a and dirs[-1] > 0 >= dirs[-2] and c > e200:
            return 1, c - 3 * a, far(c, 1), "супертренд стал зелёным над EMA200"
        if a and dirs[-1] < 0 <= dirs[-2] and c < e200:
            return -1, c + 3 * a, far(c, -1), "супертренд стал красным под EMA200"
        return None

    def exit(self, bars, d, s):
        return "супертренд сменил цвет" if supertrend_dir(bars[-80:])[-1] * d < 0 else ""


class HmaTrendBot(KbBot):
    """Hull MA (55) на 4 ч: наклон сменил знак по направлению EMA200 — вход; обратная смена — выход; стоп 2 ATR."""
    name, fam, tf, need, hold_h = "hma_trend", "trend", 4, 210, 24 * 20.0

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        h = hma_series(cl, 55, 3)
        a, c, e200 = atr(bars, 14), cl[-1], ema(cl, 200)
        if not a or len(h) < 3:
            return None
        if h[-1] > h[-2] <= h[-3] and c > e200:
            return 1, c - 2 * a, far(c, 1), "наклон HMA55 повернул вверх над EMA200"
        if h[-1] < h[-2] >= h[-3] and c < e200:
            return -1, c + 2 * a, far(c, -1), "наклон HMA55 повернул вниз под EMA200"
        return None

    def exit(self, bars, d, s):
        h = hma_series([b.close for b in bars], 55, 2)
        return "наклон HMA повернул" if len(h) == 2 and (h[-1] - h[-2]) * d < 0 else ""


class AdxTrendBot(KbBot):
    """ADX (14, 4 ч) > 25 и +DI > −DI — лонг (наоборот — шорт); выход — ADX < 20; стоп 2 ATR."""
    name, fam, tf, need, hold_h = "adx_trend", "trend", 4, 60, 24 * 20.0

    def signal(self, coin, bars, hist, ctx):
        x, pdi, mdi = adx(bars)
        px, _, _ = adx(bars[:-1])
        a, c = atr(bars, 14), bars[-1].close
        if not a or x <= 25 or px > 25:                      # только при входе ADX в зону тренда
            return None
        d = 1 if pdi > mdi else -1
        return d, c - d * 2 * a, far(c, d), f"ADX {x:.0f} > 25, {'+DI' if d > 0 else '−DI'} сверху"

    def exit(self, bars, d, s):
        x, pdi, mdi = adx(bars)
        return f"ADX {x:.0f} < 20 — тренд выдохся" if x < 20 or (pdi - mdi) * d < 0 else ""


class IchimokuBot(KbBot):
    """Ишимоку на 4 ч: цена над облаком и Тенкан над Киджун — лонг (зеркально — шорт); выход — цена в облаке."""
    name, fam, tf, need, hold_h = "ichimoku", "trend", 4, 90, 24 * 20.0

    @staticmethod
    def _cloud(bars):
        def mid(xs):
            return (max(x.high for x in xs) + min(x.low for x in xs)) / 2
        tk, kj = mid(bars[-9:]), mid(bars[-26:])
        past = bars[:-26]                                    # облако, построенное 26 свечей назад
        sa = (mid(past[-9:]) + mid(past[-26:])) / 2
        sb = mid(past[-52:])
        return tk, kj, max(sa, sb), min(sa, sb)

    def signal(self, coin, bars, hist, ctx):
        tk, kj, top, bot = self._cloud(bars)
        ptk, pkj, ptop, pbot = self._cloud(bars[:-1])
        c, a = bars[-1].close, atr(bars, 14)
        pc = bars[-2].close
        if a and c > top and tk > kj and not (pc > ptop and ptk > pkj):
            return 1, min(bot, c - 2 * a), far(c, 1), "цена над облаком, Тенкан над Киджун"
        if a and c < bot and tk < kj and not (pc < pbot and ptk < pkj):
            return -1, max(top, c + 2 * a), far(c, -1), "цена под облаком, Тенкан под Киджун"
        return None

    def exit(self, bars, d, s):
        _, _, top, bot = self._cloud(bars)
        c = bars[-1].close
        return "цена вошла в облако" if (d > 0 and c < top) or (d < 0 and c > bot) else ""


class TrendMtfBot(KbBot):
    """Несколько таймфреймов: день и 4 ч в одну сторону (цена к EMA20 дня и EMA50 4 ч), вход по часу на откате
    (RSI(2) часа против тренда); стоп за экстремумом 12 ч + 0,3 ATR, выход — часовой разворот против дня."""
    name, fam, need, hold_h = "trend_mtf", "trend", 1, 72.0

    def signal(self, coin, bars, hist, ctx):
        if len(hist) < 24 * 25:
            return None
        cl = [b.close for b in hist]
        d1 = [b.close for b in agg(hist[-24 * 25:], 24)]
        h4 = [b.close for b in agg(hist[-4 * 120:], 4)]
        c, a = cl[-1], atr1(hist)
        dd = 1 if c > ema(d1, 20) else -1
        if (1 if c > ema(h4, 50) else -1) != dd or not a:
            return None
        r = rsi2(cl)
        if dd > 0 and r < 15:
            return 1, min(b.low for b in hist[-12:]) - 0.3 * a, far(c, 1), "день и 4 ч вверх, откат часа (RSI2 < 15)"
        if dd < 0 and r > 85:
            return -1, max(b.high for b in hist[-12:]) + 0.3 * a, far(c, -1), "день и 4 ч вниз, отскок часа (RSI2 > 85)"
        return None

    def exit(self, bars, d, s):
        h = getattr(self, "_hist", bars)
        d1 = [b.close for b in agg(h[-24 * 25:], 24)]
        c = h[-1].close
        return "цена ушла против дневного тренда" if (c - ema(d1, 20)) * d < 0 else ""


# ------------------------------------------------------------------ пробой
class Nr7Bot(KbBot):
    """NR7 на 4 ч: самая узкая свеча из 7 → вход на пробое её края следующей свечой; стоп — противоположный край,
    цель — 2,5 диапазона."""
    name, fam, tf, need, hold_h = "nr7", "breakout", 4, 10, 48.0

    def signal(self, coin, bars, hist, ctx):
        nr, b = bars[-2], bars[-1]
        if (nr.high - nr.low) > min(x.high - x.low for x in bars[-8:-1]):
            return None
        rng = nr.high - nr.low
        if not rng:
            return None
        if b.close > nr.high:
            return 1, nr.low, b.close + 2.5 * rng, "пробой вверх узкой свечи NR7 (4 ч)"
        if b.close < nr.low:
            return -1, nr.high, b.close - 2.5 * rng, "пробой вниз узкой свечи NR7 (4 ч)"
        return None


class VolBreakoutBot(KbBot):
    """Пробой волатильности (Ларри Вильямс): цена ушла от открытия дня больше чем на 0,6 × вчерашний диапазон →
    вход по ходу, стоп — открытие дня, выход — закрытие дня."""
    name, fam, need, hold_h = "vol_breakout", "breakout", 1, 24.0

    def signal(self, coin, bars, hist, ctx):
        h = hist[-1].t // 3600 % 24
        if h == 23 or len(hist) < 48 + h:
            return None
        today = hist[-h - 1:]
        y = hist[-h - 25:-h - 1]
        yr = max(b.high for b in y) - min(b.low for b in y)
        o, c = today[0].open, hist[-1].close
        if not yr or any(abs(b.close - o) > 0.6 * yr for b in today[:-1]):   # первый пробой за день
            return None
        if c > o + 0.6 * yr:
            return 1, o, far(c, 1), "ушла от открытия дня вверх больше 0,6 вчерашнего диапазона"
        if c < o - 0.6 * yr:
            return -1, o, far(c, -1), "ушла от открытия дня вниз больше 0,6 вчерашнего диапазона"
        return None

    def exit(self, bars, d, s):
        return "закрытие дня" if bars[-1].t // 3600 % 24 == 23 else ""


class LondonBreakBot(KbBot):
    """Лондонский пробой: диапазон 00:00–07:00 UTC, пробой после 07:00 → по ходу; стоп — середина, выход — конец дня."""
    name, fam, need, hold_h = "london_break", "breakout", 1, 16.0
    max_side_open = 3

    def signal(self, coin, bars, hist, ctx):
        h = hist[-1].t // 3600 % 24
        if not 7 <= h <= 11 or len(hist) < 24:
            return None
        asia = hist[-h - 1:-h + 6]                            # часы 0…6 сегодняшнего дня
        if len(asia) != 7 or asia[0].t // 3600 % 24 != 0:
            return None
        hi, lo = max(b.high for b in asia), min(b.low for b in asia)
        after = hist[-h + 6:-1]
        if any(b.close > hi or b.close < lo for b in after):  # пробой уже был
            return None
        c, mid = hist[-1].close, (hi + lo) / 2
        if c > hi:
            return 1, mid, c + (hi - lo), "пробой азиатского диапазона вверх после 07:00 UTC"
        if c < lo:
            return -1, mid, c - (hi - lo), "пробой азиатского диапазона вниз после 07:00 UTC"
        return None

    def exit(self, bars, d, s):
        return "конец дня" if bars[-1].t // 3600 % 24 == 23 else ""


# ------------------------------------------------------------------ медведь
class BreakdownShortBot(KbBot):
    """Пробой вниз: закрытие под минимумом диапазона 3+ дней (72 ч, ширина ≤ 12%) → шорт, стоп — середина диапазона,
    цель — высота диапазона."""
    name, fam, need, hold_h = "breakdown_short", "bear", 80, 72.0

    def signal(self, coin, bars, hist, ctx):
        rng = bars[-73:-1]
        hi, lo = max(b.high for b in rng), min(b.low for b in rng)
        c = bars[-1].close
        if lo <= 0 or (hi - lo) / lo > 0.12 or not c < lo <= bars[-2].close:
            return None
        return -1, (hi + lo) / 2, c - (hi - lo), "закрытие под минимумом трёхдневного диапазона"


class LowerHighShortBot(KbBot):
    """Нижняя вершина (4 ч): после падения отскок сделал вершину ниже прежней и развернулся (свеча закрылась под
    минимумом предыдущей) → шорт, стоп над вершиной, выход — новый минимум (цель)."""
    name, fam, tf, need, hold_h = "lower_high_short", "bear", 4, 60, 72.0

    def signal(self, coin, bars, hist, ctx):
        cl = [b.close for b in bars]
        if cl[-1] > ema(cl, 50):
            return None
        a = atr(bars, 14)
        piv = [i for i in range(len(bars) - 30, len(bars) - 2)
               if bars[i].high == max(b.high for b in bars[max(0, i - 3):i + 4])]
        if len(piv) < 2 or not a:
            return None
        h1, h2 = bars[piv[-2]].high, bars[piv[-1]].high
        b, p = bars[-1], bars[-2]
        if h2 < h1 and len(bars) - 1 - piv[-1] <= 3 and b.close < p.low:
            low = min(x.low for x in bars[-30:])
            if low < b.close:
                return -1, h2 + 0.3 * a, low, "нижняя вершина после падения и разворот вниз"
        return None


# ------------------------------------------------------------------ наши стратегии: скорость и ИИ (kb/ours.py, 04.12)
def _fund(coin: str, now: float, hours: float = 8) -> float | None:
    """Средний годовой фандинг монеты за hours часов (crowd.py, живые данные); на истории — None."""
    try:
        from . import crowd
        f, n = crowd.funding_avg(coin, now, hours)
        return f if n else None
    except Exception:  # noqa: BLE001
        return None


class LiqSnapBot(KbBot):
    """Наша: быстрый выкуп каскада ликвидаций. Свеча ≥ 3 ATR с минимумом 48 ч и закрытием в верхней половине
    (ликвидации кончились) — лонг, стоп под тенью − 0,2 ATR, цель 1,5R, 6 ч. Зеркально — шорт после сквиза вверх."""
    name, fam, need, hold_h = "liq_snap", "meanrev", 60, 6.0
    # год истории: падение — лонг +0,14R (291), шорт +0,42R (125); боковик и рост −0,14…−0,28R
    mandate = {"down": {1, -1}}

    def signal(self, coin, bars, hist, ctx):
        a, b = atr(bars[:-1], 14), bars[-1]
        rng = b.high - b.low
        if not a or rng < 3 * a:
            return None
        mid = (b.high + b.low) / 2
        if b.low <= min(x.low for x in bars[-48:]) and b.close > mid:
            st = b.low - 0.2 * a
            return 1, st, b.close + 1.5 * (b.close - st), f"каскад вниз {rng / a:.1f} ATR и выкуп тени"
        if b.high >= max(x.high for x in bars[-48:]) and b.close < mid:
            st = b.high + 0.2 * a
            return -1, st, b.close - 1.5 * (st - b.close), f"сквиз вверх {rng / a:.1f} ATR и продажа тени"
        return None


class SqueezeFadeBot(LiqSnapBot):
    """Наша: шорт сквиза в падающем рынке (04.12, отдел гибридов; Станислав: «зарабатывать на обвале»).
    В падении резкая свеча вверх ≥ 3 ATR к максимуму 48 ч, закрытая ниже середины (шорты выбило, покупателей
    нет) — шорт: стоп над тенью + 0,2 ATR, цель 1,5R, держим ≤ 6 ч. Фильтр толпы: средний фандинг за 8 ч ≤ −50%
    годовых — толпа всё ещё в шорте, топлива для второго сквиза много — пропуск. Год истории (59 инструментов,
    тейкер 0,12%): 143 сделки, +48,5R, PF 2,98, обе половины в плюсе — единственная клетка liq_snap с плюсом
    в обеих половинах. Шорт сквиза в боковике и росте — минус, поэтому мандат только «падение»."""
    name, fam = "squeeze_fade", "bear"
    risk = 0.005
    F_CROWD = -0.50
    mandate = {"down": {-1}}

    def signal(self, coin, bars, hist, ctx):
        sig = super().signal(coin, bars, hist, ctx)
        if not sig or sig[0] != -1:
            return None
        f = _fund(coin, getattr(ctx, "now", 0) or 0, 8)
        if f is not None and f <= self.F_CROWD:
            return None
        return sig[0], sig[1], sig[2], "шорт сквиза в падении: " + sig[3]


class NewsConfirmBot(KbBot):
    """Наша: событие с подтверждением ценой. Свеча-событие ≥ 2,5 ATR, следующая продолжила в ту же сторону и не
    вернулась за середину события — вход по ходу, стоп за серединой события, выход на обратной свече или через 3 ч."""
    name, fam, need, hold_h = "news_confirm", "breakout", 40, 3.0

    def signal(self, coin, bars, hist, ctx):
        a, e, b = atr(bars[:-2], 14), bars[-2], bars[-1]
        if not a or e.high - e.low < 2.5 * a:
            return None
        d = 1 if e.close > e.open else -1
        mid = (e.high + e.low) / 2
        if (b.close - e.close) * d > 0 and (b.low - mid if d > 0 else mid - b.high) > 0:
            return d, mid, far(b.close, d), f"событие {(e.high - e.low) / a:.1f} ATR подтверждено следующей свечой"
        return None

    def exit(self, bars, d, s):
        b = bars[-1]
        return "обратная свеча после события" if (b.close - b.open) * d < 0 else ""


class SqueezeRideBot(KbBot):
    """Наша: езда на шорт-сквизе. Закрытие выше максимума 24 ч при отрицательном фандинге (живое) или после
    сжатия волатильности (история) — лонг, стоп под минимумом свечи пробоя, цель 2R, выход при фандинге ≥ 0."""
    name, fam, need, hold_h = "squeeze_ride", "breakout", 120, 12.0

    def signal(self, coin, bars, hist, ctx):
        a, b = atr(bars, 14), bars[-1]
        if not a or b.close <= max(x.high for x in bars[-25:-1]):
            return None
        f = _fund(coin, ctx.now)
        if f is not None:
            if f >= 0:
                return None
            why = f"пробой максимума 24 ч при фандинге {f:+.0%} годовых — шорты в ловушке"
        elif atr(bars[:-1], 14) < 0.8 * atr(bars[:-1], 100):
            why = "пробой максимума 24 ч после сжатия волатильности"
        else:
            return None
        st = min(b.low, b.close - a)
        return 1, st, b.close + 2 * (b.close - st), why

    def exit(self, bars, d, s):
        f = _fund(self._coin, s.get("now", 0)) if getattr(self, "_coin", None) else None
        return "фандинг вернулся к нулю" if f is not None and f >= 0 else ""

    def on_hour(self, coin, hist, ctx):
        self._coin = coin
        self.st[coin]["now"] = ctx.now
        super().on_hour(coin, hist, ctx)


class StopHuntReclaimBot(KbBot):
    """Наша: снятие стопов и возврат. Прокол минимума (максимума) 24 ч не глубже 1 ATR и закрытие обратно за
    уровнем — вход назад, стоп за проколом, цель середина диапазона 24 ч, 12 ч."""
    name, fam, need, hold_h = "stop_hunt_reclaim", "meanrev", 40, 12.0

    def signal(self, coin, bars, hist, ctx):
        a, b, prev = atr(bars[:-1], 14), bars[-1], bars[-25:-1]
        if not a:
            return None
        lo, hi = min(x.low for x in prev), max(x.high for x in prev)
        mid = (lo + hi) / 2
        if lo - a < b.low < lo and b.close > lo and mid > b.close:
            return 1, b.low - 0.1 * a, mid, "прокол минимума суток и возврат — сняли стопы"
        if hi < b.high < hi + a and b.close < hi and mid < b.close:
            return -1, b.high + 0.1 * a, mid, "прокол максимума суток и возврат — сняли стопы"
        return None


class GridToTrendBot(KbBot):
    """Наша: гибрид сетки и тренда. Узкий коридор 5 дней (4 ч, ширина ≤ 6 ATR) и закрытие за краем — позиция по
    пробою с подтягиваемым стопом 2 ATR; возврат в коридор — выход (ложный пробой)."""
    name, fam, tf, need, hold_h = "grid_to_trend", "grid", 4, 60, 24 * 10.0
    # год истории: лонг в росте +0,35R (504) и боковике +0,35R (608); шорты и лонг в падении ≤ 0.
    # Семья «сетка», а не «пробой»: книга режимов закрывала пробоям боковик — ровно тот режим, где гибрид в плюсе
    # (выход из узкого коридора 5 дней — это конец боковика, а не пробой посреди тренда).
    mandate = {"up": {1}, "range": {1}}

    def signal(self, coin, bars, hist, ctx):
        a, b, box = atr(bars[:-1], 14), bars[-1], bars[-31:-1]
        if not a:
            return None
        lo, hi = min(x.low for x in box), max(x.high for x in box)
        if hi - lo > 6 * a:
            return None
        for d, edge in ((1, hi), (-1, lo)):
            if (b.close - edge) * d > 0:
                self.st[coin].update(box=(lo, hi), best=b.close)
                return d, b.close - d * 2 * a, far(b.close, d), f"пробой коридора 5 дней ({(hi - lo) / a:.1f} ATR) — сетка → тренд"
        return None

    def exit(self, bars, d, s):
        c, a = bars[-1].close, atr(bars, 14)
        lo, hi = s.get("box", (0, 0))
        if lo and lo < c < hi:
            return "вернулись в коридор — пробой ложный"
        best = s["best"] = max(s.get("best", c) * d, c * d) * d
        if a and (best - c) * d > 2 * a:
            return "подтягиваемый стоп 2 ATR"
        return ""


class BtcLeadAltsBot(KbBot):
    """Наша: BTC ведёт альты. Час BTC ≥ 1,5 ATR за диапазоном 24 ч, а альт прошёл меньше половины хода BTC —
    вход в альт по ходу BTC, стоп 1,5 ATR, цель — догнать ход BTC, 3 ч. Не больше 3 альтов сразу."""
    name, fam, need, hold_h = "btc_lead_alts", "trend", 40, 3.0
    max_side_open = 3

    def __init__(self, coins):
        super().__init__(coins)
        self.btc = (0, 0, 0.0)                     # (час, сторона, ход)

    def on_hour(self, coin, hist, ctx):
        if coin == "BTC" and len(hist) > 30:
            a, b, prev = atr(hist[-30:-1], 14), hist[-1], hist[-25:-1]
            r = b.close / hist[-2].close - 1
            d = 1 if b.close > max(x.high for x in prev) else -1 if b.close < min(x.low for x in prev) else 0
            self.btc = (hist[-1].t, d if a and abs(b.close - hist[-2].close) >= 1.5 * a else 0, r)
            return
        super().on_hour(coin, hist, ctx)

    def signal(self, coin, bars, hist, ctx):
        t, d, r = self.btc
        if not d or t != hist[-1].t:
            return None
        a, c = atr(bars, 14), bars[-1].close
        mine = c / bars[-2].close - 1
        if not a or mine * d >= abs(r) * 0.5:
            return None
        return d, c - d * 1.5 * a, c * (1 + d * abs(r)), f"BTC {r:+.1%} за час пробил сутки, альт отстал ({mine:+.1%})"


class SessionHandoffBot(KbBot):
    """Наша: пробой на смене сессий. Первый час Европы (7 UTC) или США (13 UTC) закрылся за диапазоном прошлой
    сессии (6 ч) — вход по пробою, стоп середина диапазона, цель 2R, до конца сессии (6 ч)."""
    name, fam, need, hold_h = "session_handoff", "breakout", 30, 6.0

    def signal(self, coin, bars, hist, ctx):
        b = bars[-1]
        if (b.t // 3600) % 24 not in (7, 13) or (b.t // 86400 + 3) % 7 in (5, 6):
            return None
        prev = bars[-7:-1]
        lo, hi = min(x.low for x in prev), max(x.high for x in prev)
        mid = (lo + hi) / 2
        for d, edge in ((1, hi), (-1, lo)):
            if (b.close - edge) * d > 0:
                return d, mid, b.close + 2 * (b.close - mid), f"открытие {'Европы' if (b.t // 3600) % 24 == 7 else 'США'}: пробой прошлой сессии"
        return None


class WeekendGridThinBot(KbBot):
    """Наша: сетка выходных половинным лотом. Сб–вс: отклонение от средней 24 ч > 1,5σ — возврат к средней,
    стоп 2 ATR, риск 0,25%; всё закрыть к 21 UTC воскресенья (до открытия CME)."""
    name, fam, need, hold_h = "weekend_grid_thin", "grid", 30, 24.0
    risk = 0.0025
    # 04.12 год истории по режимам (BTC неделя к EMA 240 ч): плюс в обеих половинах только шорт в падении
    # (+37,7R, PF 1,12, 774 сделки); лонги в боковике и падении −283R/−288R — назначение «шорт в падении».
    mandate = {"down": {-1}}

    @staticmethod
    def _weekend(t: int) -> bool:
        wd, h = (t // 86400 + 3) % 7, (t // 3600) % 24       # 0 — понедельник (1.1.1970 — четверг)
        return wd == 5 or (wd == 6 and h < 20)

    def signal(self, coin, bars, hist, ctx):
        b = bars[-1]
        if not self._weekend(b.t):
            return None
        cl = [x.close for x in bars]
        m, v, a = sma(cl, 24), sd(cl, 24), atr(bars, 14)
        if not v or not a:
            return None
        z = (b.close - m) / v
        if abs(z) > 1.5:
            d = -1 if z > 0 else 1
            return d, b.close - d * 2 * a, m, f"выходные: отклонение {z:+.1f}σ от средней суток"
        return None

    def exit(self, bars, d, s):
        return "" if self._weekend(bars[-1].t) else "выходные кончаются — закрыть до CME"


class WhaleFollowBot(KbBot):
    """Наша: следом за лучшими кошельками Hyperliquid (топ-100, вес по качеству — kb/wallets.py, PR #350).
    Снимок позиций раз в час (altdata.wallets_hourly → kb_wallets.json, блок positions): по монете ≥ 3 кошельков в одну
    сторону, перевес по весам качества |bias| ≥ 0,5 и он вырос с прошлого часа — вход по их стороне, свой стоп 1,5 ATR,
    цель 2R; выход, если перевес упал ниже 0,2 или сменил знак; 72 ч. Снимок старше 2 ч — молчим."""
    name, fam, need, hold_h = "whale_follow", "trend", 40, 72.0
    live = False
    MIN_N, MIN_BIAS, EXIT_BIAS, MAX_AGE = 3, 0.5, 0.2, 2 * 3600
    _cache: dict = {"mt": 0.0, "d": {}}

    @classmethod
    def snap(cls) -> dict:
        """kb_wallets.json основного счёта (общий для служб), с кэшем по времени изменения файла."""
        from .config import STATE_DIR
        import json
        p = STATE_DIR / "kb_wallets.json"
        try:
            mt = p.stat().st_mtime
            if mt != cls._cache["mt"]:
                cls._cache = {"mt": mt, "d": json.loads(p.read_text()) or {}}
        except (OSError, ValueError):
            return {}
        return cls._cache["d"]

    def _view(self, coin, now):
        d = self.snap()
        if not d or now - float(d.get("t_pos") or 0) > self.MAX_AGE:
            return None, None
        cur = ((d.get("positions") or {}).get("by_coin") or {}).get(coin)
        prev = ((d.get("prev") or {}).get("by_coin") or {}).get(coin) or {}
        return cur, prev

    def signal(self, coin, bars, hist, ctx):
        cur, prev = self._view(coin, ctx.now)
        if not cur:
            return None
        b = float(cur.get("bias") or 0)
        d = 1 if b > 0 else -1
        n = int(cur.get("long" if d > 0 else "short") or 0)
        if n < self.MIN_N or abs(b) < self.MIN_BIAS or b * d <= float(prev.get("bias") or 0) * d:
            return None
        a, c = atr(bars, 14), bars[-1].close
        if not a:
            return None
        return d, c - d * 1.5 * a, c + d * 3 * a, f"лучшие кошельки: {n} в {'лонге' if d > 0 else 'шорте'}, перевес {b:+.2f} (рос)"

    def exit(self, bars, d, s):
        cur, _ = self._view(self._coin, s.get("now", 0)) if getattr(self, "_coin", None) else (None, None)
        if cur is None:
            return ""
        b = float(cur.get("bias") or 0)
        return f"кошельки ушли: перевес {b:+.2f}" if b * d < self.EXIT_BIAS else ""

    def on_hour(self, coin, hist, ctx):
        self._coin = coin
        self.st[coin]["now"] = ctx.now
        super().on_hour(coin, hist, ctx)


class BasisSnapBot(KbBot):
    """Наша: возврат перекоса перп/индекс. Премия перпа Hyperliquid к индексу (crowd.py, раз в час) ушла > 3σ своих
    48 ч и > 0,1% — встаём против перекоса (перп дорогой — шорт, дешёвый — лонг), стоп 1,5 ATR, выход при |z| < 0,5
    или через 12 ч. Одна нога (перп), рыночно-нейтральную вторую ногу на арене не ведём — честно: это направленная
    ставка на схождение. В прогонах истории молчит (нет истории премии)."""
    name, fam, need, hold_h = "basis_snap", "meanrev", 30, 12.0     # одна нога — не нейтральная, законы режима действуют
    live = False
    Z_IN, Z_OUT, MIN_P, N = 3.0, 0.5, 0.001, 48

    def __init__(self, coins):
        super().__init__(coins)
        self.prem: dict = {}                        # монета → [(час, премия)]

    def _z(self, coin, now):
        from . import crowd
        d = crowd._snap.get(coin) or {}
        if "premium" not in d:
            return None, None
        p, h = float(d["premium"]), int(now // 3600)
        xs = self.prem.setdefault(coin, [])
        if not xs or xs[-1][0] != h:
            xs.append((h, p))
            del xs[:-self.N]
        if len(xs) < 24:
            return None, p
        vals = [v for _, v in xs[:-1]]
        m = sum(vals) / len(vals)
        sdv = (sum((v - m) ** 2 for v in vals) / len(vals)) ** 0.5
        return ((p - m) / sdv if sdv else None), p

    def on_hour(self, coin, hist, ctx):
        if self.live:
            from . import crowd
            crowd.refresh(ctx.now)
        self._zp = self._z(coin, ctx.now)
        super().on_hour(coin, hist, ctx)

    def signal(self, coin, bars, hist, ctx):
        z, p = getattr(self, "_zp", (None, None))
        if z is None or abs(z) < self.Z_IN or abs(p) < self.MIN_P:
            return None
        d = -1 if z > 0 else 1
        a, c = atr(bars, 14), bars[-1].close
        if not a:
            return None
        return d, c - d * 1.5 * a, c + d * 1.5 * a, f"премия перпа {p:+.2%} ушла на {z:+.1f}σ от 48 ч — ставка на схождение"

    def exit(self, bars, d, s):
        z, _ = getattr(self, "_zp", (None, None))
        return f"перекос сошёлся (z {z:+.1f})" if z is not None and abs(z) < self.Z_OUT else ""


class FundingClockBot(KbBot):
    """Наша: часы фандинга (04.12, отдел гибридов, docs/HYBRIDS_RU.md). За 15 минут до расчёта фандинга Bybit
    (0, 8, 16 UTC) при крайнем фандинге (|средний за 8 ч| ≥ 50% годовых — толпа сильно перекошена) и цене, которая за
    час не идёт в сторону толпы, — малая позиция против толпы мейкером; держим 30 минут (до ~15 мин после расчёта),
    стоп 1 ATR часа, цель 1 ATR. Как у топов: базисные и арбитражные столы снимают фандинг, а перекладка толпы вокруг
    расчёта — известный внутридневной эффект; фонды перекладываются редко, мы — по минутам.
    Пессимист: ход мелкий, комиссия тейкера съест его — поэтому вход мейкером и риск 0,25%; толпа бывает права дольше;
    фандинг берём с Hyperliquid (crowd.py) как замер перекоса толпы, а расчёт — по часам Bybit. В прогонах истории молчит."""
    name, fam, need, hold_h = "funding_clock", "meanrev", 30, 0.5
    risk = 0.0025
    live = False
    F_MIN, WIN = 0.50, (45, 50)                   # порог годовых; минуты окна входа перед расчётом

    @staticmethod
    def before_settle(t: float) -> bool:
        h, m = int(t // 3600) % 24, int(t // 60) % 60
        return h % 8 == 7 and FundingClockBot.WIN[0] <= m < FundingClockBot.WIN[1]

    def on_hour(self, coin, hist, ctx):
        self._h = self.__dict__.setdefault("_h", {})
        self._h[coin] = hist[-30:] if hist else []
        if self.live:
            from . import crowd
            crowd.refresh(ctx.now)

    def on_bar(self, coin, bar, ctx):
        s = self.st[coin]
        if ctx.account.sleeves[self.name].pos(coin).qty:
            if not self.time_stop(coin, ctx, self.hold_h, bar.close):
                self.manage(coin, bar, ctx)
            return
        if "entry" in s:
            self._flat(coin)
        if not self.before_settle(ctx.now) or not ctx.can_open or s.get("done") == int(ctx.now // 3600):
            return
        s["done"] = int(ctx.now // 3600)
        f = _fund(coin, ctx.now, 8)
        hist = getattr(self, "_h", {}).get(coin) or []
        if f is None or abs(f) < self.F_MIN or len(hist) < 16:
            return
        d = -1 if f > 0 else 1                      # толпа в лонге (платит фандинг) — встаём в шорт, и наоборот
        a, px = atr(hist[:-1], 14), bar.close
        if not a or (px - hist[-2].close) * -d > 0:  # за час цена идёт в сторону толпы — не стоим на пути
            return
        if not self.allowed(ctx, d, coin, hist):
            return
        self.enter(coin, d, px, px - d * a, px + d * a, ctx,
                   f"часы фандинга: фандинг {f:+.0%} годовых, до расчёта 15 мин — против толпы", maker=True)


KB_BOTS = {c.name: c for c in (Rsi2Bot, BollFadeBot, ZScoreBot, IbsBot, KeltnerFadeBot, TurtleSoupBot, HolyGrailBot,
                               ShortTermRevBot, MaCrossBot, TurtleBot, SupertrendBot, HmaTrendBot, AdxTrendBot,
                               IchimokuBot, TrendMtfBot, Nr7Bot, VolBreakoutBot, LondonBreakBot, BreakdownShortBot,
                               LowerHighShortBot, LiqSnapBot, NewsConfirmBot, SqueezeRideBot,
                               StopHuntReclaimBot, GridToTrendBot, BtcLeadAltsBot, SessionHandoffBot, WeekendGridThinBot,
                               WhaleFollowBot, BasisSnapBot, FundingClockBot, SqueezeFadeBot)}
ARENA_NAMES.update({
    "rsi2_crypto": "База: откат RSI(2)", "boll_fade": "База: возврат от полос Боллинджера",
    "zscore": "База: z-оценка к средней", "ibs": "База: IBS дня", "keltner_fade": "База: возврат от канала Кельтнера",
    "turtle_soup": "База: черепаший суп", "holy_grail": "База: святой Грааль", "short_term_rev": "База: разворот недели",
    "ma_cross": "База: пересечение EMA20/50", "turtle": "База: черепахи", "supertrend": "База: супертренд",
    "hma_trend": "База: тренд по HMA", "adx_trend": "База: тренд по ADX", "ichimoku": "База: Ишимоку",
    "trend_mtf": "База: тренд нескольких таймфреймов", "nr7": "База: пробой NR7",
    "vol_breakout": "База: пробой волатильности", "london_break": "База: лондонский пробой",
    "breakdown_short": "База: шорт пробоя диапазона вниз", "lower_high_short": "База: шорт нижней вершины",
    "liq_snap": "Наша: выкуп каскада ликвидаций", "news_confirm": "Наша: событие с подтверждением",
    "squeeze_ride": "Наша: езда на шорт-сквизе", "stop_hunt_reclaim": "Наша: снятие стопов и возврат",
    "grid_to_trend": "Наша: сетка → тренд", "btc_lead_alts": "Наша: BTC ведёт альты",
    "session_handoff": "Наша: пробой на смене сессий", "weekend_grid_thin": "Наша: сетка выходных",
    "whale_follow": "Наша: следом за лучшими кошельками", "basis_snap": "Наша: схождение перекоса перп/индекс",
    "funding_clock": "Наша: часы фандинга", "squeeze_fade": "Наша: шорт сквиза в падении"})

# семья и по имени класса: конвейер арены (pipeline.py) и книга режимов читают regime_book.FAMILY_BY_CLASS
from . import regime_book as _rb  # noqa: E402
for _c in KB_BOTS.values():
    _rb.FAMILY_BY_CLASS.setdefault(_c.__name__, _c.fam)
