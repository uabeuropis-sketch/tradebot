"""Боты на акциях (бумага Alpaca): учёт счетов, размер по риску, усреднение, пробой утра, тормоза, только бумага."""
from datetime import datetime

import pytest

from tradebot.stocks.engine import NY, ORBBot, SideAvgBot, Sleeve, StockEngine


def ts(day, h, m):
    return datetime(2026, 12, day, h, m, tzinfo=NY).timestamp()


class FakeAPI:
    def __init__(self, equity=100_000.0):
        self.now = ts(1, 10, 0)
        self.px = {}
        self.daily = {}
        self.minute = {}
        self.pos = {}
        self.orders = []
        self.equity = equity
        self.daytrades = 0

    def clock(self):
        return {"open": True, "now": self.now, "next_open": self.now + 86400, "next_close": ts(1, 16, 0)}

    def account(self):
        return {"equity": self.equity, "last_equity": self.equity, "buying_power": self.equity * 4,
                "daytrading_buying_power": self.equity * 4, "regt_buying_power": self.equity * 2,
                "pdt": False, "daytrades": self.daytrades, "shorting": True, "multiplier": 4}

    def positions(self):
        return {k: v for k, v in self.pos.items() if v}

    def daily_bars(self, symbols, days=90):
        return {s: self.daily.get(s, []) for s in symbols}

    def minute_bars(self, symbols, start, end=None):
        return {s: self.minute.get(s, []) for s in symbols}

    def last_prices(self, symbols):
        return {s: self.px[s] for s in symbols if s in self.px}

    def market_order(self, sym, qty, tag, wait_s=0):
        self.orders.append((tag, sym, qty))
        self.pos[sym] = self.pos.get(sym, 0) + qty
        return qty, self.px[sym]


def engine(api, bots, tmp_path=None):
    e = StockEngine(api, tmp_path or "/nonexistent", bots=bots, persist=tmp_path is not None)
    e.start()
    return e


def test_sleeve_long_short_accounting():
    s = Sleeve(10_000)
    s.apply("X", 10, 100)
    s.apply("X", 10, 90)
    assert s.pos["X"]["avg"] == pytest.approx(95)
    assert s.apply("X", -20, 100) == pytest.approx(100)
    s.apply("Y", -5, 50)
    assert s.equity({"Y": 40}) == pytest.approx(10_000 + 100 + 50)
    with pytest.raises(ValueError):
        s.apply("Y", 10, 40)


def test_only_paper(monkeypatch):
    from tradebot.config import Settings
    from tradebot.stocks.api import AlpacaPaperAPI
    with pytest.raises(RuntimeError):
        AlpacaPaperAPI(Settings(alpaca_key="k", alpaca_secret="s", paper=False, live_confirmed=True))


def corridor_bars(lo=90, hi=110, n=45):
    out = []
    for i in range(n):
        t = ts(1, 16, 0) - (n - i) * 86400
        out.append((t, 100, hi if i % 5 == 0 else 105, lo if i % 7 == 0 else 95, 100))
    return out


def test_sideavg_enters_low_exits_mid():
    api = FakeAPI()
    bot = SideAvgBot("sa", "Усреднение", 2.0, symbols=["AAA"])
    e = engine(api, [bot])
    api.daily["AAA"] = corridor_bars()
    api.px["AAA"] = 93.0
    e.step(ts(1, 12, 0))
    assert not api.orders                                   # вне окна перед закрытием
    e.step(ts(1, 15, 50))
    assert api.orders and api.orders[0][2] > 0
    p = e.sleeves["sa"].pos["AAA"]
    assert p["M"] == pytest.approx(100) and p["L"] == pytest.approx(90)
    risk = p["qty"] * (93 - 90)
    assert risk <= 0.01 * 50_000 + 1e-6                     # риск до стопа ≤ 1% счёта бота
    api.now = ts(2, 15, 50)
    api.px["AAA"] = 101.0
    e.clock = api.clock()
    bot.day = ""
    e.step(ts(2, 15, 50))
    assert "AAA" not in e.sleeves["sa"].pos and e.sleeves["sa"].realized > 0


def test_sideavg_stop_below_corridor():
    api = FakeAPI()
    bot = SideAvgBot("sa", "Усреднение", 2.0, symbols=["AAA"])
    e = engine(api, [bot])
    api.daily["AAA"] = corridor_bars()
    api.px["AAA"] = 93.0
    e.step(ts(1, 15, 50))
    bot.day = ""
    api.px["AAA"] = 88.0
    e.step(ts(1, 15, 51))
    assert "AAA" not in e.sleeves["sa"].pos and e.sleeves["sa"].realized < 0


def orb_setup():
    api = FakeAPI()
    bot = ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])
    e = engine(api, [bot])
    api.minute["QQQ"] = [(ts(1, 9, 30 + i), 500, 501, 499, 500) for i in range(15)]
    return api, bot, e


def test_orb_long_breakout_trail_and_flat():
    api, bot, e = orb_setup()
    api.px["QQQ"] = 500.5
    e.step(ts(1, 9, 50))
    assert not api.orders                                   # внутри диапазона
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    q = api.orders[-1][2]
    assert q > 0 and q * (501.5 - 499) <= 0.01 * 100_000 + 1e-6
    api.px["QQQ"] = 506.0                                   # +1.8 риска: стоп подтянут
    e.step(ts(1, 10, 0))
    st = e.sleeves["orb"].pos["QQQ"]["stop"]
    assert st > 501.5
    api.px["QQQ"] = st - 0.1
    e.step(ts(1, 10, 1))
    assert "QQQ" not in e.sleeves["orb"].pos and e.sleeves["orb"].realized > 0
    api.px["QQQ"] = 510
    e.step(ts(1, 10, 2))
    assert len(api.orders) == 2                             # один вход в день


def test_orb_short_and_end_of_day():
    api, bot, e = orb_setup()
    api.px["QQQ"] = 498.0
    e.step(ts(1, 9, 46))
    assert api.orders[-1][2] < 0
    api.px["QQQ"] = 498.2
    e.step(ts(1, 15, 55))
    assert "QQQ" not in e.sleeves["orb"].pos and sum(o[2] for o in api.orders) == 0


def test_pdt_guard_blocks_daytrade():
    api, bot, e = orb_setup()
    api.equity, api.daytrades = 10_000, 3
    for s in e.sleeves.values():
        s.capital = 10_000
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    assert not api.orders


def test_bot_brake_and_day_limit(tmp_path):
    api, bot, e = orb_setup()
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    e.sleeves["orb"].realized = -16_000                     # −16% от пика бота
    e.step(ts(1, 9, 52))
    s = e.sleeves["orb"]
    assert s.paused and "QQQ" not in s.pos
    assert e.paused                                          # и дневной лимит −3% тоже сработал
    assert "снова" in e.resume("orb") and "снова" in e.resume()


def test_state_roundtrip(tmp_path):
    api, bot, _ = orb_setup()
    e = engine(api, [bot], tmp_path)
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    e2 = StockEngine(api, tmp_path, bots=[ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])])
    e2.start()
    assert e2.sleeves["orb"].pos["QQQ"]["qty"] == e.sleeves["orb"].pos["QQQ"]["qty"]
    assert "QQQ" in e2.bots[0].done
    assert (tmp_path / "trades.csv").exists()
    assert not any("не совпадают" in x for x in e2.events)


def test_resplit_after_account_reset(tmp_path):
    api = FakeAPI(equity=10_000)
    e = engine(api, [ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])], tmp_path)
    assert e.sleeves["orb"].capital == 10_000
    api.equity = 30_000
    e2 = StockEngine(api, tmp_path, bots=[ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])])
    e2.start()
    assert e2.sleeves["orb"].capital == 30_000


def test_resplit_on_new_day_without_restart():
    api = FakeAPI(equity=10_000)
    e = engine(api, [ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])])
    api.equity = 30_000
    api.px["QQQ"] = 500.0
    e.step(ts(1, 9, 31))
    assert e.sleeves["orb"].capital == 30_000


def test_restart_marks_resumed_so_group_is_not_spammed(tmp_path):
    """03.12 Т-541: перезапуск процесса слал «Акции продолжаю…» в группу 4 раза за час."""
    api, bot, _ = orb_setup()
    e = engine(api, [bot], tmp_path)
    assert e.resumed is False
    e.save()
    e2 = StockEngine(api, tmp_path, bots=[ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])])
    e2.start()
    assert e2.resumed is True


def test_move_to_new_alpaca_account_starts_clean(tmp_path):
    """03.12 Станислав: «торгуй на новом счёте на 100 000» — позиции и стоп-ордера старого счёта не тянем."""
    api, bot, _ = orb_setup()
    api.account = lambda: {**FakeAPI.account(api), "id": "old"}
    e = engine(api, [bot], tmp_path)
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    assert e.sleeves["orb"].pos and e.account_id == "old"
    e.stops.reg = {"orb|QQQ": {"id": "x1", "sym": "QQQ"}}
    e.save()
    new = FakeAPI(equity=100_000)
    new.account = lambda: {**FakeAPI.account(new), "id": "new"}
    e2 = StockEngine(new, tmp_path, bots=[ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])])
    e2.acct = new.account()
    e2.load()
    e2.split()
    assert e2.sleeves["orb"].capital == 100_000 and not e2.sleeves["orb"].pos
    assert e2.stops.reg == {} and e2.account_id == "new"
    assert any("другой счёт" in x for x in e2.events)


def test_stocks_account_choice(monkeypatch):
    from types import SimpleNamespace
    from tradebot.stocks import api as sapi
    st = SimpleNamespace(alpaca_key="old", alpaca_secret="olds")
    monkeypatch.delenv("STOCKS_ALPACA_ACCOUNT", raising=False)
    assert sapi.keys(st) == ("old", "olds")
    monkeypatch.setenv("STOCKS_ALPACA_ACCOUNT", "new100k")
    monkeypatch.setenv("ALPACA_CRYPTO_API_KEY", "k100")
    monkeypatch.setenv("ALPACA_CRYPTO_SECRET", "s100")
    assert sapi.keys(st) == ("k100", "s100")
    from tradebot.crypto import alpaca_mirror
    monkeypatch.setenv("ALPACA_CRYPTO_MIRROR", "on")
    assert alpaca_mirror.from_env(__import__("pathlib").Path("/nonexistent")) is None
