import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tradebot import broker as brk  # noqa: E402
from tradebot.backtest import run_backtest  # noqa: E402
from tradebot.config import Settings  # noqa: E402
from tradebot.data import synthetic_bars  # noqa: E402
from tradebot.indicators import donchian_high, rsi  # noqa: E402
from tradebot.regime import compute_regime  # noqa: E402
from tradebot.strategies import all_strategies  # noqa: E402

SETTINGS = Settings(alpaca_key="", alpaca_secret="", paper=True, live_confirmed=False)


def _bars():
    syms = sorted({s for st in all_strategies() for s in st.symbols})
    return synthetic_bars(syms, periods=1500)


def test_weights_valid_no_leverage_no_shorts():
    bars = _bars()
    regime = compute_regime(bars["BTC/USD"]["close"])
    for st in all_strategies():
        w = st.generate(bars, regime)
        assert (w >= 0).all().all(), st.name
        assert (w.sum(axis=1) <= 1.0 + 1e-9).all(), st.name


def test_no_lookahead_signal_unchanged_by_future_data():
    bars = _bars()
    cut = {s: df.iloc[:1000] for s, df in bars.items()}
    for st in all_strategies():
        full = st.generate(bars)
        part = st.generate(cut)
        common = part.index[-200:]
        pd.testing.assert_frame_equal(full.loc[common, part.columns], part.loc[common], check_freq=False)


def test_backtest_runs_and_costs_reduce_returns():
    bars = _bars()
    from tradebot.config import CostConfig

    st = all_strategies()[1]
    free = Settings(paper=True, costs=CostConfig(stock_cost_bps=0.0, crypto_cost_bps=0.0))
    r = run_backtest(st, bars, SETTINGS, basket_stop=False)
    r0 = run_backtest(st, bars, free, basket_stop=False)
    assert np.isfinite(r.equity.iloc[-1])
    assert {"CAGR", "MaxDD", "Trades"} <= set(r.stats)
    assert r.equity.iloc[-1] <= r0.equity.iloc[-1]


def test_basket_stop_caps_drawdown_roughly():
    bars = _bars()
    for st in all_strategies():
        r = run_backtest(st, bars, SETTINGS, basket_stop=True)
        dd = (r.equity / r.equity.cummax() - 1).min()
        assert dd > -0.40, (st.name, dd)  # one bad day can overshoot -15%, but not wildly


def test_live_trading_needs_two_flags():
    assert not Settings(paper=False, live_confirmed=False).live_trading_allowed
    assert not Settings(paper=True, live_confirmed=True).live_trading_allowed
    assert Settings(paper=False, live_confirmed=True).live_trading_allowed


def test_plan_rebalance_and_fills():
    baskets = {}
    orders = brk.plan_rebalance("s1", {"SPY": 0.5}, {"SPY": 500.0}, 1000.0, baskets)
    assert len(orders) == 1 and orders[0].side == "buy"
    assert abs(orders[0].notional - 500.0) < 1e-6
    brk.apply_fill(baskets, orders[0], 500.0, orders[0].qty)
    assert abs(brk.basket_value(baskets["s1"], {"SPY": 500.0}) - 1000.0) < 1e-6
    orders = brk.plan_rebalance("s1", {}, {"SPY": 550.0}, 1000.0, baskets)
    assert orders[0].side == "sell"


def test_indicators_sane():
    s = pd.Series(np.linspace(1, 100, 100))
    assert rsi(s, 2).iloc[-1] == 100.0
    assert donchian_high(s, 5).iloc[-1] == s.iloc[-2]


def test_backtest_basket_pause_and_resume():
    from tradebot.config import RiskConfig
    from tradebot.risk import apply_basket_stop

    idx = pd.bdate_range("2020-01-01", periods=60)
    rets = pd.DataFrame({"X": [0.0] * 5 + [-0.20] + [0.01] * 54}, index=idx)
    w = pd.DataFrame({"X": 1.0}, index=idx)
    never, stop = apply_basket_stop(w, rets, RiskConfig(), 0.0, resume_after=None)
    assert stop == idx[5] and (never.loc[idx[5]:] == 0).all().all()
    resumed, stop2 = apply_basket_stop(w, rets, RiskConfig(), 0.0, resume_after=10)
    assert stop2 == idx[5]
    assert (resumed.loc[idx[5]:idx[15]] == 0).all().all()
    assert (resumed.loc[idx[16]:] == 1).all().all()


def test_live_basket_drawdown_pause_and_manual_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(brk, "STATE_DIR", tmp_path)
    monkeypatch.setattr(brk, "BASKETS_FILE", tmp_path / "baskets.json")
    baskets = {"s1": {"cash": 1000.0, "qty": {}}}
    assert not brk.update_basket_drawdown(baskets, "s1", 1000.0, 0.15)
    assert not brk.update_basket_drawdown(baskets, "s1", 1100.0, 0.15)
    assert brk.update_basket_drawdown(baskets, "s1", 930.0, 0.15)  # -15.5% from 1100
    assert brk.is_basket_paused(baskets, "s1")
    assert not brk.update_basket_drawdown(baskets, "s1", 800.0, 0.15)  # stays paused, no repeat alert
    brk.save_baskets(baskets)
    assert "снова работает" in brk.resume_basket("s1")
    b = brk.load_baskets()
    assert not brk.is_basket_paused(b, "s1")
    assert not brk.update_basket_drawdown(b, "s1", 800.0, 0.15)
    assert b["s1"]["peak"] == 800.0  # drawdown counted from the restart
