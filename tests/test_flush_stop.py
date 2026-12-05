"""Сторож (05.12, аудитор): стоп выкупа пролива — от волатильности окна, а не фиксированный 1% (в шоке 1% — шум)."""
from types import SimpleNamespace

from tradebot.crypto.arena import FlushBot
from tradebot.crypto.market import Bar


def _run(drop: float):
    bot = FlushBot(["BTC"])
    got = {}
    bot.enter = lambda coin, d, px, stop, take, ctx, why, maker=False, **kw: got.update(d=d, px=px, stop=stop) or True
    sleeve = SimpleNamespace(pos=lambda c: SimpleNamespace(qty=0.0))
    ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"flush": sleeve}), can_open=True, now=0)
    t0 = 1_000_000
    bot.on_bar("BTC", Bar(t0, 100.0, 100.0, 100.0, 100.0), ctx)
    lo = 100.0 * (1 - drop)
    ctx.now = t0 + 1800
    bot.on_bar("BTC", Bar(t0 + 1800, 100.0, 100.0, lo, lo), ctx)
    return got, lo


def test_flush_stop_scales_with_window_range():
    got, lo = _run(0.08)                     # обвал 8% за час: запас ≥ 0,25 × 8% = 2% за дном
    assert got["d"] == 1
    assert lo - got["stop"] >= 0.25 * 8.0 - 1e-9


def test_flush_stop_keeps_one_percent_floor():
    got, lo = _run(0.04)                     # минимальный сигнал: запас не меньше прежнего 1%
    assert abs((lo - got["stop"]) / lo - max(0.01, 0.25 * 4.0 / lo)) < 1e-9
