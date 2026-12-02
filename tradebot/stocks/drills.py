"""Учебные тревоги для акций (правило «видит — значит действует», crypto/drills.py): каждый сигнал общего
каркаса на рынке акций → владелец → проверенное действие. Те же боты и тот же движок, рынок — искусственный."""
from __future__ import annotations

from datetime import datetime

from .engine import NY, ORBBot, StockEngine


def _ts(day, h, m):
    return datetime(2026, 12, day, h, m, tzinfo=NY).timestamp()


class _API:
    def __init__(self):
        self.now, self.px, self.pos, self.orders, self.daytrades, self.equity = _ts(1, 10, 0), {}, {}, [], 0, 100_000.0
        self.minute = {"QQQ": [(_ts(1, 9, 30 + i), 500, 501, 499, 500) for i in range(15)]}

    def clock(self):
        return {"open": True, "now": self.now, "next_open": self.now + 86400, "next_close": _ts(1, 16, 0)}

    def account(self):
        e = self.equity
        return {"equity": e, "last_equity": e, "buying_power": e * 4, "daytrading_buying_power": e * 4,
                "regt_buying_power": e * 2, "pdt": False, "daytrades": self.daytrades, "shorting": True, "multiplier": 4}

    def positions(self):
        return {k: v for k, v in self.pos.items() if v}

    def daily_bars(self, symbols, days=90):
        return {}

    def minute_bars(self, symbols, start, end=None):
        return {s: self.minute.get(s, []) for s in symbols}

    def last_prices(self, symbols):
        return {s: self.px[s] for s in symbols if s in self.px}

    def market_order(self, sym, qty, tag, wait_s=0):
        self.orders.append((sym, qty))
        self.pos[sym] = self.pos.get(sym, 0) + qty
        return qty, self.px[sym]


def _eng(equity=100_000.0):
    api = _API()
    api.equity = equity
    bot = ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    return api, bot, e


def d_stock_day_loss(tmp):
    api, bot, e = _eng()
    api.px["QQQ"] = 500.0
    e.step(_ts(1, 9, 50))                                   # начало дня, цена внутри диапазона
    e.sleeves["orb"].day_eq = e.sleeves["orb"].equity(e.prices) * 1.03
    api.px["QQQ"] = 501.5
    e.step(_ts(1, 9, 51))
    ok = not api.orders
    return ("ok" if ok else "fail"), ("бот −3% за день: мозг отказал во входе" if ok else "бот −3% за день, а вход прошёл")


def d_stock_exit_free(tmp):
    api, bot, e = _eng()
    api.px["QQQ"] = 501.5
    e.step(_ts(1, 9, 51))
    e.sleeves["orb"].day_eq = 10 ** 9
    api.px["QQQ"] = 498.0
    e.step(_ts(1, 9, 52))
    ok = len(api.orders) == 2 and "QQQ" not in e.sleeves["orb"].pos
    return ("ok" if ok else "fail"), ("мозг против, но стоп закрыл позицию" if ok else "выход заблокирован")


def d_stock_pdt(tmp):
    api, bot, e = _eng(equity=10_000)
    api.daytrades = 3
    e.acct = api.account()
    api.px["QQQ"] = 501.5
    e.step(_ts(1, 9, 51))
    ok = not api.orders
    return ("ok" if ok else "fail"), ("правило дневных сделок: вход пропущен" if ok else "лимит PDT, а вход прошёл")


def d_stock_review(tmp):
    api, bot, e = _eng()
    api.px["QQQ"] = 501.5
    e.step(_ts(1, 9, 51))
    api.px["QQQ"] = 498.0
    e.step(_ts(1, 9, 52))
    txt = " ".join([j["text"] for j in e.charts] + e.events)
    ok = "Разбор САК-" in txt and "цена:" in txt
    return ("ok" if ok else "fail"), ("закрытая сделка на акциях разобрана с ценой ошибки" if ok else "разбора нет")


class _BrokerAPI(_API):
    """Как Alpaca: стоп-ордера живут у брокера и срабатывают без нашего сервера."""
    def __init__(self):
        super().__init__()
        self.book, self.n = {}, 0

    def stop_order(self, symbol, qty, stop_price, tif, client_id):
        self.n += 1
        o = {"id": f"o{self.n}", "client_order_id": client_id, "symbol": symbol, "side": "buy" if qty > 0 else "sell",
             "qty": abs(qty), "stop_price": stop_price, "status": "new", "filled_qty": 0.0, "filled_avg_price": 0.0,
             "tif": tif}
        self.book[o["id"]] = o
        return dict(o)

    def get_order(self, oid):
        return dict(self.book[oid])

    def open_orders(self):
        return [dict(o) for o in self.book.values() if o["status"] == "new"]

    def cancel_order(self, oid, wait_s=0):
        if self.book[oid]["status"] == "new":
            self.book[oid]["status"] = "canceled"
        return dict(self.book[oid])

    def crash_and_fall(self, sym, price):
        self.px[sym] = price
        for o in self.open_orders():
            if o["symbol"] == sym and o["side"] == "sell" and price <= o["stop_price"]:
                self.book[o["id"]].update(status="filled", filled_qty=o["qty"], filled_avg_price=price)
                self.pos[sym] = self.pos.get(sym, 0) - o["qty"]


def d_stock_broker_stop(tmp):
    """Сервер упал после входа, цена ушла за стоп: позицию закрывает стоп-ордер у брокера, после подъёма сервера
    сделка записана боту, второй продажи (случайного шорта) нет."""
    api = _BrokerAPI()
    bot = ORBBot("orb", "Пробой", 4.0, symbols=["QQQ"])
    e = StockEngine(api, "/nonexistent", bots=[bot], persist=False)
    e.start()
    api.px["QQQ"] = 501.5
    e.step(_ts(1, 9, 51))
    placed = bool(api.open_orders())
    api.crash_and_fall("QQQ", 498.0)                        # наш сервер в это время лежит
    e.step(_ts(1, 9, 58))
    ok = placed and "QQQ" not in e.sleeves["orb"].pos and api.pos.get("QQQ", 0) == 0 and len(api.orders) == 1
    return ("ok" if ok else "fail"), ("стоп у брокера закрыл позицию без сервера, записано, шорта нет" if ok
                                      else "позиция без стоп-ордера у брокера или двойная продажа")


SIGNALS = [
    ("акции: сервер лежит, цена ушла за стоп", "Движок акций", "стоп-ордер у брокера закрывает сам, сверка без двойной продажи",
     d_stock_broker_stop),
    ("акции: бот потерял за день ≥2%", "Мозг акций", "не пускать входы до завтра", d_stock_day_loss),
    ("акции: стоп сработал при запрете мозга", "Движок акций", "выход всё равно исполнить", d_stock_exit_free),
    ("акции: исчерпан лимит дневных сделок", "Мозг акций", "пропустить внутридневной вход", d_stock_pdt),
    ("акции: сделка закрыта", "Разборы сделок", "разбор, цена ошибки, тень", d_stock_review),
]


# ---------------- капсула опционов (01.12) ----------------
def _wheel(calm=True):
    from . import earnings, options

    class _O(_API):
        def __init__(self):
            super().__init__()
            self.quotes, self.calm = {}, calm
            self.px["XLF"] = 50.0

        def daily_bars(self, symbols, days=90):
            st = 0.002 if self.calm else 0.04
            return {s: [(_ts(1, 16, 0) - (60 - i) * 86400, 1, 1, 1, 100 * (1 + (st if i % 2 else -st))) for i in range(60)]
                    for s in symbols}

        def option_chain(self, u, kind, a, b):
            return [{"symbol": "XLF261211P00048000", "strike": 48.0, "exp": "2026-12-11", "kind": "put", "delta": -0.25,
                     "bid": 0.5, "ask": 0.54}] if kind == "put" else []

        def option_quotes(self, syms):
            return {s: self.quotes[s] for s in syms if s in self.quotes}

        def option_order(self, sym, n, limit, tag, wait_s=0):
            self.orders.append((sym, n))
            self.pos[sym] = self.pos.get(sym, 0) + n
            return n, limit
    earnings._cache.update(t=1e18, dates={})
    api = _O()
    e = StockEngine(api, "/nonexistent", bots=[options.WheelBot(symbols=["XLF"])], persist=False)
    e.start()
    return api, e


def d_opt_calm(tmp):
    api, e = _wheel(calm=False)
    e.step(_ts(1, 10, 30))
    ok = not api.orders
    return ("ok" if ok else "fail"), ("рынок неспокоен — опционы не продаются" if ok else "продал опцион в бурю")


def d_opt_stop(tmp):
    api, e = _wheel()
    e.step(_ts(1, 10, 30))
    api.quotes["XLF261211P00048000"] = (1.6, 1.7)
    e.step(_ts(1, 10, 40))
    ok = "XLF261211P00048000" not in e.sleeves["opt_wheel"].pos and len(api.orders) == 2
    return ("ok" if ok else "fail"), ("опцион подорожал в 3 раза — откуплен по стопу" if ok else "стоп опциона не сработал")


SIGNALS += [
    ("опционы: рынок неспокоен", "Капсула опционов / мозг", "новых продаж нет", d_opt_calm),
    ("опционы: проданный опцион подорожал до 3× премии", "Капсула опционов", "откупить (стоп)", d_opt_stop),
]
