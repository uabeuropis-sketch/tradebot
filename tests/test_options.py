"""Капсула продажи опционов «Колесо»: только с покрытием, мозг на каждой продаже, стоп 3×, фиксация 50%, назначение."""
import pytest

from tradebot.stocks import earnings, options
from tradebot.stocks.api import parse_occ
from tradebot.stocks.engine import StockEngine
from tests.test_stocks import FakeAPI, ts

PUT = "XLF261211P00048000"
CALL = "XLF261218C00052000"


class OptAPI(FakeAPI):
    def __init__(self):
        super().__init__(equity=100_000)
        self.chain = {}
        self.quotes = {}
        self.calm = True

    def daily_bars(self, symbols, days=90):
        out = {}
        for s in symbols:
            step = 0.002 if self.calm else 0.04
            out[s] = [(ts(1, 16, 0) - (60 - i) * 86400, 1, 1, 1, 100 * (1 + (step if i % 2 else -step))) for i in range(60)]
        return out

    def option_chain(self, u, kind, a, b):
        return [o for o in self.chain.get(u, []) if o["kind"] == kind]

    def option_quotes(self, syms):
        return {s: self.quotes[s] for s in syms if s in self.quotes}

    def option_order(self, sym, n, limit, tag, wait_s=0):
        self.orders.append((tag, sym, n))
        self.pos[sym] = self.pos.get(sym, 0) + n
        return n, limit


def setup(calm=True):
    earnings._cache.update(t=1e18, dates={})
    api = OptAPI()
    api.calm = calm
    api.px["XLF"] = 50.0
    api.chain["XLF"] = [{"symbol": PUT, "strike": 48.0, "exp": "2026-12-11", "kind": "put", "delta": -0.25, "bid": 0.50, "ask": 0.54},
                        {"symbol": "XLF261211P00045000", "strike": 45.0, "exp": "2026-12-11", "kind": "put", "delta": -0.08, "bid": 0.1, "ask": 0.12}]
    bot = options.WheelBot(symbols=["XLF"])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    return api, bot, e


def test_parse_occ():
    assert parse_occ(PUT)["strike"] == 48.0 and parse_occ(PUT)["kind"] == "put"


def test_sells_covered_put_with_brain_decision():
    api, bot, e = setup()
    e.step(ts(1, 10, 30))
    p = e.sleeves["opt_wheel"].pos[PUT]
    assert p["qty"] == -100 and p["avg"] == pytest.approx(0.52) and p["stop"] == pytest.approx(1.56)
    assert any("Решение АК-" in x and "пут с покрытием" in x for x in e.events)
    assert api.orders[-1][2] == -1                                       # один контракт


def test_no_sale_when_market_not_calm():
    api, bot, e = setup(calm=False)
    e.step(ts(1, 10, 30))
    assert not api.orders and any("неспокоен" in x for x in e.events)


def test_no_sale_before_earnings():
    api, bot, e = setup()
    earnings._cache.update(t=1e18, dates={"XLF": ["2026-12-05"]})
    e.step(ts(1, 10, 30))
    assert not api.orders


def test_take_profit_and_stop():
    api, bot, e = setup()
    e.step(ts(1, 10, 30))
    api.quotes[PUT] = (0.24, 0.26)
    e.step(ts(1, 10, 40))
    assert PUT not in e.sleeves["opt_wheel"].pos and e.sleeves["opt_wheel"].realized == pytest.approx(27, abs=1)
    bot2 = setup()
    api, bot, e = bot2
    e.step(ts(1, 10, 30))
    api.quotes[PUT] = (1.6, 1.7)
    e.step(ts(1, 10, 40))
    assert PUT not in e.sleeves["opt_wheel"].pos and e.sleeves["opt_wheel"].realized < 0


def test_assignment_then_covered_call():
    api, bot, e = setup()
    e.step(ts(1, 10, 30))
    api.pos.pop(PUT)                                                     # экспирация: пут назначен
    api.pos["XLF"] = 100
    api.px["XLF"] = 47.5
    api.quotes = {}
    api.chain["XLF"] = [{"symbol": CALL, "strike": 52.0, "exp": "2026-12-18", "kind": "call", "delta": 0.24, "bid": 0.3, "ask": 0.34}]
    e.step(ts(14, 10, 30))
    s = e.sleeves["opt_wheel"]
    assert s.pos["XLF"]["qty"] == 100 and s.pos["XLF"]["avg"] == 48.0
    assert s.pos[CALL]["qty"] == -100                                    # покрытый колл со страйком выше покупки
    assert any("назначение" in x for x in e.events)


def test_broken_month_pauses_capsule():
    api, bot, e = setup()
    e.step(ts(1, 10, 30))
    api.quotes[PUT] = (1.6, 1.7)
    e.step(ts(1, 10, 40))                                                # стоп: убыток > премии месяца
    e.step(ts(1, 10, 50))
    assert e.sleeves["opt_wheel"].paused and "больше премий" in e.sleeves["opt_wheel"].paused


def test_reconcile_counts_contracts():
    api, bot, e = setup()
    e.step(ts(1, 10, 30))
    e.events.clear()
    e.reconcile()
    assert not any("не совпадают" in x for x in e.events)
