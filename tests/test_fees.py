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


def test_fee_edge_per_bot_copy(tmp_path):
    """04.12 общая модель: у копии арены своё «ход ≥ k× издержек» (атрибут fee_edge), остальные — FEE_EDGE_MULT."""
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    e.account.fill("grid", "SOL", 100 / p, p, True, "тест", edge=0.005)     # 0,5% ≥ 3 × ~0,12%: проходит
    assert e.account.last_filled > 0
    next(b for b in e.bots if b.name == "grid").fee_edge = 5.0
    e.account.fill("grid", "SOL", 100 / p, p, True, "тест", edge=0.005)     # 0,5% < 5 × ~0,12%: отказ
    assert e.account.last_filled == 0 and "комиссия съест прибыль" in e.brain.recent[-1][7]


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


def _trend_signal(closed: bool):
    """Сырые свечи: долгий рост, потом обвал — EMA разворачиваются вниз. В момент сигнала входы закрыты (closed)."""
    bot, acc = TrendBot(["X"], fast=2, slow=3, atr_n=3), _acc()
    hist, t, p = [], 0, 100.0
    for r in [0.002] * 80 + [-0.03] * 8:
        o, p = p, p * (1 + r)
        hist.append(Bar(t, o, max(o, p) * 1.001, min(o, p) * 0.999, p))
        t += 3600
        if t % 14400 == 0:
            bot.on_hour("X", hist, Ctx(acc, {"X": p}, 1.0, not closed, t))
        if bot.st["X"].get("sig") == -1:
            break
    return bot, acc, hist, t, p


def _flat_4h(bot, acc, hist, t, p, can_open=True, drift=0.0):
    for _ in range(4):
        o, p = p, p * (1 + drift)
        hist.append(Bar(t, o, max(o, p) * 1.0005, min(o, p) * 0.9995, p))
        t += 3600
        if t % 14400 == 0:
            bot.on_hour("X", hist, Ctx(acc, {"X": p}, 1.0, can_open, t))
    return t, p


def test_trend_retries_entry_missed_at_signal():
    """Аудит 01.12: сигнал пришёл, когда входы были закрыты (мозг отказал / пауза) — раньше бот ждал следующего
    разворота EMA. Теперь на следующей 4ч свече, пока сигнал жив и цена рядом с ценой сигнала, входит."""
    bot, acc, hist, t, p = _trend_signal(closed=True)
    assert bot.st["X"]["sig"] == -1 and acc.sleeves["trend"].pos("X").qty == 0 and "lim" not in bot.st["X"]
    t, p = _flat_4h(bot, acc, hist, t, p)
    assert acc.sleeves["trend"].pos("X").qty < 0 or "lim" in bot.st["X"]
    if "lim" in bot.st["X"]:
        assert "повтор входа" in bot.st["X"]["lim"]["why"]


def test_trend_no_retry_after_stop_or_when_price_ran_away():
    bot, acc, hist, t, p = _trend_signal(closed=True)
    bot.st["X"]["stopped"] = True                                       # после стопа ждём разворота, как раньше
    _flat_4h(bot, acc, hist, t, p)
    assert acc.sleeves["trend"].pos("X").qty == 0 and "lim" not in bot.st["X"]
    bot, acc, hist, t, p = _trend_signal(closed=True)
    atr = bot.st["X"]["atr"]
    bot.st["X"]["sig_px"] = p + 3 * atr                                 # цена уже ушла от сигнала дальше 1 ATR
    _flat_4h(bot, acc, hist, t, p)
    assert acc.sleeves["trend"].pos("X").qty == 0 and "lim" not in bot.st["X"]


def test_grid_lots_follow_real_position_no_phantom_short():
    """Аудит 01.12: позицию сетки урезали снаружи, а лоты остались — продажа лота по цели открывала шорт без стопа."""
    from tradebot.crypto.strategies import GridBot
    acc = PaperAccount({"grid": 1000.0}, 0.0002, 0.0005, 0.0005)
    bot = GridBot(["X"], levels=4)
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, 100.0, 100.0, 95.0, 95.5), ctx)          # падение: сетка купила лоты
    lots = bot.st["X"]["lots"]
    assert len(lots) >= 2
    pos = acc.sleeves["grid"].pos("X").qty
    acc.fill("grid", "X", -pos / 2, 95.5, False, "снаружи: урезали половину")   # книга ситуаций / Центр
    bot.on_bar("X", Bar(60, 95.5, 104.0, 95.4, 103.5), ctx)          # рост: все цели лотов достигнуты
    assert acc.sleeves["grid"].pos("X").qty >= -1e-12                 # встречного шорта нет
    acc.close("grid", "X", 103.5, "снаружи: стоп-дублёр закрыл")
    bot.on_bar("X", Bar(120, 103.5, 103.6, 103.4, 103.5), ctx)
    assert acc.sleeves["grid"].pos("X").qty >= -1e-12 and not bot.st["X"]["lots"]
