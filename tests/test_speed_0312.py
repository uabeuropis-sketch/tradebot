"""03.12 «модель за секунды»: кэши и чтение с конца дают тот же ответ, что прежний полный пересчёт."""
import csv
from collections import deque
from types import SimpleNamespace

from tradebot.crypto import center_pack
from tradebot.crypto.engine import Engine
from tradebot.crypto.paper import PaperAccount, Position, Sleeve


def _acct():
    a = PaperAccount({"a": 1000.0, "b": 2000.0}, 0.0002, 0.0005, 0.0)
    a.fill("a", "BTC", 0.01, 50000.0, True, "вход")
    a.fill("b", "ETH", -1.0, 3000.0, True, "вход")
    return a


def _full(a, prices):
    return sum(s.capital + s.realized - s.fees - s.funding
               + sum(p.qty * (prices[c] - p.avg) for c, p in s.positions.items() if p.qty and c in prices)
               for s in a.sleeves.values())


def test_equity_memo_follows_every_change():
    a = _acct()
    prices = {"BTC": 51000.0, "ETH": 2900.0}
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9
    prices["BTC"] = 49000.0                                  # цена сдвинулась
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9
    a.sleeves["a"].funding += 5.0                            # прямая правка рукава мимо fill (арена так делает)
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9
    a.sleeves["a"].positions["BTC"].qty = 0.02               # прямая правка позиции (учебные тревоги)
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9
    a.sleeves["c"] = Sleeve(500.0)                            # новый рукав
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9
    a.sleeves["c"].positions["SOL"] = Position(2.0, 100.0)
    prices["SOL"] = 110.0                                     # новая монета в ценах
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9
    n = sum(abs(p.qty) * prices[c] for s in a.sleeves.values() for c, p in s.positions.items() if p.qty)
    assert abs(a.notional(prices) - n) < 1e-9
    a.close("b", "ETH", 2800.0, "выход")
    assert abs(a.equity(prices) - _full(a, prices)) < 1e-9


def test_pos_read_does_not_replace_position():
    s = Sleeve(100.0)
    p = s.pos("BTC")
    assert s.pos("BTC") is p


def _write(path, rows):
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(Engine.TRADES_HEADER)
        w.writerows(rows)


def test_position_fills_from_memory_match_file(tmp_path):
    from tradebot.crypto import charts
    rows = [
        ["1", "2026-12-03T10:00:00+00:00", "grid", "SOL", "открыта", "лонг", "10", "1", "1", "0", "0", "r", "мозг\nмногострочно"],
        ["2", "2026-12-03T10:05:00+00:00", "grid", "SOL", "добор", "лонг", "10", "1", "1", "0", "0", "r", ""],
        ["3", "2026-12-03T10:06:00+00:00", "trend", "ETH", "закрыта", "лонг", "10", "1", "1", "0", "0", "r", ""],
    ]
    p = tmp_path / "trades.csv"
    _write(p, rows)
    e = Engine.__new__(Engine)
    e.cfg = SimpleNamespace(state_dir=tmp_path)
    assert e._position_fills("grid", "SOL") == charts.position_fills(p, "grid", "SOL")
    assert e._position_fills("trend", "ETH") == charts.position_fills(p, "trend", "ETH")
    assert e._position_fills("x", "Y") == charts.position_fills(p, "x", "Y") == []
    new = ["4", "2026-12-03T10:07:00+00:00", "grid", "SOL", "закрыта", "лонг", "20", "1", "1", "0", "0", "стоп", "выход"]
    with p.open("a", newline="") as fh:                       # так пишет _on_fill: строка в файл и в память
        csv.writer(fh).writerow(new)
    Engine._fills_add(e._fills_idx, dict(zip(Engine.TRADES_HEADER, new)))
    assert e._position_fills("grid", "SOL") == charts.position_fills(p, "grid", "SOL")


def test_center_pack_tail_equals_full_read(tmp_path):
    rows = []
    for i in range(400):
        brain = "строка\nвторая, с запятой" if i % 3 == 0 else "коротко"
        rows.append([("А-" if i % 2 else "") + str(i), f"2026-12-03T{10 + i // 60:02d}:{i % 60:02d}:00+00:00", "grid",
                     "SOL", "добор", "лонг", "10", "1", "1", "0", "0", "r", brain * (1 + i % 5)])
    p = tmp_path / "trades.csv"
    _write(p, rows)
    full = list(deque(csv.DictReader(p.open(newline="")), maxlen=50))
    assert center_pack._tail(p, 50) == full
    assert center_pack._tail(p, 3000) == list(csv.DictReader(p.open(newline="")))
    since = center_pack._ts("2026-12-03T16:00:00+00:00")
    got = [r for r in center_pack._tail(p, since=since) if center_pack._ts(r["time_utc"]) >= since]
    want = [r for r in csv.DictReader(p.open(newline="")) if center_pack._ts(r["time_utc"]) >= since]
    assert got == want and got


def test_directive_apply_saves_at_most_every_30s(tmp_path):
    from tradebot.crypto import directives
    b = directives.Book(tmp_path)
    b.add("основной", "*", "*", "half", "2", "проверка скорости записи", 0)
    saves = []
    orig = b.save
    b.save = lambda: (saves.append(1), orig())
    for _ in range(50):
        b.apply(10, "grid", "SOL", 1.0, False)
    assert len(saves) <= 1


def test_rejected_repeat_skips_full_advisor_but_keeps_verdict(tmp_path, monkeypatch):
    """Отклонённая заявка, по которой в этот час справка уже записана, не гоняет обучение и спор отделов заново."""
    from tests.test_advisor import _engine
    e = _engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name == "ladder")
    coin = bot.coins[0]
    px = e.prices[coin]
    e.paused = "тест: пауза"                                   # любая жёсткая причина отказа
    calls = []
    from tradebot.crypto import advisor
    orig = advisor.Advisor.learning
    monkeypatch.setattr(advisor.Advisor, "learning", lambda self, *a: (calls.append(a), orig(self, *a))[1])
    assert e.brain.review("ladder", coin, 50 / px, px, True, "тест") == 0
    assert len(calls) == 1                                    # первый раз — полный разбор и запись в досье
    for _ in range(5):
        assert e.brain.review("ladder", coin, 50 / px, px, True, "тест") == 0
    assert len(calls) == 1                                    # повторы в тот же час — без пересчёта, отказ тот же
    e.now += 3601
    e.brain.review("ladder", coin, 50 / px, px, True, "тест")
    assert len(calls) == 2                                    # через час — снова полный разбор


def test_slow_cycle_is_broken_down_by_stage(tmp_path):
    """04.12: цикл > 5 с раскладывается по этапам — виден виновник задержки без доступа к серверу."""
    from tradebot.crypto import speed
    t = 1_000_000.0
    d = speed.note(tmp_path, t, [("цены", t + 0.2), ("арена", t + 0.4), ("надзор", t + 8.4)])
    assert d["slow"][-1]["parts"] == {"надзор": 8.0} and d["slow_top_24h"] == {"надзор": 8.0}
    d = speed.note(tmp_path, t + 5, [("цены", t + 5.1), ("надзор", t + 5.3)])
    assert len(d["slow"]) == 1
