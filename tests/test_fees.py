"""v1.8: лимитные входы (мейкер) и фильтр мозга «комиссия не должна съедать прибыль»."""
import pytest

from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.strategies import Ctx, LadderBot, TrendBot
from test_crypto import _eng


def _acc():
    return PaperAccount({"trend": 1000.0, "ladder": 1000.0}, 0.0002, 0.0005, 0.0005)


def test_brain_rejects_trade_eaten_by_fees(tmp_path):
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    e.account.fill("grid", "SOL", 100 / p, p, True, "тест", edge=0.002)     # ждём 0,2%, а вход+выход ~0,12%
    assert e.account.last_filled == 0 and "комиссия съест прибыль" in e.brain.recent[-1][7]
    e.account.fill("grid", "SOL", 100 / p, p, True, "тест", edge=0.02)      # шаг сетки 2%: проходит
    assert e.account.last_filled > 0
    e.account.fill("breakout", "SOL", 100 / p, p, False, "тест", edge=0.004)  # по рынку дороже: 0,2% × 3 > 0,4%
    assert e.account.last_filled == 0
    e.account.fill("breakout", "SOL", 100 / p, p, False, "тест")              # без оценки движения фильтр молчит
    assert e.account.last_filled > 0


def test_trend_limit_fills_as_maker_when_price_returns():
    bot, acc = TrendBot(["X"]), _acc()
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.st["X"] = {"sig": -1, "lim": {"usd": 500, "px": 100.0, "until": 7200, "why": "тест", "edge": 0.05}}
    bot._work_limit("X", Bar(60, 99.0, 99.5, 98.8, 99.2), ctx)          # цена ниже нашей продажи: ждём
    assert "lim" in bot.st["X"] and acc.sleeves["trend"].pos("X").qty == 0
    bot._work_limit("X", Bar(120, 99.2, 100.1, 99.1, 99.9), ctx)        # вернулась к 100: продали лимиткой
    pos = acc.sleeves["trend"].pos("X")
    assert pos.qty == pytest.approx(-5.0) and pos.avg == pytest.approx(100.0)   # без проскальзывания
    assert acc.sleeves["trend"].fees == pytest.approx(500 * 0.0002)              # мейкерская комиссия
    assert bot.st["X"]["entry"] == pytest.approx(100.0) and "lim" not in bot.st["X"]


def test_trend_limit_falls_back_to_market_after_hour():
    bot, acc = TrendBot(["X"]), _acc()
    ctx = Ctx(acc, {"X": 95.0}, 1.0, True, 0)
    bot.st["X"] = {"sig": -1, "lim": {"usd": 500, "px": 100.0, "until": 3600, "why": "тест", "edge": 0.05}}
    bot._work_limit("X", Bar(3540, 96.0, 96.5, 94.5, 95.0), ctx)        # не вернулась за час: по рынку
    pos = acc.sleeves["trend"].pos("X")
    assert pos.qty == pytest.approx(-500 / 95.0) and pos.avg < 95.0      # рынок с проскальзыванием
    assert acc.sleeves["trend"].fees == pytest.approx(500 * 0.0005, rel=1e-3)


def _trend_run(tail):
    bot, acc = TrendBot(["X"], fast=2, slow=3, atr_n=3), _acc()
    hist, t, p = [], 0, 100.0
    for i, r in enumerate([0.002] * 80 + tail):
        o, p = p, p * (1 + r)
        hist.append(Bar(t, o, max(o, p) * 1.001, min(o, p) * 0.999, p))
        t += 3600
        if t % 14400 == 0:
            bot.on_hour("X", hist, Ctx(acc, {"X": p}, 1.0, True, t))
        if bot.st["X"].get("sig") == -1:
            break
    return bot, acc


def test_trend_strong_move_enters_at_market_and_normal_signal_waits():
    bot, acc = _trend_run([-0.0015] * 80)                               # спокойный разворот вниз: лимитка
    assert bot.st["X"]["sig"] == -1 and "lim" in bot.st["X"] and acc.sleeves["trend"].pos("X").qty == 0
    bot, acc = _trend_run([-0.03] * 8)                                  # обвал: сразу по рынку, шорт
    assert bot.st["X"]["sig"] == -1 and "lim" not in bot.st["X"] and acc.sleeves["trend"].pos("X").qty < 0
    assert "сильное движение" in "".join(str(v) for v in bot.st["X"].values()) or acc.sleeves["trend"].fees > 0


def test_ladder_starts_with_limit_order():
    bot, acc = LadderBot(["X"]), _acc()
    bot.st["X"]["regime"] = True
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 86400)
    bot.on_bar("X", Bar(86400, 100.0, 100.2, 99.9, 100.1), ctx)         # ставим лимитку по 100.1
    assert acc.sleeves["ladder"].pos("X").qty == 0 and bot.st["X"]["lim"] == pytest.approx(100.1)
    bot.on_bar("X", Bar(86460, 100.2, 100.4, 100.15, 100.3), ctx)       # ушла вверх: переставили
    assert bot.st["X"]["lim"] == pytest.approx(100.3)
    bot.on_bar("X", Bar(86520, 100.3, 100.35, 100.0, 100.2), ctx)       # вернулась: купили мейкером
    pos = acc.sleeves["ladder"].pos("X")
    assert pos.qty > 0 and pos.avg == pytest.approx(100.3)
    assert acc.sleeves["ladder"].fees == pytest.approx(pos.qty * 100.3 * 0.0002)
