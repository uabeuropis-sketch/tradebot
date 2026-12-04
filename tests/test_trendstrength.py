from types import SimpleNamespace

from tradebot.crypto import trendstrength as ts
from tradebot.crypto.market import Bar


def _bars(step: float, n: int = 400, wig: float = 0.002):
    out, px = [], 100.0
    for i in range(n):
        px *= 1 + step + (wig if i % 2 else -wig)
        out.append(Bar(i * 3600, px, px * 1.001, px * 0.999, px))
    return out


def test_score_direction_and_strength():
    d, t = ts.score(_bars(-0.002))           # ровное падение: все окна вниз, сила высокая
    assert d == -1 and t > 3
    d, t = ts.score(_bars(0.0))              # пила без хода: сила ничтожная — не сильный тренд
    assert t < 0.5
    assert ts.score(_bars(0.01, n=100)) == (0, 0.0)   # мало истории


def test_decouple_only_when_on(monkeypatch):
    e = SimpleNamespace(hist={"SOL": _bars(-0.002), "BTC": _bars(0.002)})
    monkeypatch.delenv("TREND_DECOUPLE", raising=False)
    assert ts.strong(e, "SOL", -1) and not ts.decouple(e, "SOL", -1)   # по умолчанию только считаем
    monkeypatch.setenv("TREND_DECOUPLE", "on")
    assert ts.decouple(e, "SOL", -1) and not ts.decouple(e, "SOL", +1)
    r = ts.rank(e)
    assert {x["coin"] for x in r if x["strong"]} == {"SOL", "BTC"}
    assert "SOL ↓" in ts.text(e)
