"""Правило №10 (04.12, Станислав: «все падения чинить сразу, а не ждать 12 часов»).

Сбой фоновой работы (учения, урок дня, ночные прогоны) повторяется через минуты, а не через час или сутки:
пауза растёт 1 → 2 → 5 → 10 мин и дальше раз в 10 мин; после ALERT_AFTER неудач подряд — тревога владельцу.
Штатное расписание (раз в сутки, раз в час) не меняется: это только повтор ПОСЛЕ сбоя.
"""
from __future__ import annotations

DELAYS = (60, 120, 300, 600)
ALERT_AFTER = 3


def delay(fails: int) -> int:
    """Пауза перед следующей попыткой после fails неудач подряд (fails ≥ 1)."""
    return DELAYS[min(max(fails, 1), len(DELAYS)) - 1]


class Retry:
    """Счётчик неудач одной работы: due() — пора ли пробовать снова, failed()/ok() — итог попытки."""

    def __init__(self) -> None:
        self.fails = 0
        self.last = -1e18

    def due(self, now: float) -> bool:
        return self.fails == 0 or now - self.last >= delay(self.fails)

    def tried(self, now: float) -> None:
        self.last = now

    def failed(self, now: float) -> bool:
        """Отметить неудачу; True — пора тревожить владельца (ровно на ALERT_AFTER-й подряд)."""
        self.fails += 1
        self.last = now
        return self.fails == ALERT_AFTER

    def ok(self) -> None:
        self.fails = 0
