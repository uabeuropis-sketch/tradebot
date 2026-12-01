"""Книга действий мозга (actions.py): ситуации распознаются по свечам, на новую ситуацию — развилка."""
from tradebot.crypto import actions, drills, pilot
from tradebot.crypto.market import Bar


def test_catalog_consistent():
    for sit, (name, sig, opts, rec, why) in actions.SITUATIONS.items():
        assert rec in actions.TOOLS and all(o in actions.TOOLS for o in opts) and rec in opts, sit
    kinds = {v[0] for v in actions.TOOLS.values()}
    assert {"стоп", "добор", "фиксация", "выход"} <= kinds
    assert sum(1 for v in actions.TOOLS.values() if v[0] == "стоп") >= 11
    assert "ИНСТРУМЕНТЫ МОЗГА" in actions.context_text()


def _pos(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout"))
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill(bot.name, coin, 100 / px, px, True, "тест")
    return e, bot, coin, px, e.pilot.plans[pilot.Pilot.key(bot.name, coin)]


def test_detect_turn_and_accel_against(tmp_path):
    e, bot, coin, px, p = _pos(tmp_path)
    e.brain._breadth = lambda: (-1, "рынок вниз")
    h = e.hist[coin]
    atr = actions._rng(list(h)[-15:-1])
    lo = h[-1].open - 2 * atr
    sits = actions.detect(e, p, Bar(int(e.now), lo, lo, lo, lo))
    assert "turn_against" in sits and "accel_against" in sits


def test_new_situation_creates_shadow_fork(tmp_path):
    e, bot, coin, px, p = _pos(tmp_path)
    h = e.hist[coin]
    atr = actions._rng(list(h)[-15:-1])
    lo = h[-1].open - 2 * atr
    e.pilot.on_bar(e, coin, Bar(int(e.now), lo, lo, lo, lo))
    assert any("урезать половину" in f["rule"] for f in e.pilot.forks)
    n = len(e.pilot.forks)
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, lo, lo, lo, lo))
    assert len(e.pilot.forks) == n                     # та же ситуация в течение часа — без новой развилки
