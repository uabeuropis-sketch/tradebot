"""Сторож класса «память "уже сказал" живёт в процессе» (04.12 Т-851: справка колеса 4 раза за час после перезапусков)."""
from tradebot.stocks.engine import StockEngine
from tests.test_stocks import FakeAPI


def test_note_once_per_day_survives_restart(tmp_path):
    msg = "Продажа опционов (колесо): рынок неспокоен — новых продаж нет"
    e1 = StockEngine(FakeAPI(), tmp_path, persist=True)
    e1.note(msg)
    e1.note(msg)
    assert sum(1 for x in e1.events if msg in x) == 1
    e2 = StockEngine(FakeAPI(), tmp_path, persist=True)      # перезапуск сервера
    e2.note(msg)
    assert not any(msg in x for x in e2.events)
