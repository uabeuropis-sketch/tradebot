"""02.12 замок прибыли: пока растёт — держим; отдали треть пика или разворот — фиксируем в плюс после комиссий."""
from types import SimpleNamespace as B

from tradebot.crypto import directives
from tradebot.crypto.pilot import LOCK_GIVE, lock_check


def bar(h, l, c):
    return B(t=0, open=c, high=h, low=l, close=c)


def plan(side=1, atr=1.0):
    return {"side": side, "atr": atr}


TK = 0.0006


def test_holds_while_profit_grows():
    p = plan()
    for c in (100.5, 101, 101.5, 102, 102.5):
        assert lock_check(p, 10, 100, bar(c, c - 0.1, c), TK) is None
    assert p["lk_armed"]


def test_fixes_after_giveback():
    p = plan()
    lock_check(p, 10, 100, bar(102, 101.9, 102), TK)
    r = lock_check(p, 10, 100, bar(102, 101.2, 101.2), TK)   # отдали ~40% чистой прибыли
    assert r and r[0] == "замок прибыли" and "после комиссий" in r[1]


def test_minute_noise_is_held():
    p = plan(atr=2.0)                                        # откат 0,2 при диапазоне 2 — шум
    lock_check(p, 10, 100, bar(101.5, 101.4, 101.5), TK)
    assert lock_check(p, 10, 100, bar(101.5, 101.3, 101.3), TK) is None


def test_not_armed_below_fees():
    p = plan(atr=0.05)                                       # +0,1% — меньше двух комиссий туда-обратно
    lock_check(p, 10, 100, bar(100.1, 100.0, 100.1), TK)
    assert lock_check(p, 10, 100, bar(100.1, 100.0, 100.02), TK) is None
    assert not p.get("lk_armed")


def test_never_exits_into_minus_after_fees():
    p = plan()
    lock_check(p, 10, 100, bar(102, 101.9, 102), TK)
    assert lock_check(p, 10, 100, bar(102, 100.05, 100.05), TK) is None   # плюс съеден — дело безубытка и стопа


def test_reversal_fixes_from_half_threshold():
    p = plan(atr=0.5)
    lock_check(p, 10, 100, bar(102, 101.9, 102), TK)
    for c in (101.85, 101.7):
        assert lock_check(p, 10, 100, bar(102, c, c), TK) is None
    r = lock_check(p, 10, 100, bar(101.7, 101.55, 101.55), TK)   # 3 мин подряд вниз, отдали ~23% < 35%
    assert r and "разворот" in r[1]


def test_short_side():
    p = plan(side=-1)
    lock_check(p, 10, 100, bar(98.1, 98, 98), TK)
    assert lock_check(p, 10, 100, bar(98.8, 98, 98.8), TK)


def test_brain_threshold_from_directive(tmp_path):
    p = plan()
    lock_check(p, 10, 100, bar(102, 101.9, 102), TK)
    c = bar(102, 101.5, 101.5)                               # отдали ~26%: меньше 35%, больше 20%
    assert lock_check(dict(p), 10, 100, c, TK) is None
    assert lock_check(dict(p), 10, 100, c, TK, give=0.2)
    bk = directives.Book(tmp_path)
    assert bk.add("основной", "trend", "SOL", "lock=0.9", "2", "проверка порога вне границ", 0).startswith("❌")
    assert bk.add("основной", "trend", "SOL", "lock=0.2", "2", "вершина коридора, тонкая монета", 0).startswith("🧭")
    assert bk.lock(10, "trend", "SOL") == 0.2 and bk.lock(10, "grid", "SOL") is None
    assert 0.15 <= LOCK_GIVE <= 0.6


def test_add_resets_peak():
    p = plan()
    lock_check(p, 10, 100, bar(102, 101.9, 102), TK)
    lock_check(p, 20, 101, bar(101.2, 101, 101.2), TK)        # долили: новая средняя, пик заново
    assert p["lk_pk"] == 101.2


def test_grid_breadth_flip(monkeypatch):
    from tradebot.crypto.strategies import GridBot
    g = GridBot(["A", "B", "C", "D"])
    mk = lambda r: [B(t=i, open=1, high=1, low=1, close=1 + (r if i == 72 else 0)) for i in range(73)]
    moves = {"A": -0.01, "B": -0.02, "C": -0.05, "D": 0.03}
    monkeypatch.setenv("GRID_BREADTH_FLIP", "off")
    sides = {c: g._range_side(mk(v), c) for c, v in moves.items()}
    sides = {c: g._range_side(mk(v), c) for c, v in moves.items()}
    assert sides["A"] == 1                       # без флага: сильная половина — лонг, даже если падает
    monkeypatch.setenv("GRID_BREADTH_FLIP", "on")
    sides = {c: g._range_side(mk(v), c) for c, v in moves.items()}
    assert sides == {"A": -1, "B": -1, "C": -1, "D": 1}
