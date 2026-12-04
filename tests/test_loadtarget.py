"""04.12 таргет загрузки (loadtarget.py): дефицит «ступень − факт» раздаётся множителем капитала тем, кто торгует."""
from tradebot.crypto import drills, loadtarget, pilot


def test_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("LOAD_TARGET", raising=False)
    e = drills._engine(tmp_path, persist=False)
    assert loadtarget.tick(e) == {}
    assert all(getattr(b, "load_k", 1.0) == 1.0 for b in e.bots)


def test_active_bot_gets_multiplier(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_TARGET", "1.0")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.05 / e.prices[coin], avg=e.prices[coin])
    out = loadtarget.tick(e)
    assert out.get(b.name) == 2.0 and b.load_k == 2.0
    assert all(x.load_k == 1.0 for x in e.bots if x.name != b.name and not any(
        p.qty for p in e.account.sleeves[x.name].positions.values()))
    assert loadtarget.k_of(e, b.name) == 2.0
    monkeypatch.setenv("LOAD_K_MAX", "50")
    assert loadtarget.k_max() == loadtarget.K_CEIL


def test_no_multiplier_when_target_met(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_TARGET", "0.01")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.5 / e.prices[coin], avg=e.prices[coin])
    loadtarget.tick(e)
    assert b.load_k == 1.0
