"""Динамичные лимиты риска (riskdial.py, 04.12): общий пул, уверенность, защита от просадки, уровни монет."""
import pytest

from tradebot.crypto import arena, drills, pilot, riskdial


def _grid_full(tmp_path, monkeypatch):
    """Сетка заняла свой лимит риска, остальные боты простаивают."""
    # механизм займа проверяем на книге рукава (4% капитала); на основном с 05.12 потолок — доля бюджета счёта
    monkeypatch.setenv("BOOK_CEIL_BUDGET", "off")
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name == "grid")
    bot.stop = 0
    coins = [c for c in bot.coins if c in e.prices]
    monkeypatch.setattr(pilot, "GOLD_SLOTS", len(coins) - 1)
    eq = e.account.sleeves["grid"].equity(e.prices)
    for c in coins[:pilot.GOLD_SLOTS]:
        e.account.sleeves["grid"].positions[c] = type(e.account.sleeves["grid"].pos(c))(
            qty=0.05 * eq / e.prices[c], avg=e.prices[c])
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "B")
    riskdial.STATS["pool"].clear()
    return e, coins[-1], eq


def test_dd_curve_and_day_curve():
    assert riskdial.dd_curve(0.0) == 1.0 and riskdial.dd_curve(-0.05) == 1.0
    assert riskdial.dd_curve(-0.075) == pytest.approx(0.75)
    assert riskdial.dd_curve(-0.12) == 0.5 and riskdial.dd_curve(-0.18) == 0.25
    assert riskdial.day_curve(-0.01) == 1.0 and riskdial.day_curve(-0.02) == 0.5


def test_pool_lends_idle_budget_only_when_on(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    q = 0.05 * eq / e.prices[other]
    monkeypatch.delenv("RISK_POOL", raising=False)
    assert pilot.risk_room(e, "grid", other, q, e.prices[other])[0] == 0.0          # выключено — как раньше
    monkeypatch.setenv("RISK_POOL", "on")
    k, _ = pilot.risk_room(e, "grid", other, q, e.prices[other])
    assert k > 0 and riskdial.STATS["pool"]["заём"] >= 1


def test_pool_never_above_double_own_limit_and_day_law(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    monkeypatch.setenv("RISK_POOL", "on")
    cap = pilot.book_risk(e, "grid") * eq
    ex, _ = riskdial.pool_extra(e, "grid", cap, eq, other)
    assert 0 < ex <= cap + 1e-9                                                    # не больше своего лимита ещё раз
    budget, used, loans, school = riskdial._core_budget(e)
    acc = e.account.equity(e.prices)
    assert budget + school + riskdial.gap_mult("B") * (loans + ex) <= riskdial.DAY_LAW * acc + 1e-6


def test_pool_closed_on_bad_day_and_small_coins(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    monkeypatch.setenv("RISK_POOL", "on")
    cap = pilot.book_risk(e, "grid") * eq
    e.day_start_equity = e.account.equity(e.prices) / 0.98                           # день −2%
    assert riskdial.pool_extra(e, "grid", cap, eq, other)[0] == 0.0
    e.day_start_equity = e.account.equity(e.prices)
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "C")
    ex, why = riskdial.pool_extra(e, "grid", cap, eq, other)
    assert ex == 0.0 and "мелкая" in why


def test_pool_not_for_school_and_arena(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    monkeypatch.setenv("RISK_POOL", "on")
    assert not riskdial.pool_on(e, "sch_grid_short")
    e.arena_names = {}
    assert not riskdial.pool_on(e, "grid")


def test_conviction_modes(tmp_path, monkeypatch):
    e = drills._engine(tmp_path, persist=True)
    monkeypatch.setattr(riskdial, "_brain_conf", lambda *a: None)   # проверяем факторы лимитов без оценки мозга
    monkeypatch.setattr(riskdial, "twin_proof", lambda eng, b: (True, "двойник доказал"))
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("тренд за", 1.0), ("BTC за", 1.0), ("разведка", 1.0)])
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "A")
    monkeypatch.setenv("RISK_CONV", "down")
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0                     # основной пока не поднимает
    monkeypatch.setenv("RISK_CONV", "on")
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 2.0
    assert riskdial.conviction(e, "grid", "BTC", 1)[0] == 1.0                      # лоты сетки не поднимаем
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "C")
    assert riskdial.conviction(e, "trend", "PEPE", 1)[0] == 1.0                    # мелкая монета — узкий коридор
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("тренд против", -1.0), ("BTC против", -1.0)])
    monkeypatch.setenv("RISK_CONV", "down")
    m, why = riskdial.conviction(e, "trend", "BTC", 1)
    assert m == 0.5 and "уверенность" in why
    monkeypatch.setenv("RISK_CONV", "off")
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0


def test_drawdown_cuts_new_entries_in_brain(tmp_path, monkeypatch):
    e = drills._engine(tmp_path, persist=True)
    coin = "SOL"
    px = e.prices[coin]
    eq = e.account.equity(e.prices)
    q = 0.002 * eq / px
    monkeypatch.setenv("RISK_DD", "off")
    a2, v2, _ = e.brain._check_open("grid", coin, q, px, False, maker=True)
    assert a2 > 0 and v2 == "одобрено"
    monkeypatch.setenv("RISK_DD", "on")
    e.peak = eq / 0.88                                                              # просадка −12% → ×0,5
    m, why = riskdial.dd_mult(e, "grid")
    assert m == 0.5 and "просадк" in why
    a1, v1, w1 = e.brain._check_open("grid", coin, q, px, False, maker=True)
    assert a1 == pytest.approx(a2 * 0.5) and v1 == "урезано" and "просадк" in w1


def test_tiers_and_gap():
    from types import SimpleNamespace
    eng = SimpleNamespace(hist={}, all_coins=["BTC", "NEAR"])
    assert riskdial.tier(eng, "BTC") == "A" and riskdial.tier(eng, "PEPE") == "C"
    assert riskdial.tier(eng, "NEAR") == "B" and riskdial.tier(eng, "NEWCOIN") == "C"
    assert riskdial.gap_mult("A") < riskdial.gap_mult("B") < riskdial.gap_mult("C")


def test_arena_twins_registered():
    for n in ("trend_dial", "breakout_dial", "grid_dial"):
        assert n in arena.SHADOWS and arena.SHADOWS[n][2].get("risk_dial")


def test_upsized_positions_capped_at_third_of_risk(tmp_path, monkeypatch):
    e = drills._engine(tmp_path, persist=True)
    monkeypatch.setattr(riskdial, "_brain_conf", lambda *a: None)   # проверяем факторы лимитов без оценки мозга
    monkeypatch.setattr(riskdial, "twin_proof", lambda eng, b: (True, "двойник доказал"))
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("a", 1.0), ("b", 1.0), ("c", 1.0)])
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "A")
    monkeypatch.setenv("RISK_CONV", "on")
    monkeypatch.setattr(riskdial, "up_share", lambda eng: 0.2)
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 2.0
    monkeypatch.setattr(riskdial, "up_share", lambda eng: 0.4)
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0


def test_brain_conf_needs_proof_and_no_objections(tmp_path, monkeypatch):
    e = drills._engine(tmp_path, persist=True)
    monkeypatch.setattr(riskdial, "twin_proof", lambda eng, b: (True, "двойник доказал"))
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("a", 1.0)])
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "A")
    monkeypatch.setenv("RISK_CONV", "on")
    riskdial.register_conf(lambda eng, b, c, s: {"conf": 1.5, "why": "x", "objections": 0, "proven": True})
    try:
        assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 2.0
        riskdial.register_conf(lambda eng, b, c, s: {"conf": 1.5, "why": "x", "objections": 1, "proven": True})
        assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0
        riskdial.register_conf(lambda eng, b, c, s: {"conf": 0.5, "why": "x", "objections": 0, "proven": False})
        assert riskdial.conviction(e, "trend", "BTC", 1)[0] == pytest.approx(0.675)
    finally:
        riskdial.BRAIN_CONF.clear()


def test_small_coin_notional_cap(tmp_path, monkeypatch):
    e = drills._engine(tmp_path, persist=True)
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "C")
    acc = e.account.equity(e.prices)
    cap, why = riskdial.tier_cap(e, "PEPE", 1)
    assert cap == pytest.approx(0.10 * acc) and "скама" in why
    e.account.sleeves["grid"].positions["PEPE"] = type(e.account.sleeves["grid"].pos("PEPE"))(
        qty=0.08 * acc / e.prices["PEPE"], avg=e.prices["PEPE"])
    assert riskdial.tier_cap(e, "PEPE", 1)[0] == pytest.approx(0.02 * e.account.equity(e.prices), rel=1e-3)
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "A")
    assert riskdial.tier_cap(e, "BTC", 1) is None


def test_brain_conf_blocks_upsize_without_proof(tmp_path, monkeypatch):
    """Подключённая оценка мозга (brainconf): без живого доказательства или с доводом отца ×>1 нет."""
    e = drills._engine(tmp_path, persist=True)
    monkeypatch.setattr(riskdial, "twin_proof", lambda eng, b: (True, "двойник доказал"))
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("a", 1.0), ("b", 1.0), ("c", 1.0)])
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "A")
    monkeypatch.setenv("RISK_CONV", "on")
    monkeypatch.setattr(riskdial, "up_share", lambda eng: 0.0)
    monkeypatch.setattr(riskdial, "_brain_conf", lambda *a: {"conf": 1.5, "why": "x", "objections": 0, "proven": False})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0
    monkeypatch.setattr(riskdial, "_brain_conf", lambda *a: {"conf": 1.5, "why": "x", "objections": 1, "proven": True})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0
    monkeypatch.setattr(riskdial, "_brain_conf", lambda *a: {"conf": 1.5, "why": "x", "objections": 0, "proven": True})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 2.0


def test_market_side_modes(tmp_path, monkeypatch):
    """04.12 Станислав: «BTC без приоритета, только то, что в плюс». hard — отказ как раньше; soft — высокая бета при
    сильном BTC — урезание, иначе своим ходом; mid — высокая бета при сильном BTC — отказ."""
    from tradebot.crypto import factor, scenarios
    e = drills._engine(tmp_path, step=0.003)
    c = next(x for x in e.all_coins if x != "BTC")
    monkeypatch.setenv("MARKET_SIDE_GUARD", "on")
    monkeypatch.setenv("CODEX_HARD", "off")
    monkeypatch.delenv("MARKET_SIDE_MODE", raising=False)
    q, _, why = e.brain._check_open("trend", c, -1.0, e.prices[c], False, maker=True)
    if "против рынка: BTC" not in why:
        pytest.skip("синтетика не дала роста BTC")
    monkeypatch.setattr(scenarios, "beta", lambda eng, coin: 0.9)
    monkeypatch.setattr(factor, "strong", lambda eng: 1)
    monkeypatch.setenv("MARKET_SIDE_MODE", "mid")
    q, _, why = e.brain._check_open("trend", c, -1.0, e.prices[c], False, maker=True)
    assert q == 0 and "высокая бета" in why
    monkeypatch.setenv("MARKET_SIDE_MODE", "soft")
    q, _, why = e.brain._check_open("trend", c, -1.0, e.prices[c], False, maker=True)
    assert "против рынка: BTC" not in why or "×" in why
    monkeypatch.setattr(scenarios, "beta", lambda eng, coin: 0.4)
    q, _, why = e.brain._check_open("trend", c, -1.0, e.prices[c], False, maker=True)
    assert "против рынка: BTC" not in why


def test_dial_snapshot_reports_over_and_real_loans(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    monkeypatch.setenv("RISK_POOL", "on")
    q = 0.05 * eq / e.prices[other]
    assert pilot.risk_room(e, "grid", other, q, e.prices[other])[0] > 0
    assert (e.__dict__.get("_dial_lent") or {}).get("grid", 0) > 0          # займ записан как выданный
    snap = riskdial.snapshot(e)["core"]
    assert "over" in snap and snap["over"] >= 0 and isinstance(snap["over_bots"], dict)


def test_core_cap_limits_directional_and_frees_hedge(tmp_path, monkeypatch):
    """04.12 плечо 200–300%: сумма стопов ядра ≤ −3% дня; встречная нога (хедж) не ограничивается."""
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    monkeypatch.setenv("RISK_CORE_CAP", "0.005")                 # потолок 0,5% счёта — уже занят сеткой
    eff, gross, how = riskdial.core_risk(e)
    assert 0 < eff <= gross + 1e-9 and "чистый" in how
    cap = riskdial.core_cap_usd(e)
    assert cap == pytest.approx(0.005 * e.account.equity(e.prices))
    # ещё лонг той же стороны — урезан
    ok, why = riskdial.core_room(e, "grid", other, 1, 0.01 * eq, 0.05 * eq)
    if eff >= cap:
        assert ok == 0.0 and "общий риск" in why
    else:
        assert ok < 0.01 * eq
    # шорт монеты, где у ядра лонг, — хедж: не урезается
    held = next(c for c, p in e.account.sleeves["grid"].positions.items() if (p.qty or 0) > 0)
    ok2, _ = riskdial.core_room(e, "trend", held, -1, 1.0, 1.0)
    assert ok2 == 1.0
    monkeypatch.setenv("RISK_CORE_CAP", "off")
    assert riskdial.core_room(e, "grid", other, 1, 0.01 * eq, 0.05 * eq)[0] == pytest.approx(0.01 * eq)


def test_core_cap_only_main():
    from types import SimpleNamespace
    e = SimpleNamespace(arena_names={})
    assert not riskdial.core_cap_on(e)                             # арена — без общего потолка ядра


def test_core_cap_counts_school_wallet(tmp_path, monkeypatch):
    """Аудитор 04.12: закон −3% на весь счёт — ядро ровно на границе, вход учебного кошелька в ту же сторону — отказ."""
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    eff, _, _ = riskdial.core_risk(e)
    acc = e.account.equity(e.prices)
    monkeypatch.setenv("RISK_CORE_CAP", str(eff / acc))           # ядро ровно на границе
    ok, why = riskdial.core_room(e, "sch_grid_short", other, 1, 0.001 * eq, 0.01 * eq)
    assert ok == 0.0 and "общий риск" in why


def test_leverage_by_tier_keeps_liquidation_3x_beyond_stop(tmp_path):
    from types import SimpleNamespace
    eng = SimpleNamespace(hist={}, all_coins=["BTC", "NEAR"])
    assert riskdial.lev_of(eng, "BTC", 0.005) == pytest.approx(10.0)          # узкий стоп — потолок уровня A
    assert riskdial.lev_of(eng, "BTC", 0.05) == pytest.approx(1 / (0.15 + riskdial.MAINT))
    L = riskdial.lev_of(eng, "NEAR", 0.03)
    assert (1 / L - riskdial.MAINT) >= 3 * 0.03 - 1e-9                          # ликвидация ≥3× дальше стопа
    assert riskdial.lev_of(eng, "PEPE", 0.001) == pytest.approx(3.0)


def test_exposure_caps_net_and_margin(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)            # 19 лонгов по 5% капитала сетки
    x = riskdial.exposure(e)
    assert x["net"] > 0 and x["gross"] == pytest.approx(x["net"]) and x["margin"] > 0
    acc = x["acc"]
    monkeypatch.setenv("RISK_NET_MAX", str(x["net_pct"] + 0.01))
    cap, why = riskdial.exposure_cap(e, "trend", other, 1, 0.05 * acc, e.prices[other])
    assert cap == pytest.approx(0.01 * acc, rel=1e-3) and "чистая" in why
    assert riskdial.exposure_cap(e, "trend", other, -1, 0.05 * acc, e.prices[other]) is None     # шорт снижает чистую
    monkeypatch.setenv("RISK_NET_MAX", "1")
    monkeypatch.setenv("RISK_MARGIN_MAX", str(x["margin_pct"]))
    c2 = riskdial.exposure_cap(e, "trend", other, 1, 0.5 * acc, e.prices[other])
    assert c2 is not None and "залог" in c2[1]
    monkeypatch.setenv("RISK_EXPO", "off")
    assert riskdial.exposure_cap(e, "trend", other, 1, 0.5 * acc, e.prices[other]) is None


def test_var_mode_day_risk_and_gap(tmp_path, monkeypatch):
    """04.12 Станислав выбрал «VaR, как фонды»: max(VaR 99% сутки, стресс BTC ±10%, гэп −30% крупнейшей B/C) ≤ 3% счёта."""
    e, other, eq = _grid_full(tmp_path, monkeypatch)              # tier → B у всех
    monkeypatch.setenv("RISK_CORE_MODE", "var")
    eff, how = riskdial.var_risk(e)
    biggest = max(abs(r[2]) for r in riskdial._core_positions(e).values())
    assert eff >= 0.30 * biggest - 1e-9 and "VaR 99%" in how and "гэп" in how
    acc = e.account.equity(e.prices)
    monkeypatch.setenv("RISK_CORE_CAP", str(eff / acc))
    ok, why = riskdial.core_room(e, "grid", other, 1, 0.001 * eq, 0.05 * eq)
    assert ok == 0.0 and "дневной риск книги" in why
    monkeypatch.setenv("RISK_CORE_CAP", "0.03")
    assert riskdial.core_room(e, "grid", other, 1, 0.001 * eq, 0.01 * eq)[0] > 0


def test_var_risk_per_capsule(tmp_path, monkeypatch):
    e, other, eq = _grid_full(tmp_path, monkeypatch)
    whole, _ = riskdial.var_risk(e)
    grid, _ = riskdial.var_risk(e, bots={"grid"})
    none, _ = riskdial.var_risk(e, bots={"trend"})
    assert none == 0.0 and 0 < grid <= whole + 1e-9


def test_single_owner_beta_and_gross_contract(tmp_path, monkeypatch):
    """04.12 карта конфликтов аудитора: потолки беты к BTC и валовой — только в riskdial, остальные читают.
    Сторож: если число снова появится в другом модуле, тест упадёт."""
    import pathlib
    import re
    from tradebot.crypto import factor
    root = pathlib.Path(__file__).resolve().parents[1] / "tradebot"
    bad = []
    for f in root.rglob("*.py"):
        if f.name == "riskdial.py":
            continue
        t = f.read_text(encoding="utf-8")
        if re.search(r'getenv\(\s*"BETA_CAP_(EQ|MID|TREND)"|_f\(\s*"BETA_CAP_(EQ|MID|TREND)"|BETA_TARGET_EQ"', t):
            bad.append(f"{f.name}: читает настройку беты сам")
        if re.search(r"1\.25\s*\*\s*(self\.)?(eng\.)?mult|1\.25\s*\*\s*m\s*\*", t):
            bad.append(f"{f.name}: скрытый потолок валовой 1,25 × плечо")
        if re.search(r'BETA_CAP\s*=\s*\{', t):
            bad.append(f"{f.name}: свои числа беты")
    assert not bad, bad
    e = drills._engine(tmp_path, persist=True)
    for side in (-1, 0, 1):
        assert factor.cap_now(e, None, side) == riskdial.beta_cap(e, side)
    monkeypatch.setenv("BETA_CAP_TREND", "0.9")                  # выше «максимум 50%» не поднимается
    assert riskdial.beta_caps()["strong"] <= riskdial.BETA_HARD_MAX
    monkeypatch.setenv("RISK_GROSS_MULT", "3")                   # и валовую выше 1,25 × плечо не поднять
    assert riskdial.gross_cap_usd(e, 1000) == pytest.approx(riskdial.GROSS_MULT * e.mult * 1000)
    assert e.brain.limits(1000)["gross"] == pytest.approx(riskdial.gross_cap_usd(e, 1000))
    from types import SimpleNamespace
    assert riskdial.twin_beta_cap_usd(SimpleNamespace(beta_cap=5.0), 100) == pytest.approx(100.0)


def test_main_upsize_only_after_live_twin_proof(tmp_path, monkeypatch):
    """Правило №11 (04.12): RISK_CONV=on на основном поднимает размер ×>1 только когда двойник <бот>_dial на арене
    доказал вживую (≥30 сделок, плюс с открытыми, не хуже базового, не прячет минус); урезание работает всегда."""
    import json
    e = drills._engine(tmp_path, persist=True)
    monkeypatch.setattr(riskdial, "_brain_conf", lambda *a: None)
    monkeypatch.setattr(riskdial, "up_share", lambda eng: 0.0)
    monkeypatch.setattr(riskdial, "tier", lambda eng, coin: "A")
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("a", 1.0), ("b", 1.0), ("c", 1.0)])
    monkeypatch.setenv("RISK_CONV", "on")
    hj = e.cfg.state_dir / "honest.json"

    def put(rows):
        hj.write_text(json.dumps({"arena": rows}))
        riskdial._TWIN_CACHE["t"] = 0.0

    put({})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0                      # нет цифр — не поднимаем
    put({"trend_dial": {"n": 12, "total": 50.0, "hides": ""}})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0                      # мало сделок
    put({"trend_dial": {"n": 40, "total": -5.0, "hides": ""}})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0                      # минус с открытыми
    put({"trend_dial": {"n": 40, "total": 30.0, "hides": "прячет"}})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0                      # прячет минус
    put({"trend_dial": {"n": 40, "total": 30.0, "hides": ""}, "trend": {"n": 40, "total": 80.0}})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 1.0                      # хуже базового
    put({"trend_dial": {"n": 40, "total": 90.0, "hides": ""}, "trend": {"n": 40, "total": 80.0}})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 2.0                      # доказал — поднимаем
    assert riskdial.conviction(e, "breakout", "BTC", 1)[0] == 1.0                   # у пробоя своего доказательства нет
    monkeypatch.setattr(riskdial, "factors", lambda eng, coin, sign: [("a", -1.0), ("b", -1.0)])
    put({})
    assert riskdial.conviction(e, "trend", "BTC", 1)[0] == 0.5                      # урезание — без доказательства
    assert "conv_proof" in riskdial.snapshot(e)
