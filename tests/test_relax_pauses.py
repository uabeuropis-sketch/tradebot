"""03.12 Станислав: «никаких суток, никаких часов не ждём» — старые длинные паузы укорачиваются до настроек."""
from tradebot.crypto import drills
from tradebot.crypto.brain import _relax_pauses


def test_old_golden_and_streak_pauses_are_shortened(tmp_path):
    e = drills._engine(tmp_path)
    from tradebot.crypto import pilot, oversight
    bot = e.bots[0].name
    coin = e.bots[0].coins[0]
    old = e.now + 24 * 3600
    e.pilot.pause[f"{bot}|{coin}"] = old
    e.bots[0].st.setdefault(coin, {})["cool_until"] = old
    e.cooldown = {bot: e.now + 4 * 3600}
    _relax_pauses(e, bot, coin)
    assert e.pilot.pause[f"{bot}|{coin}"] <= e.now + pilot.GOLD_PAUSE_H * 3600
    assert e.bots[0].st[coin]["cool_until"] <= e.now + pilot.GOLD_PAUSE_H * 3600
    assert e.cooldown[bot] <= e.now + oversight.COOLDOWN_H * 3600 + 1


def test_short_pause_and_strategy_cooldown_untouched(tmp_path):
    e = drills._engine(tmp_path)
    bot = e.bots[0].name
    coin = e.bots[0].coins[0]
    e.pilot.pause[f"{bot}|{coin}"] = e.now + 60
    e.bots[0].st.setdefault(coin, {})["cool_until"] = e.now + 48 * 3600   # своя пауза стратегии — не наша
    _relax_pauses(e, bot, coin)
    assert e.pilot.pause[f"{bot}|{coin}"] == e.now + 60
    assert e.bots[0].st[coin]["cool_until"] == e.now + 48 * 3600
