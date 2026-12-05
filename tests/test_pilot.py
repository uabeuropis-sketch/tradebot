"""Ведущий позиции (pilot.py): план сделки при открытии, ведение по плану, тень и действие, критик."""
from tradebot.crypto import drills, pilot
from tradebot.crypto.market import Bar


def _open(tmp_path, act):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout"))
    bot.pilot = act
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill(bot.name, coin, 100 / px, px, True, "тест: вход по тренду")
    return e, bot, coin, px


def test_plan_written_on_new_position(tmp_path):
    e, bot, coin, px = _open(tmp_path, False)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    assert p["side"] == 1 and p["atr"] > 0 and p["reason"].startswith("тест")
    assert any(ev.startswith("📋 План сделки") and "критик" in ev and "безубыток" in ev for ev in e.events)
    assert (tmp_path / "pilot_log.csv").exists() and (tmp_path / "plans.json").exists()


def _against(e, coin, px, p):
    e.brain._breadth = lambda: (-1, "BTC и 70% монет падают")
    lo = px - 1.2 * p["atr"]
    return Bar(int(e.now), px, px, lo, lo)


def test_pilot_copy_closes_when_thesis_broken(tmp_path):
    e, bot, coin, px = _open(tmp_path, True)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    e.pilot.on_bar(e, coin, _against(e, coin, px, p))
    assert e.account.sleeves[bot.name].pos(coin).qty == 0
    assert e.pilot.stats["acted"] == 1 and not e.pilot.plans


def test_shadow_records_and_scores_after_bot_exit(tmp_path):
    e, bot, coin, px = _open(tmp_path, False)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    bar = _against(e, coin, px, p)
    e.pilot.on_bar(e, coin, bar)
    assert e.account.sleeves[bot.name].pos(coin).qty > 0 and "тезис отменён" in p["fired"]
    low = bar.close - 2 * p["atr"]                       # бот закрыл сам ещё ниже — закрыть по плану помогло бы
    e.account.close(bot.name, coin, low, "стоп бота")
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, low, low, low, low))
    assert e.pilot.stats["helped"] == 1 and e.pilot.stats["value"] > 0
    assert "помогло бы 1" in e.pilot.text()


def test_breakeven_then_back_to_entry(tmp_path):
    e, bot, coin, px = _open(tmp_path, True)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    hi = px + 1.6 * p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, hi, px, hi))
    assert "безубыток" in p["fired"] and e.account.sleeves[bot.name].pos(coin).qty > 0
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, hi, hi, px * 0.999, px * 0.999))
    assert e.account.sleeves[bot.name].pos(coin).qty == 0


def test_critic_objects_to_chasing():
    class E:
        hist = {"X": [Bar(i * 3600, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(20)]}
        prices = {"X": 120.0}
    obj = pilot.critic(E, "X", 1, 125.0, [("обучение", -1, "")])
    assert any("догоняем" in o for o in obj) and any("против: обучение" in o for o in obj)
    assert pilot.critic_vote(obj)[0] == -1 and pilot.critic_vote([])[0] == 1


def _grid(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name == "grid")
    bot.stop = 0                                         # у сетки на основном стопа нет (GRID_STOP=0)
    coin = bot.coins[0]
    px = e.prices[coin]
    return e, bot, coin, px


def test_golden_stop_closes_stopless_position(tmp_path):
    """Золотое правило: позиция без стопа бота всё равно закрывается при убытке 2% капитала бота."""
    e, bot, coin, px = _grid(tmp_path)
    eq = e.account.sleeves["grid"].equity(e.prices)
    qty = 0.5 * eq / px
    e.account.fill("grid", coin, qty, px, True, "тест: лот сетки")
    g = pilot.golden_stop(e, "grid", qty, px)
    eq = e.account.sleeves["grid"].equity(e.prices)
    budget = pilot.GOLD_RISK * eq / pilot.GOLD_SLOTS          # 03.12: риск бота делится на GOLDEN_SLOTS мест
    assert g is not None and abs((px - g) * qty - budget) < 1e-6 * eq
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, px, px * 0.999, px * 0.999))
    assert e.account.sleeves["grid"].pos(coin).qty > 0          # стоп не задет — держим
    lo = g * 0.99
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, px, px, lo, lo))
    assert e.account.sleeves["grid"].pos(coin).qty == 0 and e.pilot.stats["golden"] == 1
    assert any("золотой стоп" in ev for ev in e.events)


def test_sentinel_sees_golden_stop(tmp_path):
    from tradebot.crypto import sentinel
    e, bot, coin, px = _grid(tmp_path)
    e.account.fill("grid", coin, 10 / px, px, True, "тест")
    snap = sentinel.snapshot(e)
    assert all(x["stop"] for x in snap["positions"])       # у сторожа нет позиций без стопа


def test_partial_take_and_trail(tmp_path):
    e, bot, coin, px = _open(tmp_path, True)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    q0 = e.account.sleeves[bot.name].pos(coin).qty
    hi = px + 2.1 * p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now), hi, hi, hi, hi))
    q1 = e.account.sleeves[bot.name].pos(coin).qty
    assert abs(q1 - q0 * 0.5) < 1e-9 * q0 and "частичная фиксация" in p["fired"]
    top = hi + p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, hi, top, hi, top))
    assert e.account.sleeves[bot.name].pos(coin).qty == q1          # растёт — держим остаток
    drop = top - 1.6 * p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 120, top, top, drop, drop))
    assert e.account.sleeves[bot.name].pos(coin).qty == 0           # скользящий стоп закрыл остаток


def test_adopts_position_without_plan(tmp_path):
    e, bot, coin, px = _grid(tmp_path)
    e.account.fill("grid", coin, 10 / px, px, True, "тест")
    e.pilot.plans.clear()
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, px, px, px))
    assert pilot.Pilot.key("grid", coin) in e.pilot.plans and e.pilot.stats["adopted"] >= 1


def test_main_promotes_rule_from_arena_shadows(tmp_path):
    e, bot, coin, px = _open(tmp_path, False)
    peer = pilot.Pilot(None)
    base = e.pilot._base(e, bot.name)
    peer.stats["rules"] = {f"{base}|тезис отменён": {"n": 40, "helped": 30, "value": 250.0},
                           f"{base}|застой": {"n": 40, "helped": 10, "value": -90.0}}
    e.pilot.peer = peer
    assert e.pilot.promoted() == {f"{base}|тезис отменён"}
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    e.pilot.on_bar(e, coin, _against(e, coin, px, p))
    assert e.account.sleeves[bot.name].pos(coin).qty == 0           # мозг сам включил доказанное правило
    peer.stats["rules"][f"{base}|тезис отменён"]["value"] = -10.0
    assert e.pilot.promoted() == set()                              # и сам снял, когда польза пропала


def test_fork_shadow_resolves_and_learns(tmp_path):
    """Развилка: мозг вышел по плану — через 1 и 6 ч сверяет, был ли выход прав, и пишет опыт."""
    from tradebot.crypto import playbook
    e, bot, coin, px = _open(tmp_path, True)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    e.pilot.on_bar(e, coin, _against(e, coin, px, p))
    assert e.pilot.forks and e.pilot.forks[0]["rule"] == "тезис отменён"
    exit_px = e.pilot.forks[0]["price"]
    e.now += 3600
    lower = exit_px * 0.95
    e.pilot.on_bar(e, coin, Bar(int(e.now), lower, lower, lower, lower))
    f = e.pilot.stats["forks"]["тезис отменён|1"]
    assert f["n"] == 1 and f["right"] == 1 and f["usd"] > 0
    e.now += 5 * 3600
    e.pilot.on_bar(e, coin, Bar(int(e.now), lower, lower, lower, lower))
    assert not e.pilot.forks
    assert any("развилка" in x["situation"] for x in playbook.stats(tmp_path))



def test_history_prior_blocks_harmful_rule(tmp_path):
    """Тезис на истории вредит fastbo (−0.09 п.п.) — мозг не закрывает по нему, даже у копии *_pilot."""
    e, bot, coin, px = _open(tmp_path, True)
    e.bot_base = {**getattr(e, "bot_base", {}), bot.name: "fastbo"}
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    e.pilot.on_bar(e, coin, _against(e, coin, px, p))
    assert e.account.sleeves[bot.name].pos(coin).qty > 0 and "тезис отменён" in p["fired"]
    assert pilot.prior("fastbo·15м", "скользящий стоп") > 0


def test_files_exist_right_after_start_without_positions(tmp_path):
    """01.12: основной счёт на паузе без позиций — чекап не должен краснеть «plans.json/chronicle.csv нет»."""
    from tradebot.crypto.pilot import Pilot
    from tradebot.crypto import promises
    Pilot(tmp_path, persist=True)
    assert (tmp_path / "plans.json").exists() and (tmp_path / "chronicle.csv").exists()
    c = {"sd": tmp_path, "now": __import__("time").time()}
    assert promises.p_pilot(c)[0] == "ok" and promises.p_golden(c)[0] == "ok"


def test_golden_budget_split_across_bot_positions(tmp_path, monkeypatch):
    """01.12 23:34: 4 лота сетки получали каждый по 2% капитала бота (вместе 8%, стоп ~−63% от цены).
    Теперь все золотые стопы бота вместе — не больше 2% его капитала."""
    monkeypatch.setenv("GOLDEN_BOOK_GATE", "off")          # здесь проверяем деление бюджета, не лимит входов
    e, bot, coin, px = _grid(tmp_path)
    coins = [c for c in bot.coins if c in e.prices][:4]
    eq = e.account.sleeves["grid"].equity(e.prices)
    for c in coins:
        e.account.fill("grid", c, 0.05 * eq / e.prices[c], e.prices[c], True, "тест: лот сетки")
    sl = e.account.sleeves["grid"]
    eq = sl.equity(e.prices)
    risk = 0.0
    for c in coins:
        p = sl.pos(c)
        g = pilot.golden_stop(e, "grid", p.qty, p.avg)
        risk += abs(p.avg - g) * abs(p.qty)
    assert len(coins) >= 2 and risk <= pilot.GOLD_RISK * eq + 1e-6 * eq


def test_golden_stop_not_closer_than_hourly_noise(tmp_path, monkeypatch):
    """03.12 карточка «Шире, меньше позиций»: поздний вход получал стоп в 0,7% — ближе часового колебания.
    Теперь стоп не ближе GOLDEN_MIN_ATR часовых диапазонов монеты."""
    e, bot, coin, px = _grid(tmp_path)
    monkeypatch.setattr(pilot, "atr_of", lambda eng, c: 0.02 * px)       # монета ходит 2% за час
    eq = e.account.sleeves["grid"].equity(e.prices)
    qty = 5 * eq / px                                                     # крупная позиция: бюджет дал бы ~0,4%
    g = pilot.golden_stop(e, "grid", qty, px, coin=coin)
    assert abs((px - g) - pilot.GOLD_MIN_ATR * 0.02 * px) < 1e-9 * px
    assert pilot.golden_stop(e, "grid", -qty, px, coin=coin) > px


def test_book_risk_limits_number_of_positions(tmp_path, monkeypatch):
    """Шире стоп — меньше позиций: общий риск бота до золотых стопов не выше GOLDEN_BOOK_RISK его капитала."""
    # 05.12 «да» Станислава 13:48 NY: на основном потолок книги рукава — доля бюджета счёта (BOOK_CEIL_BUDGET,
    # сторож — tests/test_trend_full_size.py); здесь проверяем сам механизм книги рукава (арена, BOOK_CEIL_BUDGET=off)
    monkeypatch.setenv("BOOK_CEIL_BUDGET", "off")
    e, bot, coin, px = _grid(tmp_path)
    coins = [c for c in bot.coins if c in e.prices]
    monkeypatch.setattr(pilot, "GOLD_SLOTS", len(coins) - 1)
    eq = e.account.sleeves["grid"].equity(e.prices)
    k, _ = pilot.risk_room(e, "grid", coin, 0.05 * eq / px, px)
    assert k == 1.0                                                       # пустой бот — место есть
    for c in coins[:pilot.GOLD_SLOTS]:
        e.account.sleeves["grid"].positions[c] = type(e.account.sleeves["grid"].pos(c))(
            qty=0.05 * eq / e.prices[c], avg=e.prices[c])
    eq2 = e.account.sleeves["grid"].equity(e.prices)
    assert pilot.open_risk(e, "grid") >= pilot.book_risk(e, "grid") * eq2 * (1 - 1e-6)
    other = coins[-1]
    k, why = pilot.risk_room(e, "grid", other, 0.05 * eq / e.prices[other], e.prices[other])
    assert k == 0.0 and "меньше" in why


def test_golden_stop_does_not_tighten_when_bot_opens_more(tmp_path):
    """02.12 аудит: после #135 новый вход бота делил бюджет и молча подтягивал стопы старых позиций —
    в 23:59–00:01 UTC арена закрыла ~475 позиций без движения цены. Стоп закреплён за позицией при входе."""
    e, bot, coin, px = _grid(tmp_path)
    eq = e.account.sleeves["grid"].equity(e.prices)
    e.account.fill("grid", coin, 0.05 * eq / px, px, True, "тест: первый лот")
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, px, px, px))
    p0 = e.pilot.plans[pilot.Pilot.key("grid", coin)]
    g0 = p0["stop"]
    for c in [c for c in bot.coins if c in e.prices and c != coin][:3]:
        e.account.fill("grid", c, 0.05 * eq / e.prices[c], e.prices[c], True, "тест: ещё монета")
    e.pilot.on_bar(e, coin, Bar(int(e.now) + 60, px, px, px, px))
    assert abs(e.pilot.plans[pilot.Pilot.key("grid", coin)]["stop"] - g0) < 1e-9 * px
    pos = e.account.sleeves["grid"].pos(coin)
    assert abs(pilot.protective_stop(e, bot, coin, pos.qty, pos.avg)[0] - g0) < 1e-9 * px or \
        pilot.protective_stop(e, bot, coin, pos.qty, pos.avg)[1] == "стоп бота"


def test_brain_gate_refuses_entry_when_book_risk_full(tmp_path, monkeypatch):
    """GOLDEN_BOOK_GATE=on (settings.env сервера): риск всех позиций бота до стопов съел лимит — новый вход отклонён."""
    monkeypatch.setenv("GOLDEN_BOOK_GATE", "on")
    e, bot, coin, px = _grid(tmp_path)
    monkeypatch.setattr(pilot, "open_risk", lambda eng, b: 1e9)
    q, verdict, why = e.brain._check_open("grid", coin, 0.01, px, False, maker=True)
    assert q == 0 and ("нет места для риска" in why or verdict == "отклонено")


def test_golden_stop_never_beyond_max_dist(monkeypatch):
    """03.12 («да» Станислава 09:57): у мелкой позиции сетки бюджет/размер давал −52…−100% (у PEPE ниже нуля)."""
    from types import SimpleNamespace

    import pytest
    monkeypatch.setattr(pilot, "GOLD_MAX_DIST", 0.15)
    monkeypatch.setattr(pilot, "gold_floor", lambda eng, coin, bot=None: 0.0)
    eng = SimpleNamespace()
    assert pilot.golden_stop(eng, "grid", 1e6, 3.3e-06, 96.0, "PEPE") == pytest.approx(3.3e-06 * 0.85)
    assert pilot.golden_stop(eng, "grid", -1.0, 100.0, 500.0, "ETH") == pytest.approx(115.0)
    assert pilot.golden_stop(eng, "grid", 10.0, 100.0, 5.0, "ETH") == pytest.approx(99.5)   # близкий стоп не трогаем


def test_core_side_risk_caps_correlated_positions(tmp_path, monkeypatch):
    """03.12 карточка «CTA 15%»: риск всех шортов (лонгов) ядра до стопов — не больше CORE_SIDE_RISK счёта.
    Другая сторона и выключенный лимит не мешают."""
    e, bot, coin, px = _grid(tmp_path)
    eq = e.account.sleeves["grid"].equity(e.prices)
    monkeypatch.setattr(pilot, "open_risk", lambda eng, b, side=0: (1e9 if side < 0 else 0.0) if b == "trend" else 0.0)
    monkeypatch.setenv("CORE_SIDE_RISK", "0")
    assert pilot.risk_room(e, "grid", coin, -0.01 * eq / px, px)[0] == 1.0
    monkeypatch.setenv("CORE_SIDE_RISK", "0.03")
    k, why = pilot.risk_room(e, "grid", coin, -0.01 * eq / px, px)
    assert k == 0.0 and "шортов ядра" in why
    assert pilot.risk_room(e, "grid", coin, 0.01 * eq / px, px)[0] == 1.0


def test_arena_copy_has_its_own_min_stop(tmp_path):
    """04.12 П-036: копия арены с gold_min_atr ставит стоп дальше, остальные — по GOLDEN_MIN_ATR."""
    e, bot, coin, px = _grid(tmp_path)
    base = pilot.gold_floor(e, coin, "grid")
    bot.gold_min_atr = pilot.GOLD_MIN_ATR * 3
    assert abs(pilot.gold_floor(e, coin, "grid") - 3 * base) < 1e-12 * max(1.0, base)
    assert pilot.gold_floor(e, coin) == base


def test_book_risk_own_limit_per_bot(monkeypatch):
    """04.12: свой потолок риска бота (GOLDEN_BOOK_RISK_<СЕМЬЯ>) — открыто, не выше 4%; остальные боты — общий 2%."""
    from tradebot.crypto import pilot
    monkeypatch.setenv("GOLDEN_BOOK_RISK", "0.02")
    monkeypatch.setenv("GOLDEN_BOOK_RISK_BREAKOUT", "0.03")
    assert pilot.book_risk(None, "breakout") == 0.03
    assert pilot.book_risk(None, "breakout_w45") == 0.03
    assert pilot.book_risk(None, "trend") == 0.02
    monkeypatch.setenv("GOLDEN_BOOK_RISK_BREAKOUT", "0.09")
    assert pilot.book_risk(None, "breakout") == pilot.BOOK_RISK_MAX == 0.04


def test_min_atr_per_family_env(tmp_path, monkeypatch):
    """04.12 общая модель (docs/MODEL_RU.md): своя ширина стопа у семьи — GOLDEN_MIN_ATR_<ОСНОВА>; атрибут копии главнее."""
    e, bot, coin, px = _grid(tmp_path)
    base = pilot.gold_floor(e, coin, "grid")
    monkeypatch.setenv("GOLDEN_MIN_ATR_GRID", str(pilot.GOLD_MIN_ATR * 1.5))
    assert abs(pilot.gold_floor(e, coin, "grid") - 1.5 * base) < 1e-9 * max(1.0, base)
    assert pilot.gold_floor(e, coin) == base                  # без бота — общая ширина
    bot.gold_min_atr = pilot.GOLD_MIN_ATR * 2
    assert abs(pilot.gold_floor(e, coin, "grid") - 2 * base) < 1e-9 * max(1.0, base)


def test_breakeven_moves_protective_stop_when_rule_acts(tmp_path, monkeypatch):
    """05.12 чекап (SOL/INJ шорт пробоя +9–10%): «безубыток» в плане сработал, а защитный уровень (сторож, риск до стопа)
    оставался исходным стопом за входом. Класс «правило сработало, стоп не сдвинулся»: при действующем правиле защитный
    уровень — безубыток плана; в тени — не двигаем."""
    monkeypatch.setenv("PILOT_BE_LIVE", "off")
    for act in (True, False):
        e, bot, coin, px = _open(tmp_path / str(act), act)
        p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
        q = e.account.sleeves[bot.name].pos(coin).qty
        before, _ = pilot.protective_stop(e, bot, coin, q, px)
        hi = px + 1.6 * p["atr"]
        e.pilot.on_bar(e, coin, Bar(int(e.now), px, hi, px, hi))
        assert "безубыток" in p["fired"]
        lv, src = pilot.protective_stop(e, bot, coin, q, px)
        if act:
            assert src == "безубыток плана мозга" and abs(lv - p["be"]) < 1e-9 and lv >= px
        else:
            assert lv == before and src != "безубыток плана мозга"


def test_breakeven_is_live_by_default_on_main(tmp_path, monkeypatch):
    """05.12 сервер: «стоп в безубыток» на основном был в тени (_acts=False) — SOL/INJ шорт в плюсе без защиты. Безубыток —
    защита: живёт по умолчанию (PILOT_BE_LIVE), в тень только выключателем или если опыт/история бота против."""
    monkeypatch.setenv("PILOT_BE_LIVE", "on")
    e, bot, coin, px = _open(tmp_path / "a", False)
    p = e.pilot.plans[pilot.Pilot.key(bot.name, coin)]
    hi = px + 1.6 * p["atr"]
    e.pilot.on_bar(e, coin, Bar(int(e.now), px, hi, px, hi))
    q = e.account.sleeves[bot.name].pos(coin).qty
    lv, src = pilot.protective_stop(e, bot, coin, q, px)
    assert src == "безубыток плана мозга" and lv >= px
    monkeypatch.setenv("PILOT_BE_LIVE", "off")
    lv2, src2 = pilot.protective_stop(e, bot, coin, q, px)
    assert src2 != "безубыток плана мозга"
