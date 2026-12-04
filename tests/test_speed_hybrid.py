"""04.12 правило 12 «каждая стратегия — наш гибрид»: ранний вход тренда частями и пробой частями."""
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.strategies import BreakoutBot, Ctx, TrendBot


def _acc(name):
    return PaperAccount({name: 10000.0}, 0.0002, 0.0005, 0.0)


def _down(n=640):
    return [Bar(i * 3600, p, p * 1.002, p * 0.998, p) for i, p in ((i, 200 - 100 * i / n) for i in range(n))]


def _setup(monkeypatch, frac="0.5"):
    monkeypatch.setenv("TREND_EARLY", frac)
    monkeypatch.setenv("TREND_EARLY_HOURS", "1")
    bot, acc = TrendBot.speed_from_env(TrendBot(["X"])), _acc("trend")
    bot.st["X"].update(sig=-1, stopped=True, atr=5.0, sig_px=150.0)
    hist = _down() + [Bar(640 * 3600, 100, 300, 100, 300)]       # формирующаяся 4ч свеча развернула EMA
    return bot, acc, hist, Ctx(acc, {"X": 300.0}, 1.0, True, 641 * 3600)


def test_trend_early_starter_then_add_on_confirm(monkeypatch):
    bot, acc, hist, ctx = _setup(monkeypatch)
    bot.on_hour("X", hist, ctx)
    q1 = acc.sleeves["trend"].pos("X").qty
    assert q1 > 0 and bot.st["X"]["early"]["sig"] == 1
    hist += [Bar((641 + i) * 3600, 300, 301, 299, 300) for i in range(3)]   # 4ч свеча закрылась, разворот подтверждён
    bot.on_hour("X", hist, ctx)
    q2 = acc.sleeves["trend"].pos("X").qty
    assert q2 > q1 * 1.5 and bot.st["X"]["sig"] == 1 and "early" not in bot.st["X"]
    assert abs(bot.st["X"]["entry"] - acc.sleeves["trend"].pos("X").avg) < 1e-9


def test_trend_early_starter_closed_when_not_confirmed(monkeypatch):
    bot, acc, hist, ctx = _setup(monkeypatch)
    bot.on_hour("X", hist, ctx)
    assert acc.sleeves["trend"].pos("X").qty > 0
    hist += [Bar((641 + i) * 3600, 100, 101, 99, 100) for i in range(3)]   # цена вернулась — EMA не развернулась
    bot.on_hour("X", hist, ctx)
    assert acc.sleeves["trend"].pos("X").qty == 0 and bot.st["X"]["sig"] == -1


def test_trend_early_off_by_default(monkeypatch):
    bot, acc, hist, ctx = _setup(monkeypatch, frac="0")
    bot.on_hour("X", hist, ctx)
    assert acc.sleeves["trend"].pos("X").qty == 0 and "early" not in bot.st["X"]


def test_trend_early_not_against_desk(monkeypatch):
    bot, acc, hist, ctx = _setup(monkeypatch)
    bot.desk = -1                                              # режим рынка — падение: лонг пробной долей не берём
    monkeypatch.setattr(TrendBot, "_own_trend", staticmethod(lambda h, s: False))
    bot.on_hour("X", hist, ctx)
    assert acc.sleeves["trend"].pos("X").qty == 0


def _brk(monkeypatch, frac):
    monkeypatch.setenv("BRK_STARTER", frac)
    bot, acc = BreakoutBot(["X"]), _acc("breakout")
    bot.st["X"].update(hh=110.0, ll=95.0, ll5=90.0, hh2=105.0, reg=1)
    return bot, acc, Ctx(acc, {"X": 111.0}, 1.0, True, 0)


def test_breakout_starter_and_add_on_hour_close(monkeypatch):
    bot, acc, ctx = _brk(monkeypatch, "0.5")
    bot.on_bar("X", Bar(0, 109, 111, 109, 111), ctx)
    q1 = acc.sleeves["breakout"].pos("X").qty
    full = BreakoutBot(["X"]).alloc(ctx) / 110.0
    assert 0 < q1 < full * 0.6 and "add" in bot.st["X"]
    bot.on_hour("X", [Bar(0, 109, 112, 109, 112)], ctx)          # час закрылся выше уровня 110
    assert acc.sleeves["breakout"].pos("X").qty > q1 * 1.8 and "add" not in bot.st["X"]


def test_breakout_starter_no_add_on_false_break(monkeypatch):
    bot, acc, ctx = _brk(monkeypatch, "0.5")
    bot.on_bar("X", Bar(0, 109, 111, 109, 111), ctx)
    q1 = acc.sleeves["breakout"].pos("X").qty
    bot.on_hour("X", [Bar(0, 109, 111, 108, 109)], ctx)          # вернулись под уровень — ложный пробой
    assert acc.sleeves["breakout"].pos("X").qty == q1 and "add" not in bot.st["X"]


def test_breakout_full_size_when_off(monkeypatch):
    bot, acc, ctx = _brk(monkeypatch, "0")
    bot.on_bar("X", Bar(0, 109, 111, 109, 111), ctx)
    assert "add" not in bot.st["X"] and acc.sleeves["breakout"].pos("X").qty > 0


def test_arena_speed_twins_and_main_from_env(monkeypatch):
    from tradebot.crypto import arena
    monkeypatch.setenv("TREND_EARLY", "0.5")
    assert TrendBot(["X"])._early_frac() == 0.0                     # арена не берёт настройку основного
    assert TrendBot.speed_from_env(TrendBot(["X"]))._early_frac() == 0.5
    assert arena.ARENA_BOTS["trend_early"](["BTC"])._early_frac() == 0.5
    assert arena.ARENA_BOTS["trend_retry1h"](["BTC"]).retry_1h is True


def test_trend_early_starter_narrow_stop_then_wide_after_confirm(monkeypatch):
    monkeypatch.setenv("TREND_EARLY_STOP_H", "1.5")
    bot, acc, hist, ctx = _setup(monkeypatch)
    hist[-15:-1] = [Bar(b.t, b.close, b.close + 1, b.close - 1, b.close) for b in hist[-15:-1]]   # часовой диапазон 2
    bot.on_hour("X", hist, ctx)
    s = bot.st["X"]
    assert abs(s["estop"] - (s["entry"] - 1.5 * (13 * 2.0 + 200.0) / 14)) < 1e-6
    assert bot.guard_stop("X", 1.0) == s["estop"]
    bot.on_bar("X", Bar(641 * 3600 + 60, 300, 300, s["estop"] - 0.1, s["estop"] - 0.1), ctx)   # узкий стоп сработал
    assert acc.sleeves["trend"].pos("X").qty == 0
    hist += [Bar((641 + i) * 3600, 300, 301, 299, 300) for i in range(3)]
    bot.on_hour("X", hist, ctx)                                   # подтверждение: полный вход, стоп широкий
    assert acc.sleeves["trend"].pos("X").qty > 0 and "estop" not in s
