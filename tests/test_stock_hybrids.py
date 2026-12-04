"""04.12 отдел гибридов: «утро → последние полчаса» на SPY/QQQ (stocks/engine.LastHalfHourBot)."""
from tests.test_stocks import FakeAPI, engine, ts
from tradebot.stocks.engine import LastHalfHourBot, default_bots


def setup(api, pc=100.0, p10=100.5, now_px=100.6):
    for s in ("SPY", "QQQ"):
        api.daily[s] = [(ts(1, 16, 0) - 86400, pc, pc, pc, pc)]
        api.minute[s] = [(ts(1, 9, 59), p10, p10, p10, p10)]
        api.px[s] = now_px
    api.px["QQQ"] = now_px                     # одинаково: берётся первая из равных


def test_enters_with_morning_move_and_flat_before_close():
    api = FakeAPI()
    bot = LastHalfHourBot()
    e = engine(api, [bot])
    setup(api)
    api.now = ts(1, 15, 31)
    e.step()
    p = e.sleeves["last30"].pos
    assert len(p) == 1
    sym, pos = next(iter(p.items()))
    assert pos["qty"] > 0 and pos["stop"] < 100.6               # лонг по ходу утра, стоп ниже цены
    api.now = ts(1, 15, 58)
    e.step()
    assert not e.sleeves["last30"].pos                           # на ночь не держим


def test_no_entry_on_small_or_reversed_move():
    api = FakeAPI()
    e = engine(api, [LastHalfHourBot()])
    setup(api, p10=100.1, now_px=100.1)                          # ход 0,1% < 0,25%
    api.now = ts(1, 15, 31)
    e.step()
    assert not e.sleeves["last30"].pos
    api2 = FakeAPI()
    e2 = engine(api2, [LastHalfHourBot()])
    setup(api2, p10=101.0, now_px=100.3)                         # к 15:30 отыграли больше половины хода
    api2.now = ts(1, 15, 31)
    e2.step()
    assert not e2.sleeves["last30"].pos


def test_short_on_down_morning_and_in_default_bots():
    api = FakeAPI()
    e = engine(api, [LastHalfHourBot()])
    setup(api, p10=99.4, now_px=99.3)
    api.now = ts(1, 15, 31)
    e.step()
    pos = next(iter(e.sleeves["last30"].pos.values()))
    assert pos["qty"] < 0 and pos["stop"] > 99.3                 # у шорта стоп выше цены
    assert any(b.name == "last30" for b in default_bots())
