"""05.12 разбор обвала BTC (Станислав 13:36 NY): тренд торговал копейками ($7–116), без повторных входов и доливок.
Сторожа: размер — от риска счёта; повторный вход на пробое канала после стопа; доливки с подтягиванием стопа и
безубытком всей позиции после второй."""
import pytest

from tradebot.crypto.market import Bar
from tradebot.crypto.strategies import Ctx
from test_fees import _trend_signal, _flat_4h


def test_size_from_account_risk_not_coin_share(monkeypatch):
    monkeypatch.setenv("LEARNING_MODE", "off")
    bot, acc, hist, t, p = _trend_signal(closed=True)
    ctx = Ctx(acc, {"X": p}, 1.0, True, t)
    base, _ = bot._cap_by_stop(ctx, p, p * 1.05, 100.0)
    assert base == 100.0                                            # выкл — как было
    bot.risk_acct = 0.01
    usd, why = bot._cap_by_stop(ctx, p, p * 1.05, 100.0)
    eq = acc.equity({"X": p})
    assert usd == pytest.approx(0.01 * eq / 0.05, rel=1e-6) and "риску счёта" in why


def test_reentry_on_new_channel_break_after_stop():
    bot, acc, hist, t, p = _trend_signal(closed=True)
    bot.st["X"]["stopped"] = True
    bot.st["X"]["entry"] = p                                        # остаток закрытой позиции
    _flat_4h(bot, acc, hist, t, p)
    assert acc.sleeves["trend"].pos("X").qty == 0 and "lim" not in bot.st["X"]   # без флага — ждём разворота
    bot, acc, hist, t, p = _trend_signal(closed=True)
    bot.st["X"]["stopped"] = True
    bot.st["X"]["entry"] = p
    bot.reentry_n = 3
    _flat_4h(bot, acc, hist, t, p, drift=-0.02)                     # новый минимум канала по ходу шорта
    s = bot.st["X"]
    assert acc.sleeves["trend"].pos("X").qty < 0 or "lim" in s
    assert not s.get("stopped")


def test_adds_grow_and_lift_stop_to_breakeven():
    bot, acc, hist, t, p = _trend_signal(closed=True)
    bot.adds, bot.add_atr = 3, 1.0
    t, p = _flat_4h(bot, acc, hist, t, p)                           # повторный вход (сигнал жив, цена рядом)
    s = bot.st["X"]
    if "lim" in s:                                                  # лимитка — исполним по рынку
        bot._work_limit("X", Bar(s["lim"]["until"], p, p, p, p), Ctx(acc, {"X": p}, 1.0, True, t))
    q0 = acc.sleeves["trend"].pos("X").qty
    assert q0 < 0 and "entry" in s
    atr = s["atr"]
    sizes = []
    for i in range(2):                                              # два хода вниз по 1,2 ATR — две доливки
        p2 = p - 1.2 * atr * (i + 1)
        before = acc.sleeves["trend"].pos("X").qty
        bot._add("X", Ctx(acc, {"X": p2}, 1.0, True, t), -1, atr, p2)
        sizes.append(before - acc.sleeves["trend"].pos("X").qty)
    assert bot.st["X"]["adds"] == 2 and sizes[1] > sizes[0] > 0     # доливка растёт ×1 → ×1,5
    avg = acc.sleeves["trend"].pos("X").avg
    assert s["cstop"] <= avg * 0.998 + 1e-9                         # шорт: стоп всей позиции не хуже безубытка
    assert bot.guard_stop("X", acc.sleeves["trend"].pos("X").qty) == s["cstop"]


def test_golden_budget_of_trend_is_trade_law_in_learning(tmp_path, monkeypatch):
    """«Да» Станислава 13:40 NY: золотой бюджет позиции тренда = 1,5% счёта в обучении; сетка — как была; без обучения — как было."""
    from tradebot.crypto import pilot
    from test_crane import main_engine
    e = main_engine(tmp_path)
    eq = e.account.equity(e.prices)
    monkeypatch.setenv("LEARNING_MODE", "off")
    old_t, old_g = pilot.gold_budget(e, "trend"), pilot.gold_budget(e, "grid")
    monkeypatch.setenv("LEARNING_MODE", "on")
    assert pilot.gold_budget(e, "trend") == pytest.approx(max(old_t, 0.015 * eq))
    assert pilot.gold_budget(e, "grid") == pytest.approx(old_g)
    monkeypatch.setenv("GOLDEN_TRADE_LAW", "")
    assert pilot.gold_budget(e, "trend") == pytest.approx(old_t)


def test_trend_book_ceiling_is_capsule_share_of_budget(tmp_path, monkeypatch):
    from tradebot.crypto import pilot, riskdial
    from test_crane import main_engine
    e = main_engine(tmp_path)
    monkeypatch.setenv("LEARNING_MODE", "on")
    px = e.prices["SOL"]
    cap = riskdial.capsule_var_share() * riskdial.core_cap_usd(e)
    eq_bot = e.account.sleeves["trend"].equity(e.prices)
    assert cap > pilot.BOOK_RISK_MAX * eq_bot                      # сторож: бюджет счёта шире 4% капитала рукава
    q = 0.9 * cap / (0.05 * px)                                    # заявка с риском ~0,9 потолка капсулы
    k, why = pilot.risk_room(e, "trend", "SOL", q, px)
    assert k > 0, why                                              # раньше: 4% рукава — отказ
    monkeypatch.setenv("BOOK_CEIL_BUDGET", "off")
    k2, _ = pilot.risk_room(e, "trend", "SOL", q, px)
    assert k2 < k
