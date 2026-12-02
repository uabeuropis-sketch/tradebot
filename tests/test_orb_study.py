"""Р-10: проверка пробоя утра с подтверждением на синтетических минутных свечах."""
from datetime import datetime

from tradebot.stocks import orb_study as o


def _day(path, base=100.0):
    """path: список (минута, цена закрытия); свечи с узким разбросом вокруг закрытия."""
    out = []
    for m, c in path:
        out.append((m, c, c + 0.01, c - 0.01, c))
    return out


def _range_then(after):
    rng = [(o.OPEN + i, 100.0 + (0.1 if i % 2 else -0.1)) for i in range(o.OR_MIN)]   # диапазон ~99.89–100.11
    return _day(rng + after)


def test_false_breakout_base_loses_confirm_skips():
    m0 = o.OPEN + o.OR_MIN
    # вышли вверх на 1 минуту и сразу вниз под диапазон — классический ложный пробой
    after = [(m0, 100.2)] + [(m0 + i, 99.8) for i in range(1, 60)]
    day = _range_then(after)
    assert o.simulate_day(day, "base") < 0
    assert o.simulate_day(day, "confirm15") is None or o.simulate_day(day, "confirm15") > o.simulate_day(day, "base")


def test_real_breakout_all_variants_win():
    m0 = o.OPEN + o.OR_MIN
    after = [(m0 + i, 100.2 + i * 0.02) for i in range(0, 300)] + [(o.FLAT, 106.0)]
    day = _range_then(after)
    for v in o.VARIANTS:
        r = o.simulate_day(day, v)
        assert r is not None and r > 0, v


def test_study_and_markdown():
    m0 = o.OPEN + o.OR_MIN
    after = [(m0 + i, 100.2 + i * 0.02) for i in range(0, 300)]
    ts0 = datetime(2026, 11, 30, 0, 0, tzinfo=o.NY).timestamp()
    bars = [(ts0 + m * 60, c, h, low, c) for m, _o, h, low, c in _range_then(after)]
    res = o.study({"SPY": bars})
    assert res["SPY"]["base"]["trades"] == 1
    md = o.markdown(res, "2026-12-02", "синтетика")
    assert "confirm15" in md and "SPY" in md
