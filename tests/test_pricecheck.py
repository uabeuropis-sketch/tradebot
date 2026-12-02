from tradebot.crypto.market import Bar
from tradebot.crypto.pricecheck import Checker


def test_normal_bars_pass():
    c = Checker(fetch=lambda: {})
    assert c.check("SOL", Bar(0, 100, 101, 99, 100), 0)[0]
    b, note = c.check("SOL", Bar(60, 100, 102, 99, 101), 0)
    assert b and not note


def test_unconfirmed_jump_is_held_then_accepted_if_persists():
    c = Checker(fetch=lambda: {"BNB": 600.0})
    c.check("BNB", Bar(0, 600, 601, 599, 600), 0)
    for i in range(3):
        b, note = c.check("BNB", Bar(60 * (i + 1), 600, 2400, 600, 2330), 100 * i)
        assert b is None and "не подтверждён" in note
    b, note = c.check("BNB", Bar(300, 2330, 2400, 2300, 2330), 500)
    assert b and "держится" in note


def test_confirmed_jump_passes_and_alias():
    c = Checker(fetch=lambda: {"kPEPE": 0.013})
    c.check("PEPE", Bar(0, 1e-5, 1e-5, 1e-5, 1e-5), 0)
    b, note = c.check("PEPE", Bar(60, 1e-5, 1.3e-5, 1e-5, 1.3e-5), 0)
    assert b and "подтверждён" in note


def test_bad_wick_clipped():
    c = Checker(fetch=lambda: {})
    c.check("SOL", Bar(0, 100, 100, 100, 100), 0)
    b, note = c.check("SOL", Bar(60, 100, 101, 40, 100.5), 0)
    assert b.low == 100 and b.high == 100.5 and "обрезан" in note


def test_source_down_holds():
    def boom():
        raise OSError("down")
    c = Checker(fetch=boom)
    c.check("SOL", Bar(0, 100, 100, 100, 100), 0)
    assert c.check("SOL", Bar(60, 100, 160, 100, 160), 0)[0] is None
