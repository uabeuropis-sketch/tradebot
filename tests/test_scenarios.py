"""Сценарный риск-офис, книга ситуаций и риск-механизмы арены (1.12.2026)."""
import random

from tradebot.crypto import scenarios, situations
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar


def _hist(coins=("BTC", "ETH", "SOL", "DOGE"), hours=600, seed=3):
    rnd = random.Random(seed)
    out = {c: [] for c in coins}
    px = {c: 100.0 for c in coins}
    for i in range(hours):
        m = rnd.gauss(0, 0.008)
        for c in coins:
            o = px[c]
            px[c] *= 1 + m * (1.5 if c != "BTC" else 1) + rnd.gauss(0, 0.004)
            out[c].append(Bar(1_700_000_000 + i * 3600, o, max(o, px[c]) * 1.002, min(o, px[c]) * 0.998, px[c]))
    return out


def test_scenarios_joint_paths_and_actions():
    h = _hist()
    sc = scenarios.build(h, seed=1)
    assert sc is not None and sc.r.shape == (scenarios.N_PATHS, scenarios.HORIZON, 4)
    px = h["ETH"][-1].close
    a = scenarios.actions(sc, "ETH", 30.0, px, 10_000)
    assert set(a) >= {"держать", "урезать", "закрыть", "развернуть", "совет"}
    assert a["закрыть"]["worst"] > a["держать"]["worst"]          # закрыть всегда безопаснее держать
    small = scenarios.max_order_usd(sc, "ETH", 1, px, 10_000, limit=0.001)
    big = scenarios.max_order_usd(sc, "ETH", 1, px, 10_000, limit=0.01)
    assert 0 < small < big
    p = scenarios.portfolio(sc, {c: -10.0 for c in h}, {c: h[c][-1].close for c in h}, 10_000, 4000)
    assert p["corr_btc"] < -0.5                                    # все шорты — одна ставка против BTC
    assert "Сценарии" in scenarios.text({"book": "основной", "portfolio": p, "positions": []})


def test_scenarios_need_history():
    assert scenarios.build(_hist(hours=100)) is None


def test_situations_classify_and_book():
    btc = [100.0] * 1400 + [100.0 * (1 + 0.01 * i) for i in range(1, 5)]
    basket = [[50.0] * len(btc)]
    for i in range(1368, 1400):
        btc[i] = 100 - (i - 1368) * 0.2                            # падающий режим
    assert situations.classify(btc, basket, len(btc) - 1) in ("pop_in_down", "surge", "breadth_up")
    eps = [{"kind": "surge", "f24": 0.02, "f72": 0.03, "src": "история"}] * 9
    book = situations.summarize(eps)
    assert book["surge"]["best"] == "развернуть" and book["surge"]["n"] == 9
    assert "взлёт" in situations.advice(book, "surge")
    assert situations.summarize(eps[:3])["surge"]["best"] is None  # мало случаев — реакции нет


def _engine(tmp_path):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    h = _hist(tuple(e.all_coins), hours=200)
    for c in e.all_coins:
        e.seed_history(c, h[c])
    e.prices = {c: h[c][-1].close for c in e.all_coins}
    e.now = h["BTC"][-1].t + 3600
    return e


def test_trailing_stop_follows_best_price(tmp_path):
    e = _engine(tmp_path)
    bot = e.bots[0]
    coin = bot.coins[0]
    px = e.prices[coin]
    atr = sum(b.high - b.low for b in e.hist[coin][-14:]) / 14
    e.account.fill(bot.name, coin, 10.0, px, False, "тест")
    bot.trail_atr = 2.0
    bot.on_bar = lambda *a: None                                   # свой тейк бота не мешает проверке
    t = e.now
    up = px + 5 * atr
    e.on_bar(coin, Bar(t, px, up, px, up), 60)                     # ушли в плюс на 5 диапазонов
    assert e.account.sleeves[bot.name].pos(coin).qty == 10.0
    e.on_bar(coin, Bar(t + 60, up, up, up - 2.5 * atr, up - 2.5 * atr), 60)   # откат больше 2 диапазонов
    assert e.account.sleeves[bot.name].pos(coin).qty == 0


def test_vol_and_group_limits(tmp_path):
    e = _engine(tmp_path)
    v = scenarios.vol_d(e, "ETH")
    assert v and v > 0
    assert scenarios.corr(e, "ETH", "SOL") > 0.5
    pos = {"ETH": (-20.0, e.prices["ETH"]), "SOL": (-20.0, e.prices["SOL"])}
    room_same = scenarios.group_room(e, pos, "DOGE", -1, e.prices["DOGE"], 2000, 2.0)
    room_other = scenarios.group_room(e, pos, "DOGE", 1, e.prices["DOGE"], 2000, 2.0)
    assert room_same < room_other                                  # в ту же сторону места меньше


def test_portfolio_tail_counts_stops():
    """04.12: у каждой позиции есть стоп — хвост портфеля со стопами не хуже, чем «держим сутки без стопа»."""
    h = _hist()
    sc = scenarios.build(h, seed=1)
    px = {c: h[c][-1].close for c in h}
    net = {c: -10.0 for c in h}
    bare = scenarios.portfolio(sc, net, px, 10_000, 4000)
    legs = [(c, -10.0, px[c] * 1.01) for c in h]               # шорты со стопом +1%
    stopped = scenarios.portfolio(sc, net, px, 10_000, 4000, legs)
    assert stopped["n"] == bare["n"]
    assert stopped["worst"] >= bare["worst"] - 1e-12
    cap = sum(10.0 * px[c] * (0.01 + 3 * scenarios.FEE) for c in h) / 10_000
    assert stopped["worst"] >= -cap - 1e-9                    # убыток ограничен стопами
