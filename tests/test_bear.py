"""03.12: боты падающего рынка на арене (bear.py) — сигнал, стоп у каждой позиции, книга режимов, свой счёт."""
from types import SimpleNamespace

import pytest

from tradebot.crypto import regime_book
from tradebot.crypto.arena import ARENA_BOTS, ArenaEngine
from tradebot.crypto.bear import BEAR_BOTS, rsi2
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.market import Bar

T0 = 1_700_000_000 - 1_700_000_000 % 86400


@pytest.fixture(autouse=True)
def _no_extra_coins(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")


def eng(tmp_path, bots, coins=("BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "LINK")):
    c = CryptoConfig(coins=list(coins), trend_coins=["BTC", "ETH"], state_dir=tmp_path)
    return ArenaEngine(c, persist=False, bots=bots)


def ctx(e, px, now):
    return SimpleNamespace(account=e.account, prices=px, mult=1, can_open=True, now=now)


def down_hist(n=320, p0=100.0, step=-0.002):
    out, p = [], p0
    for i in range(n):
        q = p * (1 + step)
        out.append(Bar(T0 + i * 3600, p, max(p, q) * 1.002, min(p, q) * 0.998, q))
        p = q
    return out


def test_bear_bots_registered_with_own_account_and_bear_family(tmp_path):
    e = eng(tmp_path, list(BEAR_BOTS))
    assert set(BEAR_BOTS) <= set(ARENA_BOTS)
    for b in (x for x in e.bots if x.name in BEAR_BOTS):
        assert regime_book.family(b) == "bear"
        assert e.account.sleeves[b.name].capital == pytest.approx(10_000)
    assert "bear" in regime_book.BOOK["down"] and "bear" in regime_book.BOOK["range"]
    assert "bear" not in regime_book.BOOK["up"]                       # в росте молчат


def test_rally_short_sells_bounce_to_ema20_with_stop_above(tmp_path):
    e = eng(tmp_path, ["rally_short"], coins=("SOL", "ETH"))
    b = e.bots[0]
    h = down_hist()
    last = h[-1].close
    from tradebot.crypto.bear import ema
    ef = ema([x.close for x in h[-300:]], 20)
    h.append(Bar(h[-1].t + 3600, last, ef * 1.001, last * 0.999, last * 1.001 if last * 1.001 < ef else ef * 0.999))
    bounce = h[-1]
    h[-1] = Bar(bounce.t, ef * 0.999, ef * 1.002, ef * 0.995, ef * 0.996)   # дошла до EMA20 и закрылась ниже
    c = ctx(e, {"SOL": h[-1].close}, h[-1].t)
    b.on_hour("SOL", h, c)
    assert b.st["SOL"]["sig"][0] == -1
    b.on_bar("SOL", Bar(h[-1].t + 60, h[-1].close, h[-1].close, h[-1].close, h[-1].close), c)
    p = e.account.sleeves["rally_short"].pos("SOL")
    assert p.qty < 0
    assert b.st["SOL"]["stop"] > h[-1].close                            # стоп над ценой — у позиции есть стоп


def test_retest_short_waits_for_retest_then_shorts(tmp_path):
    e = eng(tmp_path, ["retest_short"], coins=("SOL", "ETH"))
    b = e.bots[0]
    h = [Bar(T0 + i * 3600, 100, 101, 99, 100) for i in range(80)]
    h.append(Bar(h[-1].t + 3600, 100, 100, 97.5, 98.0))              # пробой поддержки 99 закрытием
    c = ctx(e, {"SOL": 98.0}, h[-1].t)
    b.on_hour("SOL", h, c)
    assert b.st["SOL"]["lvl"] == 99 and "sig" not in b.st["SOL"]
    h.append(Bar(h[-1].t + 3600, 98.0, 99.0, 97.9, 98.3))             # ретест уровня снизу и отказ
    c = ctx(e, {"SOL": 98.3}, h[-1].t)
    b.on_hour("SOL", h, c)
    d, stop, take, _ = b.st["SOL"]["sig"]
    assert d == -1 and stop > 99 and take < 98.3


def test_capitulation_bounce_long_with_tight_stop_and_time_stop(tmp_path):
    e = eng(tmp_path, ["capit_bounce"], coins=("SOL", "ETH"))
    b = e.bots[0]
    h = [Bar(T0 + i * 3600, 100, 100.5, 99.5, 100) for i in range(80)]
    p = 100.0
    for _ in range(6):                                                # обвал −12% за 6 ч
        q = p * 0.978
        h.append(Bar(h[-1].t + 3600, p, p, q * 0.998, q))
        p = q
    assert rsi2([x.close for x in h[-60:]]) < 5
    c = ctx(e, {"SOL": p}, h[-1].t)
    b.on_hour("SOL", h, c)
    d, stop, take, _ = b.st["SOL"]["sig"]
    assert d == 1 and stop < p and take > p
    b.on_bar("SOL", Bar(h[-1].t + 60, p, p, p, p), c)
    assert e.account.sleeves["capit_bounce"].pos("SOL").qty > 0
    c2 = ctx(e, {"SOL": p}, h[-1].t + 9 * 3600)                     # 8 ч прошло — стоп по времени
    b.on_bar("SOL", Bar(c2.now, p, p * 1.001, p * 0.999, p), c2)
    assert not e.account.sleeves["capit_bounce"].pos("SOL").qty


def test_alts_btc_shorts_weak_alts_and_longs_btc_when_dominance_rises(tmp_path):
    coins = ("BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "LINK")
    e = eng(tmp_path, ["alts_btc"], coins=coins)
    b = e.bots[0]
    now = T0 + 200 * 3600
    for i, c in enumerate(coins):
        step = 0.0 if c == "BTC" else -0.0006 * (i + 1)               # альты отстают от BTC
        h = down_hist(200, step=step)
        b.on_bar(c, h[-1], ctx(e, {c: h[-1].close}, now))           # запомнить цену
        b.on_hour(c, h, ctx(e, {c: h[-1].close}, now))
    sig = {c: b.st[c].get("sig") for c in coins}
    assert sig["BTC"] and sig["BTC"][0] == 1
    shorts = [c for c in coins if sig[c] and sig[c][0] == -1]
    assert len(shorts) == 4 and "ETH" not in shorts                  # самые слабые — с большим падением


def test_bear_book_refuses_entries_in_uptrend(tmp_path, monkeypatch):
    e = eng(tmp_path, ["rally_short"], coins=("SOL", "ETH"))
    monkeypatch.setattr(regime_book, "regime", lambda _e: "up")
    assert "книга режимов" in regime_book.refuse(e, "rally_short", "SOL", -1.0)
    monkeypatch.setattr(regime_book, "regime", lambda _e: "down")
    assert regime_book.refuse(e, "rally_short", "SOL", -1.0) == ""
