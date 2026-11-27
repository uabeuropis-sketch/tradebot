"""Alpaca execution: rebalance each strategy basket to its target weights.

Several baskets share one Alpaca account, so each basket's holdings are tracked in
state/baskets.json (virtual sub-accounts). Paper trading is the default; live orders
require settings.live_trading_allowed (two explicit .env flags).
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .data import is_crypto

STATE_DIR = Path(__file__).resolve().parent.parent / "state"
BASKETS_FILE = STATE_DIR / "baskets.json"
PAUSE_FILE = STATE_DIR / "PAUSED"
MIN_ORDER_USD = 2.0


@dataclass
class PlannedOrder:
    strategy: str
    symbol: str
    side: str        # "buy" / "sell"
    qty: float       # units (fractional allowed)
    est_price: float

    @property
    def notional(self) -> float:
        return self.qty * self.est_price


def load_baskets() -> dict:
    if BASKETS_FILE.exists():
        return json.loads(BASKETS_FILE.read_text())
    return {}


def save_baskets(baskets: dict) -> None:
    STATE_DIR.mkdir(exist_ok=True)
    BASKETS_FILE.write_text(json.dumps(baskets, indent=2))


def is_paused() -> bool:
    return PAUSE_FILE.exists()


def set_paused(paused: bool, reason: str = "") -> None:
    STATE_DIR.mkdir(exist_ok=True)
    if paused:
        PAUSE_FILE.write_text(reason or "paused")
    elif PAUSE_FILE.exists():
        PAUSE_FILE.unlink()


def is_basket_paused(baskets: dict, strategy_id: str) -> bool:
    return bool(baskets.get(strategy_id, {}).get("paused"))


def update_basket_drawdown(baskets: dict, strategy_id: str, value: float,
                           max_drawdown: float) -> bool:
    """Track the basket's peak value. Returns True if the basket JUST hit the limit
    (then it is marked paused; the caller must sell it to cash and notify).
    A paused basket stays paused until resume_basket() — by hand, via Telegram."""
    b = baskets.get(strategy_id)
    if b is None or b.get("paused"):
        return False
    if b.pop("reset_peak", False) or "peak" not in b:
        b["peak"] = value
    b["peak"] = max(b["peak"], value)
    if b["peak"] > 0 and value / b["peak"] - 1 <= -max_drawdown:
        b["paused"] = f"просадка {value / b['peak'] - 1:.1%} от пика ${b['peak']:,.2f}"
        return True
    return False


def resume_basket(strategy_id: str) -> str:
    """Manual restart after review: unpause and count drawdown from the next valuation."""
    baskets = load_baskets()
    b = baskets.get(strategy_id)
    if b is None:
        return f"Корзины {strategy_id} нет."
    if not b.get("paused"):
        return f"Корзина {strategy_id} и так работает."
    b.pop("paused")
    b["reset_peak"] = True
    save_baskets(baskets)
    return f"▶️ Корзина {strategy_id} снова работает с ближайшего дневного цикла. Просадка считается заново."


def basket_value(basket: dict, prices: dict[str, float]) -> float:
    return basket.get("cash", 0.0) + sum(q * prices.get(s, 0.0) for s, q in basket.get("qty", {}).items())


def plan_rebalance(strategy_id: str, target_weights: dict[str, float], prices: dict[str, float],
                   budget: float, baskets: dict) -> list[PlannedOrder]:
    basket = baskets.setdefault(strategy_id, {"cash": budget, "qty": {}})
    value = basket_value(basket, prices)
    orders = []
    symbols = set(target_weights) | set(basket["qty"])
    for s in sorted(symbols):
        px = prices.get(s)
        if not px:
            continue
        target_qty = target_weights.get(s, 0.0) * value / px
        diff = target_qty - basket["qty"].get(s, 0.0)
        if abs(diff * px) < MIN_ORDER_USD:
            continue
        orders.append(PlannedOrder(strategy_id, s, "buy" if diff > 0 else "sell", abs(diff), px))
    # sells first so cash is available for buys
    return sorted(orders, key=lambda o: o.side != "sell")


def apply_fill(baskets: dict, order: PlannedOrder, fill_price: float, fill_qty: float) -> None:
    b = baskets[order.strategy]
    sign = 1 if order.side == "buy" else -1
    b["qty"][order.symbol] = b["qty"].get(order.symbol, 0.0) + sign * fill_qty
    if abs(b["qty"][order.symbol]) < 1e-9:
        del b["qty"][order.symbol]
    b["cash"] -= sign * fill_qty * fill_price


class AlpacaBroker:
    def __init__(self, settings: Settings):
        from alpaca.trading.client import TradingClient

        if not settings.paper and not settings.live_trading_allowed:
            raise RuntimeError("Live trading blocked: set LIVE_TRADING_CONFIRMED=yes explicitly.")
        self.settings = settings
        self.client = TradingClient(settings.alpaca_key, settings.alpaca_secret, paper=settings.paper)

    def account_summary(self) -> dict:
        a = self.client.get_account()
        return {"equity": float(a.equity), "cash": float(a.cash), "paper": self.settings.paper,
                "last_equity": float(a.last_equity)}

    def positions(self) -> list[dict]:
        return [{"symbol": p.symbol, "qty": float(p.qty), "market_value": float(p.market_value),
                 "unrealized_pl": float(p.unrealized_pl)} for p in self.client.get_all_positions()]

    def submit(self, order: PlannedOrder) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        req = MarketOrderRequest(
            symbol=order.symbol,
            qty=round(order.qty, 6 if is_crypto(order.symbol) else 4),
            side=OrderSide.BUY if order.side == "buy" else OrderSide.SELL,
            time_in_force=TimeInForce.GTC if is_crypto(order.symbol) else TimeInForce.DAY,
            client_order_id=f"{order.strategy}-{uuid.uuid4().hex[:12]}",
        )
        return str(self.client.submit_order(req).id)

    def close_all(self) -> None:
        """Kill switch: cancel open orders and liquidate every position."""
        self.client.close_all_positions(cancel_orders=True)
