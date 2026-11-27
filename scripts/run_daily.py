"""Daily cycle: compute today's target weights, plan orders per basket, execute (paper by default).

  python scripts/run_daily.py --dry-run     # show the plan only
  python scripts/run_daily.py               # submit orders (PAPER unless both live flags are set)

Schedule after the US close for stocks (e.g. 16:15 ET) via cron/launchd; crypto uses the same daily bar.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradebot import broker as brk  # noqa: E402
from tradebot.config import get_settings  # noqa: E402
from tradebot.data import load_bars  # noqa: E402
from tradebot.journal import log_trade  # noqa: E402
from tradebot.regime import compute_regime, fetch_fear_greed, fetch_stablecoin_supply  # noqa: E402
from tradebot.risk import daily_loss_breached  # noqa: E402
from tradebot.strategies import all_strategies  # noqa: E402


def notify(settings, text: str) -> None:
    print(text)
    if settings.telegram_token and settings.telegram_chat_id:
        try:
            from tradebot.telegram_bot import TelegramPanel

            TelegramPanel(settings).send(text)
        except Exception as e:
            print(f"[telegram] не отправлено: {e}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    s = get_settings()

    if brk.is_paused() and not args.dry_run:
        notify(s, "⏸ Бот на паузе — сегодня сделок нет.")
        return

    strategies = all_strategies()
    symbols = sorted({x for st in strategies for x in st.symbols})
    bars = load_bars(symbols, start="2015-01-01", end=None, settings=s, use_cache=False)
    try:
        stable, fg = fetch_stablecoin_supply(), fetch_fear_greed()
    except Exception:
        stable = fg = None
    regime = compute_regime(bars["BTC/USD"]["close"], stable, fg) if "BTC/USD" in bars else None
    prices = {sym: float(df["close"].iloc[-1]) for sym, df in bars.items()}

    broker = None if args.dry_run else brk.AlpacaBroker(s)
    if broker:
        acct = broker.account_summary()
        if daily_loss_breached(acct["last_equity"], acct["equity"], s.risk):
            brk.set_paused(True, "daily loss limit")
            notify(s, "🛑 Дневной лимит убытка −3% достигнут. Бот на паузе.")
            return

    baskets = brk.load_baskets()
    mode = "DRY" if args.dry_run else ("PAPER" if s.paper else "LIVE")
    report = [f"📊 Дневной цикл ({mode}) | режим крипты: {regime.iloc[-1] if regime is not None else 'n/a'}"]
    for st in strategies:
        if hasattr(st, "fear_greed"):
            st.fear_greed = fg
        w = st.generate(bars, regime)
        target = {k: float(v) for k, v in w.iloc[-1].items() if v > 0}
        baskets.setdefault(st.id, {"cash": s.budget(st.id), "qty": {}})
        value = brk.basket_value(baskets[st.id], prices)
        if brk.update_basket_drawdown(baskets, st.id, value, s.risk.basket_max_drawdown):
            notify(s, f"⛔ {st.name}: {baskets[st.id]['paused']}. Корзина продаётся в кэш и встаёт "
                      f"на паузу. Перезапуск после разбора: /resume_basket {st.id}")
        if brk.is_basket_paused(baskets, st.id):
            target = {}  # paused basket: only exits (to cash), no new trades
        orders = brk.plan_rebalance(st.id, target, prices, s.budget(st.id), baskets)
        status = " ⏸ НА ПАУЗЕ" if brk.is_basket_paused(baskets, st.id) else ""
        report.append(f"\n{st.name}{status}: корзина ${value:,.2f}, цель {target or 'кэш'}")
        for o in orders:
            oid = ""
            if broker:
                try:
                    oid = broker.submit(o)
                    brk.apply_fill(baskets, o, o.est_price, o.qty)  # TODO: reconcile real fills
                except Exception as e:
                    report.append(f"  ⚠️ {o.side} {o.symbol}: ошибка {e}")
                    continue
            log_trade(mode, st.id, o.symbol, o.side, o.qty, o.est_price, oid, "rebalance")
            report.append(f"  {o.side.upper()} {o.symbol} ~${o.notional:,.2f}")
    if broker:
        brk.save_baskets(baskets)
    notify(s, "\n".join(report))


if __name__ == "__main__":
    main()
