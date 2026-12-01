"""Отдел режима рынка (стратегия v2, 01.12.2026): одно определение «куда идёт рынок» на весь основной портфель.

Зачем. До v2 у каждого бота был свой режим (медленная 50-дневная средняя по монете), а 01.12 утром добавили быстрый
поворот по ширине рынка с подтверждением 2 часа. Проверка на годе часовых свечей (6 окон) показала: медленный режим
держит шорты на развороте, а двухчасовой поворот — пила, портфель хуже во всех 6 окнах. Отдел режима — середина:
решение по четырём независимым голосам и смена режима только после суток подтверждения.

Голоса (каждый +1 / −1, медленный режим может дать 0):
  1. BTC выше / ниже EMA 72 часа (3 дня) — быстрый;
  2. BTC выше / ниже EMA 240 часов (10 дней) — средний;
  3. медленный режим BTC: 50-дневная средняя и её наклон за неделю (strategies.market_regime);
  4. ширина рынка: доля монет портфеля выше своей средней за 240 часов (> 60% → +1, < 40% → −1, иначе 0).
Счёт −4…+4. Рост: счёт ≥ +2. Падение: счёт ≤ −2. Иначе боковик (0).
Новый режим включается, только если держится CONFIRM часов подряд (по умолчанию 24).
Шок: BTC за 4 часа прошёл больше 6 средних часовых диапазонов — флаг на сутки (для отчётов и риск-офиса).

Что делают боты с режимом (strategies.py, атрибут desk у бота):
  сетка — сторона по режиму, в боковике по своей монете (обе стороны рынка в портфеле → почти нейтрально);
  пробой — входит только по режиму, в боковике новых входов нет, позицию против нового режима закрывает;
  тренд — входы только по режиму (в боковике — любые).
"""
from __future__ import annotations

import os

from .strategies import market_regime

UP_TH = int(os.getenv("DESK_UP_TH", "2"))
CONFIRM = int(os.getenv("DESK_CONFIRM_H", "24"))
FAST, MID = 72, 240
NAMES = {1: "рост", -1: "падение", 0: "боковик"}


def _ema(xs, n):
    k = 2 / (n + 1)
    e = xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


class RegimeDesk:
    def __init__(self, up_th: int | None = None, confirm: int | None = None):
        self.up_th = up_th if up_th is not None else int(os.getenv("DESK_UP_TH", UP_TH))
        self.confirm = confirm if confirm is not None else int(os.getenv("DESK_CONFIRM_H", CONFIRM))
        self.t = None              # время последней учтённой часовой свечи BTC
        self.state = 0             # действующий режим: +1 рост, −1 падение, 0 боковик
        self.cand, self.cand_n = 0, 0
        self.score = 0
        self.votes: dict = {}
        self.breadth = 0.5
        self.shock_until = 0
        self.since = 0             # когда включился действующий режим
        self.changes: list = []    # последние смены режима (время, режим, счёт, ширина)

    # ---------- расчёт ----------
    def update(self, hist: dict, coins: list) -> bool:
        """Пересчитать по закрытым часовым свечам. True — режим сменился."""
        h = hist.get("BTC") or []
        if len(h) < MID + 10 or h[-1].t == self.t:
            return False
        self.t = h[-1].t
        cl = [b.close for b in h[-MID * 3:]]
        c = cl[-1]
        v_fast = 1 if c > _ema(cl[-FAST * 3:], FAST) else -1
        v_mid = 1 if c > _ema(cl, MID) else -1
        v_slow = market_regime(h)
        up = n = 0
        for coin in coins:
            hh = hist.get(coin) or []
            if len(hh) >= MID:
                n += 1
                up += hh[-1].close > sum(b.close for b in hh[-MID:]) / MID
        self.breadth = up / n if n else 0.5
        v_br = 1 if self.breadth > 0.6 else (-1 if self.breadth < 0.4 else 0)
        self.votes = {"BTC к EMA 3 дня": v_fast, "BTC к EMA 10 дней": v_mid, "BTC 50 дней": v_slow,
                      "ширина рынка": v_br}
        self.score = v_fast + v_mid + v_slow + v_br
        raw = 1 if self.score >= self.up_th else (-1 if self.score <= -self.up_th else 0)
        atr = sum(x.high - x.low for x in h[-24:]) / 24
        if atr and len(h) > 5 and abs(h[-1].close - h[-5].close) > 6 * atr:
            self.shock_until = self.t + 24 * 3600
        if raw == self.state:
            self.cand, self.cand_n = raw, 0
            return False
        if raw == self.cand:
            self.cand_n += 1
        else:
            self.cand, self.cand_n = raw, 1
        if self.cand_n < self.confirm:
            return False
        self.state, self.since = raw, self.t + 3600
        self.cand_n = 0
        self.changes.append((self.since, raw, self.score, round(self.breadth, 2)))
        del self.changes[:-20]
        return True

    # ---------- текст ----------
    def text(self) -> str:
        vs = ", ".join(f"{k} {'+' if v > 0 else ('−' if v < 0 else '0')}" for k, v in self.votes.items())
        wait = ""
        if self.cand != self.state and self.cand_n:
            wait = f"; к режиму «{NAMES[self.cand]}» {self.cand_n} из {self.confirm} ч подтверждения"
        return (f"Режим рынка: {NAMES[self.state]} (счёт {self.score:+d} из ±4: {vs}; "
                f"ширина {self.breadth:.0%} монет выше средней за 10 дней{wait})")

    # ---------- состояние ----------
    def to_dict(self) -> dict:
        return {"t": self.t, "state": self.state, "cand": self.cand, "cand_n": self.cand_n, "score": self.score,
                "votes": self.votes, "breadth": self.breadth, "shock_until": self.shock_until, "since": self.since,
                "changes": self.changes}

    def load(self, d: dict | None) -> None:
        for k, v in (d or {}).items():
            if hasattr(self, k):
                setattr(self, k, v)
        self.changes = [tuple(x) for x in self.changes]
