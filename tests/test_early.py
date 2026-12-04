"""04.12 ранний вход (early.py): половина риска на первом развороте отката, добор на подтверждении, стоп общий."""
from types import SimpleNamespace

import pytest

from tradebot.crypto.arena import ARENA_BOTS, ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.market import Bar
from tradebot.kb import STRAT, live

T0 = 1_700_000_000 - 1_700_000_000 % 86400


@pytest.fixture(autouse=True)
def _no_extra(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")


def _path():
    """Минутные цены: спад 20 ч (≈−14%), откат вверх 1 ч (≈1,8%), потом снова вниз — «откат в падении»."""
    px, out = 100.0, []
    for i in range(23 * 60):
        if i < 20 * 60:
            px *= 1 - 0.000125
        elif i < 21 * 60:
            px *= 1 + 0.0003
        else:
            px *= 1 - 0.0002
        out.append(px)
    return out


def test_registered_and_in_base():
    assert "early_turn" in ARENA_BOTS and "early_turn" in STRAT and live.strategy_of("early_turn") == "early_turn"


def test_starter_then_add_with_stop_above(tmp_path):
    e = ArenaEngine(CryptoConfig(coins=["BTC"], trend_coins=["BTC"], state_dir=tmp_path), persist=False,
                    bots=["early_turn"])
    e.account.gate = None
    b = e.bots[0]
    p = _path()
    entry_q = add_q = None
    for i, c in enumerate(p):
        prev = p[i - 1] if i else c
        bar = Bar(T0 + i * 60, prev, max(prev, c) * 1.0003, min(prev, c) * 0.9997, c)
        cx = SimpleNamespace(account=e.account, prices={"BTC": c}, mult=1, can_open=True, now=bar.t + 60)
        q0 = e.account.sleeves["early_turn"].pos("BTC").qty
        b.on_bar("BTC", bar, cx)
        q1 = e.account.sleeves["early_turn"].pos("BTC").qty
        if not q0 and q1 and entry_q is None:
            entry_q, at = q1, i
            s = b.st["BTC"]
            assert q1 < 0 and s["stop"] > s["entry"]                # шорт, стоп над вершиной отката
        elif entry_q is not None and add_q is None and q0 and abs(q1) > abs(q0):
            add_q, add_at = q1, i
    assert entry_q is not None, "ранний вход не сработал"
    assert at < 21 * 60 + 120, "вход не ранний: позже 2 ч после разворота"
    assert add_q is not None and abs(add_q) > abs(entry_q) * 1.5     # добор второй половины
    # 04.12 (Т-785): добор шёл через минуту после входа — уровень подтверждения стоял по другую сторону минимума
    assert add_at > at + 1, "добор без подтверждения: сразу на следующей минуте"


def test_mandate_no_entries_in_shock_or_range():
    b = ARENA_BOTS["early_turn"](["BTC"])
    assert b.mandate == {"up": {1}, "down": {-1}}
