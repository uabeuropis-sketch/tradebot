"""04.12 вечерний разбор: копия trend_brain_calm не входит, когда ATR часа монеты выше 1,2% (гипотеза ученика)."""
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.market import Bar

T0 = 1_796_000_400


def _bars(rng: float, n: int = 60, px: float = 3000.0) -> list:
    return [Bar(T0 + i * 3600, px, px * (1 + rng / 2), px * (1 - rng / 2), px) for i in range(n)]


def _why(e, bot):
    return next((r for r in reversed(list(e.brain.recent)) if r[1] == bot), None)


def test_calm_copy_refuses_entry_in_wild_hour_only(tmp_path):
    for rng, blocked in ((0.03, True), (0.004, False)):
        e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], state_dir=tmp_path / str(rng)),
                        persist=False, bots=["trend_brain_calm"])
        assert next(b for b in e.bots if b.name == "trend_brain_calm").calm_atr == 0.012
        for c, p in (("BTC", 60_000.0), ("ETH", 3000.0)):
            e.seed_history(c, _bars(rng, px=p))
        e.prices = {"BTC": 60_000.0, "ETH": 3000.0}
        e.now = T0 + 60 * 3600
        e.day_start_equity = e.account.equity(e.prices)
        got = e.brain.review("trend_brain_calm", "ETH", 100 / 3000.0, 3000.0, True, "тест")
        r = _why(e, "trend_brain_calm")
        text = " ".join(str(x) for x in r) if r else ""
        if blocked:
            assert got == 0 and "спокойный рынок" in text
        else:
            assert "спокойный рынок" not in text
