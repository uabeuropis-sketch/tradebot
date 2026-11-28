"""Настройки крипто-ботов. Всё читается из .env, значения по умолчанию = согласованный план (26.11.2026)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _f(name: str, default: float) -> float:
    v = os.getenv(name)
    return float(v) if v not in (None, "") else default


def _list(name: str, default: str) -> list[str]:
    return [x.strip().upper() for x in os.getenv(name, default).split(",") if x.strip()]


STATE_DIR = Path(os.getenv("CRYPTO_STATE_DIR", Path(__file__).resolve().parents[2] / "state" / "crypto"))


@dataclass
class CryptoConfig:
    # Монеты: базовый символ, цены берём с Coinbase (<BASE>-USD)
    coins: list[str] = field(default_factory=lambda: _list("CRYPTO_COINS", "SOL,DOGE,PEPE,ETH,BNB"))
    trend_coins: list[str] = field(default_factory=lambda: _list("CRYPTO_TREND_COINS", "SOL,DOGE,PEPE,ETH,BNB,BTC"))
    paper_capital: float = field(default_factory=lambda: _f("CRYPTO_PAPER_CAPITAL", 10_000))
    # Доли капитала по ботам (равный риск, см. документ «Финальная стратегия»)
    weights: dict = field(default_factory=lambda: {
        "ladder": _f("W_LADDER", 0.45), "grid": _f("W_GRID", 0.20),
        "breakout": _f("W_BREAKOUT", 0.20), "trend": _f("W_TREND", 0.15)})
    # Агрессивный вариант (выбран 26.11.2026): цель 4x, на живых деньгах ступенями 2x → 3x → 4x
    leverage: float = field(default_factory=lambda: _f("CRYPTO_LEVERAGE", 4.0))
    max_leverage: float = 4.0                                                        # жёсткий потолок кода
    brake_half_dd: float = field(default_factory=lambda: _f("BRAKE_HALF_DD", 0.30))   # −30% от пика → плечо вдвое
    brake_stop_dd: float = field(default_factory=lambda: _f("BRAKE_STOP_DD", 0.50))   # −50% → всё закрыть и пауза
    bot_month_stop: float = field(default_factory=lambda: _f("BOT_MONTH_STOP", 0.0))  # 0 = авто: 10% + 10%×плечо (4x → −50% за 30 дней)
    rebalance_days: int = field(default_factory=lambda: int(_f("REBALANCE_DAYS", 7)))
    stale_minutes: int = 5        # нет данных дольше → новых входов нет
    crash_1h: float = 0.20        # монета −20% за час → по ней всё закрыть
    maker_fee: float = field(default_factory=lambda: _f("FEE_MAKER", 0.0002))
    taker_fee: float = field(default_factory=lambda: _f("FEE_TAKER", 0.0005))
    slippage: float = field(default_factory=lambda: _f("SLIPPAGE", 0.0005))
    funding_annual: float = field(default_factory=lambda: _f("FUNDING_ANNUAL", 0.10))  # лонги платят, шорты получают
    # v1.9: Лесенка, Сетка и Пробой зарабатывают и на падении (мозг включает сторону по режиму рынка)
    two_sided: bool = field(default_factory=lambda: os.getenv("CRYPTO_TWO_SIDED", "on").lower() not in ("off", "no", "0"))
    # v1.9: мозг не даёт одному боту открывать позицию против позиции другого бота по той же монете
    no_conflict: bool = field(default_factory=lambda: os.getenv("CRYPTO_NO_CONFLICT", "on").lower() not in ("off", "no", "0"))
    live: bool = field(default_factory=lambda: os.getenv("CRYPTO_MODE", "paper").lower() == "live")
    report_hour_utc: int = field(default_factory=lambda: int(_f("REPORT_HOUR_UTC", 1)))  # 1:00 UTC ≈ 20:00 во Флориде зимой
    state_dir: Path = STATE_DIR

    def __post_init__(self):
        self.leverage = min(self.leverage, self.max_leverage)
        if not self.bot_month_stop:
            self.bot_month_stop = min(0.6, 0.10 + 0.10 * self.leverage)
