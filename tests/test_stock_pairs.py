"""Пары акций (04.12): лонг дешёвой + шорт дорогой в одной отрасли, равные доллары, стоп у каждой ноги, голую ногу не держим."""
import math

from tradebot.stocks.engine import RSI2Bot, StockEngine, StockPairsBot, default_bots
from tests.test_desk import daily
from tests.test_stocks import FakeAPI, engine, ts


def wave(n, amp=0.03, k=0.0):
    return [100 * (1 + amp * math.sin(i / 3) + k * i) for i in range(n)]


def setup(z_shift=0.009):
    api = FakeAPI()
    bot = StockPairsBot("p", "Пары", 1.0, pairs=[("AAA", "BBB")])
    e = engine(api, [bot])
    a = wave(80)
    b = [x * (1 + 0.004 * math.sin(i)) for i, x in enumerate(a)]     # ходят вместе, отношение шумит
    api.daily["AAA"], api.daily["BBB"] = daily(a), daily(b)
    api.px["AAA"], api.px["BBB"] = a[-1] * (1 + z_shift), b[-1]      # AAA ушла вверх относительно BBB
    return api, bot, e


def test_pair_opens_long_cheap_short_rich_with_stops_both_sides():
    api, bot, e = setup()
    e.step(ts(1, 15, 50))
    pos = e.sleeves["p"].pos
    assert pos["AAA"]["qty"] < 0 and pos["BBB"]["qty"] > 0
    assert pos["AAA"]["stop"] > api.px["AAA"] and pos["BBB"]["stop"] < api.px["BBB"]
    assert pos["AAA"]["mate"] == "BBB" and pos["AAA"]["pair"] == "AAA/BBB"
    assert float(pos["AAA"]["qty"]).is_integer()                     # шорт — целыми акциями
    da, db = -pos["AAA"]["qty"] * api.px["AAA"], pos["BBB"]["qty"] * api.px["BBB"]
    assert abs(da - db) <= 0.25 * max(da, db)                         # равные доллары
    assert da + db <= e.sleeves["p"].capital * 1.01                   # плечо 1x


def test_short_leg_stop_closes_mate_too():
    api, bot, e = setup()
    e.step(ts(1, 15, 50))
    st = e.sleeves["p"].pos["AAA"]["stop"]
    api.px["AAA"] = st * 1.01                                         # шорт выбило стопом вверх
    e.step(ts(1, 15, 51))
    assert e.sleeves["p"].pos == {}                                   # и лонг-нога закрыта: голую не держим


def test_pair_closes_on_convergence():
    api, bot, e = setup()
    e.step(ts(1, 15, 50))
    bot.day = ""
    r = [math.log(x[4] / y[4]) for x, y in zip(api.daily["AAA"][-60:], api.daily["BBB"][-60:])]
    api.px["AAA"] = api.px["BBB"] * math.exp(sum(r) / len(r))             # отношение вернулось к средней
    e.step(ts(1, 15, 52))
    assert e.sleeves["p"].pos == {}


def test_no_entry_inside_band_or_broken_link():
    api, bot, e = setup(z_shift=0.0)
    e.step(ts(1, 15, 50))
    assert e.sleeves["p"].pos == {}
    api2 = FakeAPI()
    bot2 = StockPairsBot("p", "Пары", 1.0, pairs=[("AAA", "BBB")])
    e2 = engine(api2, [bot2])
    a = wave(80)
    b = [100 * (1 + 0.03 * math.sin(i * 1.7 + 1)) for i in range(80)]  # не связаны
    api2.daily["AAA"], api2.daily["BBB"] = daily(a), daily(b)
    api2.px["AAA"], api2.px["BBB"] = a[-1] * 1.3, b[-1]
    e2.step(ts(1, 15, 50))
    assert e2.sleeves["p"].pos == {}


def test_skips_symbols_held_by_other_bots_and_small_share(monkeypatch):
    api = FakeAPI()
    pairs = StockPairsBot("p", "Пары", 1.0, pairs=[("AAA", "BBB")])
    other = RSI2Bot("r", "Откат", 1.0, symbols=["ZZZ"])
    e = engine(api, [other, pairs])
    assert e.sleeves["p"].capital == 10_000 and e.sleeves["r"].capital == 90_000
    e.sleeves["r"].pos["AAA"] = {"qty": 1.5, "avg": 100, "stop": 90}
    a = wave(80)
    b = [x * (1 + 0.004 * math.sin(i)) for i, x in enumerate(a)]
    api.daily["AAA"], api.daily["BBB"] = daily(a), daily(b)
    api.px["AAA"], api.px["BBB"] = a[-1] * 1.009, b[-1]
    e.step(ts(1, 15, 50))
    assert e.sleeves["p"].pos == {}


def test_in_default_bots_and_switch(monkeypatch):
    monkeypatch.delenv("STOCK_PAIRS", raising=False)
    assert "pairs_stk" in [b.name for b in default_bots()]
    monkeypatch.setenv("STOCK_PAIRS", "off")
    assert "pairs_stk" not in [b.name for b in default_bots()]


def test_broker_stops_on_both_legs_and_mate_closed_after_broker_fill():
    """Сервер мог лежать: шорт-ногу закрыл стоп-ордер брокера (на покупку) — на следующей минуте закрываем лонг-ногу."""
    from tests.test_stock_broker_stops import Broker
    api = Broker()
    bot = StockPairsBot("p", "Пары", 1.0, pairs=[("AAA", "BBB")])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    a = wave(80)
    b = [x * (1 + 0.004 * math.sin(i)) for i, x in enumerate(a)]
    api.daily["AAA"], api.daily["BBB"] = daily(a), daily(b)
    api.px["AAA"], api.px["BBB"] = a[-1] * 1.009, b[-1]
    api.now = ts(1, 15, 50)
    e.step(ts(1, 15, 50))
    sides = {o["symbol"]: o["side"] for o in api.open_orders()}
    assert sides == {"AAA": "buy", "BBB": "sell"}                     # у шорта стоп на покупку, у лонга — на продажу
    api.move("AAA", e.sleeves["p"].pos["AAA"]["stop"] + 1)
    assert api.pos.get("AAA", 0) == 0
    api.now = ts(1, 15, 51)
    e.step(ts(1, 15, 51))
    assert e.sleeves["p"].pos == {} and api.pos.get("BBB", 0) == 0
