"""Устав пула ботов (charter.py, 04.12)."""
import importlib

from tradebot.crypto import charter, regime_book


def test_every_rule_has_executor_module():
    for code, _, mod in charter.RULES:
        importlib.import_module(f"tradebot.crypto.{mod}")


def test_families_cover_regime_book_and_have_stop_and_trail():
    fams = set(regime_book.FAMILY_BY_CLASS.values())
    assert fams <= set(charter.FAMILIES)
    for f, c in charter.FAMILIES.items():
        assert c["stop"] and c["trail"] and c["regimes"], f
        for reg in c["regimes"]:
            assert f in regime_book.BOOK[reg] or f == "control", (f, reg)


def test_family_of_names():
    assert charter.family_of("ladder_brain") == "meanrev"
    assert charter.family_of("sch_grid_short") == "grid"
    assert charter.family_of("orig_trend") == "trend"
    assert charter.family_of("cta") == "trend"
    assert charter.family_of("xyz") is None


def test_health_flags_pennies_before_steamroller():
    rows = [{"bot": "ladder", "result_usd": "1"}] * 30 + [{"bot": "ladder", "result_usd": "-40"}] * 2
    rows += [{"bot": "trend", "result_usd": "3"}] * 10 + [{"bot": "trend", "result_usd": "-60"}] * 10
    rows += [{"bot": "grid", "result_usd": "2"}] * 15 + [{"bot": "grid", "result_usd": "-1"}] * 10
    rep = {r["bot"]: r for r in charter.health(rows, min_n=20)}
    assert rep["ladder"]["verdict"] == "копейки перед катком"
    assert rep["trend"]["verdict"] == "режет прибыль"
    assert rep["grid"]["verdict"] == "в норме"
    assert "копейки" in charter.text(list(rep.values()))


def _acc(name):
    from tradebot.crypto.paper import PaperAccount
    return PaperAccount({name: 10000.0}, 0.0002, 0.0005, 0.0)


def test_trend_chandelier_rides_and_exits_above_entry():
    """У6: люстра ведёт стоп за пиком и не отдаёт прибыль до исходного стопа; без неё — стоп от входа."""
    from tradebot.crypto.market import Bar
    from tradebot.crypto.strategies import Ctx, TrendBot
    bot, acc = TrendBot(["X"]), _acc("trend")
    bot.chand_atr, bot.chand_tight = 3.0, 1.5
    acc.fill("trend", "X", 10.0, 100.0, True, "тест")
    bot.st["X"].update(entry=100.0, atr=2.0, sig=1)
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    for i, p in enumerate([104, 108, 112, 116, 120]):        # ход +10 ATR
        bot.on_bar("X", Bar(i * 60, p - 1, p, p - 1.5, p), ctx)
    assert acc.sleeves["trend"].pos("X").qty > 0
    assert abs(bot.st["X"]["cstop"] - 114.0) < 1e-9            # 120 − 3×2
    bot.st["X"]["rev"] = True                                    # разворот по EMA20 → 1,5 ATR
    bot.on_bar("X", Bar(400, 120, 120.5, 119.5, 120), ctx)
    assert abs(bot.st["X"]["cstop"] - 117.5) < 1e-9            # 120.5 − 1.5×2
    bot.on_bar("X", Bar(460, 119, 119, 117, 117.5), ctx)
    assert acc.sleeves["trend"].pos("X").qty == 0
    assert bot.guard_stop("X", 0) is None


def test_ladder_take_turns_into_trailing():
    """У6: у лесенки цель включает скольжение; выход не ниже половины цели."""
    from tradebot.crypto.market import Bar
    from tradebot.crypto.strategies import Ctx, LadderBot
    bot, acc = LadderBot(["X"]), _acc("ladder")
    bot.tp_trail = 0.004
    acc.fill("ladder", "X", 10.0, 100.0, True, "тест")
    bot.st["X"].update(k=0, d=1, n0=1000.0, next=97.5, last=100.0)
    ctx = Ctx(acc, {"X": 100.0}, 1.0, True, 0)
    bot.on_bar("X", Bar(0, 100.0, 100.9, 100.0, 100.9), ctx)  # цель 100,8 пройдена
    assert acc.sleeves["ladder"].pos("X").qty > 0 and "tpk" in bot.st["X"]
    bot.on_bar("X", Bar(60, 100.9, 102.0, 100.9, 102.0), ctx)  # пик 102
    assert acc.sleeves["ladder"].pos("X").qty > 0
    bot.on_bar("X", Bar(120, 102.0, 102.0, 101.0, 101.2), ctx)  # отдача 0,4% от 102 = 101,592
    assert acc.sleeves["ladder"].pos("X").qty == 0


def test_shock_on_12h_crash_even_when_range_inflates(monkeypatch):
    """04.12: обвал −13,5% за 8 ч с раздутым диапазоном — шок по второму признаку (ход за 12 ч ≥ 6%)."""
    from tradebot.crypto.market import Bar
    from tradebot.crypto.regime_desk import RegimeDesk
    monkeypatch.setenv("SHOCK_MOVE_12H", "0.06")
    h, p, t = [], 60000.0, 0
    for i in range(400):                                  # спокойный рынок, диапазон ~1,5%
        h.append(Bar(t, p, p * 1.0075, p * 0.9925, p)); t += 3600
    for r in [-0.012] * 8:                                # −9% за 8 ч, свечи широкие (4% диапазон)
        o, p = p, p * (1 + r)
        h.append(Bar(t, o, o * 1.02, p * 0.98, p)); t += 3600
    d = RegimeDesk()
    d.update({"BTC": h}, ["BTC"])
    assert d.shock_until > d.t
    monkeypatch.setenv("SHOCK_MOVE_12H", "0")
    d2 = RegimeDesk()
    d2.update({"BTC": h}, ["BTC"])
    assert d2.shock_until == 0


def test_trend_size_capped_by_stop_budget():
    """04.12: размер тренда от стопа — убыток на стопе 2 ATR ≤ stop_budget капитала бота."""
    from tradebot.crypto.strategies import Ctx, TrendBot
    bot, acc = TrendBot(["X", "Y"]), _acc("trend")
    ctx = Ctx(acc, {"X": 100.0}, 3.0, True, 0)
    usd, why = bot._cap_by_stop(ctx, 100.0, 95.0, 15000.0)
    assert usd == 15000.0 and why == ""                       # выключено
    bot.stop_budget = 0.005
    usd, why = bot._cap_by_stop(ctx, 100.0, 95.0, 15000.0)
    assert abs(usd - 1000.0) < 1e-6 and "черепах" in why        # 0,5% × $10 000 / 5%
    usd, _ = bot._cap_by_stop(ctx, 100.0, 95.0, 500.0)
    assert usd == 500.0                                         # только уменьшает


def test_every_bot_in_exactly_one_capsule():
    """04.12: 6 капсул крипты (+ страховка и контроль вне 500%) — каждый бот арены, кошелька и ядра ровно в одной."""
    from tradebot.crypto import arena, toolkit
    coins = ["BTC", "ETH", "SOL"]
    seen = {}
    for n, f in arena.ARENA_BOTS.items():
        seen[n] = charter.capsule_of(n, f(coins))
    for b in toolkit.make_bots(coins):                # только рукава, у которых есть бот (не «знаем, не торгуем»)
        seen[b.name] = charter.capsule_of(b.name, b)
    for n in ("grid", "ladder", "trend", "breakout", "cta", "pairs", "relval", "hunt_long", "hunt_short"):
        seen[n] = charter.capsule_of(n)
    bad = {n: c for n, c in seen.items() if c not in charter.CAPSULES}
    assert not bad, bad
    assert sum(1 for c in charter.CAPSULES.values() if c["in_500"]) == 6


def test_capsule_meaning_not_class():
    c = charter.capsule_of
    assert c("strong_weak") == c("sch_alts_btc") == c("pairs") == "pairs"
    assert c("capit_bounce") == c("ladder") == "grid"
    assert c("rally_short") == c("sch_retest_short") == c("trend_brain_chand") == c("cta_trend") == "trend"
    assert c("fastbo_m5") == c("scalp_trail") == c("sch_hunt_short") == "hunters"
    assert c("basis_snap") == c("carry") == "carry"
    assert c("hedge_a15") == "insurance" and c("coin") == "control"
    assert c("liq_snap") == c("whale_follow") == "hybrids"
