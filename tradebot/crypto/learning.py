"""Режим обучения на демо (05.12 08:29 UTC, прямое «да» Станислава: «сейчас учебная модель… дать модели быстрее
открывать сделки, больше сделок… немножко расширим лимиты… проверим их на максимальных колебаниях в реальных боевых
условиях»; 08:31 UTC: «доля одной стратегии в сильном тренде… если сделка защищена… лимиты убрать»).

Один флаг LEARNING_MODE=on (config/settings.env). Только демо/бумага: при ALPACA_PAPER=false, CRYPTO_MODE=live или
LIVE_TRADING_CONFIRMED=yes режим НЕ включается и все законы — базовые (сторож tests/test_learning_mode.py).

Что расширяет (законы демо на время обучения):
  * дневной закон счёта −3% → LEARN_DAY_LAW (−10%, «да» 10:00 UTC; лесенка −5% → ×0,5, −7,5% → ×0,25) VaR99 и дневной стоп;
  * риск сделки до стопа ×LEARN_TRADE_K (1% → 1,5%);
  * доля стратегии (капсулы) в VaR счёта: 50% → LEARN_CAPSULE_STRONG (90%) для трендовой капсулы по ходу
    подтверждённого сильного рынка (сильнейший тренд — решение мозга/factor.strong); остальным — как было.
Что НЕ трогает: стоп у каждой позиции (golden_stop), аварийный стоп у биржи, ликвидация ≥3× дальше стопа, −20% от пика.
Как у фондов: лимиты risk-taking на этапе инкубации стратегии задаёт CIO, а не код; у нас — «да» владельца на демо.
"""
from __future__ import annotations

import os


def live() -> bool:
    """Признак живых денег — тогда режим обучения не включается никогда."""
    return (os.getenv("ALPACA_PAPER", "true").strip().lower() in ("false", "0", "no")
            or os.getenv("CRYPTO_MODE", "paper").strip().lower() == "live"
            or os.getenv("LIVE_TRADING_CONFIRMED", "").strip().lower() == "yes")


def on() -> bool:
    return os.getenv("LEARNING_MODE", "off").strip().lower() in ("on", "yes", "1") and not live()


def _f(k: str, d: float, lo: float, hi: float) -> float:
    try:
        v = float(os.getenv(k, "") or d)
    except ValueError:
        v = d
    return max(lo, min(hi, v))


def day_law(base: float) -> float:
    """Дневной закон счёта: на демо в обучении −10% (потолок кода 10%)."""
    # 05.12 10:00 UTC Станислав: «Дневной лимит 10%!!» (режим обучения, только демо); потолок кода 10%
    return _f("LEARN_DAY_LAW", 0.10, base, 0.10) if on() else base


def day_size_k(day_ret: float) -> float:
    """Лесенка дня при лимите −10% (защита координатора к «да» 10:00 UTC): убыток за сутки −5% → новые входы ×0,5,
    −7,5% → ×0,25. Вне режима обучения — 1 (там лимит дня −3% и он сам стоп)."""
    if not on():
        return 1.0
    if day_ret <= -_f("LEARN_DAY_STEP2", 0.075, 0.03, 0.1):
        return 0.25
    if day_ret <= -_f("LEARN_DAY_STEP1", 0.05, 0.02, 0.1):
        return 0.5
    return 1.0


def trade_k() -> float:
    """Множитель риска сделки до стопа: 1% → 1,5% (потолок кода ×2)."""
    return _f("LEARN_TRADE_K", 1.5, 1.0, 2.0) if on() else 1.0


def nonbase_k() -> float:
    """Не-базовые лимиты в обучении ×2 («да» Станислава 08:29 UTC 05.12): книга риска бота до золотых стопов, книга
    кошелька. Базовые законы (стоп, сделка, день, 50%, плечо, −20%) — своими функциями, не этой."""
    return _f("LEARN_NONBASE_K", 2.0, 1.0, 2.0) if on() else 1.0


def capsule_share(base: float, strong: bool, spread: bool = True) -> float:
    """Доля одной стратегии в дневном риске счёта. Обучение на демо, сильный подтверждённый тренд по ходу заявки:
    «да» Станислава 08:29 UTC — до 60%; 08:31 UTC («если уверен в защите — до 100»; вариант координатора) — до 90%
    незащищённого риска, если идея разложена (spread: ≥ LEARN_MIN_COINS монет, ни одна > 30% денег капсулы) и стоит
    бета-хедж против отскока; иначе 60%. Вне режима — base (закон 50%)."""
    if not on() or not strong:
        return base
    if spread:
        return max(base, _f("LEARN_CAPSULE_STRONG", 0.9, 0.5, 0.9))
    return max(base, _f("LEARN_CAPSULE_BASE", 0.6, 0.5, 0.6))


def text() -> str:
    if not on():
        return "режим обучения выключен" + (" (живые деньги — запрещён)" if live() else "")
    return (f"🎓 Режим обучения (демо): день −{day_law(0.03):.0%}, риск сделки ×{trade_k():g}, трендовая капсула в "
            f"сильном тренде до {capsule_share(0.5, True):.0%} VaR; стопы, аварийный стоп, ликвидация ≥3× и −20% — как всегда")
