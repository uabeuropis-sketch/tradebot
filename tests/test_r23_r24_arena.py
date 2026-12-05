"""05.12 вечернее совещание 04.12: Р-23 (стоп ноги пар от хода монеты) и Р-24 (шорт монеты сильнее BTC на 20%+ ×0,5)
— двойники арены."""
from tradebot.crypto.arena import ARENA_BOTS, ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.market import Bar

T0 = 1_796_000_400


def _bars(px0: float, px1: float, n: int = 60) -> list:
    out = []
    for i in range(n):
        p = px0 if i < n - 24 else px0 + (px1 - px0) * (i - (n - 25)) / 24
        out.append(Bar(T0 + i * 3600, p, p * 1.002, p * 0.998, p))
    return out


def _eng(tmp, bot, eth_end):
    e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], grid_coins=["BTC", "ETH"],
                                 state_dir=tmp), persist=False, bots=[bot])
    e.seed_history("BTC", _bars(60_000.0, 60_000.0))
    e.seed_history("ETH", _bars(3000.0, eth_end))
    e.prices, e.now = {"BTC": 60_000.0, "ETH": eth_end}, T0 + 59 * 3600
    e.day_start_equity = e.account.equity(e.prices)
    return e


def test_r24_halves_short_of_coin_far_stronger_than_btc(tmp_path):
    for end, half in ((3750.0, True), (3150.0, False)):            # +25% против BTC 0% — ×0,5; +5% — как есть
        e = _eng(tmp_path / str(end), "grid_r24", end)
        q = -300 / end
        e.brain.review("grid_r24", "ETH", q, end, True, "тест")
        r = next((x for x in reversed(list(e.brain.recent)) if x[1] == "grid_r24"), None)
        text = " ".join(str(x) for x in r) if r else ""
        assert ("Р-24" in text) == half, text


def test_r24_never_touches_longs(tmp_path):
    e = _eng(tmp_path, "grid_r24", 3750.0)
    e.brain.review("grid_r24", "ETH", 300 / 3750.0, 3750.0, True, "тест")
    r = next((x for x in reversed(list(e.brain.recent)) if x[1] == "grid_r24"), None)
    assert "Р-24" not in " ".join(str(x) for x in r or ())


def test_r23_pairs_stop_follows_coin_range():
    b = ARENA_BOTS["pairs_atr"](["BTC", "ETH"])
    b.rng = {"ETH": 0.02, "BTC": 0.004}
    assert abs(b.dist("ETH") - 0.12) < 1e-9                         # бешеная монета — стоп шире
    assert b.dist("BTC") == 0.03                                     # спокойная — не ближе 3%
    b.rng["ETH"] = 0.05
    assert b.dist("ETH") == 0.15                                     # потолок 15%
    base = ARENA_BOTS["pairs"](["BTC", "ETH"])
    base.rng = {"ETH": 0.02}
    assert base.dist("ETH") == base.stop                             # у контроля прежние 6%
    # тот же риск: шире стоп — меньше нога
    legs_w = b._legs({"ETH": 1, "BTC": -1}, 10_000.0, 1)
    b.rng = {"ETH": 0.005, "BTC": 0.004}
    legs_n = b._legs({"ETH": 1, "BTC": -1}, 10_000.0, 1)
    assert legs_w["ETH"] <= legs_n["ETH"]
