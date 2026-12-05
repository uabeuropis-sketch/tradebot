"""04.12 таргет загрузки (loadtarget.py): дефицит «ступень − факт» раздаётся множителем капитала тем, кто торгует."""
from tradebot.crypto import drills, loadtarget, pilot


def test_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("LOAD_TARGET", raising=False)
    e = drills._engine(tmp_path, persist=False)
    assert loadtarget.tick(e) == {}
    assert all(getattr(b, "load_k", 1.0) == 1.0 for b in e.bots)


def test_active_bot_gets_multiplier(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_TARGET", "1.0")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.05 / e.prices[coin], avg=e.prices[coin])
    out = loadtarget.tick(e)
    assert out.get(b.name) == 2.0 and b.load_k == 2.0
    assert all(x.load_k == 1.0 for x in e.bots if x.name != b.name and not any(
        p.qty for p in e.account.sleeves[x.name].positions.values()))
    assert loadtarget.k_of(e, b.name) == 2.0
    monkeypatch.setenv("LOAD_K_MAX", "50")
    assert loadtarget.k_max() == loadtarget.K_CEIL


def test_no_multiplier_when_target_met(tmp_path, monkeypatch):
    monkeypatch.setenv("LOAD_TARGET", "0.01")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.5 / e.prices[coin], avg=e.prices[coin])
    loadtarget.tick(e)
    assert b.load_k == 1.0


def test_multiplier_capped_by_trade_risk_1pct(tmp_path, monkeypatch):
    """Аудитор 04.12: ×2 не поднимает риск одной сделки выше 1% счёта."""
    monkeypatch.setenv("GOLDEN_BOOK_RISK", "0.5")             # книга бота не мешает — упираемся именно в 1%
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    px = e.prices[coin]
    monkeypatch.setattr(pilot, "gold_floor", lambda eng, c, bot=None: 0.10 * px)   # стоп 10% от цены ($ на монету)
    acc = e.account.equity(e.prices)
    q = acc * 0.5 / px                                      # заявка 50% счёта → риск 5% счёта
    b.load_k = 2.0
    k, why = pilot.risk_room(e, b.name, coin, q, px)
    assert abs(k * abs(q) * px * 0.10 - 0.01 * acc) < 1e-6 * acc and "1%" in why
    b.load_k = 1.0
    k1, why1 = pilot.risk_room(e, b.name, coin, q, px)
    assert "множитель загрузки" not in why1                 # без множителя правило не вмешивается


def test_multiplier_does_not_bypass_gap_cap(tmp_path, monkeypatch):
    """Аудитор 04.12: потолок монеты gap_cap — от счёта, множитель загрузки его не раздвигает."""
    from tradebot.crypto import riskdial, scamguard
    e = drills._engine(tmp_path, persist=False)
    coin = next(c for c in e.prices if c not in ("BTC", "ETH"))
    monkeypatch.setattr(riskdial, "tier", lambda eng, c: "C")
    monkeypatch.setattr(scamguard, "level", lambda c, hunt_level=None, now=None: (0, []))
    room1, _ = scamguard.gap_cap(e, coin, 1)
    for b in e.bots:
        b.load_k = 2.0
    room2, _ = scamguard.gap_cap(e, coin, 1)
    assert room1 == room2
    acc = e.account.equity(e.prices)
    assert abs(room2 * 0.9 - 0.02 * acc * 0.85) < 1e-6        # обвал −90% на входе стоит ≤1,7% счёта
    b = e.bots[0]
    q, verdict, why = e.brain._check_open(b.name, coin, acc * 0.5 / e.prices[coin], e.prices[coin], False)
    assert abs(q) * e.prices[coin] <= room2 + 1e-6            # мозг урезал заявку ×2 до потолка монеты


def test_exit_frees_capital_to_active_same_minute(tmp_path, monkeypatch):
    """Аудитор п. 5: выход мозга освобождает деньги — в ту же минуту множитель получают те, кто прислал заявки."""
    monkeypatch.setenv("LOAD_TARGET", "0.3")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    a, b = e.bots[0], e.bots[1]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[a.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.5 / e.prices[coin], avg=e.prices[coin])
    e.brain.opens.setdefault(b.name, __import__("collections").deque()).append(e.now)   # b прислал заявку
    loadtarget.tick(e)
    assert b.load_k == 1.0                                   # ступень выполнена — множителя нет
    e.account.close(a.name, coin, e.prices[coin], "выход мозга")
    loadtarget.tick(e)                                       # следующая минута (end_of_slice)
    assert b.load_k == 2.0 and a.load_k == 1.0              # освобождённое — тому, кто торгует; a без позиции и заявок


def test_losing_sleeve_gets_half_extra(tmp_path, monkeypatch):
    """Аудитор п. 2: дефицит делится по честному итогу — рукав в минусе (с переоценкой) получает половину добавки."""
    monkeypatch.setenv("LOAD_TARGET", "1.0")
    monkeypatch.setenv("LOAD_K_MAX", "2")
    e = drills._engine(tmp_path, persist=False)
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    px = e.prices[coin]
    sl.positions[coin] = type(sl.pos(coin))(qty=e.account.equity(e.prices) * 0.05 / px, avg=px * 1.2)  # в минусе
    loadtarget.tick(e)
    assert b.load_k == 1.5


def _ladder_eng(tmp_path, monkeypatch, stages="0.05,0.1,0.2"):
    monkeypatch.setenv("LOAD_TARGET", "1.0")
    monkeypatch.setenv("LOAD_LADDER", "on")
    monkeypatch.setenv("LOAD_STAGES", stages)
    monkeypatch.delenv("LEARNING_MODE", raising=False)
    e = drills._engine(tmp_path, persist=False)
    e.now = 10 ** 9
    b = e.bots[0]
    coin = next(c for c in e.prices)
    sl = e.account.sleeves[b.name]
    eq = e.account.equity(e.prices)
    sl.positions[coin] = type(sl.pos(coin))(qty=eq * 0.06 / e.prices[coin], avg=e.prices[coin])
    monkeypatch.setattr(loadtarget, "violations", lambda eng, st: [])
    return e, sl


def test_ladder_climbs_only_by_conditions_and_never_skips(tmp_path, monkeypatch):
    """05.12 лестница 100 → 250 → 500%: вверх — только ≥4 ч и ≥15 сделок на ступени без нарушений и при занятой ступени."""
    e, sl = _ladder_eng(tmp_path, monkeypatch)
    assert loadtarget.ladder(e) == 0.05
    e.now += 3 * 3600
    sl.wins += 20
    assert loadtarget.ladder(e) == 0.05                       # 3 ч — мало
    e.now += 2 * 3600
    assert loadtarget.ladder(e) == 0.1                        # 5 ч и 20 сделок — одна ступень, не две
    e.now += 5 * 3600
    assert loadtarget.ladder(e) == 0.1                        # на новой ступени сделки считаются заново (0 из 15)
    sl.wins += 15
    e.now += 600
    assert loadtarget.ladder(e) == 0.1                        # валовая 6% < 80% ступени 10% — ступень не занята
    assert "валовая" in e.ladder["wait"]


def test_ladder_steps_down_on_violation_and_live_money_is_first_step(tmp_path, monkeypatch):
    e, sl = _ladder_eng(tmp_path, monkeypatch, stages="0.01,0.02,0.04")
    loadtarget.ladder(e)
    e.ladder["i"] = 2
    monkeypatch.setattr(loadtarget, "violations", lambda eng, st: ["позиция без стопа: grid BTC"])
    e.now += 600
    assert loadtarget.ladder(e) == 0.02 and "откат" in e.ladder["why"]
    monkeypatch.setenv("CRYPTO_MODE", "live")
    e.ladder["i"] = 2
    e.now += 600
    assert loadtarget.ladder(e) == 0.01


def test_ladder_learning_mode_is_one_shared_flag(tmp_path, monkeypatch):
    """Учебный режим «Торговой модели» — один флаг (learning.on): лестница быстрее (2 ч, 10 сделок), лимит сделки —
    из learning.trade_k(), своих цифр нет."""
    class L:
        on = staticmethod(lambda: True)
        trade_k = staticmethod(lambda: 1.5)
        day_law = staticmethod(lambda base: 0.05)
    e, sl = _ladder_eng(tmp_path, monkeypatch)
    monkeypatch.setattr(loadtarget, "_learning_mod", L)
    assert abs(loadtarget.trade_risk_max() - 0.015) < 1e-12 and loadtarget.day_law() == 0.05
    loadtarget.ladder(e)
    e.now += int(2.1 * 3600)
    sl.wins += 10
    assert loadtarget.ladder(e) == 0.1
    monkeypatch.setattr(loadtarget, "_learning_mod", None)
    assert loadtarget.trade_risk_max() == 0.01


def test_ladder_off_keeps_constant_target(tmp_path, monkeypatch):
    e, sl = _ladder_eng(tmp_path, monkeypatch)
    monkeypatch.setenv("LOAD_LADDER", "off")
    loadtarget.tick(e)
    assert e.load_state["target"] == 1.0 and "ladder" not in e.load_state


def test_ladder_violations_real_checks(tmp_path, monkeypatch):
    """Нарушения считаются по-настоящему: просадка от пика ступени ≥3% — откат."""
    monkeypatch.delenv("LEARNING_MODE", raising=False)
    e = drills._engine(tmp_path, persist=False)
    eq = e.account.equity(e.prices)
    st = {"peak": eq / 0.96}
    bad = loadtarget.violations(e, st)
    assert any("просадка" in x for x in bad)
    assert not any("просадка" in x for x in loadtarget.violations(e, {"peak": eq}))
