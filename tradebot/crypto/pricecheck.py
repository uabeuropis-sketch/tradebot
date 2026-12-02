"""Сверка скачка цены по второму источнику (02.12, отчёт «три проблемы»: «+288% по BNB» — битые данные не должны
доходить до мозга и стопов).

Минутная свеча Coinbase, у которой закрытие ушло от прошлого больше чем на PRICE_JUMP_CHECK (20%) за минуту,
сверяется с ценой Hyperliquid (allMids). Совпало в пределах 3% — свеча настоящая, идёт в торговлю. Не совпало или
второй источник молчит — свеча откладывается и тревога Центру; если скачок держится 3 минуты подряд на Coinbase,
принимаем его (рынок правда сдвинулся, монета не должна замёрзнуть). Хвост свечи (high/low) со скачком при
нормальном закрытии обрезается до тела: одна битая сделка не выбивает стопы.
"""
from __future__ import annotations

import os
import time
from dataclasses import replace

import requests

from .derivs import HL_ALIASES, HL_URL

JUMP_X = float(os.getenv("PRICE_JUMP_CHECK", "0.2"))
AGREE = 0.03
HOLD_MAX = 3


def hl_mids() -> dict[str, float]:
    r = requests.post(HL_URL, json={"type": "allMids"}, timeout=5)
    r.raise_for_status()
    return {k: float(v) for k, v in r.json().items()}


class Checker:
    def __init__(self, fetch=hl_mids):
        self.fetch = fetch
        self.prev: dict[str, float] = {}
        self.held: dict[str, int] = {}
        self._mids: tuple[float, dict] = (float("-inf"), {})
        self.stats = {"checked": 0, "held": 0, "clipped": 0, "accepted_jump": 0}

    def mid(self, coin: str, now: float) -> float | None:
        if now - self._mids[0] > 20:
            try:
                self._mids = (now, self.fetch())
            except Exception as e:  # noqa: BLE001
                print(f"pricecheck: второй источник молчит: {type(e).__name__}: {e}", flush=True)
                self._mids = (now, {})
        m = self._mids[1]
        alias = HL_ALIASES.get(coin)
        if alias and alias in m:
            return m[alias] / 1000
        return m.get(coin)

    def check(self, coin: str, bar, now: float | None = None):
        """(свеча для торговли или None, пояснение для тревоги или '')."""
        now = time.time() if now is None else now
        p = self.prev.get(coin)
        if not p or p <= 0 or bar.close <= 0:
            self.prev[coin] = bar.close
            return bar, ""
        jump = bar.close / p - 1
        if abs(jump) > JUMP_X:
            self.stats["checked"] += 1
            m = self.mid(coin, now)
            if m and abs(bar.close / m - 1) <= AGREE:
                note = f"{coin}: скачок {jump:+.0%} за минуту подтверждён вторым источником ({m:.6g})"
            elif self.held.get(coin, 0) < HOLD_MAX:
                self.held[coin] = self.held.get(coin, 0) + 1
                self.stats["held"] += 1
                src = f"Hyperliquid {m:.6g}" if m else "второй источник молчит"
                return None, (f"{coin}: скачок {jump:+.0%} за минуту ({p:.6g} → {bar.close:.6g}) не подтверждён "
                              f"({src}) — свеча отложена, стопы и мозг её не видят")
            else:
                self.stats["accepted_jump"] += 1
                note = f"{coin}: скачок {jump:+.0%} держится {HOLD_MAX} мин на Coinbase — принимаю, второй источник не подтвердил"
            self.held[coin] = 0
            self.prev[coin] = bar.close
            return bar, note
        self.held[coin] = 0
        self.prev[coin] = bar.close
        body_hi, body_lo = max(bar.open, bar.close), min(bar.open, bar.close)
        if bar.high / p - 1 > JUMP_X or 1 - bar.low / p > JUMP_X:
            self.stats["clipped"] += 1
            return replace(bar, high=body_hi, low=body_lo), (
                f"{coin}: хвост свечи {bar.low:.6g}–{bar.high:.6g} при закрытии {bar.close:.6g} — обрезан до тела")
        return bar, ""
