"""Б-3 (03.12): паритет риска как у CTA — размер обратно пропорционален дневной волатильности монеты."""
import math

from tradebot.crypto.market import Bar
from tradebot.crypto.strategies import BreakoutBot, TrendBot


def _hist(vol: float, n: int = 400, t0: int = 0):
    out, px = [], 100.0
    for i in range(n):
        px *= math.exp(vol if i % 2 else -vol)          # пила с заданным часовым ходом
        out.append(Bar(t0 + i * 3600, px, px * 1.001, px * 0.999, px))
    return out


def test_calm_coin_bigger_wild_coin_smaller():
    b = TrendBot(["A", "B", "C"])
    b.vol_parity = 2.0
    for c, v in (("A", 0.002), ("B", 0.004), ("C", 0.008)):
        b._vp_update(c, _hist(v))
    ka, why = b._vp("A")
    kb, _ = b._vp("B")
    kc, _ = b._vp("C")
    assert ka > 1.0 > kc and abs(kb - 1.0) < 0.05
    assert ka <= 2.0 and kc >= 0.5
    assert "паритет риска" in why


def test_off_by_default_main_unchanged():
    b = BreakoutBot(["A", "B"])
    b._vp_update("A", _hist(0.002))
    b._vp_update("B", _hist(0.008))
    assert b._vp("A") == (1.0, "") and "vp_vol" not in b.st["A"]


def test_bounds():
    b = BreakoutBot(["A", "B", "C"])
    b.vol_parity = 2.0
    for c, v in (("A", 0.0001), ("B", 0.004), ("C", 0.5)):
        b._vp_update(c, _hist(v))
    assert b._vp("A")[0] == 2.0 and b._vp("C")[0] == 0.5


def test_arena_copies_and_twin_registered():
    from tradebot.crypto import arena, twins
    for n in ("trend_vp", "breakout_vp"):
        bot = arena.ARENA_BOTS[n](["BTC", "ETH"])
        assert bot.vol_parity == 2.0 and bot.name == n
    assert twins.VARIANTS["VP"][1]["only"] == ["trend", "breakout"]


def test_fast_vol_takes_bigger_window():
    b = TrendBot(["A", "B"])
    b.vol_parity, b.vp_fast = 2.0, True
    h = _hist(0.002, 400) [:-72] + _hist(0.02, 72, t0=328 * 3600)   # тихо 2 недели, взрыв за 3 дня
    b._vp_update("A", h)
    slow = TrendBot(["A"])
    slow.vol_parity = 2.0
    slow._vp_update("A", h)
    assert b.st["A"]["vp_vol"] > slow.st["A"]["vp_vol"]


def test_breakout_risk_by_stop_distance():
    from types import SimpleNamespace
    b = BreakoutBot(["A"])
    b.risk_stop = 0.01
    sl = SimpleNamespace(equity=lambda prices: 1000.0)
    ctx = SimpleNamespace(account=SimpleNamespace(sleeves={"breakout": sl}), prices={}, mult=1.0)
    usd, why = b._risk_usd(ctx, 100.0, 95.0, 300.0)      # стоп 5% → риск $10 → $200
    assert abs(usd - 200.0) < 1e-9 and "черепах" in why
    assert b._risk_usd(ctx, 100.0, 99.5, 300.0)[0] == 600.0   # тесный стоп — не больше двойного обычного
    b.risk_stop = 0.0
    assert b._risk_usd(ctx, 100.0, 95.0, 300.0) == (300.0, "")


def test_new_arena_copies():
    from tradebot.crypto import arena
    t = arena.ARENA_BOTS["trend_vpf"](["BTC", "ETH"])
    bo = arena.ARENA_BOTS["breakout_risk"](["BTC", "ETH"])
    assert t.vp_fast and t.vol_parity == 2.0 and bo.risk_stop == 0.01
    c = arena.ARENA_BOTS["trend_vpc"](["BTC", "ETH"])
    assert c.vp_fast and c.corr_units == 2.0
