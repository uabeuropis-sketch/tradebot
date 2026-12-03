"""Цель 10%/мес (goal.py) и замкнутый цикл обучения (отчёт мозга, запрос в Центр обучения)."""
from tradebot.crypto import drills, goal, pilot
from tradebot.crypto.market import Bar


def test_pace_math():
    assert abs(goal.pace(100, 110, 30) - 0.10) < 1e-9
    assert goal.pace(100, 105, 15) > 0.10 and goal.pace(0, 1, 1) is None


def test_goal_text(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    e.equity_log = [(int(e.now) - 10 * 86400, e.cfg.paper_capital)]
    t = goal.text(e)
    assert t.startswith("🎯 Цель 10%/мес") and "разрыв" in t


def test_report_after_close_and_school_blocks_by_experience(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout"))
    bot.pilot = True
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill(bot.name, coin, 100 / px, px, True, "тест")
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    e.account.close(bot.name, coin, px * 1.01, "бот: цель")
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, px, px, px))
    assert (tmp_path / "brain_reports.csv").exists() and e.pilot.stats["reports"] == 1
    assert e.pilot.stats["learn_ms"] and any("Отчёт мозга" in x for x in e.events)
    base = e.pilot._base(e, bot.name).split("·")[0]
    e.pilot.stats["rules"][f"{base}|тезис отменён"] = {"n": 12, "helped": 3, "value": -40.0}   # опыт против
    plan = dict(p, act=True, fired={})
    assert e.pilot._acts(e, plan, "тезис отменён") is False
    assert plan["school"]["тезис отменён"]["n"] == 12
    e.pilot.stats["rules"][f"{base}|тезис отменён"] = {"n": 12, "helped": 9, "value": 40.0}
    assert e.pilot._acts(e, plan, "тезис отменён") is True


def test_utilization_snapshot_fresh_every_5_min(tmp_path):
    """03.12 вызов №230: снимок загрузки писался раз в час — чекап видел 18%, когда дозор видел 55%."""
    import json
    e = drills._engine(tmp_path, persist=True)
    e.equity_log = [(e.now, e.cfg.paper_capital)]          # часовой снимок ещё не подошёл
    e.end_of_slice(1 / 60)
    u1 = json.loads((tmp_path / "utilization.json").read_text())
    e.now += 120
    e.end_of_slice(1 / 60)
    assert json.loads((tmp_path / "utilization.json").read_text())["t"] == u1["t"]   # 2 мин — не пишем
    e.now += 200
    e.end_of_slice(1 / 60)
    assert json.loads((tmp_path / "utilization.json").read_text())["t"] == e.now     # 5+ мин — свежий
