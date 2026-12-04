"""03.12 А-8: боты арены для стратегий базы без своего бота (kbbots.py)."""
import math
import random
from types import SimpleNamespace

import pytest

from tradebot.crypto import regime_book
from tradebot.crypto.arena import ARENA_BOTS, ARENA_NAMES, ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.kbbots import KB_BOTS, adx, agg
from tradebot.crypto.market import Bar
from tradebot.kb import live
from tradebot.kb.strategies import STRATEGIES

T0 = 1_700_000_000 - 1_700_000_000 % 86400


@pytest.fixture(autouse=True)
def _no_extra_coins(monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")


def walk(n, seed, drift=0.0):
    rnd, p, out = random.Random(seed), 100.0, []
    for i in range(n):
        q = p * math.exp(drift + rnd.gauss(0, 0.01))
        out.append(Bar(T0 + i * 3600, p, max(p, q) * (1 + abs(rnd.gauss(0, 0.003))),
                       min(p, q) * (1 - abs(rnd.gauss(0, 0.003))), q))
        p = q
    return out


def test_twenty_bots_registered_as_kb_strategies():
    ids = {s["id"]: s for s in STRATEGIES}
    assert len(KB_BOTS) == 32
    for n, cls in KB_BOTS.items():
        assert n in ARENA_BOTS and n in ARENA_NAMES and n in ids, n
        assert live.strategy_of(n) == n
        b = cls(["BTC"])
        assert regime_book.family(b) == cls.fam and b.no_standby and b.risk <= 0.01
        assert regime_book.FAMILY_BY_CLASS[cls.__name__] == cls.fam      # конвейер арены читает семью по классу


def test_agg_and_adx():
    h = walk(400, 1)
    a4 = agg(h, 4)
    assert len(a4) == 100 and a4[-1].close == h[-1].close and a4[0].open == h[0].open
    x, pdi, mdi = adx(walk(300, 2, drift=0.004))
    assert x > 20 and pdi > mdi


@pytest.mark.parametrize("name", sorted(set(KB_BOTS) - {"liq_snap", "whale_follow", "basis_snap", "funding_clock", "squeeze_fade"}))
def test_each_bot_enters_with_stop_on_right_side(tmp_path, name):
    coins = ["BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "LINK", "AVAX", "DOT", "LTC", "BNB"]
    e = ArenaEngine(CryptoConfig(coins=coins, trend_coins=["BTC"], state_dir=tmp_path), persist=False, bots=[name])
    e.account.gate = None                       # техосмотр механики без мозга
    b = e.bots[0]
    H = {c: walk(1700, i, drift=(0.0006 if i % 3 == 0 else -0.0006 if i % 3 == 1 else 0.0)) for i, c in enumerate(coins)}
    ent = 0
    for i in range(1000, 1699):
        px = {c: H[c][i].close for c in coins}
        cx = SimpleNamespace(account=e.account, prices=px, mult=1, can_open=True, now=H["BTC"][i].t + 3600)
        for c in coins:
            b.on_hour(c, H[c][i - 999:i + 1], cx)
        cx.now += 3600
        for c in coins:
            q0 = e.account.sleeves[name].pos(c).qty
            b.on_bar(c, H[c][i + 1], cx)
            q1 = e.account.sleeves[name].pos(c).qty
            if not q0 and q1:
                ent += 1
                s = b.st[c]
                assert (s["stop"] - s["entry"]) * (1 if q1 > 0 else -1) < 0, (name, c, s)
    assert ent > 0, name


def test_our_bots_are_our_strategies_and_liq_snap_buys_cascade():
    """04.12: наши стратегии kb/ours.py с ботом — статус «arena», имя бота = id; каскад → лонг со стопом под тенью."""
    from tradebot.kb.ours import OURS
    from tradebot.crypto.kbbots import LiqSnapBot
    ours = {s["id"]: s for s in OURS}
    arena = {k for k in KB_BOTS if k in ours}
    assert len(arena) == 12 and all(ours[k]["status"] in ("arena", "reserve") for k in arena)
    # 04.12: опровергнутые на истории сняты с арены по умолчанию, в базе — статус «refuted»
    from tradebot.crypto.arena import RETIRED_DEFAULT
    from tradebot.kb.ours import REFUTED
    assert REFUTED and all(k in RETIRED_DEFAULT.split(",") and ours[k]["status"] == "reserve" for k in REFUTED)
    from tradebot.kb.ours import RESERVE
    assert set(RESERVE) == REFUTED and all("вернуть" in ours[k]["off"] for k in REFUTED)
    from tradebot.kb.priority import level
    assert all(level(k)[0] == 5 for k in REFUTED) and level("grid_to_trend")[0] == 4
    h = walk(100, 7)
    p = h[-1].close
    h.append(Bar(h[-1].t + 3600, p, p * 1.002, p * 0.90, p * 0.99))
    sig = LiqSnapBot(["BTC"]).signal("BTC", h, h, SimpleNamespace(now=h[-1].t))
    assert sig and sig[0] == 1 and sig[1] < h[-1].low < h[-1].close < sig[2]


def test_whale_follow_and_basis_snap_trade_on_live_data(monkeypatch):
    """04.12: кошельки — по снимку kb_wallets.json, базис — по премии перпа crowd.py; без данных молчат."""
    from tradebot.crypto import crowd
    from tradebot.crypto.kbbots import BasisSnapBot, WhaleFollowBot
    h = walk(100, 3)
    now = h[-1].t + 3600
    cx = SimpleNamespace(now=now)
    snap = {"t_pos": now - 600, "positions": {"by_coin": {"BTC": {"long": 4, "short": 1, "bias": 0.7}}},
            "prev": {"by_coin": {"BTC": {"long": 2, "short": 1, "bias": 0.3}}}}
    monkeypatch.setattr(WhaleFollowBot, "snap", classmethod(lambda cls: snap))
    w = WhaleFollowBot(["BTC"])
    sig = w.signal("BTC", h, h, cx)
    assert sig and sig[0] == 1 and sig[1] < h[-1].close
    snap["t_pos"] = now - 3 * 3600                                    # старый снимок — молчим
    assert w.signal("BTC", h, h, cx) is None
    b = BasisSnapBot(["BTC"])
    for i in range(30):                                               # 30 часов спокойной премии
        monkeypatch.setitem(crowd._snap, "BTC", {"premium": 0.0002 * (1 if i % 2 else -1)})
        b._zp = b._z("BTC", now - (30 - i) * 3600)
    monkeypatch.setitem(crowd._snap, "BTC", {"premium": 0.004})       # перп резко дороже индекса
    b._zp = b._z("BTC", now)
    sig = b.signal("BTC", h, h, cx)
    assert sig and sig[0] == -1 and sig[1] > h[-1].close
    assert BasisSnapBot(["BTC"]).signal("BTC", h, h, cx) is None       # нет истории премии — молчит


def test_mandate_by_regime_narrows_entries_only():
    """04.12 гибриды: мандат по режиму — liq_snap только в падении, grid_to_trend только лонг в росте/боковике."""
    from types import SimpleNamespace as NS
    from tradebot.crypto.kbbots import GridToTrendBot, LiqSnapBot

    def eng(state, shock=0):
        return NS(now=100, main=None, desk=NS(t=1, state=state, shock_until=shock))

    liq = LiqSnapBot(["BTC"])
    assert liq.allowed(eng(-1), 1) and liq.allowed(eng(-1), -1)
    assert not liq.allowed(eng(1), 1) and not liq.allowed(eng(0), -1)
    assert not liq.allowed(eng(-1, shock=10**9), 1)            # шок не в мандате
    g = GridToTrendBot(["BTC"])
    assert g.allowed(eng(1), 1) and g.allowed(eng(0), 1)
    assert not g.allowed(eng(0), -1) and not g.allowed(eng(-1), 1)
    assert g.allowed(NS(now=1, main=None, desk=None), -1)     # режим неизвестен — решают книга и мозг
    assert g.fam == "grid"


def test_funding_clock_against_crowd_before_settlement(tmp_path, monkeypatch):
    """04.12 гибриды: часы фандинга — за 15 мин до расчёта Bybit против крайнего фандинга, мейкером, 30 мин, стоп."""
    from tradebot.crypto import kbbots
    e = ArenaEngine(CryptoConfig(coins=["BTC", "ETH"], trend_coins=["BTC"], state_dir=tmp_path), persist=False,
                    bots=["funding_clock"])
    e.account.gate = None
    b = e.bots[0]
    h = walk(60, 5)
    day = h[-1].t - h[-1].t % 86400 + 86400
    t_win = day + 7 * 3600 + 45 * 60                     # 07:45 UTC, до расчёта 08:00 — 15 минут
    last = h[-1].close
    h = [Bar(day + 6 * 3600 - (len(h) - i) * 3600, x.open, x.high, x.low, x.close) for i, x in enumerate(h)]
    h.append(Bar(day + 6 * 3600, last, last * 1.001, last * 0.995, last * 0.997))   # час вниз — не в сторону лонгов
    b.on_hour("ETH", h, e)
    monkeypatch.setattr(kbbots, "_fund", lambda c, now, hours=8: 0.9)              # толпа в лонге, 90% годовых
    assert kbbots.FundingClockBot.before_settle(t_win + 60) and not kbbots.FundingClockBot.before_settle(t_win + 900)
    px = h[-1].close
    e.on_bar("ETH", Bar(t_win, px, px, px, px), 60)
    q = e.account.sleeves["funding_clock"].pos("ETH").qty
    st = b.st["ETH"]
    assert q < 0 and st["stop"] > px and st["take"] < px                          # шорт против толпы, стоп выше
    for k in range(1, 35):                                                       # через 30 мин — выход по времени
        e.on_bar("ETH", Bar(t_win + 60 * k, px, px, px, px), 60)
    assert not e.account.sleeves["funding_clock"].pos("ETH").qty
    monkeypatch.setattr(kbbots, "_fund", lambda c, now, hours=8: 0.1)              # обычный фандинг — молчим
    b2 = kbbots.FundingClockBot(["ETH"])
    assert not b2.before_settle(day + 3 * 3600 + 46 * 60)                         # не перед расчётом


def test_squeeze_fade_shorts_squeeze_only_in_down_and_not_into_crowd(monkeypatch):
    """04.12: сквиз вверх с продажей тени → шорт со стопом над тенью; лонга (каскад вниз) у бота нет;
    мандат — только падение; фандинг ≤ −50% годовых (толпа в шорте) — пропуск."""
    from tradebot.crypto import kbbots
    from tradebot.crypto.kbbots import SqueezeFadeBot
    h = walk(100, 7)
    p = h[-1].close
    up = h + [Bar(h[-1].t + 3600, p, p * 1.15, p * 0.998, p * 1.02)]
    dn = h + [Bar(h[-1].t + 3600, p, p * 1.002, p * 0.90, p * 0.99)]
    b = SqueezeFadeBot(["BTC"])
    monkeypatch.setattr(kbbots, "_fund", lambda *a, **k: None)
    sig = b.signal("BTC", up, up, SimpleNamespace(now=up[-1].t))
    assert sig and sig[0] == -1 and sig[1] > up[-1].high > up[-1].close > sig[2]
    assert b.signal("BTC", dn, dn, SimpleNamespace(now=dn[-1].t)) is None
    monkeypatch.setattr(kbbots, "_fund", lambda *a, **k: -0.8)
    assert b.signal("BTC", up, up, SimpleNamespace(now=up[-1].t)) is None
    assert b.mandate == {"down": {-1}} and b.fam == "bear"
