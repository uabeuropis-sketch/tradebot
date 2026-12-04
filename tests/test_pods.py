"""Многостратегийная платформа (pods.py) и капсулы по образцу фондов (arena: ensemble, relval), 01.12."""
import math

from tradebot.crypto import pods
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.strategies import Ctx

T0 = 1_790_000_000 - 1_790_000_000 % 86400


def _hist(n, drift, wave=0.0, start=100.0):
    out, px = [], start
    for i in range(n):
        o = px
        px = px * (1 + drift) * (1 + wave * math.sin(i / 5))
        out.append(Bar(T0 + i * 3600, o, max(o, px) * 1.002, min(o, px) * 0.998, px))
    return out


def test_regime_picks_book_and_pod_stop(tmp_path):
    coins = ["BTC", "ETH", "SOL"]
    hist = {c: _hist(900, 0.002) for c in coins}             # устойчивый рост
    pf = pods.Platform(tmp_path)
    eq = {n: 10_000.0 for r in pods.BOOK.values() for n, _ in r}
    now = hist["BTC"][-1].t + 3600
    ev = pf.tick(now, hist, coins, eq)
    assert pf.desk.state == 1 and set(pf.weights) == {n for n, _ in pods.BOOK[1]}
    assert abs(sum(pf.weights.values()) - 1) < 1e-9 and ev
    eq2 = dict(eq, grid_long=9_000.0)                         # капсула −10% от пика → выключена на 7 дней
    pf.tick(now + 3600, hist, coins, eq2)
    assert "grid_long" not in pf.weights and pf.cool["grid_long"] > now
    assert pf.nav < 1.0                                       # её убыток вошёл в счёт платформы по действовавшим весам
    pf2 = pods.Platform(tmp_path)                             # состояние сохраняется
    assert pf2.weights == pf.weights and abs(pf2.nav - pf.nav) < 1e-12
    assert "Многостратегийная" in pf2.text()


def _run(bot, hist_by_coin, hours=300):
    acc = PaperAccount({bot.name: 10_000.0}, 0.0002, 0.0005, 0.0005)
    n0 = len(next(iter(hist_by_coin.values()))) - hours
    for i in range(n0, n0 + hours):
        prices = {c: h[i].close for c, h in hist_by_coin.items()}
        for c, h in hist_by_coin.items():
            ctx = Ctx(account=acc, prices=prices, now=h[i].t + 3600, mult=4.0, can_open=True)
            bot.on_hour(c, h[:i + 1], ctx)
            bot.on_bar(c, h[i], ctx)
    return acc


def test_fund_capsules_trade_and_stay_in_risk():
    from tradebot.crypto.arena import EnsembleBot, RelValBot
    hist = {"BTC": _hist(700, 0.001, 0.004), "ETH": _hist(700, 0.002, 0.006), "SOL": _hist(700, -0.001, 0.006),
            "DOGE": _hist(700, 0.003, 0.008), "ADA": _hist(700, -0.002, 0.005), "XRP": _hist(700, 0.0, 0.007)}
    for cls in (EnsembleBot, RelValBot):
        bot = cls(list(hist))
        acc = _run(bot, hist)
        sl = acc.sleeves[bot.name]
        assert sl.fees > 0, f"{bot.name} не торговал"
        assert sl.equity({c: h[-1].close for c, h in hist.items()}) > 5_000


def test_duplicate_pods_halved(tmp_path):
    from tradebot.crypto import pods
    p = pods.Platform(tmp_path)
    days = [f"2026-12-{i:02d}" for i in range(1, 9)]
    xs = [0.01, -0.02, 0.015, -0.005, 0.02, -0.01, 0.005, 0.01]
    p.daily["relval"] = dict(zip(days, xs))
    p.daily["pairs"] = dict(zip(days, [x * 1.1 + 0.001 for x in xs]))     # та же ставка, чуть лучше
    p.daily["orig_grid"] = dict(zip(days, [0.01, 0.01, -0.01, 0.0, -0.02, 0.03, -0.01, 0.0]))
    assert p.duplicates(["relval", "pairs", "orig_grid"]) == ["relval"]


def test_pod_returns_when_twin_back_in_plus(tmp_path):
    """04.12 Станислав: капсула после стопа −7,5% возвращается, когда двойник снова в плюсе (7 дней — потолок)."""
    coins = ["BTC", "ETH", "SOL"]
    hist = {c: _hist(900, 0.002) for c in coins}
    pf = pods.Platform(tmp_path)
    eq = {n: 10_000.0 for r in pods.BOOK.values() for n, _ in r}
    now = hist["BTC"][-1].t + 3600
    pf.tick(now, hist, coins, eq)
    pf.tick(now + 3600, hist, coins, dict(eq, grid_long=9_000.0))
    assert pf.cool["grid_long"] > now + 3600 and pf.cool_eq["grid_long"] == 9_000.0
    pf.tick(now + 7200, hist, coins, dict(eq, grid_long=8_950.0))      # ещё в минусе — выключена
    assert "grid_long" not in pf.weights
    ev = pf.tick(now + 10800, hist, coins, dict(eq, grid_long=9_050.0))  # двойник в плюсе от момента стопа
    assert pf.cool["grid_long"] <= now + 10800 and "grid_long" not in pf.cool_eq
    assert any("снова в плюсе" in x for x in ev)
    assert "grid_long" in pf.weights
