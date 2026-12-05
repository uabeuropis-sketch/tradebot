"""v1.9: боты зарабатывают и на падении, мозг не даёт ботам спорить по одной монете."""
import pytest

from tradebot.crypto.market import Bar
from tradebot.crypto.paper import PaperAccount
from tradebot.crypto.strategies import BreakoutBot, Ctx, GridBot, LadderBot, market_regime
from test_crypto import _eng


def _acc(*bots):
    return PaperAccount({b: 1000.0 for b in bots}, 0.0002, 0.0005, 0.0005)


def _hist(n, r, p=100.0):
    out = []
    for i in range(n):
        o, p = p, p * (1 + r)
        out.append(Bar(i * 3600, o, max(o, p), min(o, p), p))
    return out


def test_regime_up_down_unclear():
    assert market_regime(_hist(1400, 0.0005)) == 1
    assert market_regime(_hist(1400, -0.0005)) == -1
    assert market_regime(_hist(100, -0.0005)) == 0                # мало истории
    h = _hist(1300, -0.0005) + _hist(100, 0.004, p=_hist(1300, -0.0005)[-1].close)
    assert market_regime(h) == 0                                   # отскок выше средней, но средняя ещё падает


def test_ladder_short_in_downtrend():
    bot, acc = LadderBot(["X"]), _acc("ladder")
    bot.on_hour("X", _hist(1400, -0.0005), None)
    assert bot.st["X"]["dir"] == -1
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 86400)
    bot.on_bar("X", Bar(86400, 100.0, 100.1, 99.8, 100.0), ctx)    # лимитка на продажу по 100
    bot.on_bar("X", Bar(86460, 99.9, 100.05, 99.9, 100.0), ctx)    # вернулась к 100: шорт открыт
    p = acc.sleeves["ladder"].pos("X")
    assert p.qty < 0 and p.avg == pytest.approx(100.0)
    bot.on_bar("X", Bar(86520, 100.0, 102.6, 100.0, 102.5), ctx)   # рост на 2,5%: добор шорта
    assert bot.st["X"]["k"] == 1
    avg = acc.sleeves["ladder"].pos("X").avg
    bot.on_bar("X", Bar(86580, 102.5, 102.5, avg * 0.99, avg * 0.99), ctx)   # падение ниже средней на 0,8%: тейк
    assert acc.sleeves["ladder"].pos("X").qty == 0 and acc.sleeves["ladder"].realized > 0


def test_grid_short_side_in_downtrend():
    bot, acc = GridBot(["X"]), _acc("grid")
    bot.on_hour("X", _hist(1400, -0.0005), None)
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, 100.0, 100.0, 100.0, 100.0), ctx)
    bot.on_bar("X", Bar(60, 100.0, 102.1, 100.0, 102.0), ctx)      # +2%: продали лот
    assert acc.sleeves["grid"].pos("X").qty < 0
    bot.on_bar("X", Bar(120, 102.0, 102.0, 99.9, 100.0), ctx)      # −2% от лота: откупили с прибылью
    assert acc.sleeves["grid"].pos("X").qty == 0 and acc.sleeves["grid"].realized > 0


def test_grid_switches_side_only_when_flat():
    bot, acc = GridBot(["X"]), _acc("grid")
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, 100.0, 100.0, 97.9, 98.0), ctx)         # лонг-лот куплен
    assert acc.sleeves["grid"].pos("X").qty > 0
    bot.st["X"]["want"] = -1                                       # рынок стал падающим
    bot.on_bar("X", Bar(60, 98.0, 98.5, 97.5, 98.2), ctx)
    assert bot.st["X"].get("side", 1) == 1 and acc.sleeves["grid"].pos("X").qty > 0   # пока лот открыт, сторона не меняется


def test_breakout_short_on_5day_low():
    bot, acc = BreakoutBot(["X"]), _acc("breakout")
    h = _hist(1400, -0.0005)
    bot.on_hour("X", h, None)
    ll5 = bot.st["X"]["ll5"]
    ctx = Ctx(acc, {"X": ll5}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, ll5 * 1.001, ll5 * 1.001, ll5 * 0.99, ll5 * 0.995), ctx)
    assert acc.sleeves["breakout"].pos("X").qty < 0
    hh2 = bot.st["X"]["hh2"]
    bot.on_bar("X", Bar(60, hh2, hh2 * 1.01, hh2, hh2 * 1.005), ctx)   # выход по 2-дневному максимуму
    assert acc.sleeves["breakout"].pos("X").qty == 0


def test_brain_blocks_opposite_positions_between_bots(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HARD", "off")     # проверяем другой механизм на искусственном рынке; свод — tests/test_codex.py
    e = _eng(tmp_path)
    p = e.prices["SOL"]
    """05.12 Д-66 по семьям: встречная позиция запрещена внутри одной семьи (тренд против CTA ядра), а разные идеи
    (тренд и сетка) могут держать встречные позиции — как поды фондов, неттинг на исполнении."""
    e.account.fill("trend", "SOL", -100 / p, p, False, "тест")         # тренд в шорте
    e.account.fill("grid", "SOL", 50 / p, p, True, "тест")             # сетка — другая идея: встречно можно
    assert e.account.last_filled > 0, e.brain.recent[-1][7]
    from tradebot.crypto import regime_book
    monkeypatch.setattr(regime_book, "family", lambda b: "одна")       # та же семья: встречно нельзя
    e.account.fill("breakout", "SOL", 50 / p, p, True, "тест")
    assert e.account.last_filled == 0 and "конфликт" in e.brain.recent[-1][7] and "семья" in e.brain.recent[-1][7]
    e.account.fill("ladder", "SOL", -50 / p, p, True, "тест")          # в ту же сторону можно
    assert e.account.last_filled < 0
    e.account.fill("trend", "SOL", 100 / p, p, False, "тест")          # выход тренда не блокируется
    assert e.account.sleeves["trend"].pos("SOL").qty == pytest.approx(0, abs=1e-12)


def test_btc_hourly_move_alert(tmp_path):
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["BTC"], state_dir=tmp_path), persist=False)
    e.prices["SOL"] = 100.0
    t, p = 1_700_000_000, 60000.0
    for i in range(40):                                  # спокойно: тревоги нет
        e.on_bar("BTC", Bar(t + i * 60, p, p, p, p), 60)
    assert not any("⚡" in x for x in e.events)
    for i in range(40, 60):                              # −6% за 20 минут: одна тревога
        p *= 0.997
        e.on_bar("BTC", Bar(t + i * 60, p, p, p, p), 60)
    alerts = [x for x in e.events if "⚡" in x]
    assert len(alerts) == 1 and "упал" in alerts[0] and "плечо" in alerts[0]


def test_grid_stops_adding_lots_against_regime():
    bot, acc = GridBot(["X"]), _acc("grid")
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, 100.0, 100.0, 97.9, 98.0), ctx)          # лонг-лот 1
    q1 = acc.sleeves["grid"].pos("X").qty
    bot.st["X"]["want"] = -1                                        # рынок стал падающим
    bot.on_bar("X", Bar(60, 98.0, 98.0, 95.9, 96.0), ctx)           # ещё −2%: второй лот НЕ покупаем
    assert acc.sleeves["grid"].pos("X").qty == pytest.approx(q1)
    bot.on_bar("X", Bar(120, 96.0, 100.1, 96.0, 100.0), ctx)        # старый лот закрывается с прибылью
    assert acc.sleeves["grid"].pos("X").qty == 0 and acc.sleeves["grid"].realized > 0


def test_ladder_confirm_waits_for_hour_in_trade_side():
    """03.12 вызов №270: копия арены ladder_confirm входит, только когда закрытый час идёт в сторону сделки."""
    from tradebot.crypto.arena import ARENA_BOTS
    bot, acc = ARENA_BOTS["ladder_confirm"](["X"]), None
    assert bot.confirm_hour is True and not getattr(LadderBot(["X"]), "confirm_hour", False)
    bot.name = "ladder"
    acc = _acc("ladder")
    h = _hist(1400, -0.0005)
    h[-1] = Bar(h[-1].t, 99.0, 100.5, 98.9, 100.4)                # последний час закрылся ростом — против шорта
    bot.on_hour("X", h, None)
    bot.st["X"]["dir"] = -1
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 86400)
    for t in (86400, 86460):
        bot.on_bar("X", Bar(t, 100.0, 100.1, 99.8, 100.0), ctx)
    assert acc.sleeves["ladder"].pos("X").qty == 0               # ждёт подтверждения
    h[-1] = Bar(h[-1].t, 100.4, 100.5, 99.0, 99.1)                # час закрылся падением
    bot.on_hour("X", h, None)
    bot.st["X"]["dir"] = -1
    for t in (86520, 86580):
        bot.on_bar("X", Bar(t, 100.0, 100.1, 99.8, 100.0), ctx)
    assert acc.sleeves["ladder"].pos("X").qty < 0
