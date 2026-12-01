"""1.12 надзор после сделки А-8667: безубыток после хода в плюс (движок) и запрет добора против ширины рынка (мозг)."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar

T0 = 1_796_000_000 - 1_796_000_000 % 3600


def _eng(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    e.hist["SOL"] = [Bar(T0 - (20 - i) * 3600, 100, 101, 99, 100) for i in range(20)]   # часовой диапазон 2
    e.prices = {"SOL": 100.0}
    e.now = T0
    return e


def test_guard_be_closes_at_breakeven_after_gain(tmp_path):
    e = _eng(tmp_path)
    bot = next(b for b in e.bots if b.name == "trend")
    bot.guard_be = 2.0
    e.account.fill("trend", "SOL", 5.0, 100.0, True, "тест: вход")
    e._trail("SOL", Bar(T0, 100, 103, 100, 102.5))          # был в плюсе на 1.5 диапазона — рано
    e._trail("SOL", Bar(T0 + 60, 102.5, 104.5, 102, 104))     # +2.25 диапазона — безубыток включён
    assert e.account.sleeves["trend"].pos("SOL").qty == 5.0
    e._trail("SOL", Bar(T0 + 120, 101, 101, 99.8, 100.1))     # вернулся к входу — закрыто в ноль
    assert e.account.sleeves["trend"].pos("SOL").qty == 0


def test_guard_off_by_default_and_main_env(tmp_path, monkeypatch):
    assert not any(getattr(b, "guard_be", 0) for b in _eng(tmp_path).bots)
    monkeypatch.setenv("MAIN_GUARD_BE_TREND", "2")
    e = _eng(tmp_path)
    assert {b.name: b.guard_be for b in e.bots if b.guard_be} == {"trend": 2.0}


def test_brain_blocks_add_against_market_breadth(tmp_path):
    e = _eng(tmp_path)
    bot = next(b for b in e.bots if b.name == "grid")
    bot.no_add_against = True
    e.account.fill("grid", "SOL", -1.0, 100.0, True, "шорт")
    e.market_turn = lambda upto=0: (1, "BTC и 80% монет растут")
    q, verdict, why = e.brain._check_open("grid", "SOL", -1.0, 100.0, False, maker=True)
    assert q == 0 and "добор против рынка" in why
    q, verdict, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)   # уменьшает — не мешаем
    assert "добор против рынка" not in why
