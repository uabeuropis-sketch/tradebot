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
убыток хеджа при прибыли книги; после стопа новый хедж — только когда бета книги вернулась в коридор (условие, не таймер), чтобы не ловить пилу.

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
    if abs(b) <= w:
        return 0.0, f"бета книги {b / eq:+.0%} в коридоре ±{w / eq:.0%}"
    h = -(abs(b) - w) * (1 if b > 0 else -1)
    h = max(-abs(b), min(abs(b), h))
    mx = _f("BETA_HEDGE_MAX", 0.30, 0.0, 0.5) * eq
    h = max(-mx, min(mx, h))
    return h, f"бета книги {b / eq:+.0%} счёта вне коридора ±{w / eq:.0%} — хедж BTC ${h:+,.0f}"


class BetaHedgeBot(Bot):
    """Рукав бета-хеджа: позиция BTC-перпа против чистой беты книги основного. Подправка раз в BETA_HEDGE_EVERY_MIN
    минут, если цель отличается от позиции больше чем на max($100, 25% позиции). Стоп — свой, не ближе
    BETA_HEDGE_STOP_ATR часовых диапазонов и BETA_HEDGE_STOP_MIN. После стопа — не таймер (закон pauses.py: паузы ≤1 мин),
    а условие: новый хедж только после того, как бета книги хоть раз вернулась в коридор (сигнал «взвёлся» заново) —
    так не ловим пилу тем же движением (единая модель 04.12, правило №7)."""
    name = NAME
    family = "neutral"          # книга режимов: рыночно-нейтральные входят во всех режимах

    def __init__(self, coins=None):
        super().__init__(["BTC"])
        self.last = 0
        self.cool = 0
        self.rearm = True          # False после стопа: ждём, пока бета книги вернётся в коридор

    def guard_stop(self, coin, qty):
        return self.st.get("BTC", {}).get("stop") if qty else None

    def _stop_dist(self, price: float) -> float:
        hist = list((getattr(getattr(self, "eng", None), "hist", None) or {}).get("BTC") or [])[-15:]
        atr = 0.0
        if len(hist) >= 2:
            rs = [max(b.high, p.close) - min(b.low, p.close) for p, b in zip(hist, hist[1:])]
            atr = sum(rs) / len(rs) / price if price else 0.0
        return max(_f("BETA_HEDGE_STOP_ATR", 3.0, 1.5, 10.0) * atr, _f("BETA_HEDGE_STOP_MIN", 0.02, 0.01, 0.1))

    def on_bar(self, coin, bar, ctx):
        if coin != "BTC":
            return
        acc = ctx.account
        s = self.st.setdefault("BTC", {})
        q = acc.sleeves[self.name].pos("BTC").qty
        if q and s.get("stop"):
            d = 1 if q > 0 else -1
            if (bar.low <= s["stop"]) if d > 0 else (bar.high >= s["stop"]):
                acc.close(self.name, "BTC", s["stop"], "бета-хедж: стоп — BTC ушёл против хеджа, книга при этом в плюсе")
                s.clear()
                from . import pauses
                self.cool = pauses.until(bar.t)
                self.rearm = False
                return
        if bar.t - self.last < int(_f("BETA_HEDGE_EVERY_MIN", 15, 1, 240)) * 60:
            return
        self.last = bar.t
        eng = getattr(self, "eng", None)               # ставит движок при создании рукава
        if eng is None:
            return
        h, why = target(eng)
        px = bar.close
        cur = q * px
        if not on():
            h = 0.0
        if h == 0:
            self.rearm = True                               # бета в коридоре — сигнал взведён заново
        if cur and (h == 0 or h * cur < 0):
            acc.close(self.name, "BTC", px, f"бета-хедж снят: {why or 'выключен'}")
            s.clear()
            return
        delta = h - cur
        if abs(delta) < max(100.0, 0.25 * abs(cur)):
            return
        if abs(h) < abs(cur):                               # книга выровнялась — хедж уменьшаем
            acc.fill(self.name, "BTC", delta / px, px, False, f"бета-хедж меньше: {why}")
            return
        if bar.t < self.cool or not self.rearm or not ctx.can_open:
            return
        acc.fill(self.name, "BTC", delta / px, px, False, f"бета-хедж: {why}")
        q2 = acc.sleeves[self.name].pos("BTC")
        if q2.qty:
            d = 1 if q2.qty > 0 else -1
            s["stop"] = q2.avg * (1 - d * self._stop_dist(px))

    def to_dict(self):
        return {**self.st, "_cool": self.cool, "_rearm": self.rearm}

    def load(self, d):
        super().load(d or {})
        self.cool = int((d or {}).get("_cool") or 0)
        self.rearm = bool((d or {}).get("_rearm", True))
