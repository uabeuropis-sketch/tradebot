import json
from types import SimpleNamespace

from tradebot.crypto import booktilt
from tradebot.crypto.paper import Sleeve


def snap(t, pnl, eq=1000.0, n=None):
    return {"t": t, "pnl": pnl, "eq": {b: eq for b in pnl}, "n": n or {b: 0 for b in pnl}}


def test_multipliers_reward_winner_and_cut_loser():
    s = [snap(0, {"grid": 0, "trend": 0}, n={"grid": 0, "trend": 0}),
         snap(72 * 3600, {"grid": 50, "trend": -30}, n={"grid": 5, "trend": 40})]
    m, why = booktilt.multipliers(s)
    assert m["grid"] == 1.25                       # +5% → ×1,25
    assert m["trend"] == 0.5                       # −3% на 40 сделках → Д-3 вдвое
    assert "Д-3" in why["trend"]


def test_reset_jump_ignored():
    s = [snap(0, {"grid": 0}), snap(3600, {"grid": -900})]
    assert booktilt.multipliers(s)[0] == {}


def test_tilt_keeps_sum_floor_cap_and_zero():
    w = {"grid": 0.4, "trend": 0.45, "breakout": 0.15, "ladder": 0.0, "sch_x": 0.2}
    out = booktilt.tilt(w, {"grid": 1.5, "trend": 1.5, "breakout": 0.5})
    core = {b: v for b, v in out.items() if not b.startswith("sch_")}
    assert abs(sum(core.values()) - 1.0) < 1e-9
    assert out["ladder"] == 0.0 and out["sch_x"] == 0.2
    assert all(v <= 0.5 + 1e-9 for v in core.values())
    assert out["breakout"] >= 0.05 - 1e-9
    assert out["breakout"] < 0.15


def test_apply_only_when_on(monkeypatch):
    booktilt._STATE["mult"] = {"grid": 1.5, "trend": 0.5}
    w = {"grid": 0.5, "trend": 0.5}
    monkeypatch.setenv("BOOK_PERF", "shadow")
    assert booktilt.apply(w) == w
    monkeypatch.setenv("BOOK_PERF", "on")
    out = booktilt.apply(w)
    assert out["grid"] == 0.5 and out["trend"] == 0.5   # потолок 50% держит при двух стратегиях
    booktilt._STATE["mult"] = {}


def test_hour_writes_shadow(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOK_PERF", "shadow")
    from tradebot.crypto import regime_book
    monkeypatch.setattr(regime_book, "main_key", lambda e: "up")
    monkeypatch.setattr(regime_book, "main_weights", lambda k, e=None: {"grid": 0.5, "trend": 0.5})
    sl = {"grid": Sleeve(capital=1000.0), "trend": Sleeve(capital=1000.0)}
    e = SimpleNamespace(arena_names=None, persist=True, cfg=SimpleNamespace(state_dir=tmp_path),
                        account=SimpleNamespace(sleeves=sl), prices={}, now=0)
    booktilt.hour(e)
    sl["grid"].realized = 40.0
    sl["grid"].wins = 3
    e.now = 3600
    txt = booktilt.hour(e)
    d = json.loads((tmp_path / "book_perf.json").read_text())
    assert d["shadow"]["hours"] == 1 and d["shadow"]["trades"] == 3
    assert d["last"]["tilt"]["grid"] >= d["last"]["tilt"]["trend"]
    assert "Двойник" in txt


def test_snapshot_uses_honest_measure_equal_to_equity():
    """03.12: снимок считает тем же honest.row, что конвейер и комитет; совпадает с equity − capital."""
    from tradebot.crypto.paper import Position
    s = Sleeve(capital=1000.0, realized=30.0, fees=2.0, funding=1.0)
    s.positions["BTC"] = Position(qty=0.01, avg=50000.0)
    snap = booktilt.snapshot({"trend": s}, {"BTC": 51000.0}, 0.0)
    assert snap["pnl"]["trend"] == round(s.equity({"BTC": 51000.0}) - s.capital, 2) == 37.0
