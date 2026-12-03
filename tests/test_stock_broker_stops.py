"""Стоп-ордера у брокера для акций (03.12): позиция защищена у Alpaca, даже если сервер упал.

Подделка брокера ведёт себя как Alpaca там, где это важно: открытый стоп на продажу блокирует рыночную покупку
(wash trade), продать можно только незанятое стоп-ордерами количество, дробные стопы — только DAY, стоп
срабатывает, когда цена дошла до уровня."""
from datetime import datetime

import pytest

from tradebot.stocks.engine import NY, ORBBot, RSI2Bot, StockEngine
from tradebot.stocks.stops import round_stop


def ts(day, h, m):
    return datetime(2026, 12, day, h, m, tzinfo=NY).timestamp()


class Broker:
    def __init__(self, equity=100_000.0):
        self.now = ts(1, 10, 0)
        self.is_open = True
        self.px, self.pos, self.minute, self.daily = {}, {}, {}, {}
        self.orders = {}                # id -> заявка
        self.market = []                # наши рыночные заявки
        self.equity = equity
        self.n = 0

    # --- счёт ---
    def clock(self):
        return {"open": self.is_open, "now": self.now, "next_open": self.now + 86400, "next_close": ts(1, 16, 0)}

    def account(self):
        e = self.equity
        return {"equity": e, "last_equity": e, "buying_power": e * 4, "daytrading_buying_power": e * 4,
                "regt_buying_power": e * 2, "pdt": False, "daytrades": 0, "shorting": True, "multiplier": 4}

    def positions(self):
        return {k: v for k, v in self.pos.items() if abs(v) > 1e-9}

    def daily_bars(self, symbols, days=90):
        return {s: self.daily.get(s, []) for s in symbols}

    def minute_bars(self, symbols, start, end=None):
        return {s: self.minute.get(s, []) for s in symbols}

    def last_prices(self, symbols):
        return {s: self.px[s] for s in symbols if s in self.px}

    # --- заявки ---
    def _open(self, sym=None):
        return [o for o in self.orders.values() if o["status"] == "new" and (sym is None or o["symbol"] == sym)]

    def market_order(self, sym, qty, tag, wait_s=0):
        for o in self._open(sym):
            if (o["side"] == "sell") == (qty > 0):
                raise RuntimeError("potential wash trade detected")
        if qty < 0 and self.pos.get(sym, 0) > 0:
            held = sum(o["qty"] for o in self._open(sym) if o["side"] == "sell")
            if -qty > self.pos[sym] - held + 1e-9:
                raise RuntimeError("insufficient qty available for order")
        self.market.append((sym, qty))
        self.pos[sym] = round(self.pos.get(sym, 0) + qty, 6)
        return qty, self.px[sym]

    def stop_order(self, symbol, qty, stop_price, tif, client_id):
        if abs(qty) != int(abs(qty)) and tif != "day":
            raise RuntimeError("fractional orders must be DAY orders")
        assert round(stop_price, 2) == stop_price, "субпенни"
        self.n += 1
        oid = f"o{self.n}"
        self.orders[oid] = {"id": oid, "client_order_id": client_id, "symbol": symbol,
                            "side": "buy" if qty > 0 else "sell", "qty": abs(qty), "stop_price": stop_price,
                            "status": "new", "filled_qty": 0.0, "filled_avg_price": 0.0, "tif": tif}
        return dict(self.orders[oid])

    def get_order(self, oid):
        return dict(self.orders[oid])

    def open_orders(self):
        return [dict(o) for o in self._open()]

    def cancel_order(self, oid, wait_s=0):
        o = self.orders[oid]
        if o["status"] == "new":
            o["status"] = "canceled"
        return dict(o)

    # --- рынок ---
    def move(self, sym, price):
        """Цена дошла — стоп-ордера срабатывают у брокера сами, без нашего сервера."""
        self.px[sym] = price
        for o in self._open(sym):
            hit = price <= o["stop_price"] if o["side"] == "sell" else price >= o["stop_price"]
            if hit:
                o.update(status="filled", filled_qty=o["qty"], filled_avg_price=price)
                self.pos[sym] = round(self.pos.get(sym, 0) + (o["qty"] if o["side"] == "buy" else -o["qty"]), 6)

    def end_of_day(self):
        for o in self._open():
            if o["tif"] == "day":
                o["status"] = "expired"


def orb_engine(tmp_path=None):
    api = Broker()
    api.minute["QQQ"] = [(ts(1, 9, 30 + i), 500, 501, 499, 500) for i in range(15)]
    api.px["QQQ"] = 500.0
    bot = ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])
    e = StockEngine(api, tmp_path or "/nonexistent", bots=[bot], persist=tmp_path is not None)
    e.start()
    e.step(ts(1, 9, 50))
    return api, bot, e


def enter_long(api, e):
    api.px["QQQ"] = 501.5
    api.now = ts(1, 9, 51)
    e.step(ts(1, 9, 51))
    assert e.sleeves["orb"].pos["QQQ"]["qty"] > 0


def test_round_stop():
    assert round_stop(498.999, 1) == 498.99
    assert round_stop(501.001, -1) == 501.01
    assert round_stop(0.12345, 1) == 0.1234


def test_entry_places_broker_stop_at_bot_stop():
    api, bot, e = orb_engine()
    enter_long(api, e)
    q = e.sleeves["orb"].pos["QQQ"]["qty"]
    st = api.open_orders()
    assert len(st) == 1
    o = st[0]
    assert o["side"] == "sell" and o["qty"] == q and o["tif"] == "gtc" and o["stop_price"] == 499.0
    assert any("Стоп-ордер у Alpaca" in x for x in e.events)


def test_server_down_stop_fires_and_is_booked_on_restart(tmp_path):
    """Сервер лежит, цена падает — стоп исполнил брокер. После перезапуска сделка записана боту, второй продажи нет."""
    api, bot, e = orb_engine(tmp_path)
    enter_long(api, e)
    e.save()
    q = e.sleeves["orb"].pos["QQQ"]["qty"]
    api.move("QQQ", 498.5)                                    # сервер мёртв: никто не шлёт рыночных заявок
    assert api.pos.get("QQQ", 0) == 0                         # защита сработала у брокера
    bot2 = ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])
    e2 = StockEngine(api, tmp_path, bots=[bot2])
    e2.start()
    assert "QQQ" not in e2.sleeves["orb"].pos
    assert e2.sleeves["orb"].trades == 1
    n = len(api.market)
    api.now = ts(1, 9, 53)
    e2.step(ts(1, 9, 53))
    assert len(api.market) == n                               # бот не продаёт второй раз
    assert api.pos.get("QQQ", 0) == 0                         # и не уходит в шорт
    rows = (tmp_path / "trades.csv").read_text()
    assert "стоп-ордер у брокера" in rows and str(-q) in rows


def test_program_exit_cancels_stop_first():
    """Плановый выход (конец дня): стоп-ордер снят до рыночной заявки, иначе Alpaca не даст продать."""
    api, bot, e = orb_engine()
    enter_long(api, e)
    api.now = ts(1, 15, 56)
    e.step(ts(1, 15, 56))
    assert "QQQ" not in e.sleeves["orb"].pos
    assert api.pos.get("QQQ", 0) == 0
    assert api.open_orders() == []                            # висящего стопа (будущего шорта) нет


def test_stop_filled_between_minutes_no_double_sell():
    """Стоп брокера сработал, а сервер ещё не сверился; бот видит стоп и хочет продать — продажи нет."""
    api, bot, e = orb_engine()
    enter_long(api, e)
    api.move("QQQ", 498.9)
    n = len(api.market)
    e.trade(bot, "QQQ", -e.sleeves["orb"].pos["QQQ"]["qty"], "стоп бота")
    assert len(api.market) == n
    assert "QQQ" not in e.sleeves["orb"].pos and api.pos.get("QQQ", 0) == 0


def test_broker_stop_follows_breakeven_and_trailing():
    api, bot, e = orb_engine()
    enter_long(api, e)
    p = e.sleeves["orb"].pos["QQQ"]
    for i, c in enumerate([503.0, 504.5]):                   # +1 риск — безубыток, дальше скользящий
        api.px["QQQ"] = c
        api.now = ts(1, 9, 52 + i)
        e.step(api.now)
    o = api.open_orders()
    assert len(o) == 1
    assert o[0]["stop_price"] == pytest.approx(round_stop(p["stop"], 1)) and o[0]["stop_price"] > 499.0
    old = [x for x in api.orders.values() if x["status"] == "canceled"]
    assert old                                                # старый уровень снят, а не оставлен вторым ордером


def test_brain_stop_tighter_than_bot_is_used():
    api, bot, e = orb_engine()
    enter_long(api, e)
    plan = e.review.plans["orb|QQQ"]
    plan["bstop"] = 500.75
    api.now = ts(1, 9, 52)
    e.step(api.now)
    assert api.open_orders()[0]["stop_price"] == 500.75


def test_short_gets_buy_stop():
    api, bot, e = orb_engine()
    api.px["QQQ"] = 498.5
    api.now = ts(1, 9, 51)
    e.step(api.now)
    assert e.sleeves["orb"].pos["QQQ"]["qty"] < 0
    o = api.open_orders()[0]
    assert o["side"] == "buy" and o["stop_price"] == 501.0
    api.move("QQQ", 501.2)
    api.now = ts(1, 9, 52)
    e.step(api.now)
    assert "QQQ" not in e.sleeves["orb"].pos and api.pos.get("QQQ", 0) == 0


def test_opposite_bots_protect_only_net():
    """Один бот в лонге, другой в шорте той же бумаги: на счёте чистая позиция, стоп только на неё."""
    api = Broker()
    api.minute["QQQ"] = [(ts(1, 9, 30 + i), 500, 501, 499, 500) for i in range(15)]
    api.px["QQQ"] = 500.0
    a, b = ORBBot("orb_a", "A", 4.0, symbols=["QQQ"]), ORBBot("orb_b", "B", 2.0, symbols=["QQQ"])
    e = StockEngine(api, "/nonexistent", bots=[a, b], persist=False)
    e.start()
    e.step(ts(1, 9, 50))
    e.trade(a, "QQQ", 100, "тест лонг", stop=499.0, r=1.0, best=500.0, tbest=0, entry=500.0, day=a.day or "x")
    e.trade(b, "QQQ", -40, "тест шорт", stop=501.0, r=1.0, best=500.0, tbest=0, entry=500.0, day=b.day or "x")
    assert api.pos["QQQ"] == 60
    o = api.open_orders()
    assert len(o) == 1 and o[0]["side"] == "sell" and o[0]["qty"] == 60


def test_fractional_split_gtc_and_day_and_day_part_replaced_next_session():
    api = Broker()
    api.px["LLY"] = 900.0
    bot = RSI2Bot("rsi2", "Откат", 1.0, symbols=["LLY"])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    e.step(ts(1, 10, 0))
    e.trade(bot, "LLY", 2.5, "тест", stop=870.0, days=0)
    o = sorted(api.open_orders(), key=lambda x: x["tif"])
    assert [(x["tif"], x["qty"]) for x in o] == [("day", 0.5), ("gtc", 2)]
    api.end_of_day()                                          # DAY-хвост истёк у брокера
    api.now = ts(2, 9, 31)
    e.step(api.now)
    o = sorted(api.open_orders(), key=lambda x: x["tif"])
    assert [(x["tif"], x["qty"]) for x in o] == [("day", 0.5), ("gtc", 2)]


def test_add_to_position_not_blocked_by_wash_rule():
    api = Broker()
    api.px["LLY"] = 900.0
    bot = RSI2Bot("rsi2", "Откат", 1.0, symbols=["LLY"])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    e.step(ts(1, 10, 0))
    e.trade(bot, "LLY", 2, "вход", stop=870.0)
    assert e.trade(bot, "LLY", 1, "добор")                   # без снятия стопа Alpaca отклонила бы (wash trade)
    o = api.open_orders()
    assert len(o) == 1 and o[0]["qty"] == 3


def test_orphan_order_cancelled_and_switch_off(monkeypatch):
    api, bot, e = orb_engine()
    api.stop_order("QQQ", -5, 450.0, "gtc", "stp-old-123")
    e.step(ts(1, 9, 50))
    assert api.open_orders() == []
    monkeypatch.setenv("STOCK_BROKER_STOPS", "off")
    enter_long(api, e)
    assert api.open_orders() == []


def test_broker_error_does_not_break_trading():
    api, bot, e = orb_engine()

    def boom(*a, **k):
        raise RuntimeError("503")
    api.stop_order = boom
    enter_long(api, e)
    assert any("стоп-ордера Alpaca: сбой" in x for x in e.events)


def test_rejected_stop_on_one_symbol_does_not_leave_others_unprotected():
    """03.12 Т-509: Alpaca отказала «stop price must be less than current price» по одной бумаге — исключение
    обрывало весь цикл, и стопы остальных бумаг не ставились. Теперь отказ по одной бумаге — только по ней."""
    api = Broker()
    api.px.update({"LLY": 900.0, "SPY": 600.0})
    bot = RSI2Bot("rsi2", "Откат", 1.0, symbols=["LLY", "SPY"])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    e.step(ts(1, 10, 0))
    real = api.stop_order

    def picky(symbol, qty, stop_price, tif, client_id):
        if symbol == "LLY":
            raise RuntimeError('{"code":42210000,"message":"stop price must be less than current price"}')
        return real(symbol, qty, stop_price, tif, client_id)
    api.stop_order = picky
    e.trade(bot, "LLY", 2, "вход", stop=870.0)
    e.trade(bot, "SPY", 3, "вход", stop=590.0)
    o = api.open_orders()
    assert [(x["symbol"], x["qty"]) for x in o] == [("SPY", 3)]
    assert any("уже за стопом" in x for x in e.events)

def test_price_already_through_stop_gets_emergency_stop():
    """Гэп ниже стопа, а бот (усреднение) решает только у закрытия: позиция не остаётся без ордера у брокера."""
    from tradebot.stocks.engine import SideAvgBot
    api = Broker()
    api.px["MSFT"] = 480.0
    bot = SideAvgBot("sideavg_1x", "Усреднение", 1.0, symbols=["MSFT"])  # контрольный: мозг не ведёт
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    e.step(ts(1, 10, 0))
    e.trade(bot, "MSFT", 1, "вход", H=500.0, L=472.0, M=486.0, n=1, last=480.0, stop=472.0)
    assert api.open_orders()[0]["stop_price"] == 472.0
    api.px["MSFT"] = 469.0                                    # открылись ниже стопа, стоп брокера не сработал
    for o in api.open_orders():
        api.cancel_order(o["id"])                             # (например, дневной ордер истёк)
    api.now = ts(2, 9, 31)
    e.step(api.now)
    o = api.open_orders()
    assert len(o) == 1 and o[0]["side"] == "sell" and o[0]["stop_price"] < 469.0
