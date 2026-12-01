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


def test_side_ban_after_proven_losses_against_market(tmp_path):
    """01.12 (тень dca24: 9 шортов подряд в убыток на растущем рынке): мозг выключает проигрывающую сторону бота,
    пока рынок против неё; вторая сторона и выходы работают."""
    from types import SimpleNamespace

    from tradebot.crypto.oversight import Oversight
    now = T0
    rows = [{"bot": "dca24", "coin": "ARB", "action": "закрыта", "side": "шорт",
             "time_utc": __import__("datetime").datetime.fromtimestamp(now - 3600 * (i + 1),
                                                                      __import__("datetime").timezone.utc).isoformat(),
             "result_usd": str(-10 if i < 6 else 5)} for i in range(8)]
    eng = SimpleNamespace(market_turn=lambda upto=0: (1, "BTC и 70% монет растут"), names={})
    ov = Oversight(tmp_path)
    msg = ov._side_ban(eng, "арена", rows, now)
    assert msg and "шорты" in msg[0] and eng.side_ban["dca24"][0] == -1
    assert not ov._side_ban(eng, "арена", rows, now + 300)          # повтор — без нового сообщения
    eng2 = SimpleNamespace(market_turn=lambda upto=0: (-1, "падают"), names={})
    assert not ov._side_ban(eng2, "арена", rows, now)                 # рынок за шорты — не выключаем

    e = _eng(tmp_path)
    e.side_ban = {"grid": (-1, T0 + 3600, "тест")}
    e.market_turn = lambda upto=0: (1, "BTC и 80% монет растут")
    q, verdict, why = e.brain._check_open("grid", "SOL", -1.0, 100.0, False, maker=True)
    assert q == 0 and "выключена мозгом" in why
    q, verdict, why = e.brain._check_open("grid", "SOL", 1.0, 100.0, False, maker=True)
    assert "выключена мозгом" not in why


def test_no_chase_blocks_entry_after_big_run(tmp_path):
    """01.12: копия «не догонять» не входит в лонг, если монета за сутки уже прошла ≥3 часовых диапазона вверх."""
    e = _eng(tmp_path)
    e.hist["SOL"] = [Bar(T0 - (30 - i) * 3600, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(30)]   # +24 за сутки, ATR≈2
    bot = next(b for b in e.bots if b.name == "trend")
    bot.no_chase_atr = 3.0
    q, _, why = e.brain._check_open("trend", "SOL", 1.0, 129.0, False, maker=True)
    assert q == 0 and "не догоняю" in why
    q, _, why = e.brain._check_open("trend", "SOL", -1.0, 129.0, False, maker=True)
    assert "не догоняю" not in why                                      # шорт после роста — не «догоняем»
