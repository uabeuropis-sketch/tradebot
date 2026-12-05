"""Отборщик стратегий (04.12): полки → стратегии → книга, размер по живому доказательству, законы риска на месте."""
import types

from tradebot.kb import select, SHELF


def _hits(*ids):
    return [{"id": i, "score": 0.7, "why": "тест"} for i in ids]


def _live(sid, key, verdict, n=40, wins=31, pnl=500.0):
    return {"strategies": {sid: {"by": {key: {"verdict": verdict, "n": n, "wins": wins, "pnl": pnl, "pf": 1.4}},
                                 "bots": []}}}


def test_book_from_shelves_respects_caps():
    sh = [s for s in SHELF if len(SHELF[s]["strategies"]) >= 3][:4]
    d = select.book(_hits(*sh), "range")
    assert d["picks"], d
    assert len(d["picks"]) <= select._n()
    assert abs(sum(r["w"] for r in d["picks"]) - 1) < 0.02
    assert all(r["w"] <= 0.5 + 1e-6 for r in d["picks"])
    cats = {}
    for r in d["picks"]:
        cats[r["cat"]] = cats.get(r["cat"], 0) + 1
    assert max(cats.values()) <= 2


def test_size_follows_our_live_evidence_not_history_labels():
    sid = SHELF["range_tight"]["strategies"][0]
    k0 = select.size_of(sid, "range", {})[0]
    assert k0 in (0.25, 0.5)                                   # история больше не запрет
    assert select.size_of(sid, "range", _live(sid, "range", "работает", wins=10))[0] == 1.0
    assert select.size_of(sid, "range", _live(sid, "range", "работает", wins=31))[0] == 1.25
    assert select.size_of(sid, "range", _live(sid, "range", "не работает", pnl=-300))[0] == 0.0


def test_banned_never_and_live_failure_out_of_book():
    from tradebot.kb import STRAT
    banned = [s for s, v in STRAT.items() if v["status"] == "banned"]
    assert banned and all(select.size_of(s, "up", {})[0] == 0 for s in banned)


def test_have_filter_and_background_shelves():
    d = select.book(_hits("weekend", "halving_cycle"), "up")
    assert d["picks"] == []                                    # фон — не повод входить
    sh = SHELF["range_tight"]["strategies"]
    d = select.book(_hits("range_tight"), "range", have={sh[0]})
    assert [r["sid"] for r in d["picks"]] == [sh[0]]


def test_wallet_weight_and_main_tilt_flag(monkeypatch):
    e = types.SimpleNamespace(_kb_select={"picks": [{"sid": "rsi2_crypto", "bot": "rsi2_crypto", "w": 0.6, "size": 0.5},
                                                     {"sid": "zscore", "bot": "zscore", "w": 0.4, "size": 1.0}]})
    assert abs(select.weight(e, "sch_rsi2_crypto") - 0.6) < 1e-9
    assert select.weight(e, "sch_other") is None
    w = {"trend": 0.4, "grid": 0.4, "breakout": 0.2}
    assert select.main_tilt(e, w) == w                         # ядро — только по флагу
    monkeypatch.setenv("KB_SELECT_MAIN", "on")
    e._kb_select = {"picks": [{"sid": "grid", "w": 1.0, "size": 1.0}]}
    t = select.main_tilt(e, w)
    assert abs(sum(t.values()) - 1.0) < 1e-6 and max(t.values()) <= 0.5 + 1e-6 and t["grid"] >= t["trend"]


def test_main_tilt_never_grows_core_total(monkeypatch):
    monkeypatch.setenv("KB_SELECT_MAIN", "on")
    e = types.SimpleNamespace(_kb_select={"picks": [{"sid": "grid", "w": 1.0, "size": 1.25}]})
    w = {"grid": 0.5, "trend": 0.02, "breakout": 0.02, "ladder": 0.1}
    t = select.main_tilt(e, w)
    assert abs(sum(t.values()) - sum(w.values())) < 1e-9


def test_wallet_size_is_absolute(monkeypatch):
    from tradebot.crypto import toolkit
    monkeypatch.setattr(toolkit, "choose", lambda e, key=None: {"sch_a": "x", "sch_b": "y"})
    monkeypatch.setattr(toolkit, "spec", lambda n: {})
    monkeypatch.setattr(toolkit, "busy", lambda e, n: 1.0)
    monkeypatch.setattr(toolkit, "share", lambda: 0.2)
    e = types.SimpleNamespace(_kb_select={"picks": [{"sid": "a", "bot": "a", "w": 1.0, "size": 0.25}]})
    w = toolkit.weights(e, "down")
    assert abs(w["sch_a"] - 0.2 * 0.25) < 1e-9           # ×0,25 — четверть доли, а не вся доля
    assert w["sch_b"] < 0.02 and sum(w.values()) <= 0.2 + 1e-9


def test_blocked_bot_gives_slot_to_next(monkeypatch, tmp_path):
    """04.12: мозг не пускает бота законом — отборщик сразу отдаёт его слот следующей стратегии."""
    from tradebot.kb import select, SHELF
    from tradebot.crypto import toolkit
    sh = next(h for h in SHELF if len(SHELF[h]["strategies"]) >= 2)
    hits = [{"id": sh, "score": 1.0}]
    brain = types.SimpleNamespace(blocked=lambda: {})
    e = types.SimpleNamespace(brain=brain, arena_names=None, cfg=types.SimpleNamespace(state_dir=tmp_path), persist=False,
                              now=1000)
    monkeypatch.setattr(toolkit, "regime", lambda e: "down")
    d0 = select.hour(e, hits)
    if not d0["picks"]:
        return
    first = d0["picks"][0]
    b = first.get("bot") or first["sid"]
    brain.blocked = lambda: {b: "закон Т-2"}
    d1 = select.hour(e, hits)
    assert first["sid"] not in [r["sid"] for r in d1["picks"]]
    assert any("мозг не пускает" in x["why"] for x in d1["skipped"] if x["sid"] == first["sid"])
    assert d1["blocked"] == {b: "закон Т-2"}


def test_heal_due_only_when_low_and_changed(monkeypatch):
    from tradebot.kb import select
    from tradebot.crypto import utilization
    e = types.SimpleNamespace(brain=types.SimpleNamespace(blocked=lambda: {"x": "закон"}), arena_names=None)
    monkeypatch.setattr(utilization, "load", lambda e: 0.1)
    monkeypatch.setattr(utilization, "util_min", lambda: 0.9)
    assert select.heal_due(e, {"blocked": {}})
    assert not select.heal_due(e, {"blocked": {"x": "закон"}})
    monkeypatch.setattr(utilization, "load", lambda e: 0.95)
    assert not select.heal_due(e, {"blocked": {}})


def test_btc_state_and_tilt():
    from tradebot.kb import select
    from tradebot.crypto.market import Bar
    up = [Bar(i * 3600, 100 * 1.001 ** i, 100 * 1.001 ** i * 1.002, 100 * 1.001 ** i * 0.998, 100 * 1.001 ** i)
          for i in range(150)]
    flat = [Bar(i * 3600, 100, 100.5, 99.5, 100 + (0.3 if i % 2 else -0.3)) for i in range(150)]
    s1 = select.btc_state(types.SimpleNamespace(hist={"BTC": up}))
    s2 = select.btc_state(types.SimpleNamespace(hist={"BTC": flat}))
    assert s1["state"] == "strong" and s1["beta_cap"] == 0.5 and s1["dir"] == 1
    assert s2["state"] == "weak" and s2["beta_cap"] == 0.15
    from tradebot.kb import SHELF
    sh = next(h for h in SHELF if len(SHELF[h]["strategies"]) >= 4)
    a = select.book([{"id": sh, "score": 1.0}], "up", {}, btc="strong")
    b = select.book([{"id": sh, "score": 1.0}], "up", {}, btc=None)
    sa = {r["sid"]: r["score"] for r in a["picks"]}
    sb = {r["sid"]: r["score"] for r in b["picks"]}
    for r in a["picks"]:
        if r["cat"] in ("trend", "breakout", "momentum") and r["sid"] in sb:
            assert sa[r["sid"]] > sb[r["sid"]]


def test_selected_neutral_book_opens_both_sides(monkeypatch):
    """04.12 аудитор: пара, взятая отборщиком, в падении открывает и лонг-ногу (иначе пара = ещё один шорт)."""
    from tradebot.kb import select
    from tradebot.crypto import toolkit
    monkeypatch.setattr(select, "enabled", lambda: True)
    monkeypatch.setattr(select, "_load", lambda sd: {"added": {"pairs": {"name": "Пары (коинтеграция)"},
                                                               "trend": {"name": "Тренд"}}})
    sp = select.added_specs("x")
    assert sp["pairs"]["neutral"] is True and sp["trend"]["neutral"] is False
    monkeypatch.setattr(toolkit, "spec", lambda n: sp.get(n.removeprefix("sch_")))
    assert toolkit.sides("sch_pairs", "down") == [-1, 1]
    assert toolkit.sides("sch_trend", "down") == [-1]


def test_guard_every_neutral_wallet_sleeve_opens_both_sides(monkeypatch):
    """Сторож класса ошибок: у ЛЮБОГО рукава кошелька, который свод законов считает нейтральным, в падении и шоке
    обе стороны — независимо от того, кто собрал карточку (каталог, конвейер, отборщик) и есть ли в ней флаг."""
    from tradebot.crypto import codex, toolkit
    monkeypatch.setattr(toolkit, "spec", lambda n: {"name": n})          # карточка без флага neutral
    names = list(codex.NEUTRAL_NAMES) + ["pairs", "relval", "pairs_ethbtc", "pairs_rev"]
    assert names
    for n in names:
        for key in ("down", "shock"):
            assert toolkit.sides("sch_" + n, key) == [-1, 1], n


def test_selected_sleeve_side_belongs_to_strategy_where_proven_live(monkeypatch):
    """04.12 сверка с правилами: отборщик брал «выкуп пролива» по полке «Капитуляция», а кошелёк давал ему «только
    шорт» (24 отказа лонга). Сторож: в режиме, где стратегия доказана вживую, сторону решает стратегия; где не
    доказана — по рынку, как раньше."""
    from tradebot.kb import select, live
    from tradebot.crypto import toolkit
    monkeypatch.setattr(select, "enabled", lambda: True)
    monkeypatch.setattr(select, "_load", lambda sd: {"added": {"flush": {"sid": "flush_buy", "name": "Выкуп пролива"},
                                                               "hedge_a1": {"sid": "hedge", "name": "Страховщик"}}})
    monkeypatch.setattr(live, "load", lambda sd: {"strategies": {
        "flush_buy": {"by": {"down": {"verdict": "работает"}, "up": {"verdict": "мало сделок"}}},
        "hedge": {"by": {"down": {"verdict": "мало сделок"}}}}})
    sp = select.added_specs("x")
    monkeypatch.setattr(toolkit, "spec", lambda n: sp.get(n.removeprefix("sch_")))
    monkeypatch.setattr(toolkit, "is_school", lambda n: n.startswith("sch_"))
    assert toolkit.sides("sch_flush", "down") == [-1, 1] and toolkit.against("sch_flush")
    # 05.12 контролёр №654: пролив — возврат к среднему, обе стороны в любом режиме (природа стратегии, codex.MEAN_REV);
    # недоказанность режима решает размер (ворота ×0,5 с тенью), а не запрет стороны
    assert toolkit.sides("sch_flush", "up") == [-1, 1]
    assert toolkit.sides("sch_hedge_a1", "down") == [-1, 1]  # страховщик — нейтральная книга (codex.is_neutral)
