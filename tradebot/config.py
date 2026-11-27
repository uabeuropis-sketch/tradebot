"""Settings loaded from .env with safe defaults (paper trading, small budgets)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional for tests
    pass


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "y"}


@dataclass(frozen=True)
class RiskConfig:
    risk_per_trade: float = 0.01          # 1% of basket per trade
    max_risk_per_trade: float = 0.02      # hard cap
    basket_max_drawdown: float = 0.15     # stop a basket at -15% from its peak
    daily_loss_limit: float = 0.03        # pause everything at -3% day
    max_position_weight: float = 1.0      # no leverage: total weight per basket <= 1


@dataclass(frozen=True)
class CostConfig:
    stock_cost_bps: float = 5.0    # slippage + fees per side, bps of traded notional
    crypto_cost_bps: float = 25.0  # Alpaca crypto fees + spread are higher


@dataclass(frozen=True)
class Settings:
    alpaca_key: str = field(default_factory=lambda: os.getenv("ALPACA_API_KEY", ""))
    alpaca_secret: str = field(default_factory=lambda: os.getenv("ALPACA_SECRET_KEY", ""))
    paper: bool = field(default_factory=lambda: _bool("ALPACA_PAPER", True))
    live_confirmed: bool = field(default_factory=lambda: _bool("LIVE_TRADING_CONFIRMED", False))
    telegram_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_ALLOWED_CHAT_ID", ""))
    risk: RiskConfig = field(default_factory=RiskConfig)
    costs: CostConfig = field(default_factory=CostConfig)

    def budget(self, strategy_id: str) -> float:
        return float(os.getenv(f"BUDGET_{strategy_id.upper()}", "1000"))

    @property
    def live_trading_allowed(self) -> bool:
        """Live orders need BOTH paper=false and an explicit confirmation flag."""
        return (not self.paper) and self.live_confirmed


def get_settings() -> Settings:
    return Settings()
