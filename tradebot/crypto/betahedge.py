"""Бета-хедж книги основного счёта (04.12, Станислав: «согласен, если это решает наши проблемы — давай делать»).

Проблема (сверка торговли с правилами 04.12, п.1): книга почти вся в шорт, чистая бета к BTC −27% счёта, и дневной риск
VaR 99% упирается в −3% дня уже на ~30% валовой. Ослаблять закон нельзя. Значит, нужно убрать из книги общий фактор.

Как у фондов (мультистраты Millennium / Citadel / Balyasny): центральная книга держит чистую бету портфеля к рынку в
коридоре дешёвым инструментом на индекс (фьючерс), а капсулы торгуют свои идеи. Наша скорость: бету книги
пересчитываем каждую минуту (factor.exposure, беты монет за 30 дней) и подправляем хедж, когда она вышла из коридора.
Гибрид: хедж — встречная позиция по BTC-перпу только против беты книги (никогда не добавляет бету), размер — чтобы
чистая бета вернулась к краю коридора BETA_HEDGE_BAND, не больше |беты книги|. Освобождённый VaR (стресс BTC ±10% и
VaR 99% книги падают) сам уходит остальным капсулам через общий потолок (riskdial.core_room): загрузку не «поднимаем
ручкой», её поднимают сигналы стратегий под освободившимся местом.

Законы не меняются: у хеджа свой стоп (золотое правило), риск сделки ≤1% счёта и риск рукава ≤ его книги (pilot),
день −3% (VaR) и −20% от пика — как у всех. Капсула «страховка» (charter.capsule_of: hedge*) — вне предела 50% на
капсулу; выходы не держит никто.

Пессимист: хедж стоит фандинга (лонг BTC-перпа платит при положительном фандинге, ≈ 0,01%/8 ч) и комиссий на
подправке; при продолжении падения он режет доход книги шортов (это его работа). Стоп хеджа на резком падении BTC —
убыток хеджа при прибыли книги; после стопа пауза BETA_HEDGE_COOL_H, чтобы не ловить пилу.

Один владелец: числа коридора — здесь; потолки беты для входов остаются у riskdial.beta_cap. BETA_HEDGE=off — выключить.
"""
from __future__ import annotations

import os

from .strategies import Bot

NAME = "hedge"


def _f(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(os.getenv(name, "") or default)
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def on() -> bool:
    return os.getenv("BETA_HEDGE", "off").lower() in ("on", "yes", "1")


def share() -> float:
    """Доля капитала основного у рукава хеджа (его книга риска до стопа — от этого капитала)."""
    return _f("BETA_HEDGE_SHARE", 0.05, 0.0, 0.15) if on() else 0.0


def band() -> float:
    """Коридор чистой беты книги (доля счёта): внутри него хедж не нужен."""
    return _f("BETA_HEDGE_BAND", 0.15, 0.0, 0.5)


def book_beta(eng, skip: str = NAME) -> tuple[float, float]:
    """(чистая бета книги к BTC без хеджа, $; капитал счёта, $)."""
    from .factor import _betas
    px = eng.prices or {}
    bt = _betas(eng)
    b = 0.0
    for name, sl in eng.account.sleeves.items():
        if name == skip:
            continue
        for c, p in sl.positions.items():
            q = getattr(p, "qty", 0) or 0
            x = px.get(c) or getattr(p, "avg", 0) or 0
            if q and x:
                b += q * x * bt.get(c, 1.0)
    return b, eng.account.equity(px)


def target(eng) -> tuple[float, str]:
    """Цель позиции хеджа по BTC, $ (знак — сторона) и пояснение. 0 — хедж не нужен."""
    b, eq = book_beta(eng)
    if eq <= 0:
        return 0.0, ""
    w = band() * eq
    try:
        from . import factor
        k, d = factor._btc(eng)
        if k == "strong" and d and d * b > 0:
            w *= 2            # сильный тренд BTC в сторону книги: ставку держим шире, хедж меньше
    except Exception:  # noqa: BLE001
        pass
    # 05.12 протокол «одна ставка / отскок» (чекап дня: 14 шортов, бета −27%, связь с BTC −0,81): тест отскока —
    # рывок BTC на BOUNCE_MOVE (10%) против книги не должен стоить больше BOUNCE_LOSS (2%) счёта. Коридор не шире
    # этого, даже в сильном тренде в сторону книги. Это адаптивная граница, а не запрет: ставка живёт, хедж добирает.
    bl = _f("BOUNCE_LOSS", 0.02, 0.005, 0.03)
    try:
        # 05.12 «сильный тренд → разгон»: в подтверждённом сильном тренде в сторону книги отскок держат стопы за пиком
        # (люстра), и тест отскока равен дневному закону (−3%), а не 2% — иначе хедж гасит разгон трендовых рукавов.
        if factor.strong(eng) * b > 0:
            bl = max(bl, _f("BOUNCE_LOSS_TREND", 0.03, 0.005, 0.03))
    except Exception:  # noqa: BLE001
        pass
    w = min(w, bl / _f("BOUNCE_MOVE", 0.10, 0.05, 0.30) * eq)
    if abs(b) <= w:
        return 0.0, f"бета книги {b / eq:+.0%} в коридоре ±{w / eq:.0%}"
    h = -(abs(b) - w) * (1 if b > 0 else -1)
    h = max(-abs(b), min(abs(b), h))
    mx = _f("BETA_HEDGE_MAX", 0.30, 0.0, 0.5) * eq
    h = max(-mx, min(mx, h))
    return h, f"бета книги {b / eq:+.0%} счёта вне коридора ±{w / eq:.0%} — хедж BTC ${h:+,.0f}"


# 05.12 чекап после 496: хедж молчал при бете −27% — BTC и ETH держали встречные шорты рукавов (Д-66), монеты хеджа
# не было. Как у фондов: факторный хедж ставят на любой ликвидный инструмент с высокой бетой; размер — по бете монеты.
# 05.12 (координатор: «сработает ли хедж при развороте вверх, если BTC и ETH заняты шортами?»): запасные монеты с
# высокой бетой из вселенной ядра — DOGE, NEAR; размер хеджа делится на бету монеты, у каждой свой стоп.
HEDGE_COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "NEAR")


def hedge_coin(eng, side: int) -> str | None:
    """Монета хеджа без встречной позиции (критик 05.12: лонг BTC хеджа против шорта BTC у sch_cta_trend — встречная
    позиция на одном счёте). Первая из HEDGE_COINS, где ни один рукав не держит сторону против хеджа. None — некуда."""
    for c in HEDGE_COINS:
        if c not in (eng.prices or {}):
            continue
        if not any((getattr(sl.positions.get(c), "qty", 0) or 0) * side < 0
                   for b, sl in eng.account.sleeves.items() if b != NAME):
            return c
    return None


def risk_cap_usd(eng, stop: float) -> float:
    """Размер хеджа от риска (критик 05.12: позиция до 30% счёта при стопе ≥2% в шоке давала риск сделки 1,1–1,5% счёта
    при законе ≤1%): риск до своего стопа ≤ BETA_HEDGE_RISK счёта (0,5%, жёсткий верх — закон сделки 1%)."""
    eq = eng.account.equity(eng.prices or {})
    return _f("BETA_HEDGE_RISK", 0.005, 0.0, 0.01) * eq / max(stop, 1e-6)


class BetaHedgeBot(Bot):
    """Рукав бета-хеджа: позиция BTC- (или ETH-) перпа против чистой беты книги основного. Подправка раз в
    BETA_HEDGE_EVERY_MIN минут, если цель отличается от позиции больше чем на max($100, 25% позиции). Заявки идут через
    мозг (account.fill → привратник), размер — от риска до своего стопа ≤ BETA_HEDGE_RISK счёта; монета — без встречной
    позиции на счёте. Стоп — свой, не ближе BETA_HEDGE_STOP_ATR часовых диапазонов и BETA_HEDGE_STOP_MIN. После стопа — не таймер
    (закон pauses.py: паузы ≤1 мин), а условие: новый хедж только после того, как бета книги хоть раз вернулась в
    коридор (сигнал «взвёлся» заново) — так не ловим пилу тем же движением (единая модель 04.12, правило №7)."""
    name = NAME
    family = "neutral"          # книга режимов: рыночно-нейтральные входят во всех режимах

    def __init__(self, coins=None):
        super().__init__(list(HEDGE_COINS))
        self.last = 0
        self.cool = 0
        self.rearm = True          # False после стопа: ждём, пока бета книги вернётся в коридор

    def guard_stop(self, coin, qty):
        return self.st.get(coin, {}).get("stop") if qty else None

    def _stop_dist(self, coin: str, price: float) -> float:
        hist = list((getattr(getattr(self, "eng", None), "hist", None) or {}).get(coin) or [])[-15:]
        atr = 0.0
        if len(hist) >= 2:
            rs = [max(b.high, p.close) - min(b.low, p.close) for p, b in zip(hist, hist[1:])]
            atr = sum(rs) / len(rs) / price if price else 0.0
        return max(_f("BETA_HEDGE_STOP_ATR", 3.0, 1.5, 10.0) * atr, _f("BETA_HEDGE_STOP_MIN", 0.02, 0.01, 0.1))

    def _held(self, acc):
        for c in self.coins:
            q = acc.sleeves[self.name].pos(c).qty
            if q:
                return c, q
        return None, 0.0

    def on_bar(self, coin, bar, ctx):
        acc = ctx.account
        c0, q = self._held(acc)
        if coin == c0:
            s = self.st.setdefault(coin, {})
            if s.get("stop"):
                d = 1 if q > 0 else -1
                if (bar.low <= s["stop"]) if d > 0 else (bar.high >= s["stop"]):
                    acc.close(self.name, coin, s["stop"], "бета-хедж: стоп — рынок ушёл против хеджа, книга при этом в плюсе")
                    s.clear()
                    from . import pauses
                    self.cool = pauses.until(bar.t)
                    self.rearm = False
                    return
        if coin != "BTC" or bar.t - self.last < int(_f("BETA_HEDGE_EVERY_MIN", 15, 1, 240)) * 60:
            return
        self.last = bar.t
        eng = getattr(self, "eng", None)               # ставит движок при создании рукава
        if eng is None:
            return
        from .factor import _betas
        h, why = target(eng)
        if not on():
            h = 0.0
        if h == 0:
            self.rearm = True                                        # бета в коридоре — сигнал взведён заново
        px_of = eng.prices or {}
        if c0:
            px0 = px_of.get(c0) or bar.close
            b0 = (_betas(eng).get(c0, 1.0) or 1.0)
            cur = q * px0 * b0                                       # бета хеджа, $
            side_bad = any((getattr(sl.positions.get(c0), "qty", 0) or 0) * q < 0
                           for b, sl in acc.sleeves.items() if b != NAME)
            if h == 0 or h * cur < 0 or side_bad:
                acc.close(self.name, c0, px0, "бета-хедж снят: " + ("на монете появилась встречная позиция рукава"
                                                                     if side_bad else (why or "выключен")))
                self.st[c0] = {}
                return
            delta = h - cur
            if abs(delta) < max(100.0, 0.25 * abs(cur)):
                return
            if abs(h) < abs(cur):                                    # книга выровнялась — хедж уменьшаем
                acc.fill(self.name, c0, delta / b0 / px0, px0, False, f"бета-хедж меньше: {why}")
                return
            coin_h, px, bh = c0, px0, b0
        else:
            if h == 0:
                return
            coin_h = hedge_coin(eng, 1 if h > 0 else -1)
            if coin_h is None:
                return
            px = px_of.get(coin_h) or bar.close
            bh = (_betas(eng).get(coin_h, 1.0) or 1.0)
            cur = 0.0
        if bar.t < self.cool or not self.rearm or not ctx.can_open:
            return
        stop = self._stop_dist(coin_h, px)
        usd_now = abs(cur) / bh
        usd_max = risk_cap_usd(eng, stop)
        add = min(abs(h - cur) / bh, max(0.0, usd_max - usd_now))
        if add < max(100.0, 0.25 * usd_now):
            return
        d = 1 if h > 0 else -1
        acc.fill(self.name, coin_h, d * add / px, px, False,
                 f"бета-хедж ({coin_h}): {why}; риск до стопа ≤ {_f('BETA_HEDGE_RISK', 0.005, 0.0, 0.01):.1%} счёта")
        p2 = acc.sleeves[self.name].pos(coin_h)
        if p2.qty:
            self.st.setdefault(coin_h, {})["stop"] = p2.avg * (1 - d * stop)

    def to_dict(self):
        return {**self.st, "_cool": self.cool, "_rearm": self.rearm}

    def load(self, d):
        super().load(d or {})
        self.cool = int((d or {}).get("_cool") or 0)
        self.rearm = bool((d or {}).get("_rearm", True))
