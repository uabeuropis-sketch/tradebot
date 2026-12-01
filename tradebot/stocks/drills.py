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


SIGNALS = [
    ("акции: бот потерял за день ≥2%", "Мозг акций", "не пускать входы до завтра", d_stock_day_loss),
    ("акции: стоп сработал при запрете мозга", "Движок акций", "выход всё равно исполнить", d_stock_exit_free),
    ("акции: исчерпан лимит дневных сделок", "Мозг акций", "пропустить внутридневной вход", d_stock_pdt),
    ("акции: сделка закрыта", "Разборы сделок", "разбор, цена ошибки, тень", d_stock_review),
]
