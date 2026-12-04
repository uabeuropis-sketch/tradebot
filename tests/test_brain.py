"""Мозг: проверки новых входов (Brain._check_open)."""
from tradebot.crypto.config import CryptoConfig


def test_r20_arena_crowd_cap_two_copies_per_coin_side_per_hour(tmp_path, monkeypatch):
    """Р-20 (совещание 03.12): пять копий арены шортили ETH одной ставкой (−$525 на золотом стопе)."""
    from tradebot.crypto.arena import ArenaEngine
    e = ArenaEngine(CryptoConfig(state_dir=tmp_path), persist=False, bots=["trend_part", "pyramid", "pyramid_trail",
                                                                           "orig_breakout", "ladder_same"])
    e.now = 1_764_000_000
    b = e.brain
    log = b.__dict__.setdefault("crowd_log", {})
    log[("ETH", -1)] = {"trend_part": e.now - 600, "pyramid": e.now - 300}
    assert "Р-20" in b.crowd_cap("pyramid_trail", "ETH", -1.0)            # третья копия за час — нет
    assert b.crowd_cap("pyramid_trail", "ETH", 1.0) == ""                 # другая сторона — можно
    assert b.crowd_cap("pyramid_trail", "SOL", -1.0) == ""                # другая монета — можно
    assert b.crowd_cap("orig_breakout", "ETH", -1.0) == ""                # контроль — мерило, не ограничиваем
    assert b.crowd_cap("ladder_same", "ETH", -1.0) == ""                  # лесенки и сетки — по устройству во многих монетах
    e.now += 3600
    assert b.crowd_cap("pyramid_trail", "ETH", -1.0) == ""                # час прошёл
    monkeypatch.setenv("ARENA_CROWD_MAX", "0")
    log[("ETH", -1)] = {"trend_part": e.now, "pyramid": e.now}
    assert b.crowd_cap("pyramid_trail", "ETH", -1.0) == ""                # выключатель
