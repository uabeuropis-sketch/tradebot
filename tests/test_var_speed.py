"""05.12: VaR книги считается на каждую заявку — ряды доходностей кешируются до новой свечи и не устаревают."""
from types import SimpleNamespace

from tradebot.crypto import riskdial
from tradebot.crypto.market import Bar


def _bars(n, step=1.0):
    return [Bar(i * 3600, 100 + i * step, 101 + i * step, 99 + i * step, 100 + i * step) for i in range(n)]


def test_hour_rets_cached_until_new_bar():
    e = SimpleNamespace(hist={"ETH": _bars(50)})
    a = riskdial._hour_rets(e, "ETH", 24)
    assert riskdial._hour_rets(e, "ETH", 24) is a            # та же свеча — из кеша, без пересчёта
    e.hist["ETH"].append(Bar(50 * 3600, 150, 160, 140, 200))
    b = riskdial._hour_rets(e, "ETH", 24)
    assert b is not a and abs(b[-1] - (200 / 149 - 1)) < 1e-12   # новая свеча — пересчёт
    e.hist["ETH"][-1] = Bar(50 * 3600, 150, 160, 140, 100)       # та же свеча, новая цена закрытия
    assert abs(riskdial._hour_rets(e, "ETH", 24)[-1] - (100 / 149 - 1)) < 1e-12
