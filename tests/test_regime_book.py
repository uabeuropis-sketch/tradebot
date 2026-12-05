"""02.12 книга режимов: стратегия соответствует состоянию рынка (regime_book.py)."""
from pathlib import Path

from tradebot.crypto import drills, regime_book
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def _main(tmp, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = Engine(CryptoConfig(state_dir=tmp), persist=False)
    for c in e.all_coins:
        e.seed_history(c, drills._bars(1500))
    e.now = drills.T0 + 1500 * 3600
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    for b in e.bots:
        b.close_all(e._ctx(), "чистый старт")
    e.desk.t, e.desk.shock_until = e.now - 3600, 0
    return e


def test_families_cover_main_bots(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    fams = {b.name: regime_book.family(b) for b in e.bots}
    assert fams == {"grid": "grid", "trend": "trend", "breakout": "breakout", "ladder": "meanrev"}


def test_range_blocks_trend_and_moves_capital(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 0
    c = e.all_coins[0]
    for bot in ("trend", "breakout"):
        q, _, why = e.brain._check_open(bot, c, 1.0, e.prices[c], False, maker=True)
        assert q == 0 and "книга режимов" in why
    e._book_alloc()
    p = e.prices
    tot = sum(s.equity(p) for s in e.account.sleeves.values())
    assert e.account.sleeves["trend"].equity(p) < 1 and e.account.sleeves["breakout"].equity(p) < 1
    assert abs(e.account.sleeves["ladder"].equity(p) - 0.4 * tot) < 2
    assert e.to_dict()["book_key"] == "range"


def test_trend_regime_ladder_off_and_shock_blocks_mean_reversion(tmp_path, monkeypatch):
    monkeypatch.setenv("GRID_SHOCK_COIN", "off")
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 1
    e.account.sleeves["ladder"].capital += 1000      # остаток с боковика: позиции доводит, новых не открывает
    c = e.all_coins[0]
    q, _, why = e.brain._check_open("ladder", c, 1.0, e.prices[c], False, maker=True)
    assert q == 0 and "доля бота 0" in why
    e.desk.shock_until = e.now + 3600
    q, _, why = e.brain._check_open("grid", c, 1.0, e.prices[c], False, maker=True)
    assert q == 0 and "шок" in why


def test_positions_keep_running_capital_only_free(tmp_path, monkeypatch):
    """Позиции не трогаем: у стратегии с открытой позицией забираем только свободный капитал."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 1
    e._book_alloc()
    p = e.prices
    c = e.all_coins[0]
    tr = e.account.sleeves["trend"]
    tr.pos(c).qty, tr.pos(c).avg = 0.5 * tr.equity(p) / p[c], p[c]
    e.desk.state = 0
    e._book_alloc()
    assert tr.equity(p) >= tr.notional(p) - 1


def test_controls_and_off_switch(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 0
    assert regime_book.is_control("v1_trend") and regime_book.is_control("orig_breakout")
    monkeypatch.setenv("REGIME_BOOK", "off")
    assert regime_book.refuse(e, "trend") == ""


def test_drill():
    import tempfile
    assert drills.d_regime_book(Path(tempfile.mkdtemp()))[0] == "ok"


def test_brain_plan_decides_side_and_coins(tmp_path, monkeypatch):
    """02.12: главный трейдер — мозг. В росте план даёт тренду только лонги; шорт — «план мозга», а не сигнал бота."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 1
    pl = regime_book.make_plan(e)
    assert pl["bots"]["trend"]["sides"] == [1] and pl["bots"]["ladder"]["on"] is False
    c = e.all_coins[0]
    e.account.sleeves["trend"].capital = max(e.account.sleeves["trend"].capital, 1000)
    assert regime_book.refuse(e, "trend", c, -1.0).startswith("план мозга")
    e.desk.state = 0
    pl = regime_book.plan_of(e)
    assert pl["regime"] == "range" and pl["bots"]["grid"]["sides"] == [-1, 1]
    assert "План мозга" in regime_book.plan_text(e) and "включены" in regime_book.plan_text(e, short=True)
    monkeypatch.setenv("BRAIN_PLAN", "off")
    assert regime_book.refuse(e, "grid", "NOPE", 1.0) == ""


def test_plan_skips_coin_in_strong_run(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 0
    monkeypatch.setattr(e.brain, "_run_atr", lambda coin: 9.0)
    pl = regime_book.make_plan(e)
    assert pl["bots"]["grid"]["coins"] == [] and not pl["bots"]["grid"]["on"]


def test_main_grid_loads_capital(tmp_path, monkeypatch):
    """02.12 загрузка основного была 0,02x: сетка основного — 10 уровней и стартовый лот у рынка."""
    e = _main(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    assert g.levels == 10 and g.first_step == 0.0
    from tradebot.crypto.strategies import GridBot
    assert GridBot(["SOL"]).first_step is None and GridBot(["SOL"]).levels == 25      # арена и v1 как раньше


def test_main_ladder_range_neutral(tmp_path, monkeypatch):
    """02.12: в боковике лесенка основного — сильная половина монет лонг, слабая шорт (как нейтральная сетка)."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    lb = next(b for b in e.bots if b.name == "ladder")
    assert lb.range_neutral and lb.desk == 0
    lb.coins = ["UP", "DN"]
    lb.st.update({"UP": {}, "DN": {}})
    up = [Bar(i * 3600, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(80)]
    dn = [Bar(i * 3600, 200 - i, 201 - i, 199 - i, 200 - i) for i in range(80)]
    ctx = e._ctx()
    lb.on_hour("UP", up, ctx)
    lb.on_hour("DN", dn, ctx)
    lb.on_hour("UP", up, ctx)
    assert lb.st["UP"]["dir"] == 1 and lb.st["DN"]["dir"] == -1


def test_ladder_follows_grid_side_instead_of_conflict(tmp_path, monkeypatch):
    """03.12: лесенка не шлёт встречную заявку против сетки (отказ «конфликт», капитал стоит) — идёт её стороной."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 0
    e._book_alloc()
    lb = next(b for b in e.bots if b.name == "ladder")
    c = e.all_coins[0]
    px = e.prices[c]
    e.account.fill("grid", c, -100 / px, px, True, "сетка шорт (тест)")
    assert e.account.sleeves["grid"].pos(c).qty < 0
    lb.st[c] = {"dir": 1, "regime": True}
    ctx = e._ctx()
    sent = []
    real = e.account.fill
    monkeypatch.setattr(e.account, "fill", lambda bot, coin, q, *a, **k: sent.append((bot, coin, q)) or real(bot, coin, q, *a, **k))
    t = int(e.now)
    lb.on_bar(c, Bar(t, px, px, px, px), ctx)               # первая минута — ставит лимитку
    lb.on_bar(c, Bar(t + 60, px, px * 1.001, px * 0.999, px), ctx)
    lb.on_bar(c, Bar(t + 120, px, px * 1.001, px * 0.999, px), ctx)
    mine = [x for x in sent if x[0] == "ladder"]
    assert mine and all(q < 0 for _, _, q in mine), "лесенка должна пойти стороной сетки (шорт), а не встречно"
    assert lb.st[c]["why"].count("сторона сетки") == 1


def test_breakout_follows_desk_without_hour_lag(tmp_path, monkeypatch):
    """03.12: режим сменился — пробой шортит пробой минимума сразу, не ждёт закрытия часа монеты."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    bo = next(b for b in e.bots if b.name == "breakout")
    c = bo.coins[0]
    s = bo.st[c]
    s.update(hh=1e9, ll=0.0, ll5=e.prices[c] * 0.99, hh2=1e9, reg=None)   # час закрылся ещё в боковике
    e.desk.state = bo.desk = -1                                         # отдел уже сказал «падение»
    e.account.sleeves["breakout"].capital = 3000.0
    px = e.prices[c]
    bo.on_bar(c, Bar(int(e.now), px, px, px * 0.98, px * 0.985), e._ctx("breakout", c))
    assert e.account.sleeves["breakout"].pos(c).qty < 0


def test_core_cta_sleeve_10pct_up_down_not_range(tmp_path, monkeypatch):
    """03.12 карточка «Рукав 10% в ядро»: CTA 10% ядра в росте и падении, 0 в боковике; ни одна стратегия >50%."""
    monkeypatch.setenv("CORE_CTA_SHARE", "0.10")
    monkeypatch.setenv("BOOK_W_RANGE_GRID", "0.5")      # как в config/settings.env (карточка 03.12)
    monkeypatch.setenv("BOOK_W_RANGE_LADDER", "0.5")
    for key in ("up", "down", "range"):
        w = regime_book.main_weights(key)
        assert abs(sum(w.values()) - 1) < 1e-9
        assert abs(w["cta"] - (0.10 if key != "range" else 0.0)) < 1e-9
        assert max(w.values()) <= 0.5 + 1e-9
    e = _main(tmp_path, monkeypatch)
    cta = [b for b in e.bots if b.name == "cta"]
    assert cta and cta[0].side == 0 and regime_book.family(cta[0]) == "trend"
    assert "cta" in e.account.sleeves


def test_core_cta_off_by_default(monkeypatch):
    monkeypatch.delenv("CORE_CTA_SHARE", raising=False)
    assert "cta" not in regime_book.main_weights("down")


def test_core_cta_is_best_hypothesis_level():
    from tradebot.kb import priority
    assert priority.level("cta")[0] == 3


def test_core_cta_15pct_in_down_card(monkeypatch):
    """03.12 19:11 UTC карточка «CTA 15%, осторожно»: в падении сетка 13 / тренд 45 / пробой 27 / CTA 15 (из
    config/settings.env), в росте CTA остаётся 10%."""
    import re
    from pathlib import Path
    env = Path(__file__).resolve().parents[1] / "config" / "settings.env"
    for k, v in re.findall(r"^(BOOK_W_\w+|CORE_CTA_SHARE\w*)=(.*)$", env.read_text(encoding="utf-8"), re.M):
        monkeypatch.setenv(k, v.strip())
    w = regime_book.main_weights("down")
    want = {"grid": 0.1224, "trend": 0.4232, "breakout": 0.2544, "cta": 0.20}   # 04.12 CTA 20% (PR 356)
    for b, v in want.items():
        assert abs(w[b] - v) < 0.002, (b, w[b])
    assert max(w.values()) <= 0.5
    assert abs(regime_book.main_weights("up")["cta"] - 0.20) < 1e-9


def test_reflow_moves_blocked_share_to_working_within_50pct():
    """03.12 Станислав: доля стратегии, которую мозг не пускает, переливается работающим (≤50% каждой)."""
    w = {"grid": 0.13, "trend": 0.45, "breakout": 0.27, "cta": 0.15, "sch_cta_trend": 0.2}
    out = regime_book.reflow(w, {"grid": "закон С-5"})
    assert abs(sum(out.values()) - sum(w.values())) < 1e-9
    assert abs(out["grid"] - 0.13 * regime_book.REFLOW_KEEP) < 1e-9
    assert out["sch_cta_trend"] == 0.2                       # кошелёк не трогаем
    assert all(out[b] > w[b] for b in ("trend", "breakout", "cta"))
    assert max(v for b, v in out.items()) <= 0.5 + 1e-9
    # все упёрлись в 50% — остаток возвращается заблокированной
    out2 = regime_book.reflow({"grid": 0.5, "trend": 0.5}, {"grid": "закон С-5"})
    assert abs(out2["trend"] - 0.5) < 1e-9 and abs(out2["grid"] - 0.5) < 1e-9
    assert regime_book.reflow(w, {}) == w


def test_brain_blocked_needs_most_requests_refused(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    br = e.brain
    from collections import deque
    t = e.now or 0
    br.trail = {"grid": deque([(t - 60 * i, True, "закон С-5") for i in range(5)]),
                "trend": deque([(t - 60, True, "закон Т-2"), (t - 120, False, ""), (t - 180, False, "")]),
                "breakout": deque([(t - 3 * 3600, True, "закон С-5")] * 5)}   # старое — не в окне
    assert br.blocked() == {"grid": "закон С-5"}
    w = regime_book.main_weights("down", e)
    monkeypatch.setenv("BOOK_REFLOW", "off")
    w0 = regime_book.main_weights("down", e)
    assert w["grid"] < w0["grid"] and w["trend"] > w0["trend"]


def test_idle_share_flows_to_entering(tmp_path, monkeypatch):
    """04.12: доля без позиций и без входов IDLE_H часов — простой; первый вход возвращает долю."""
    from collections import deque
    e = _main(tmp_path, monkeypatch)
    t = e.now or 0
    monkeypatch.setattr(regime_book, "IDLE_H", 2.0)
    regime_book._SEEN[id(e)] = t - 10 * 3600
    w = {"trend": 0.4, "breakout": 0.3, "grid": 0.3}
    for b in w:
        for p in e.account.sleeves[b].positions.values():
            p.qty = 0
    coin = next(iter(e.prices))
    e.account.sleeves["grid"].pos(coin).qty = 1.0
    e.brain.opens = {"breakout": deque([t - 600])}
    idl = regime_book.idle(w, e)
    assert set(idl) == {"trend"}                      # у пробоя вход 10 мин назад, у сетки позиция
    out = regime_book.reflow(w, idl)
    assert out["trend"] < 0.4 and out["grid"] > 0.3 and max(out.values()) <= 0.5 + 1e-9
    regime_book._SEEN[id(e)] = t                      # только что запустились — никого не трогаем
    assert regime_book.idle(w, e) == {}


def test_main_trend_gates_like_arena_twin(tmp_path, monkeypatch):
    """04.12: MAIN_TREND_GATES=on — тренд ядра как trend_brain (справка, сценарии, ситуации); остальные как были."""
    monkeypatch.setenv("MAIN_TREND_GATES", "on")
    monkeypatch.setenv("MAIN_BRAIN_EXIT", "")
    e = _main(tmp_path, monkeypatch)
    t = next(b for b in e.bots if b.name == "trend")
    assert t.learn_gate and t.risk_gate and t.scen_risk and t.situ_react
    g = next(b for b in e.bots if b.name == "grid")
    assert not g.scen_risk and not g.situ_react


def test_main_brain_exit_grid_ladder(tmp_path, monkeypatch):
    """04.12 пул ботов: MAIN_BRAIN_EXIT=grid,ladder — сетка и лесенка ядра как grid_brain/ladder_brain арены."""
    monkeypatch.setenv("MAIN_TREND_GATES", "on")
    monkeypatch.setenv("MAIN_BRAIN_EXIT", "grid,ladder")
    e = _main(tmp_path, monkeypatch)
    for name in ("grid", "ladder", "trend"):
        b = next((x for x in e.bots if x.name == name), None)
        if b is not None:
            assert b.scen_risk and b.situ_react and b.learn_gate and b.risk_gate, name
    br = next(x for x in e.bots if x.name == "breakout")
    assert not br.scen_risk


def test_core_neutral_sleeve_takes_not_from_trend(monkeypatch):
    """04.12 рыночно-нейтральный рукав ядра (relval): доля CORE_NEUTRAL_SHARE берётся у сетки/лесенки/пробоя/CTA,
    тренд ядра не трогаем (история: кошелёк нейтральных за счёт тренда стоил −1,6%/мес); потолок 20%."""
    for k in ("CORE_NEUTRAL_SHARE", "CORE_NEUTRAL_SHARE_UP", "CORE_NEUTRAL_SHARE_DOWN", "CORE_NEUTRAL_SHARE_RANGE",
              "CORE_NEUTRAL_FROM"):
        monkeypatch.delenv(k, raising=False)
    base = regime_book.main_weights("down")
    assert "relval" not in base
    monkeypatch.setenv("CORE_NEUTRAL_SHARE", "0.10")
    w = regime_book.main_weights("down")
    assert abs(w["relval"] - 0.10) < 1e-9
    assert abs(w["trend"] - base["trend"]) < 1e-9
    assert abs(sum(w.values()) - sum(base.values())) < 1e-9
    monkeypatch.setenv("CORE_NEUTRAL_SHARE", "0.9")
    assert regime_book.core_neutral("up") == 0.5                 # 05.12: потолок — закон «≤50% на стратегию»
    monkeypatch.setenv("CORE_NEUTRAL_SHARE", "0")
    monkeypatch.setenv("CORE_NEUTRAL_SHARE_RANGE", "0.10")
    assert regime_book.main_weights("up")["relval"] == 0.0
    assert abs(regime_book.main_weights("range")["relval"] - 0.10) < 1e-9


def test_core_neutral_bot_is_neutral_and_sees_btc(tmp_path, monkeypatch):
    """Рукав relval ядра: семья neutral (потолок беты factor.room его не режет), монеты основного + BTC."""
    from tradebot.crypto import codex
    monkeypatch.setenv("CORE_NEUTRAL_SHARE", "0.10")
    e = _main(tmp_path, monkeypatch)
    rb = next(b for b in e.bots if b.name == "relval")
    assert rb.family == "neutral" and "BTC" in rb.coins and codex.is_neutral("relval")
    assert e.target_w["relval"] > 0


def test_reflow_message_not_repeated_when_set_flaps(tmp_path, monkeypatch):
    """04.12 (Т-727): набор «мозг не пускает» мигал A → B → A — одно сообщение уходило 4 раза за час."""
    monkeypatch.setenv("BOOK_REFLOW", "on")
    e = _main(tmp_path, monkeypatch)
    sets = [{"grid": "закон С-5"}, {"grid": "закон С-5", "trend": "закон Т-2"}] * 3
    cur = {"v": sets[0]}
    monkeypatch.setattr(e.brain, "blocked", lambda: dict(cur["v"]))
    monkeypatch.setattr(regime_book, "on", lambda: True)
    monkeypatch.setattr(regime_book, "reflow_on", lambda: True)
    e.events = []
    for s_ in sets:
        cur["v"] = s_
        e.now += 300
        e._reflow_check()
    said = [x for x in e.events if x.startswith("🔀 Перелив доли")]
    assert len(said) == 2                              # каждый набор — один раз за час
    e.now += 3700
    cur["v"] = sets[0]                                 # через час тот же набор снова сообщается
    e._reflow_check()
    assert sum(x.startswith("🔀 Перелив доли") for x in e.events) == 3


def test_reflow_message_not_repeated_after_restart(tmp_path, monkeypatch):
    """04.12 (Т-794): служба перезапускается при каждом обновлении (раз в 10 мин), память «уже сказано» жила только
    в памяти процесса — то же сообщение уходило после каждого перезапуска. Теперь память в state.json."""
    monkeypatch.setenv("BOOK_REFLOW", "on")
    monkeypatch.setattr(regime_book, "on", lambda: True)
    monkeypatch.setattr(regime_book, "reflow_on", lambda: True)
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setattr(e.brain, "blocked", lambda: {"grid": "книга режимов"})
    e.events = []
    e._reflow_check()
    assert sum(x.startswith("🔀 Перелив доли") for x in e.events) == 1
    e.save()
    e2 = _main(tmp_path, monkeypatch)
    assert e2.load()
    monkeypatch.setattr(e2.brain, "blocked", lambda: {"grid": "книга режимов"})
    e2.events = []
    e2.now += 600
    e2._reflow_check()
    assert not [x for x in e2.events if x.startswith("🔀 Перелив")]   # после перезапуска молчит


def test_shock_grid_works_on_calm_coins_only(tmp_path, monkeypatch):
    """04.12 «нет плохих ботов»: шок у BTC — сетка работает на монетах в своём боковике, монету в ходе не трогает."""
    monkeypatch.setenv("GRID_SHOCK_HALF_MAIN", "off")    # 05.12: здесь проверяется сам отказ (в ядре теперь ×0,5)
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    e.desk.shock_until = e.now + 3600
    calm, hot = e.cfg.coins[0], e.cfg.coins[1]
    for c, step in ((calm, 0.0), (hot, -0.01)):          # монета в боковике и монета в обвале −1%/ч
        h = e.hist[c]
        px = h[-1].close
        for i in range(30):
            px = px * (1 + step) if step else px * (1.002 if i % 2 else 0.998)
            t = h[-1].t + 3600
            h.append(Bar(t, px, px * 1.002, px * 0.998, px))
        e.prices[c] = px
    monkeypatch.setattr(e.brain, "_run_atr", lambda c: 0.5 if c == calm else 9.0)
    monkeypatch.setattr(regime_book, "btc_corr", lambda e_, c: 0.2)   # связь с BTC проверяем отдельно
    assert regime_book.coin_calm(e, calm) and not regime_book.coin_calm(e, hot)
    plan = regime_book.make_plan(e)["bots"]["grid"]
    assert plan["on"] and calm in plan["coins"] and hot not in plan["coins"] and plan["sides"] == [-1, 1]
    why_hot = regime_book.refuse(e, "grid", hot, -1.0)
    assert why_hot.startswith(f"шок у BTC: {hot} — ") and "книга режимов" not in why_hot   # причина по монете
    assert regime_book.shock_lot(e, "grid") == 0.5 and regime_book.shock_lot(e, "trend") == 1.0
    monkeypatch.setattr(regime_book, "btc_corr", lambda e_, c: 0.9)   # ходит вместе с BTC — не берём
    p2 = regime_book.make_plan(e)["bots"]["grid"]
    assert not p2["on"] and "нет места под мандат" in p2["why"] and "связь с BTC 0.90" in p2["why"]
    monkeypatch.setenv("GRID_SHOCK_COIN", "off")
    assert not regime_book.make_plan(e)["bots"]["grid"]["on"] and regime_book.shock_lot(e, "grid") == 1.0


def test_btc_corr_bounds(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    assert regime_book.btc_corr(e, "BTC") == 1.0
    v = regime_book.btc_corr(e, e.cfg.coins[1])
    assert -1.0001 <= v <= 1.0001


def test_shock_fuse_turns_grid_off_until_shock_ends(tmp_path, monkeypatch):
    """Аудитор 04.12: сетка в шоке −0,3% счёта — до конца шока работа на спокойных монетах выключена."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    e.desk.shock_until = e.now + 3600
    monkeypatch.setattr(e.brain, "_run_atr", lambda c: 0.5)
    monkeypatch.setattr(regime_book, "btc_corr", lambda e_, c: 0.2)
    monkeypatch.setattr(regime_book, "coin_calm", lambda e_, c, v=None: True)
    assert regime_book.shock_fuse(e) == "" and regime_book.make_plan(e)["bots"]["grid"]["on"]
    eq = e.account.equity(e.prices)
    e.account.sleeves["grid"].realized -= 0.004 * eq             # минус 0,4% счёта за шок
    why = regime_book.shock_fuse(e)
    assert "отставшая монета догоняет" in why
    p = regime_book.make_plan(e)["bots"]["grid"]
    assert not p["on"] and "предохранитель" in p["why"] and regime_book.shock_lot(e, "grid") == 1.0
    e.now += 3 * 3600                                             # шок сняли рано (PR 439), через 3 ч — снова шок
    e.desk.shock_until = e.now + 7200
    assert "предохранитель" in regime_book.shock_fuse(e)          # тот же обвал: память о минусе не обнуляется
    e.now += 13 * 3600                                            # новый шок через 13 ч — новая мерка
    e.desk.shock_until = e.now + 7200
    assert regime_book.shock_fuse(e) == ""


def test_shock_keeper_life_fast_exit_and_step(tmp_path, monkeypatch):
    """04.12 правило №12: лот сетки, открытый в шоке, живёт ≤60 мин; две 5-мин свечи против с размахом ×2 — выход;
    шаг в шоке ≥2 ATR и возвращается после шока; позиции до шока не трогаем."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    g = next(b for b in e.bots if b.name == "grid")
    c = g.coins[0]
    px = e.prices[c]
    base_step = g.step
    e.account.gate = None                                     # мозг здесь не проверяем: только ведение лотов
    e.account.fill("grid", c, 100 / px, px, True, "старый лот до шока")
    regime_book.shock_keeper(e, c, Bar(e.now - 60, px, px, px, px), 60)    # до шока: родился вне шока
    e.desk.shock_until = e.now + 6 * 3600
    regime_book.shock_keeper(e, c, Bar(e.now, px, px, px, px), 60)
    assert g.step == base_step                                # общий шаг бота не трогаем (05.12)
    assert g.step_of(c) >= base_step and g.step_of(c) >= 2 * regime_book._atr_pct(e, c) - 1e-12
    e.now += 2 * 3600
    assert regime_book.shock_keeper(e, c, Bar(e.now, px, px, px, px), 60) == []   # старый лот живёт по своим правилам
    e.account.close("grid", c, px, "сброс")
    regime_book.shock_keeper(e, c, Bar(e.now, px, px, px, px), 60)
    e.account.fill("grid", c, 100 / px, px, True, "лот в шоке")
    regime_book.shock_keeper(e, c, Bar(e.now, px, px, px, px), 60)
    e.now += 61 * 60
    ev = regime_book.shock_keeper(e, c, Bar(e.now, px, px, px, px), 60)
    assert ev and "живёт не дольше" in ev[0] and e.account.sleeves["grid"].pos(c).qty == 0
    # быстрый выход: тихие 5-мин свечи, потом две против (вниз для лонга) с размахом ×3
    e.account.fill("grid", c, 100 / px, px, True, "лот в шоке")
    t = e.now - e.now % 300 + 300
    e.now = t
    regime_book.shock_keeper(e, c, Bar(t, px, px, px, px), 60)
    for i in range(6):
        t += 300
        e.now = t
        regime_book.shock_keeper(e, c, Bar(t, px, px * 1.001, px * 0.999, px), 60)
    for i in range(2):
        t += 300
        e.now = t
        regime_book.shock_keeper(e, c, Bar(t, px, px * 1.001, px * 0.993, px * 0.995), 60)
        px *= 0.995
    t += 300
    e.now = t
    ev = regime_book.shock_keeper(e, c, Bar(t, px, px, px, px), 60)
    assert ev and "5-мин" in ev[0] and e.account.sleeves["grid"].pos(c).qty == 0, (e.grid_shock_keep, ev)
    st = e.grid_shock_keep["stats"]
    assert st["life"] == 1 and st["fast"] == 1
    # новый лот в той же 5-мин свече не выбивает та же пара свечей (иначе вход-выход каждую минуту)
    e.account.fill("grid", c, 100 / px, px, True, "лот в шоке снова")
    e.now = t + 60
    assert regime_book.shock_keeper(e, c, Bar(t + 60, px, px, px, px), 60) == []
    assert e.account.sleeves["grid"].pos(c).qty > 0 and st["fast"] == 1
    e.account.close("grid", c, px, "сброс")
    regime_book.shock_keeper(e, c, Bar(t + 120, px, px, px, px), 60)
    e.desk.shock_until = 0                                    # шок кончился — шаг прежний
    regime_book.shock_keeper(e, c, Bar(t + 60, px, px, px, px), 60)
    assert g.step == base_step and g.step_of(c) == base_step


def test_book_message_only_on_regime_change(tmp_path, monkeypatch):
    """04.12 Т-784: «Книга режимов: рынок — …» в группу только при смене режима, не на каждый перелив внутри режима."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 0
    e.events = []
    e._book_alloc()
    assert sum(x.startswith("📚 Книга режимов") for x in e.events) == 1
    p = e.prices
    e.account.sleeves["grid"].capital += 0.1 * sum(s.equity(p) for s in e.account.sleeves.values())   # освободился капитал
    e._book_alloc()
    assert sum(x.startswith("📚 Книга режимов") for x in e.events) == 1


def test_main_grid_in_shock_takes_calm_extra_instruments(tmp_path, monkeypatch):
    """04.12 аудитор (закон №2): все 20 альтов сетки основного в шоке связаны с BTC — мозг даёт ей спокойные
    запасные инструменты (золото, валюта Bybit) со своим шагом; вне шока они уходят; отказ называет причину по монете."""
    monkeypatch.setenv("GRID_SHOCK_HALF_MAIN", "off")    # 05.12: здесь проверяется сам отказ (в ядре теперь ×0,5)
    from tradebot.crypto import drills
    from tradebot.crypto.market import Bar
    monkeypatch.setenv("GRID_SHOCK_EXTRA", "XAU,EURUSD")
    e = _main(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    for c in ("XAU", "EURUSD"):
        e.all_coins.append(c)
        e.seed_history(c, drills._bars(200))
        e.prices[c] = e.hist[c][-1].close
    e.desk.state = -1
    e.desk.shock_until = e.now + 3600
    monkeypatch.setattr(e.brain, "_run_atr", lambda c: 0.5)
    monkeypatch.setattr(regime_book, "btc_corr", lambda e_, c: 0.2 if c in ("XAU", "EURUSD") else 0.82)
    assert regime_book.shock_extra_coins() == ["XAU", "EURUSD"]
    assert "XAU" not in e.desk_coins()                            # режим крипты меряем только по крипте
    plan = regime_book.make_plan(e)["bots"]["grid"]
    assert plan["on"] and set(plan["coins"]) == {"XAU", "EURUSD"}
    alt = g.coins[0]
    assert regime_book.refuse(e, "grid", alt, 1.0) == (f"шок у BTC: {alt} — связь с BTC 0.82; сетка в шоке работает "
                                                        f"только на монетах в своём боковике и без связи с BTC")
    regime_book.shock_keeper(e, "XAU", Bar(e.now, 1, 1, 1, 1), 60)
    assert "XAU" in g.coins and "EURUSD" in g.coins and 0.003 <= g.coin_step["XAU"] < g.step
    assert regime_book.refuse(e, "grid", "XAU", 1.0) == ""
    e.desk.shock_until = 0                                        # шок снят — запасные без позиции уходят
    e.now += 60
    regime_book.shock_keeper(e, "XAU", Bar(e.now, 1, 1, 1, 1), 60)
    assert "XAU" not in g.coins and "XAU" not in g.coin_step


def test_shock_extra_is_main_only_and_tradfi_only(monkeypatch):
    monkeypatch.setenv("GRID_SHOCK_EXTRA", "XAU,QQQ,SOL")
    monkeypatch.setenv("TRADFI_COINS", "XAU,CL")
    assert regime_book.shock_extra_coins() == ["XAU"]             # только включённый TradFi; крипту и индексы не берём
    monkeypatch.setenv("ARENA_TRADFI", "off")
    assert regime_book.shock_extra_coins() == []


def _ny_ts(y, mo, d, h, mi):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo("America/New_York")).timestamp()


def test_tradfi_hours_weekend_and_daily_pause():
    from tradebot.crypto import tradfi
    fri = (2026, 12, 4)                                           # пятница
    assert tradfi.base_open("XAU", _ny_ts(*fri, 15, 0)) and not tradfi.base_open("XAU", _ny_ts(*fri, 16, 30))
    assert not tradfi.base_open("EURUSD", _ny_ts(2026, 12, 5, 12, 0))          # суббота
    assert not tradfi.base_open("CL", _ny_ts(2026, 12, 6, 18, 15))             # вс до 18:30
    assert tradfi.base_open("CL", _ny_ts(2026, 12, 6, 18, 45))
    assert not tradfi.base_open("CL", _ny_ts(2026, 12, 9, 17, 30))             # ежедневная пауза
    assert tradfi.base_open("BTC", _ny_ts(2026, 12, 5, 12, 0))                 # крипта всегда
    assert tradfi.lot_window("XAU", _ny_ts(2026, 12, 9, 12, 0)) == ""
    assert tradfi.lot_window("XAU", _ny_ts(*fri, 15, 30))         # лот проживёт час — за пятничное закрытие нельзя
    assert tradfi.gap_depth("XAU") == 0.05 and tradfi.gap_depth("EURUSD") == 0.03 and tradfi.gap_depth("CL") == 0.10


def test_grid_extra_refused_friday_after_close_and_flat_before_close(tmp_path, monkeypatch):
    """Аудитор 04.12: пятница 16:30 NY → вход XAU отклонён; к 16:00 лоты запасных в ноль."""
    from tradebot.crypto import drills
    from tradebot.crypto.market import Bar
    monkeypatch.setenv("GRID_SHOCK_EXTRA", "XAU")
    e = _main(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    e.all_coins.append("XAU")
    e.seed_history("XAU", drills._bars(200))
    e.prices["XAU"] = e.hist["XAU"][-1].close
    e.desk.state = -1
    monkeypatch.setattr(e.brain, "_run_atr", lambda c: 0.5)
    monkeypatch.setattr(regime_book, "btc_corr", lambda e_, c: 0.1)
    e.now = _ny_ts(2026, 12, 4, 16, 30)
    e.desk.shock_until = e.now + 3600
    why = regime_book.refuse(e, "grid", "XAU", 1.0)
    assert why.startswith("шок у BTC: XAU — базовый рынок XAU закрыт")
    assert "XAU" not in regime_book.make_plan(e)["bots"]["grid"]["coins"]
    e.now = _ny_ts(2026, 12, 2, 12, 0)                            # среда, рынок открыт — можно
    e.desk.shock_until = e.now + 3600
    e.brain_plan = None
    assert regime_book.refuse(e, "grid", "XAU", 1.0) == ""
    regime_book.shock_keeper(e, "XAU", Bar(e.now, 1, 1, 1, 1), 60)
    assert "XAU" in g.coins
    e.account.gate = None
    px = e.prices["XAU"]
    e.account.fill("grid", "XAU", 100 / px, px, True, "лот в шоке")
    e.now = _ny_ts(2026, 12, 4, 15, 56)                           # пятница, до закрытия 4 мин
    e.desk.shock_until = e.now + 3600
    regime_book.shock_keeper(e, "XAU", Bar(e.now, px, px, px, px), 60)
    assert not e.account.sleeves["grid"].pos("XAU").qty          # лоты в ноль до выходных


def test_gap_stress_tradfi_weekend_scenario(tmp_path, monkeypatch):
    from tradebot.crypto import drills, scamguard
    e = _main(tmp_path, monkeypatch)
    e.all_coins.append("XAU")
    e.seed_history("XAU", drills._bars(200))
    e.prices["XAU"] = e.hist["XAU"][-1].close
    room, why = scamguard.gap_cap(e, "XAU", 1)
    eq = e.account.equity(e.prices)
    assert "обвал −5%" in why and "гэп выходных TradFi" in why
    assert abs(room - scamguard.budget() * eq / 0.05 * 0.85) < 1


def test_shock_step_is_per_coin_not_shared(tmp_path, monkeypatch):
    """05.12 (Т-944…Т-954): шаг сетки в шоке хранился в общем b.step и брался по ATR монеты, свеча которой пришла
    последней, — сетка ADA ждала цель шага PEPE. Класс: параметр, зависящий от монеты, в общем атрибуте бота.
    Сторож: после свечей двух монет с разным ATR у каждой свой шаг, общий шаг бота прежний."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    g = next(b for b in e.bots if b.name == "grid")
    c1, c2 = g.coins[0], g.coins[1]
    base_step = g.step
    h2 = e.hist[c2]
    e.hist[c2] = [type(b)(b.t, b.open, b.close * 1.06, b.close * 0.94, b.close) for b in h2]   # у c2 ATR ~12%
    e.desk.shock_until = e.now + 6 * 3600
    for c in (c1, c2):
        px = e.prices[c]
        regime_book.shock_keeper(e, c, Bar(e.now, px, px, px, px), 60)
    s1 = max(base_step, 2 * regime_book._atr_pct(e, c1))
    s2 = max(base_step, 2 * regime_book._atr_pct(e, c2))
    assert s2 > s1 * 1.5
    assert abs(g.step_of(c1) - s1) < 1e-12 and abs(g.step_of(c2) - s2) < 1e-12
    assert g.step == base_step
    lad = next((b for b in e.bots if regime_book.family(b) == "ladder" and hasattr(b, "step")), None)
    if lad is not None and c1 in lad.coins:
        assert lad.step_of(c1) == max(lad.step, 2 * regime_book._atr_pct(e, c1))
