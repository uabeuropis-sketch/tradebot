"""01.12 решение Станислава: основной портфель подстраивается под рынок."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar


def _seed(e, up_from=None, hours=200):
    for c in e.all_coins:
        bars = []
        px = 100.0
        for i in range(hours):
            o = px
            px *= 0.998 if (up_from is None or i < up_from) else 1.01
            bars.append(Bar(1_700_000_000 + i * 3600, o, max(o, px), min(o, px), px))
        e.seed_history(c, bars)
        e.prices[c] = px
    e.now = 1_700_000_000 + hours * 3600


def test_market_turn_closes_against_and_blocks(tmp_path):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    assert e.adapt
    _seed(e, up_from=150)                                   # долго падали, последние 50 часов все растут (подтверждение 24 ч)
    assert e.market_turn()[0] == 1 and e.market_turn(1)[0] == 1
    bot = e.bots[0]
    coin = bot.coins[0]
    e.account.sleeves[bot.name].pos(coin)                   # создать
    e.adapt = False
    e.account.fill(bot.name, coin, -5.0, e.prices[coin], False, "шорт до поворота")
    e.adapt = True
    e._main_adapt()
    assert e.mkt == 1 and e.account.sleeves[bot.name].pos(coin).qty == 0
    assert all(b.mkt_override == 1 and b.trail_atr for b in e.bots)
    q = e.brain.review(bot.name, coin, -5.0, e.prices[coin], False, "шорт против рынка")
    assert q == 0                                           # против рынка не пускает
    assert any("Рынок повернул" in x for x in e.events)


def test_no_turn_when_market_mixed(tmp_path):
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    _seed(e)                                                # все падают — поворота вверх нет, сигнал «вниз»
    e._main_adapt()
    assert e.mkt == -1
    e.adapt = False
    e.mkt = 0
    e._main_adapt()
    assert e.mkt == 0
