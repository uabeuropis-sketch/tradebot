"""Ведущий позиции (pilot.py): план сделки при открытии, ведение по плану, тень и действие, критик."""
from tradebot.crypto import drills, pilot
from tradebot.crypto.market import Bar


def _open(tmp_path, act):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout"))
    bot.pilot = act
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill(bot.name, coin, 100 / px, px, True, "тест: вход по тренду")
    return e, bot, coin, px


def test_plan_written_on_new_position(tmp_path):
    e, bot, coin, px = _open(tmp_path, False)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    assert p["side"] == 1 and p["atr"] > 0 and p["reason"].startswith("тест")
    assert any(ev.startswith("📋 План сделки") and "критик" in ev and "безубыток" in ev for ev in e.events)
    assert (tmp_path / "pilot_log.csv").exists() and (tmp_path / "plans.json").exists()


def _against(e, coin, px, p):
    e.brain._breadth = lambda: (-1, "BTC и 70% монет падают")
    lo = px - 1.2 * p["atr"]
    return Bar(int(e.now), px, px, lo, lo)


def test_pilot_copy_closes_when_thesis_broken(tmp_path):
    e, bot, coin, px = _open(tmp_path, True)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    e.pilot.on_bar(e, coin, _against(e, coin, px, p))
    assert e.account.sleeves[bot.name].pos(coin).qty == 0
    assert e.pilot.stats["acted"] == 1 and not e.pilot.plans


def test_shadow_records_and_scores_after_bot_exit(tmp_path):
    e, bot, coin, px = _open(tmp_path, False)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    bar = _against(e, coin, px, p)
    e.pilot.on_bar(e, coin, bar)
    assert e.account.sleeves[bot.name].pos(coin).qty > 0 and "тезис отменён" in p["fired"]
    low = bar.close - 2 * p["atr"]                       # бот закрыл сам ещё ниже — закрыть по плану помогло бы
    e.account.close(bot.name, coin, low, "стоп бота")
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, low, low, low, low))
    assert e.pilot.stats["helped"] == 1 and e.pilot.stats["value"] > 0
    assert "помогло бы 1" in e.pilot.text()


def test_breakeven_then_back_to_entry(tmp_path):
    e, bot, coin, px = _open(tmp_path, True)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    hi = px + 1.6 * p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, hi, px, hi))
    assert "безубыток" in p["fired"] and e.account.sleeves[bot.name].pos(coin).qty > 0
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, hi, hi, px * 0.999, px * 0.999))
    assert e.account.sleeves[bot.name].pos(coin).qty == 0


def test_critic_objects_to_chasing():
    class E:
        hist = {"X": [Bar(i * 3600, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(20)]}
        prices = {"X": 120.0}
    obj = pilot.critic(E, "X", 1, 125.0, [("обучение", -1, "")])
    assert any("догоняем" in o for o in obj) and any("против: обучение" in o for o in obj)
    assert pilot.critic_vote(obj)[0] == -1 and pilot.critic_vote([])[0] == 1
