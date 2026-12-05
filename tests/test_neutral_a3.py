"""03.12 А-3: рыночно-нейтральные книги на арене (пары, relval, carry)."""
import time

import pytest
from types import SimpleNamespace

from tradebot.crypto import crowd
from tradebot.crypto.arena import RelValBot
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar


def _seed(e, up_from=None, hours=200):
    for c in e.all_coins:
        bars, px = [], 100.0
        for i in range(hours):
            o = px
            px *= 0.998 if (up_from is None or i < up_from) else 1.01
            bars.append(Bar(1_700_000_000 + i * 3600, o, max(o, px), min(o, px), px))
        e.seed_history(c, bars)
        e.prices[c] = px
    e.now = 1_700_000_000 + hours * 3600


def test_neutral_leg_not_refused_as_against_market(tmp_path):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    _seed(e, up_from=150)
    e._main_adapt()
    assert e.mkt == 1
    coin = e.bots[0].coins[0]
    for name in ("relval", "pairs"):
        _, _, why = e.brain._check_open(name, coin, -5.0, e.prices[coin], False)
        assert "против рынка" not in (why or "")
    _, verdict, why = e.brain._check_open(e.bots[0].name, coin, -5.0, e.prices[coin], False)
    assert verdict == "отклонено" and "против рынка" in why


def test_relval_keeps_legs_until_rank_recomputed_after_restart():
    b = RelValBot(["BTC", "ETH"])
    closed = []
    sl = SimpleNamespace(pos=lambda c: SimpleNamespace(qty=-3.0))
    acc = SimpleNamespace(sleeves={"relval": sl}, close=lambda *a: closed.append(a))
    ctx = SimpleNamespace(account=acc, now=1_700_000_000, can_open=True)
    b.st["ETH"] = {"entry": 10.0, "stop": 11.0, "d": -1, "t0": 1_700_000_000}
    b.time_stop = lambda *a: False
    b.manage = lambda *a: None
    b.on_bar("ETH", Bar(1_700_000_000, 10, 10, 10, 10), ctx)
    assert closed == []                       # рейтинг ещё не пересчитан — ногу не закрываем
    b.day = 5
    b.on_bar("ETH", Bar(1_700_000_000, 10, 10, 10, 10), ctx)
    assert len(closed) == 1                   # рейтинг есть, монета вне краёв — закрываем


def test_crowd_warm_restores_funding_history(tmp_path, monkeypatch):
    monkeypatch.setattr(crowd, "_f_hist", {})
    monkeypatch.setenv("DERIVS_ARCHIVE", "on")
    now = time.time()
    for h in range(60, 0, -1):
        crowd.archive("funding", [{"coin": "SOL", "funding_ann": 0.2}, {"coin": "ETH", "funding_ann": -0.1}],
                      now - h * 3600, folder=tmp_path)
    n = crowd.warm(now, folder=tmp_path)
    assert n == 120
    avg, k = crowd.funding_avg("SOL", now, 72)
    assert k >= 48 and abs(avg - 0.2) < 1e-9


def test_neutral_book_golden_budget_per_pair():
    from tradebot.crypto import pilot
    from tradebot.crypto.paper import Sleeve
    sl = Sleeve(10000.0)
    for i, c in enumerate(("A", "B", "C", "D", "E", "F")):
        sl.pos(c).qty, sl.pos(c).avg = (1.0 if i < 3 else -1.0), 1000.0
    eng = SimpleNamespace(account=SimpleNamespace(sleeves={"pairs": sl, "grid": sl}), prices={})
    eng.prices = {c: 1000.0 for c in "ABCDEF"}
    assert pilot.gold_budget(eng, "pairs") == pytest.approx(2 * pilot.gold_budget(eng, "grid"))   # 3 пары, а не 6 ног


def test_relval_shared_takes_legs_in_pairs_only():
    """04.12 чекап 09:00 NY (Т-803/807): на общем счёте лонг-ноги заняты встречными шортами — книга не голый шорт."""
    from tradebot.crypto.paper import PaperAccount
    coins = ["BTC", "A", "B", "C", "D", "E", "F"]
    b = RelValBot(coins)
    b.shared = True
    acc = PaperAccount({"relval": 5_000, "grid": 5_000}, 0.0, 0.0, 0.0)
    px = {c: 100.0 for c in coins}
    for c in ("A", "B", "C", "D", "E", "F"):            # ядро держит шорт почти везде
        acc.sleeves["grid"].positions[c] = type(acc.sleeves["grid"].pos(c))(qty=-1.0, avg=100.0)
    b.rel = {"BTC": -0.10, "A": -0.20, "B": -0.18, "C": -0.15, "D": -0.12, "E": -0.05, "F": -0.02}
    ctx = SimpleNamespace(account=acc, prices=px, now=86400 * 30, can_open=True)
    hist = [Bar(0, 1, 1, 1, 1)] * 200
    b.on_hour("BTC", hist, ctx)
    assert sum(1 for v in b.want.values() if v > 0) == sum(1 for v in b.want.values() if v < 0)


def test_relval_empty_book_reranks_after_an_hour_not_next_day():
    """05.12 H6 (паритет риска): пустая книга relval (ноги не открылись, стопы выбили) пересчитывает рейтинг через час,
    а не ждёт новых суток; с живыми ногами — только суточная перестановка."""
    from tradebot.crypto.paper import PaperAccount
    coins = ["BTC", "A", "B", "C", "D", "E", "F"]
    b = RelValBot(coins)
    acc = PaperAccount({"relval": 5_000}, 0.0, 0.0, 0.0)
    hist = [Bar(0, 1, 1, 1, 1)] * 200
    t0 = 86400 * 30 + 600
    ctx = SimpleNamespace(account=acc, prices={c: 100.0 for c in coins}, now=t0, can_open=True)
    for c in coins:
        b.on_hour(c, hist, ctx)
    assert b.day == 30 and b.t_rank == t0
    b.st["A"]["done_day"] = 30                     # нога открывалась сегодня и выбита стопом
    ctx.now = t0 + 1800
    b.on_hour("A", hist, ctx)
    assert b.t_rank == t0                          # полчаса — рано
    ctx.now = t0 + 3600
    b.on_hour("A", hist, ctx)
    assert b.t_rank == t0 + 3600 and "done_day" not in b.st["A"]   # час — пересчёт, монета снова доступна
    acc.sleeves["relval"].pos("B").qty = 1.0       # живая нога — ждём суточной перестановки
    ctx.now = t0 + 3 * 3600
    b.on_hour("A", hist, ctx)
    assert b.t_rank == t0 + 3600
