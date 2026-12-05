"""03.12 инструментарий мозга и учебный кошелёк (toolkit.py, решение Станислава 06:34 UTC)."""
from tradebot.crypto import drills, regime_book, toolkit
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def _main(tmp, monkeypatch, school="on"):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("SCHOOL", school)
    e = Engine(CryptoConfig(state_dir=tmp), persist=False)
    for c in e.all_coins:
        e.seed_history(c, drills._bars(1500))
    e.now = drills.T0 + 1500 * 3600
    e.prices = {c: e.hist[c][-1].close for c in e.all_coins}
    for b in e.bots:
        b.close_all(e._ctx(), "чистый старт")
    e.desk.t, e.desk.shock_until = e.now - 3600, 0
    return e


def test_off_by_default_core_unchanged(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch, school="off")
    assert not [b for b in e.bots if toolkit.is_school(b.name)]
    assert set(regime_book.main_weights("down", e)) == {"grid", "trend", "breakout", "ladder"}


def test_wallet_created_with_share(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    sch = [b.name for b in e.bots if toolkit.is_school(b.name)]
    assert "sch_grid_short" in sch and "sch_rally_short" in sch
    p = e.prices
    tot = sum(s.equity(p) for s in e.account.sleeves.values())
    assert abs(toolkit.equity(e) - 0.2 * tot) < 1
    assert abs(tot - e.cfg.paper_capital) < 1
    assert "BTC" in e.all_coins


def test_brain_picks_by_regime_and_capital_moves(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setattr(toolkit, "fast_down", lambda e: False)
    e.desk.state = 1                                  # рост: медвежьим стратегиям нечего делать — доля у ядра
    w = regime_book.main_weights("up", e)
    # 04.12: в росте из кошелька работают только охотник разведки на лонг и тренд CTA на 15-мин (дополняющий рукав)
    # 05.12: нейтральные книги кошелька (пары, relval, сила против слабости) работают в любом режиме (NEUTRAL_ALWAYS)
    # 05.12 09:45 NY: невыбранные рукава — «дежурная» доля (SCHOOL_UNPICKED_K), меньше любой выбранной
    picked = [v for n, v in w.items() if n in ("sch_hunt_long", "sch_cta15") and v > 0]
    assert all(v <= min(picked or [1.0]) for n, v in w.items() if toolkit.is_school(n) and n not in ("sch_hunt_long", "sch_cta15")
               and not (toolkit.spec(n) or {}).get("neutral"))
    assert any(v > 0 for n, v in w.items() if (toolkit.spec(n) or {}).get("neutral"))
    assert abs(sum(w.values()) - 1) < 1e-9
    c = e.cfg.coins[0]
    q, _, why = e.brain._check_open("sch_rally_short", c, -1.0, e.prices[c], False)
    # 05.12 09:55 NY: режим учебного рукава — ×0,5 с тенью (rulebook.HALF «кошелёк: режим»), а не отказ
    assert abs(q) <= 0.5 + 1e-9 and ("кошелёк: режим" in why or q == 0), (q, why)
    e.desk.state = -1                                 # падение: кошелёк торгует
    w = regime_book.main_weights("down", e)
    sw = sum(v for n, v in w.items() if toolkit.is_school(n))
    assert 0.05 < sw <= 0.2 and abs(sum(w.values()) - 1) < 1e-9
    assert w["sch_rally_short"] > 0 and w["sch_grid_short"] > 0
    e._book_alloc()
    assert abs(toolkit.equity(e) - sw * sum(s.equity(e.prices) for s in e.account.sleeves.values())) < 2
    pl = regime_book.make_plan(e)
    assert pl["bots"]["sch_rally_short"]["on"] and pl["bots"]["sch_rally_short"]["sides"] == [-1]
    q, _, why = e.brain._check_open("sch_grid_short", c, -0.01, e.prices[c], False)
    assert q != 0, why
    q, _, why = e.brain._check_open("sch_grid_short", c, 0.01, e.prices[c], False)
    assert q == 0 and "только шорт" in why


def test_fast_down_turns_range_into_down_for_wallet_only(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    e.desk.state = 0
    monkeypatch.setattr(toolkit, "fast_down", lambda e: True)
    assert toolkit.regime(e) == "down" and regime_book.regime(e) == "range"
    assert "sch_grid_short" in toolkit.choose(e)


def test_against_market_small_and_marked(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    c = e.cfg.coins[0]
    q0 = 50 / e.prices[c]
    q, verdict, why = e.brain._check_open("sch_capit_bounce", c, q0, e.prices[c], False)
    assert 0 < q < q0 and "ПРОТИВ РЫНКА" in why, why


def test_wallet_drawdown_halves_share_not_pause(tmp_path, monkeypatch):
    """05.12 правило 8 (опись правил из реплик, п. 8): просадка кошелька −10% — доля ×0,5 до условия «отыграл половину»,
    а не пауза; ядро не трогаем. Сторож класса «таймер-пауза вместо условия»."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    toolkit.tick(e)
    w = toolkit.wallet(e.account, e.prices)
    sch = [s for n, s in e.account.sleeves.items() if toolkit.is_school(n)]
    for s in sch:
        s.capital *= 0.5                                  # книга режимов забрала капитал — это не убыток
    assert toolkit.tick(e) == "" and not toolkit.guard(e)
    sch[0].realized -= 0.11 * w                           # настоящий убыток 11% кошелька
    full = {n: v for n, v in regime_book.main_weights("down", e).items() if toolkit.is_school(n)}
    assert "−10%" in toolkit.tick(e) and toolkit.dd_mult(e) == 0.5 and not toolkit.guard(e)
    half = {n: v for n, v in regime_book.main_weights("down", e).items() if toolkit.is_school(n)}
    assert sum(full.values()) > 0 and abs(sum(half.values()) - 0.5 * sum(full.values())) < 1e-9
    sch[0].realized += 0.07 * w                           # отыграл больше половины просадки — доля снова полная
    assert "снова полная" in toolkit.tick(e) and toolkit.dd_mult(e) == 1.0


def test_load_old_state_gives_wallet_no_phantom_money(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    old = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    old.save()
    monkeypatch.setenv("SCHOOL", "on")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    assert e.load()
    assert toolkit.equity(e) == 0
    assert abs(sum(s.capital for s in e.account.sleeves.values()) - e.cfg.paper_capital) < 1


def test_catalog_text_and_panel(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    t = toolkit.catalog_text(full=True)
    assert "Шорт отскока" in t and "вход:" in t and "новост" in t.lower()
    assert "Учебный кошелёк" in toolkit.text(e)


def test_idle_strategy_gives_capital_back(tmp_path, monkeypatch):
    """Депозит не стоит: стратегия сутки без позиций держит четверть доли, занятая — всю."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    e.school_st = {"peak": 0.0, "until": 0, "busy": {"sch_rally_short": [1] * 24, "sch_grid_short": [0] * 24}}
    w = toolkit.weights(e)
    assert abs(w["sch_rally_short"] / w["sch_grid_short"] - 4) < 1e-9


def test_core_entry_takes_coin_from_wallet(tmp_path, monkeypatch):
    """Д-66 + ядро главнее: встречная позиция кошелька по монете закрывается, ядро входит."""
    e = _main(tmp_path, monkeypatch)
    from tradebot.crypto import codex
    monkeypatch.setattr(codex, "check", lambda *a, **k: None)
    e.desk.state = -1
    c = e.cfg.coins[0]
    sl = e.account.sleeves["sch_capit_bounce"]
    sl.capital = 1000
    sl.pos(c).qty, sl.pos(c).avg = 1.0, e.prices[c]
    q, _, why = e.brain._check_open("trend", c, -0.001, e.prices[c], False)
    assert sl.pos(c).qty == 0
    assert "конфликт" not in why


def test_school_size_and_risk_from_wallet_not_sleeve(tmp_path, monkeypatch):
    """03.12 загрузка 0,36%: лот сетки кошелька был $10, лимит риска рукава $5. База — кошелёк целиком."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    p = e.prices
    w = toolkit.wallet(e.account, p)
    assert abs(w - 0.2 * e.account.equity(p)) < 1
    g = next(b for b in e.bots if b.name == "sch_grid_short")
    ctx = e._ctx("sch_grid_short")
    assert abs(g.alloc(ctx) - w / toolkit.slots()) < 1e-6
    assert g.alloc(ctx) > 3 * e.account.sleeves["sch_grid_short"].equity(p) / len(g.coins)
    core = next(b for b in e.bots if b.name == "grid")
    assert abs(core.alloc(e._ctx("grid")) - e.account.sleeves["grid"].equity(p) / len(core.coins)) < 1e-6
    c = e.cfg.coins[0]
    q0 = -300 / p[c]                                  # шорт $300 — раньше «размер одной сделки» рукава резал до ~$100
    q, verdict, why = e.brain._check_open("sch_grid_short", c, q0, p[c], False)
    assert abs(q) > 0.9 * abs(q0), why
    from tradebot.crypto import pilot
    k, _ = pilot.risk_room(e, "sch_grid_short", c, q0, p[c])
    assert k > 0
    monkeypatch.setenv("SCHOOL_BOOK_RISK", "0")      # общий риск кошелька исчерпан — новых входов нет
    k, why = pilot.risk_room(e, "sch_grid_short", c, q0, p[c])
    assert k == 0 and "учебного кошелька" in why


def test_false_pause_from_old_state_is_lifted(tmp_path, monkeypatch):
    """03.12 вызов №381: пауза, поставленная старым расчётом по капиталу (без peak_pnl), снимается на первом tick."""
    e = _main(tmp_path, monkeypatch)
    e.school_st = {"peak": 1201.0, "until": (e.now or 0) + 19 * 3600}
    assert toolkit.guard(e)
    assert toolkit.tick(e) == ""
    assert not toolkit.guard(e) and "peak_pnl" in e.school_st


def test_school_open_risk_counts_bot_own_stop(tmp_path, monkeypatch):
    """03.12: риск учебного рукава — до ближайшего защитного стопа (свой стоп бота ближе золотого)."""
    from tradebot.crypto import pilot
    e = _main(tmp_path, monkeypatch)
    c = e.cfg.coins[0]
    px = e.prices[c]
    e.account.fill("sch_rally_short", c, -200 / px, px, True, "тест")
    gold = pilot.open_risk(e, "sch_rally_short")
    b = next(b for b in e.bots if b.name == "sch_rally_short")
    b.st.setdefault(c, {})["stop"] = px * 1.02
    own = pilot.open_risk(e, "sch_rally_short")
    assert own < gold and abs(own - 4.0) < 1.0, (own, gold)
def test_old_long_school_pause_shortened_to_setting(tmp_path, monkeypatch):
    """03.12: «минута максимум» — пауза кошелька по старой длине 24 ч укорачивается сразу при проверке входа."""
    from tradebot.crypto import drills, toolkit
    monkeypatch.setenv("SCHOOL_DD_PAUSE_H", "0.0167")
    e = drills._engine(tmp_path)
    e.school_st = {"peak": 0.0, "until": e.now + 18 * 3600, "peak_pnl": 0.0}
    toolkit.guard(e)
    assert e.school_st["until"] <= e.now + 61


def test_cta_trend_in_wallet_shorts_downtrend_with_stop(tmp_path, monkeypatch):
    """03.12 «берём у лучших»: тренд CTA в учебном кошельке — шорт по ансамблю горизонтов, стоп у позиции."""
    from tradebot.crypto import bear
    from tradebot.crypto.strategies import Bar
    e = _main(tmp_path, monkeypatch)
    assert "sch_cta_trend" in [b.name for b in e.bots]
    b = bear.CtaTrendBot(["X"])
    h = [Bar(t=i * 3600, open=200 - i * 0.05, high=200 - i * 0.05 + 0.5, low=200 - i * 0.05 - 0.5,
             close=200 - i * 0.05) for i in range(1300)]
    assert b._signal(h) == -1
    b.st["X"] = {}

    class _Acc:
        sleeves = {"cta_trend": type("S", (), {"pos": lambda self, c: type("P", (), {"qty": 0})()})()}

    b.on_hour("X", h, type("C", (), {"account": _Acc()})())
    d, stop, take, why = b.st["X"]["sig"]
    assert d == -1 and stop > h[-1].close and "CTA" in why


def test_cta_daily_range_scales_by_sqrt_time():
    """03.12 А-4: дневной диапазон CTA = 4-часовой × √6, а не × 6 (стоп BNB был 46% от цены, позиции по $12–19)."""
    from tradebot.crypto import bear
    from tradebot.crypto.arena import atr4
    from tradebot.crypto.strategies import Bar
    b = bear.CtaTrendBot(["X"], side=0)
    h = [Bar(t=i * 3600, open=200 - i * 0.05, high=200 - i * 0.05 + 0.5, low=200 - i * 0.05 - 0.5,
             close=200 - i * 0.05) for i in range(1300)]
    b.st["X"] = {}

    class _Acc:
        sleeves = {"cta_trend": type("S", (), {"pos": lambda self, c: type("P", (), {"qty": 0})()})()}

    b.on_hour("X", h, type("C", (), {"account": _Acc()})())
    d, stop, _, _ = b.st["X"]["sig"]
    assert abs((stop - h[-1].close) - 3 * atr4(h) * 6 ** 0.5) < 1e-9


def test_school_arm_without_share_says_why_not_stop(tmp_path, monkeypatch):
    """04.12 аудитор №10: «нельзя поставить стоп ×21» у sch_grid_short — рукав с долей 0, а не беда со стопом."""
    e = _main(tmp_path, monkeypatch)
    e.desk.state = -1
    sl = e.account.sleeves["sch_grid_short"]
    sl.capital, sl.realized = 0.0, 0.0
    c = e.cfg.coins[0]
    q, verdict, why = e.brain._check_open("sch_grid_short", c, -0.01, e.prices[c], False)
    assert q == 0 and "нельзя поставить стоп" not in why and "без доли" in why
    from tradebot.crypto import oversight
    assert oversight.starve_level(why) == "watch"
    e.account.sleeves["grid"].capital = 0.0         # у ядра прежнее золотое правило
    e.account.sleeves["grid"].realized = 0.0
    q, _, why = e.brain._check_open("grid", c, 0.01, e.prices[c], False)
    assert q == 0


def test_grid_short_in_shock_and_no_orders_without_share(tmp_path, monkeypatch):
    """04.12 чекап 06:30 NY: шорт-сетка кошелька работает и в шоке; рукав без доли не шлёт заявок (выходы — да)."""
    e = _main(tmp_path, monkeypatch)
    assert "sch_grid_short" in toolkit.choose(e, "shock")
    e.account.sleeves["sch_grid_short"].capital = 0.0
    assert e._ctx("sch_grid_short").can_open is False
    assert e._ctx("grid").can_open is True


def test_core_bot_off_by_book_sends_no_orders(tmp_path, monkeypatch):
    """04.12 чекап 07:20 NY: бот ядра вне книги режимов (тренд в боковике) не шлёт заявок, которые мозг отклонит."""
    e = _main(tmp_path, monkeypatch)
    c = e.cfg.coins[0]
    e.desk.state = 0                                  # боковик: тренд и пробой книга не пускает
    rb = regime_book.refuse(e, "trend", c, 0.0)
    assert rb.startswith("книга режимов")
    assert e._ctx("trend", c).can_open is False
    e.desk.state = 1                                  # рост: тренд в книге
    assert e._ctx("trend", c).can_open is True


def test_book_full_mutes_orders_until_risk_frees(tmp_path, monkeypatch):
    """04.12 Р-22: «нет места для риска» — бот молчит, пока риск не освободится или не пройдёт 10 минут."""
    from tradebot.crypto import pilot
    e = _main(tmp_path, monkeypatch)
    c = e.cfg.coins[0]
    e.desk.state = 1
    r = [5.0]
    monkeypatch.setattr(pilot, "open_risk", lambda eng, b: r[0])
    e._book_full = {"trend": (5.0, e.now)}
    assert e._ctx("trend", c).can_open is False
    r[0] = 3.0                                          # стоп или выход освободил риск
    assert e._ctx("trend", c).can_open is True and "trend" not in e._book_full
    e._book_full = {"trend": (5.0, e.now - 601)}        # 10 минут прошло
    r[0] = 5.0
    assert e._ctx("trend", c).can_open is True


def test_neutral_wallet_risk_counts_net_pair_not_legs(tmp_path, monkeypatch):
    """04.12 аудитор: лимит кошелька тот же, но пара relval считается по чистому риску (max лонгов/шортов), а не сумме ног;
    relval и pairs_rev в кошельке включены и в падении/шоке."""
    from tradebot.crypto import pilot
    e = _main(tmp_path, monkeypatch)
    assert {"down", "shock"} <= toolkit.spec("sch_relval")["regimes"]
    assert {"down", "shock"} <= toolkit.spec("sch_pairs_rev")["regimes"]
    c1, c2 = e.cfg.coins[0], e.cfg.coins[1]
    p = e.prices
    e.account.fill("sch_relval", c1, 300 / p[c1], p[c1], True, "тест")
    e.account.fill("sch_relval", c2, -300 / p[c2], p[c2], True, "тест")
    lo, sh = pilot.open_risk(e, "sch_relval", 1), pilot.open_risk(e, "sch_relval", -1)
    assert lo > 0 and sh > 0
    cap = 10_000.0
    used, room = pilot.wallet_room(e, "sch_relval", 1, cap)
    assert abs(used - max(lo, sh)) < 1e-6                     # не lo + sh
    # направленный рукав видит чистый риск пары
    used2, room2 = pilot.wallet_room(e, "sch_grid_short", -1, cap)
    assert abs(used2 - max(lo, sh)) < 1e-6 and abs(room2 - min(cap - used2, 0.5 * cap)) < 1e-6
    # кошелёк исчерпан: нога, выравнивающая пару, место ещё получает (до равенства сторон)
    tight = max(lo, sh)
    _, r_lo = pilot.wallet_room(e, "sch_relval", 1, tight)
    _, r_sh = pilot.wallet_room(e, "sch_relval", -1, tight)
    assert abs(max(0.0, r_lo) - max(0.0, sh - lo)) < 1e-6 and abs(max(0.0, r_sh) - max(0.0, lo - sh)) < 1e-6


def test_one_wallet_sleeve_takes_at_most_half_of_wallet_risk(tmp_path, monkeypatch):
    """04.12 вызовы №616/617: sch_rally_short держал весь риск кошелька ($81 из $80) — охотникам места не было.
    Рукав берёт ≤ SCHOOL_SLEEVE_SHARE (50%) риска кошелька, остальное место — другим рукавам; общий потолок тот же."""
    from tradebot.crypto import pilot
    e = _main(tmp_path, monkeypatch)
    c = e.cfg.coins[0]
    px = e.prices[c]
    e.account.fill("sch_rally_short", c, -300 / px, px, True, "тест")
    r = pilot.open_risk(e, "sch_rally_short")
    cap = 1.5 * r                                    # рукав уже выше половины
    _, mine = pilot.wallet_room(e, "sch_rally_short", -1, cap)
    _, other = pilot.wallet_room(e, "sch_relval", -1, cap)
    assert mine < 0 and abs(mine - (0.5 * cap - r)) < 1e-6
    assert abs(other - (cap - r)) < 1e-6 and other > 0
    monkeypatch.setenv("SCHOOL_SLEEVE_SHARE", "1")
    _, mine1 = pilot.wallet_room(e, "sch_rally_short", -1, cap)
    assert abs(mine1 - (cap - r)) < 1e-6


def test_low_since_not_before_account_reset(tmp_path, monkeypatch):
    """04.12 Д-68/Д-79: «59% уже 40 ч» — отсчёт простоя шёл со старого счёта (02.12). Не раньше сброса (epoch.cut)."""
    import json
    from tradebot.crypto import promises, utilization
    e = _main(tmp_path, monkeypatch)
    reset = e.now - 3 * 3600
    (tmp_path / "reset_x.json").write_text(json.dumps({"phase": "done", "t_begin": reset}))
    (tmp_path / "utilization.json").write_text(json.dumps({"low_since": e.now - 40 * 3600}))
    assert utilization._low_since(e, tmp_path, {"low_since": e.now - 40 * 3600}) == reset
    assert utilization._low_since(e, tmp_path, {"low_since": e.now - 3600}) == e.now - 3600
    assert "срок" in promises._eta("Д-68").lower() and promises._eta("Д-1") == ""


def test_fixed_side_grid_never_sends_long_lots_before_first_hour(tmp_path, monkeypatch):
    """04.12 чекап 11:00 NY: sch_grid_short после перезапуска слал «сетка лонг» (×85 отказов) до первого on_hour."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "sch_grid_short")
    c = g.coins[0]
    g.st[c] = {}
    px = e.prices[c]
    g.on_bar(c, Bar(e.now, px, px * 1.01, px * 0.95, px * 0.96), e._ctx("sch_grid_short"))
    assert g.st[c]["want"] == -1 and g.st[c].get("side", -1) == -1
    assert e.account.sleeves["sch_grid_short"].pos(c).qty <= 0


def test_one_bet_gives_neutral_wallet_books_a_real_share_under_selector(tmp_path, monkeypatch):
    """04.12 аудитор: отборщик полок (KB_SELECT) давал sch_relval/sch_pairs_rev 5% веса — $1,5 капитала, входов нет,
    neutral_share 0 при бете 91%. При «одной ставке» нейтральные книги получают долю как выбранные; сумма ≤ доли кошелька."""
    from tradebot.crypto import factor
    e = _main(tmp_path, monkeypatch)
    e._kb_select = {"picks": ["a", "b", "c", "d"]}
    monkeypatch.setattr(toolkit, "_sel", lambda e_, n: None)
    monkeypatch.setattr(factor, "one_bet", lambda e_, x=None: False)
    w0 = toolkit.weights(e, "down")
    monkeypatch.setattr(factor, "one_bet", lambda e_, x=None: True)
    w1 = toolkit.weights(e, "down")
    # 05.12: нейтральная книга при отборщике получает S×v/k при ЛЮБОМ one_bet (постоянная доля, как у фондов)
    assert w0["sch_relval"] > 0 and abs(w1["sch_relval"] - w0["sch_relval"]) < 1e-9
    assert abs(w1["sch_pairs_rev"] - w0["sch_pairs_rev"]) < 1e-9
    assert w1["sch_grid_short"] == w0["sch_grid_short"] or w1["sch_grid_short"] < w0["sch_grid_short"]
    assert sum(w1.values()) <= toolkit.share() + 1e-9


def test_neutral_leg_below_min_is_not_traded(tmp_path, monkeypatch):
    """04.12 сравнение 11:30 NY: ноги нейтральных пар по $4–40 съедали комиссии. Нога < NEUTRAL_MIN_LEG ($200) —
    мозг отказывает, а бот такую ногу и не шлёт; направленные рукава не задеты."""
    from tradebot.crypto.codex import neutral_min_leg
    e = _main(tmp_path, monkeypatch)
    assert neutral_min_leg("sch_relval") == 200 and neutral_min_leg("relval") == 200
    assert neutral_min_leg("sch_grid_short") == 0
    c = e.cfg.coins[0]
    px = e.prices[c]
    monkeypatch.setenv("NEUTRAL_LEG_LIFT", "off")
    q, verdict, why = e.brain._check_open("sch_relval", c, 40 / px, px, False)
    assert q == 0 and verdict == "отклонено" and "нейтральной пары" in why
    # 05.12 загрузка: места по всем лимитам хватает — нога поднимается до минимума, а не отклоняется
    monkeypatch.setenv("NEUTRAL_LEG_LIFT", "on")
    q, verdict, why = e.brain._check_open("sch_relval", c, 40 / px, px, False)
    assert verdict == "одобрено" and abs(abs(q) * px - 200) < 1e-6
    monkeypatch.setenv("NEUTRAL_MIN_LEG", "0")
    q, verdict, why = e.brain._check_open("sch_relval", c, 40 / px, px, False)
    assert "нейтральной пары" not in why


def test_soft_multiplier_does_not_push_neutral_leg_below_min_ticket(tmp_path, monkeypatch):
    """05.12 аудитор (сервер: нейтраль 0) + LIVE-прогон: ногу $245 мягкий множитель (уверенность ×0,65) опускал до
    $159 < $200 → отказ. Множитель уменьшает до минимального тикета, если остальные лимиты пускают; кран — отказ."""
    from tradebot.crypto import budget
    e = _main(tmp_path, monkeypatch)
    c = e.cfg.coins[0]
    px = e.prices[c]
    monkeypatch.setenv("NEUTRAL_LEG_LIFT", "on")
    monkeypatch.setattr(budget, "caps", lambda *a, **k: {"уверенность ×0.5 (тест)": 150.0})
    q, verdict, why = e.brain._check_open("sch_relval", c, 300 / px, px, False)
    assert verdict == "одобрено" and abs(abs(q) * px - 200) < 1e-6
    monkeypatch.setattr(budget, "caps", lambda *a, **k: {"стоп-кран риск-офиса: капсула ×0.5 (тест)": 150.0})
    q, verdict, why = e.brain._check_open("sch_relval", c, 300 / px, px, False)
    assert q == 0 and "нейтральной пары" in why


def test_wallet_ceiling_is_share_of_account_var_one_owner(tmp_path, monkeypatch):
    """04.12 карта конфликтов аудитора: 50 отказов «нет места: риск учебного кошелька» при свободном VaR счёта ($220 из
    $301). У риска кошелька один владелец — общий потолок счёта (riskdial): кошелёк ≤ SCHOOL_VAR_SHARE VaR счёта,
    рукав ≤ SCHOOL_SLEEVE_SHARE доли кошелька. Свой потолок суммы стопов (SCHOOL_BOOK_RISK) в режиме var не решает."""
    from tradebot.crypto import pilot, riskdial
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setenv("SCHOOL_VAR_BORROW", "0")                 # здесь проверяется сама доля, без долга (05.12)
    c, c2 = e.cfg.coins[0], e.cfg.coins[1]
    px = e.prices
    e.account.fill("sch_rally_short", c, -300 / px[c], px[c], True, "тест")
    q = -200 / px[c2]
    monkeypatch.setenv("SCHOOL_BOOK_RISK", "0.0001")              # старый свой потолок кошелька — исчерпан
    monkeypatch.setenv("RISK_CORE_MODE", "stops")
    k_old, why_old = pilot.risk_room(e, "sch_retest_short", c2, q, px[c2])
    assert k_old == 0.0 and "учебного кошелька" in why_old
    monkeypatch.setenv("RISK_CORE_MODE", "var")                    # один владелец: доля VaR счёта
    assert riskdial.wallet_var_on(e)
    k_new, why_new = pilot.risk_room(e, "sch_retest_short", c2, q, px[c2])
    assert k_new > 0, why_new
    # доля кошелька в VaR счёта исчерпана — отказ с причиной «VaR счёта», не «сумма стопов кошелька»
    monkeypatch.setenv("SCHOOL_VAR_SHARE", "0.000001")
    k0, why0 = pilot.risk_room(e, "sch_retest_short", c2, q, px[c2])
    assert k0 < k_new and "VaR счёта" in why0
    # рукав не берёт больше SCHOOL_SLEEVE_SHARE доли кошелька
    monkeypatch.setenv("SCHOOL_VAR_SHARE", "0.15")
    sv, _ = riskdial.var_risk(e, None, {"sch_rally_short"})
    cap = riskdial.school_cap_usd(e)
    monkeypatch.setenv("SCHOOL_SLEEVE_SHARE", str(max(1e-6, 0.5 * sv / cap)))
    ok, why = riskdial.wallet_var_room(e, "sch_rally_short", c2, -1, 5.0, 200)
    assert ok == 0.0 and "рукава sch_rally_short" in why
    ok2, _ = riskdial.wallet_var_room(e, "sch_retest_short", c2, -1, 5.0, 200)
    assert ok2 > 0                                                 # другому рукаву место есть


def test_wallet_pairs_size_from_wallet_and_net_book_risk(tmp_path, monkeypatch):
    """04.12 (neutral_share 0 после PR 463): у sch_pairs_rev капитал рукава $6, ноги $0,19 — порог ноги их правильно
    не пускал, и нейтраль молчала. Класс: нейтральная книга кошелька считала размер от капитала рукава и риск — по
    сумме ног в бюджете $40. Теперь размер — от кошелька (как у всех учебных рукавов), при малом бюджете — меньше пар, но ноги
    не меньше порога. Риск книги бота — по-прежнему сумма стопов ног (линия паузы бота Р-9)."""
    from tradebot.crypto import pilot
    from tradebot.crypto.codex import neutral_min_leg
    e = _main(tmp_path, monkeypatch)
    bot = next(b for b in e.bots if b.name == "sch_pairs_rev")
    sl = e.account.sleeves[bot.name]
    sl.capital = 6.5                                              # как на сервере
    asks = []
    orig = e.brain._log
    e.brain._log = lambda *a: (asks.append((a[2], abs(a[2]) * a[3])), orig(*a))[1]
    hour = int(e.now // 3600)
    coins = [c for c in bot.st if c in e.prices]                  # все монеты книги пар (≥ 2k+2)
    bot.score = {c: (hour, 0.01 * i) for i, c in enumerate(coins)}
    bot.last_rebal = None
    bot.k = 2                                                      # в тестовом наборе 6 монет (пересмотр ждёт 2k+2)
    bot._rebalance(e._ctx(), hour)
    assert asks, "книга пар кошелька не прислала ни одной ноги"
    assert min(u for _, u in asks) >= neutral_min_leg(bot.name) - 1e-6
    assert {1, -1} <= {1 if q > 0 else -1 for q, _ in asks}


def test_every_wallet_sleeve_can_size_above_its_minimum(tmp_path, monkeypatch):
    """04.12 аудитор (правило №11, «статичный стопор»): рукав кошелька, чей размер при типичном счёте $10 тыс. ниже
    его же минимума (MIN_ORDER_USD, NEUTRAL_MIN_LEG), не откроется никогда. Сторож на каждый рукав кошелька."""
    from tradebot.crypto.brain import MIN_ORDER_USD
    from tradebot.crypto.codex import neutral_min_leg
    e = _main(tmp_path, monkeypatch)
    ctx = e._ctx()
    w = toolkit.wallet(e.account, e.prices)
    bad = []
    for b in e.bots:
        if not toolkit.is_school(b.name):
            continue
        c = next(iter(e.prices))
        px = e.prices[c]
        mn = max(MIN_ORDER_USD, neutral_min_leg(b.name))
        if hasattr(b, "_legs"):
            legs = b._legs({c: 1, next(x for x in e.prices if x != c): -1}, w, 1)
            usd = min(legs.values())
        elif hasattr(b, "size_usd"):
            usd = b.size_usd(ctx, px, px * 0.98)       # стоп 2% — 3 часовых диапазона крупной монеты (~0,7%)
        else:
            usd = b.alloc(ctx) * ctx.mult
        if usd < mn:
            bad.append(f"{b.name}: ${usd:.0f} < ${mn:.0f}")
    assert not bad, bad


def test_dust_leg_is_swept_and_pairs_rebalance_next_hour(tmp_path, monkeypatch):
    """04.12 аудитор 14:45 NY: «пылевые» ноги ($0,00–0,14, qty 1e−18) после входов до PR 475 считались живыми — после
    перезапуска last_rebal брался из их t0, повтор «через час» не срабатывал (условие «нет ног»), пересмотр ждал до
    завтра. Класс: позиция дешевле минимальной заявки считается живой. Пыль закрывает factor.dust у всех рукавов,
    пустая книга пар пробует снова через час."""
    from tradebot.crypto import factor, paper
    e = _main(tmp_path, monkeypatch)
    bot = next(b for b in e.bots if b.name == "sch_pairs_rev")
    sl = e.account.sleeves[bot.name]
    e.account.gate = None
    c = next(iter(bot.st))
    sl.pos(c).qty, sl.pos(c).avg = -2.5e-18, e.prices[c]
    sl.pos("ETH").qty, sl.pos("ETH").avg = -0.0001, e.prices["ETH"]        # ~$0,1
    assert not paper.is_live(sl.pos(c), e.prices[c]) and not paper.is_live(sl.pos("ETH"), e.prices["ETH"])
    hour = int(e.now // 3600)
    bot.last_rebal = hour - 2                                            # «пересмотр был 2 ч назад»
    out = factor.dust(e)
    assert f"{bot.name}:{c}" in out and f"{bot.name}:ETH" in out
    assert not any(p.qty for p in sl.positions.values())
    e.now += 3600
    bot.on_hour(c, e.hist[c], e._ctx())
    assert bot.last_rebal is None or int(e.now // 3600) - bot.last_rebal >= bot.every   # пересмотр не ждёт сутки
    # живая нога не пыль и не трогается
    sl.pos(c).qty, sl.pos(c).avg = -300 / e.prices[c], e.prices[c]
    assert paper.is_live(sl.pos(c), e.prices[c]) and factor.dust(e) == []


def test_promoted_mean_reversion_opens_both_sides_in_any_regime(monkeypatch):
    """Чекап 16:00 NY: sch_flush (выкуп пролива с арены) в падении получал «открывает только шорт» ×39 за час —
    его сигнал в падении и есть лонг на проливе. Класс: сторона рукава с арены по рынку вопреки природе стратегии.
    Возврат к среднему (codex.MEAN_REV) — обе стороны; направленный рукав с арены — по рынку, как раньше."""
    from tradebot.crypto import toolkit
    monkeypatch.setattr(toolkit, "promoted", lambda: {
        "flush": {"id": "flush", "name": "Выкуп пролива", "regimes": {"down", "range", "up", "shock"}, "promoted": True},
        "trend_cap": {"id": "trend_cap", "name": "Тренд", "regimes": {"down", "up"}, "promoted": True}})
    for key in ("down", "shock", "up", "range"):
        assert toolkit.sides("sch_flush", key) == [-1, 1]
    assert toolkit.sides("sch_trend_cap", "down") == [-1]
    assert toolkit.sides("sch_grid_short", "down") == [-1]      # каталожная шорт-сетка не меняется


def test_pair_legs_are_judged_together_by_var_ceilings(tmp_path, monkeypatch):
    """04.12 аудитор 16:55 NY: в 21:00 UTC sch_pairs попросил ноги $222–334, но первая нога (шорт BTC) несла всю бету
    и упёрлась в «дневной риск учебного кошелька $54 из $45», а гасящая её лонг-нога до проверки не дошла. Класс: проверка
    риска по одной ноге у нейтральной книги. Ноги одного пересмотра судятся вместе (riskdial.pair_extras): пара, у
    которой VaR вместе не выше остатка, проходит; одиночная направленная заявка режется как раньше."""
    from tradebot.crypto import riskdial
    monkeypatch.setenv("RISK_CORE_MODE", "var")
    monkeypatch.setenv("RISK_PAIR_JOINT", "on")
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setenv("SCHOOL_VAR_BORROW", "0")                 # здесь проверяется сама доля, без долга (05.12)
    px = e.prices
    a = [c for c in e.cfg.coins if riskdial.tier(e, c) == "A"]
    gate, e.account.gate = e.account.gate, None
    e.account.fill("sch_rally_short", a[0], -500 / px[a[0]], px[a[0]], True, "тест")   # кошелёк уже в шорт
    e.account.gate = gate
    bot = next(b for b in e.bots if b.name == "sch_pairs_rev")
    school = {b for b in e.account.sleeves if riskdial._school(b)}
    now, _ = riskdial.var_risk(e, None, school)
    monkeypatch.setenv("SCHOOL_VAR_SHARE", str((now + 1.0) / riskdial.core_cap_usd(e)))   # почти полон
    c1, c2 = a[1], a[0]
    one = (c1, -1, 6.0, 300.0)
    ok_alone, why = riskdial.wallet_var_room(e, "sch_pairs_rev", *one)
    assert ok_alone < 6.0 and "учебного кошелька" in why      # одна нога-шорт — режется
    bot.plan_legs = {c1: (-300.0, 0.02), c2: (300.0, 0.02)}   # пересмотр: шорт c1 + лонг c2 гасит бету кошелька
    try:
        ok_pair, why2 = riskdial.wallet_var_room(e, "sch_pairs_rev", *one)
        assert ok_pair == 6.0, why2                           # пара вместе VaR не повышает — проходит целиком
        okc, _ = riskdial.core_room(e, "sch_pairs_rev", *one)
        assert okc == 6.0
    finally:
        bot.plan_legs = {}
    # направленный рукав не получает «пару» из чужого плана
    ok_dir, _ = riskdial.wallet_var_room(e, "sch_retest_short", *one)
    assert ok_dir < 6.0
    # книга, что открывает ноги по одной в разные часы (relval: want), судится по одной ноге: её первая нога могла бы
    # остаться голой сверх потолка (критик 05.12), пары не откатываются
    rv = next(b for b in e.bots if b.name == "sch_relval")
    old, rv.want = getattr(rv, "want", {}), {c1: -1, c2: 1}
    try:
        ok_rv, _ = riskdial.wallet_var_room(e, "sch_relval", *one)
        assert ok_rv < 6.0
    finally:
        rv.want = old


def test_pair_joint_is_off_by_default_each_leg_alone(monkeypatch):
    """05.12 ИИ-критик PR 496: суд ног пары вместе оставляет голую первую ногу сверх потолка VaR, если вторую отклонят.
    Пока нет защиты сироты-ноги, по умолчанию каждая нога судится одна (RISK_PAIR_JOINT=off), как на main."""
    from tradebot.crypto import riskdial
    monkeypatch.delenv("RISK_PAIR_JOINT", raising=False)
    order = ("BTC", -1, 6.0, 300.0)
    assert riskdial.pair_extras(object(), "sch_pairs_rev", order) == [order]


def test_pair_enters_whole_or_not_at_all(tmp_path, monkeypatch):
    """Критик 05.12: потолки VaR судят ногу вместе с парой — значит, если вторую сторону отклонили, первая нога не
    должна остаться голой (сирота держалась бы час сверх потолка). Пара входит целиком или откатывается сразу."""
    e = _main(tmp_path, monkeypatch)
    bot = next(b for b in e.bots if b.name == "sch_pairs_rev")
    sl = e.account.sleeves[bot.name]
    hour = int(e.now // 3600)
    coins = [c for c in bot.st if c in e.prices]
    bot.score = {c: (hour, 0.01 * i) for i, c in enumerate(coins)}
    bot.last_rebal, bot.k = None, 2
    # открытие шорт-ноги отклоняется (закрытие лонга — нет: выходы мозг не блокирует)
    e.account.gate = lambda b, c, q, px, mk, why: (0.0 if b == bot.name and q < 0 and sl.pos(c).qty <= 0 else q)
    bot._rebalance(e._ctx(), hour)
    assert not any(p.qty for p in sl.positions.values()), "лонг-нога осталась без второй стороны"
    assert not bot.plan_legs


def test_wallet_borrows_free_account_risk(tmp_path, monkeypatch):
    """05.12 загрузка: риск-бюджет счёта занят на 29%, а кошелёк упирался в свои 15%. Кошелёк берёт в долг половину
    СВОБОДНОГО дневного риска счёта, но не больше 40% потолка; при занятом счёте долга нет; выключатель — 0."""
    from tradebot.crypto import riskdial
    e = _main(tmp_path, monkeypatch)
    full = riskdial.core_cap_usd(e)
    base = riskdial.school_var_share() * full
    b = riskdial._school_borrow(e, 0.0)                               # счёт пуст — долг упирается в 40% потолка
    assert abs(b - (0.40 * full - base)) < 1e-6
    assert riskdial._school_borrow(e, full) == 0.0                    # счёт занят целиком — долга нет
    mid = riskdial._school_borrow(e, full - 0.1 * full)               # свободно 10% — долг половина свободного
    assert abs(mid - 0.05 * full) < 1e-6
    monkeypatch.setenv("SCHOOL_VAR_BORROW", "0")
    assert riskdial._school_borrow(e, 0.0) == 0.0


def test_selector_added_pairs_book_gets_share_in_shock_and_down(tmp_path, monkeypatch):
    """05.12 вызов №657 (чекап): «отборщик: Пары (коинтеграция)» 6 ч без входов — «учебный рукав без доли». Рукав,
    который добавил отборщик, — нейтральная книга (codex.is_neutral): в шоке и падении он получает долю, даже когда
    полки в этот час его не советуют (как у market-neutral книг фондов — смысл именно в обвале)."""
    from types import SimpleNamespace
    from tradebot.kb import select as kbsel
    e = _main(tmp_path, monkeypatch)
    spec = {"id": "pairs", "neutral": True, "name": "отборщик: Пары (коинтеграция)", "status": "school",
            "regimes": {"up", "down", "range", "shock"}, "fam": "", "selected": True}
    from tradebot.crypto.codex import is_neutral
    assert is_neutral("pairs") and is_neutral("sch_pairs") and kbsel.added_specs
    monkeypatch.setattr(toolkit, "promoted", lambda: {"pairs": spec})
    e.bots = list(e.bots) + [SimpleNamespace(name="sch_pairs")]
    e._kb_select = {"picks": ["a", "b", "c"]}
    monkeypatch.setattr(toolkit, "_sel", lambda e_, n: None)
    for key in ("shock", "down", "up", "range"):
        w = toolkit.weights(e, key)
        assert w.get("sch_pairs", 0) > 0, key
        assert abs(w["sch_pairs"] - w["sch_relval"]) < 1e-9, key     # наравне с нейтральными книгами каталога
        assert sum(w.values()) <= toolkit.share() + 1e-9


def test_risk_office_halving_does_not_push_neutral_leg_below_min_ticket(tmp_path, monkeypatch):
    """05.12 сервер 07:00 NY: «нога $120–194 < $200 (край «риск-офис (Р-17) … новые входы вдвое»)». Тормоз Р-17 — множитель
    к направленному хвосту; нога нейтральной пары хвост книги не растит — поднимается до минимального тикета."""
    from tradebot.crypto import budget
    e = _main(tmp_path, monkeypatch)
    c = e.cfg.coins[0]
    px = e.prices[c]
    monkeypatch.setenv("NEUTRAL_LEG_LIFT", "on")
    monkeypatch.setattr(budget, "caps", lambda *a, **k: {"риск-офис (Р-17): новые входы вдвое (тест)": 150.0})
    q, verdict, why = e.brain._check_open("sch_relval", c, 300 / px, px, False)
    assert verdict == "одобрено" and abs(abs(q) * px - 200) < 1e-6, why


def test_unpicked_sleeve_gets_duty_share_not_zero(tmp_path, monkeypatch):
    """05.12 09:45 NY (аудитор: «sch_flush: учебный рукав без доли» ×405; Станислав: «всё ради прибыли»): рукав, не
    выбранный под рынок, получает дежурную долю — размер меньше, а не запрет; SCHOOL_UNPICKED_K=0 — как было."""
    e = _main(tmp_path, monkeypatch)
    ch = toolkit.choose(e)
    w = toolkit.weights(e)
    rest = [n for n in w if n not in ch]
    assert rest and all(w[n] > 0 for n in rest)
    assert sum(w.values()) <= toolkit.share() + 1e-9
    monkeypatch.setenv("SCHOOL_UNPICKED_K", "0")
    assert set(toolkit.weights(e)) == set(ch)


def test_unpicked_share_only_for_listed_sleeves(tmp_path, monkeypatch):
    """05.12 11:45 NY: дежурная доля адресно (SCHOOL_UNPICKED_ONLY) — рукав с живым плюсом, а не все невыбранные."""
    e = _main(tmp_path, monkeypatch)
    ch = toolkit.choose(e)
    monkeypatch.setenv("SCHOOL_UNPICKED_K", "0.25")
    allw = toolkit.weights(e)
    rest = [n for n in allw if n not in ch]
    assert rest
    monkeypatch.setenv("SCHOOL_UNPICKED_ONLY", rest[0])
    w = toolkit.weights(e)
    assert set(w) == set(ch) | {rest[0]} and w[rest[0]] > 0
