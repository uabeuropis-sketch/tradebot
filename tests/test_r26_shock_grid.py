"""05.12 Р-26 (брифинг 5.12): копия сетки grid_shock50 в шоке у BTC торгует неспокойную монету размером ×0,5,
а не стоит; контроль grid_same на той же монете по-прежнему стоит."""
from tradebot.crypto import regime_book
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.market import Bar

T0 = 1_796_000_400


def _eng(tmp, monkeypatch, fuse=""):
    e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], grid_coins=["BTC", "ETH"],
                                 state_dir=tmp), persist=False, bots=["grid_shock50", "grid_same"])
    for c, p in (("BTC", 60_000.0), ("ETH", 3000.0)):
        e.seed_history(c, [Bar(T0 + i * 3600, p, p * 1.002, p * 0.998, p) for i in range(60)])
    e.prices, e.now = {"BTC": 60_000.0, "ETH": 3000.0}, T0 + 59 * 3600
    e.day_start_equity = e.account.equity(e.prices)
    monkeypatch.setattr(regime_book, "regime_for", lambda e_, c=None, hist=None: "shock")
    monkeypatch.setattr(regime_book, "calm_why", lambda e_, c, v=None: "свой ход 4.0 диапазона за сутки")
    monkeypatch.setattr(regime_book, "shock_fuse", lambda e_: fuse)
    monkeypatch.setenv("BRAIN_PLAN", "off")
    return e


def test_shock_copy_trades_half_control_stands(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    assert regime_book.refuse(e, "grid_shock50", "ETH", -0.1) == ""
    assert regime_book.refuse(e, "grid_same", "ETH", -0.1).startswith("шок у BTC: ETH")
    e.brain.review("grid_shock50", "ETH", -0.1, 3000.0, True, "тест")
    r = next((x for x in reversed(list(e.brain.recent)) if x[1] == "grid_shock50"), None)
    assert "Р-26" in " ".join(str(x) for x in r or ())


def test_shock_fuse_still_stops_the_copy(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, fuse="предохранитель режима: сетка в шоке −0,40% счёта")
    assert "предохранитель" in regime_book.refuse(e, "grid_shock50", "ETH", -0.1)


def test_main_grid_in_shock_trades_half_not_refused(tmp_path, monkeypatch):
    """05.12 09:45 NY (Станислав: «шок — тоже рынок»): Р-26 в ядре — сетка основного на неспокойной монете в шоке
    не стоит, а входит ×0,5; GRID_SHOCK_HALF_MAIN=off возвращает запрет."""
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = Engine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC", "ETH"], grid_coins=["BTC", "ETH"],
                            state_dir=tmp_path), persist=False)
    for c, p in (("BTC", 60_000.0), ("ETH", 3000.0)):
        e.seed_history(c, [Bar(T0 + i * 3600, p, p * 1.002, p * 0.998, p) for i in range(60)])
    e.prices, e.now = {"BTC": 60_000.0, "ETH": 3000.0}, T0 + 59 * 3600
    monkeypatch.setattr(regime_book, "regime_for", lambda e_, c=None, hist=None: "shock")
    monkeypatch.setattr(regime_book, "calm_why", lambda e_, c, v=None: "свой ход 4.0 диапазона за сутки")
    monkeypatch.setattr(regime_book, "shock_fuse", lambda e_: "")
    grid = next(b for b in e.bots if b.name == "grid")
    assert regime_book.shock_half(e, grid)
    assert not regime_book.refuse(e, "grid", "ETH", -0.1).startswith("шок у BTC")
    monkeypatch.setenv("BRAIN_PLAN", "off")
    q, verdict, why = e.brain._check_open("grid", "ETH", -0.1, 3000.0, False)
    assert q != 0 and abs(q) <= 0.025 + 1e-9, (q, verdict, why)          # 05.12 12:15 NY: в ядре ×0,25 (история −0,48%/мес на ×0,5)
    monkeypatch.setenv("GRID_SHOCK_HALF_MAIN", "off")
    assert not regime_book.shock_half(e, grid)
