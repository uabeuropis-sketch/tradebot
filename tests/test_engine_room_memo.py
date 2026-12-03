"""03.12: «есть ли место» считается один раз на проход ботов по свече и заново после каждой сделки."""
from types import SimpleNamespace

from tradebot.crypto.engine import Engine


class _Acct:
    def __init__(self):
        self.rev, self.calls, self.n = 0, 0, 0.0

    def equity(self, prices):
        self.calls += 1
        return 1000.0

    def notional(self, prices):
        return self.n


def _eng():
    e = Engine.__new__(Engine)
    e.account, e.prices, e.mult = _Acct(), {"BTC": 1.0}, 1.0
    e.cfg = SimpleNamespace(paper_capital=1000.0)
    e.paused, e.stale, e.bot_paused, e.blocked, e.now = "", False, {}, {}, 0
    return e


def test_room_memo_inside_bar_and_reset_after_fill():
    e = _eng()
    e._room_memo = (None, None)
    assert e._ctx("a").can_open and e._ctx("b").can_open
    assert e.account.calls == 1                       # один пересчёт на проход
    e.account.n, e.account.rev = 5000.0, 1           # сделка: объём вырос — место кончилось
    assert not e._ctx("c").can_open and e.account.calls == 2


def test_no_memo_outside_bar():
    e = _eng()
    e._room_memo = None
    e._ctx(); e._ctx()
    assert e.account.calls == 2
