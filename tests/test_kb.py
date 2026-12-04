"""База трейдера (этап 1, 03.12): полнота по чек-листу, ссылки, скорость, распознаватель, команды."""
import random
import re
import time
import types

import tradebot.kb as kb
from tradebot.crypto.market import Bar
from tradebot.kb import wallets


def _bars(trend, vol=0.004, n=800, seed=1, t0=1796200000):
    random.seed(seed)
    px, out = 100000.0, []
    for i in range(n):
        o = px
        px *= 1 + trend + random.gauss(0, vol)
        out.append(Bar(t0 - (n - i) * 3600, o, max(o, px) * (1 + vol / 2), min(o, px) * (1 - vol / 2), px))
    return out


def _eng(trend, now=1796200000):
    return types.SimpleNamespace(hist={"BTC": _bars(trend), "ETH": _bars(trend * 1.2, seed=2),
                                       "SOL": _bars(trend * 1.5, seed=3)}, now=now)


def test_completeness_thresholds():
    """Чек-лист этапа 1 в числах: не меньше обещанного."""
    s = kb.stats()
    assert s["shelves"] >= 80 and len(s["shelf_groups"]) == 8
    assert s["detectable"] >= 30
    assert s["strategies"] >= 120 and len(s["strategy_cats"]) == 13
    assert s["players"] >= 100
    assert s["styles"] >= 12 and s["risk"] >= 30 and s["traps"] >= 35 and s["trends"] >= 15
    assert s["indicators"] >= 45 and s["stocks"] >= 10 and s["glossary"] >= 100 and s["sources"] >= 70


def test_every_shelf_has_nine_sections():
    for h in kb.SHELVES:
        assert h["signs"] and h["off"], h["id"]
        assert len(h["players"]) >= 3, h["id"]
        assert len(h["strategies"]) >= 3, h["id"]
        assert len(h["rules"]) >= 3, h["id"]
        assert len(h["hacks"]) >= 2, h["id"]
        assert len(h["traps"]) >= 2, h["id"]
        assert re.search(r"(19|20)\d\d", h["example"]), h["id"]
        assert len(h["tags"]) >= 2 and h["near"], h["id"]


def test_every_strategy_has_fifteen_fields():
    for s in kb.STRATEGIES:
        for f in kb.strategies.FIELDS:
            assert s[f] not in ("", None), (s["id"], f)
        assert 1 <= s["aggr"] <= 5 and s["sits"] <= set(kb.REGIMES)


def test_references_resolve_and_ids_unique():
    for table in (kb.SHELVES, kb.STRATEGIES, kb.PLAYERS):
        ids = [x["id"] for x in table]
        assert len(ids) == len(set(ids))
    for h in kb.SHELVES:
        assert all(s in kb.STRAT for s in h["strategies"]), h["id"]
        assert all(n in kb.SHELF for n in h["near"]), h["id"]
    for p in kb.PLAYERS:
        assert all(s in kb.STRAT for s in p["strategies"]), p["id"]
    assert set(kb.DETECT_KEY) <= set(kb.SHELF)


def test_wallets_show_life_and_drawdown():
    ws = [p for p in kb.PLAYERS if p["group"] == "wallet"]
    assert ws and all(p.get("life") and p.get("dd") and p.get("verdict") for p in ws)


def test_sizes_and_speed():
    assert len(kb.toc().encode()) <= 4000
    assert all(len(kb.brief(h["id"]).encode()) <= 3000 for h in kb.SHELVES)
    t = time.perf_counter()
    for _ in range(1000):
        kb.shelf("capitulation")
        kb.by_tag("риск")
    assert (time.perf_counter() - t) / 1000 < 0.001
    assert kb.search("каскад ликвидаций")[0][1] == "liq_cascade_long"


def test_detector_recognises_trend_and_falls_back():
    up = [h["id"] for h in kb.detect(_eng(0.001))]
    down = [h["id"] for h in kb.detect(_eng(-0.001))]
    assert "up_strong" in up and "down_strong" in down
    flat = kb.detect_features({"hour": 12, "wday": 2})
    assert flat[0]["id"] == "no_shelf"
    e = _eng(-0.001)
    t = time.perf_counter()
    kb.detect(e)
    kb.detect(e)                     # второй раз — из кэша часа
    assert time.perf_counter() - t < 0.5


def test_detector_rare_signals():
    hits = {h["id"] for h in kb.detect_features({"wick": 0.08, "atr24": 0.005, "hour": 7, "wday": 4,
                                                 "opex": True, "funding_ann": 0.8})}
    assert {"flash_crash", "options_expiry", "funding_high"} <= hits


def test_context_and_commands():
    e = _eng(-0.001)
    kb.note_main(e)
    assert "СИТУАЦИЯ ПО БАЗЕ" in kb.LAST["text"] and len(kb.LAST["text"].encode()) <= 3000
    assert "ОГЛАВЛЕНИЕ" in kb.kb_command("", e)
    assert "/shelf" in kb.kb_command("сетка")
    assert "ПОЛКА" in kb.shelf_command("coin_leverage_crash")
    assert "СТРАТЕГИЯ" in kb.shelf_command("grid")
    assert "ИГРОК" in kb.shelf_command("millennium")
    assert kb.for_question("что делать при каскаде ликвидаций")


def test_wallet_parsers():
    board = {"leaderboardRows": [
        {"ethAddress": "0xaaa", "accountValue": "1000000", "windowPerformances": [
            ["month", {"pnl": "10", "roi": "0.01"}], ["allTime", {"pnl": "500000", "roi": "0.5"}]]},
        {"ethAddress": "0xbbb", "accountValue": "10", "windowPerformances": [["allTime", {"pnl": "9", "roi": "1"}]]}]}
    rows = wallets.parse_leaderboard(board)
    assert rows[0]["addr"] == "0xaaa" and rows[0]["pnl_all"] == 500000
    day = 86_400_000
    pf = [["allTime", {"accountValueHistory": [[0, "100000"], [200 * day, "150000"], [400 * day, "130000"]],
                       "pnlHistory": [[0, "0"], [200 * day, "50000"], [400 * day, "30000"]]}]]
    r = wallets.parse_portfolio(pf)
    assert r["life_d"] == 400 and 0.1 < r["dd"] < 0.2
    assert wallets.verdict(r["life_d"], r["dd"]) == "учиться"
    assert wallets.verdict(30, 0.7) == "антипример"


def test_wallet_drawdown_ignores_tiny_start_and_deposits():
    """04.12: ранний счёт $500 с минусом $2 тыс. и пополнение до $5 млн не делают просадку 100% — считаем TWR."""
    day = 86_400_000
    pf = [["allTime", {
        "accountValueHistory": [[0, "500"], [10 * day, "50"], [20 * day, "5000000"], [400 * day, "5500000"],
                                [500 * day, "5200000"], [700 * day, "6000000"]],
        "pnlHistory": [[0, "0"], [10 * day, "-2000"], [20 * day, "-2000"], [400 * day, "498000"],
                       [500 * day, "198000"], [700 * day, "998000"]]}]]
    r = wallets.parse_portfolio(pf)
    assert r["life_d"] == 700 and 0.04 < r["dd"] < 0.07          # 300 тыс. от 5,5 млн ≈ 5,5%, не 100%
    assert wallets.verdict(r["life_d"], r["dd"]) == "учиться"


def test_wallet_candidates_skip_dead_and_losers():
    rows = [{"addr": f"0x{i}", "equity": e, "pnl_all": p, "roi_all": 1.0, "pnl_month": 0, "roi_month": 0}
            for i, (e, p) in enumerate([(5e6, 9e7), (0, 8e7), (2e6, -1e6), (3e5, 5e6), (5e4, 7e7)])]
    got = [w["addr"] for w in wallets.candidates(rows, 10)]
    assert got == ["0x0", "0x3"]                                  # без вышедших (счёт 0 / $50 тыс.) и убыточных


def test_stage2_fit_and_outcomes(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_FIT", "on")
    """Этап 2: полки советуют стратегию → её доля в кошельке больше; опыт в минусе → меньше."""
    from tradebot.kb import learn
    hits = [{"id": "bear_rally", "score": 0.7, "why": ""}]
    f, why = learn.fit("rally_short", "sch_rally_short", hits)
    assert f > 1 and "bear_rally" in why
    assert learn.fit("capit_bounce", "sch_capit_bounce", hits)[0] == 1.0
    bad = {"bear_rally": {"sch_rally_short": {"n": 10, "wins": 2, "pnl": -50.0}}}
    assert learn.fit("rally_short", "sch_rally_short", hits, bad)[0] < f
    # журнал: вход в час, когда действовала полка, выход с прибылью → полка × бот
    t0 = 1796200000 // 3600 * 3600
    learn.log_hour(tmp_path, t0, hits)
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))  # noqa: E731
    (tmp_path / "journal.csv").write_text(
        "time_utc,bot,coin,side,qty,price,notional,fee,realized_pnl,reason\n"
        f"{iso(t0 + 60)},sch_rally_short,ETH,sell,1,100,100,0.1,0.00,вход\n"
        f"{iso(t0 + 7200)},sch_rally_short,ETH,buy,1,90,90,0.1,10.00,выход\n")
    t = learn.outcomes(tmp_path, now=t0 + 8000)
    assert t["bear_rally"]["sch_rally_short"] == {"n": 1, "wins": 1, "pnl": 10.0}
    assert "сделок" in learn.text(t)


def test_note_main_feeds_school_weights(tmp_path):
    e = _eng(-0.001)
    e.cfg = types.SimpleNamespace(state_dir=tmp_path)
    kb.note_main(e)
    assert e._kb_hits and (tmp_path / "kb_hours.csv").exists()


def test_decide_weights_journal_and_trust(tmp_path, monkeypatch):
    """Механизм решения: веса по проверке, отказы с причинами, условие опровержения, журнал, сверка прогноза."""
    from tradebot.kb import decide
    monkeypatch.setattr(decide, "proof", lambda s: {"verdict": "проверено", "sits": [], "line": "x"}
                        if s == "rally_short" else {"verdict": "не подтверждено", "sits": [], "line": "y"})
    e = _eng(-0.001)
    e.cfg = types.SimpleNamespace(state_dir=tmp_path)
    hits = [{"id": "down_strong", "score": 0.8, "why": ""}, {"id": "bear_rally", "score": 0.6, "why": ""}]
    d = decide.decide(e, "down", hits)
    c = d["cands"]
    assert c["sch_rally_short"]["share"] > c["sch_grid_short"]["share"]       # проверенное весит больше
    assert abs(sum(x["share"] for x in c.values()) - 1) < 0.01
    assert d["refute"] and d["forecast"] and 0 < d["conf"] <= 1
    up = decide.decide(e, "up", hits)
    assert "sch_rally_short" in up["off"] and "режима" in up["off"]["sch_rally_short"]
    assert "Опровергнет" in decide.text(d)
    # журнал и сверка: прогноз «ниже» через 24 ч на падающем рынке сбывается → доверие растёт
    e.now = e.hist["BTC"][-30].t
    full = e.hist
    e.hist = {k: v[:-29] for k, v in full.items()}
    monkeypatch.setattr("tradebot.crypto.toolkit.regime", lambda e: "down")
    decide.hour(e, hits)
    e.hist, e.now = full, full["BTC"][-1].t
    d2 = decide.hour(e, hits)
    assert (tmp_path / "kb_decisions.csv").exists()
    assert d2["checked"] and decide._load(tmp_path)["n"]["down"] == 1
    # KB_FIT выключен → доли кошелька не меняются; включён → меняются по решению
    from tradebot.crypto import toolkit
    e._kb_hits, e._kb_decision = hits, d
    monkeypatch.setenv("KB_FIT", "off")
    assert toolkit.kb_fit(e, "sch_rally_short")[0] == 1.0
    monkeypatch.setenv("KB_FIT", "on")
    assert toolkit.kb_fit(e, "sch_rally_short")[0] > toolkit.kb_fit(e, "sch_grid_short")[0]


def test_decide_trusts_strategy_inside_its_shelf():
    from tradebot.kb import decide
    pr = {"verdict": "не подтверждено", "sits": [], "line": "", "in_shelf": {"capitulation": "в полке capitulation: 80"}}
    assert decide.p_factor(pr, "down", ["capitulation"])[0] == decide.P_SIT
    assert decide.p_factor(pr, "down", ["down_strong"])[0] == decide.P_FAILED


def test_proof_exact_bot_specs_run():
    """Боты кошелька в точных правилах (стоп за структурой, безубыток) прогоняются и связаны с базой."""
    from tradebot.kb import proof, decide
    hist = {"BTC": _bars(-0.0005, n=900), "ETH": _bars(-0.0006, n=900, seed=2)}
    rows = proof.run_all(hist, [s for s in proof.SPECS if s.id.startswith("bot_")])
    assert {r["id"] for r in rows} == set(proof.BOT_OF)
    assert all(r["all"]["n"] >= 0 and r["verdict"] for r in rows)
    assert decide.PROOF_OF["rally_short"] == "bot_rally_short50"


def test_priority_levels_order_and_brief():
    """03.12 иерархия доверия: ядро — проверенное, CTA — гипотеза лучших, опровергнутые шорты ниже; справка ≤ 2 КБ."""
    from tradebot.kb import decide, priority
    assert priority.level("grid")[0] == 2
    assert priority.level("sch_cta_trend")[0] == 3
    assert priority.level("rally_short")[0] >= 4
    f_down, _ = decide.p_factor(decide.proof("cta_trend"), "down")
    f_up, _ = decide.p_factor(decide.proof("cta_trend"), "up")
    assert f_down > f_up
    b = priority.brief()
    assert len(b.encode()) <= 2000 and b.index("1 ЗАКОН") < b.index("2 ПРОВЕРЕНО") < b.index("3 ГИПОТЕЗА ЛУЧШИХ")
    assert "cta_trend" in b


def test_our_strategies_marked_and_linked_to_shelves():
    from tradebot.kb.ours import NEEDS, OURS, SHELF_LINKS
    ours = [s for s in kb.STRATEGIES if s["cat"] == "ours"]
    assert len(ours) == len(OURS) >= 15 and "наши" in kb.CATEGORIES["ours"].lower()
    for s in ours:
        assert "наша" in s["who"] and s["status"] in ("know", "arena", "refuted"), s["id"]
        assert SHELF_LINKS[s["id"]] and s["id"] in NEEDS, s["id"]
        assert set(kb.STRAT_SHELVES[s["id"]]) == set(SHELF_LINKS[s["id"]]), s["id"]
    assert "·наша" in kb.brief("liq_cascade_long")
    assert len([s for s in kb.STRATEGIES if s["cat"] == "ours"]) == len(OURS)   # повторный импорт не дублирует
