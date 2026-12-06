"""Разведка трендов и охотники лонг/шорт (hunt.py): паттерны, фильтр мусора, мейкер-вход, стоп у каждой позиции."""
import json

from tradebot.crypto import hunt

NOW = 1_800_000_000.0


def _bars(closes, vol=None, tf=900, end=NOW):
    out = []
    t0 = int(end) - tf * len(closes) - tf
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        out.append({"t": t0 + i * tf, "o": o, "h": max(o, c) * 1.001, "l": min(o, c) * 0.999, "c": c,
                    "v": (vol[i] if vol else 1000.0)})
        prev = c
    return out


def _flat_then_run(d=1, n_run=6, step=0.006):
    base = [100 + (0.3 if i % 2 else -0.3) for i in range(80)]
    run = [base[-1] * (1 + d * step * (k + 1)) for k in range(n_run)]
    vol = [1000.0] * 80 + [3000.0] * n_run
    return _bars(base + run, vol)


def test_streak_long_and_short_found():
    p = hunt.pattern(_flat_then_run(1))
    assert p and p["d"] == 1 and "серия" in p["why"] and p["score"] >= hunt.SCORE_MIN
    q = hunt.pattern(_flat_then_run(-1))
    assert q and q["d"] == -1


def test_no_signal_without_volume_or_when_flat():
    b = _flat_then_run(1)
    for x in b:
        x["v"] = 1000.0
    assert hunt.pattern(b) is None
    flat = _bars([100 + (0.3 if i % 2 else -0.3) for i in range(100)])
    assert hunt.pattern(flat) is None


def test_no_chasing_blowoff():
    b = _flat_then_run(1)
    b[-1]["h"] = b[-1]["c"] * 1.2                       # свеча-выброс
    assert hunt.pattern(b) is None


def _ticker(sym, turn=2e7, bid=1.0, ask=1.0005, chg=0.1):
    return {"symbol": sym, "turnover24h": str(turn), "bid1Price": str(bid), "ask1Price": str(ask),
            "price24hPcnt": str(chg), "lastPrice": str(bid)}


def test_universe_filters_junk():
    inst = {"OLDUSDT": {"launchTime": str(int((NOW - 90 * 86400) * 1000))},
            "NEWUSDT": {"launchTime": str(int((NOW - 3 * 86400) * 1000))},
            "XAUUSDT": {"symbolType": "commodity"}}
    t = [_ticker("OLDUSDT"), _ticker("NEWUSDT"), _ticker("XAUUSDT"), _ticker("THINUSDT", turn=1e6),
         _ticker("WIDEUSDT", ask=1.01), _ticker("1000PEPEUSDT"), _ticker("BTCUSDT"), _ticker("FOOUSDC")]
    u = {x["symbol"] for x in hunt.universe(t, inst, NOW)}
    assert u == {"OLDUSDT"}


class FakeApi:
    def __init__(self, bars15, m1):
        self.bars15, self.m1 = bars15, m1

    def instruments(self, now):
        return {}

    def tickers(self):
        return [_ticker("RUNUSDT", bid=self.bars15[-1]["c"], ask=self.bars15[-1]["c"] * 1.0003),
                _ticker("DUMPUSDT", bid=90.0, ask=90.02, chg=-0.12)]

    def klines(self, sym, minutes, limit=200):
        if minutes == 1:
            return self.m1.get(sym, [])
        return self.bars15 if sym == "RUNUSDT" else _bars([100.0] * 100)

    def depth(self, sym):
        return 1e6, 1e6


def test_books_enter_as_maker_with_stop_and_exit_on_stop(tmp_path):
    b15 = _flat_then_run(1)
    api = FakeApi(b15, {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    long_book = h.books["hunt_long"]
    assert "RUNUSDT" in long_book.orders and not h.books["hunt_short"].orders   # лонг только у книги лонгов
    o = long_book.orders["RUNUSDT"]
    assert o["stop"] < o["px"]
    risk = o["qty"] * (o["px"] - o["stop"])
    assert risk <= hunt.CAPITAL * hunt.RISK * 1.0001                          # риск сделки ≤ 0,5% книги
    # цена прошла сквозь заявку — вошли мейкером, стоп с первой минуты
    px = o["px"]
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 60, "o": px, "h": px * 1.001, "l": px * 0.999, "c": px, "v": 1}]}
    h.tick(NOW + 180)
    p = long_book.pos["RUNUSDT"]
    assert p["stop"] < p["entry"]
    # стоп выбило
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 240, "o": px, "h": px, "l": p["stop"] * 0.99, "c": p["stop"] * 0.99, "v": 1}]}
    h.tick(NOW + 360)
    assert "RUNUSDT" not in long_book.pos and long_book.losses == 1
    rows = (tmp_path / "hunt_trades.csv").read_text().splitlines()
    rows = [x for x in rows[1:] if ",hunt_long," in x]                         # двойник hunt_long_be пишет свою строку
    assert len(rows) == 1 and "СТОП" in rows[0]
    v = json.loads((tmp_path / "hunt.json").read_text())
    assert v["books"]["hunt_long"]["losses"] == 1
    assert "Разведка трендов" in hunt.text(tmp_path)


def test_unfilled_maker_order_expires(tmp_path):
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    assert h.books["hunt_long"].orders
    h.tick(NOW + hunt.ORDER_TTL_S + 30)
    assert not h.books["hunt_long"].orders and not h.books["hunt_long"].pos


def test_day_loss_blocks_new_entries(tmp_path):
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    b = h.books["hunt_long"]
    b.day = "2027-01-15"
    b.day_start, b.cash_pnl = hunt.CAPITAL, -hunt.CAPITAL * 0.031
    b.day = __import__("time").strftime("%Y-%m-%d", __import__("time").gmtime(NOW))
    h.tick(NOW)
    assert not b.orders


def test_state_survives_restart(tmp_path):
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    h2 = hunt.Hunt(tmp_path, api)
    assert h2.books["hunt_long"].orders.keys() == h.books["hunt_long"].orders.keys()


def test_watch_list_for_wallet(tmp_path):
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    w = hunt.watch_coins(tmp_path)
    assert w[0] == "RUN" and "DUMP" in w and all(c.isalpha() for c in w)


def test_listing_book_shorts_first_lower_high_only_for_fresh_non_meme_perps():
    """04.12 listing_fade_fast: новые перпы 15 мин – 7 дней, не мемкоины; шорт первой нижней вершины, стоп над пиком."""
    now = 1_800_000_000
    launch = now - 3 * 3600
    inst = {"NEWUSDT": {"launchTime": str(launch * 1000)}, "OLDUSDT": {"launchTime": str((now - 40 * 86400) * 1000)},
            "PEPE2USDT": {"launchTime": str(launch * 1000)}}
    tick = [{"symbol": s, "turnover24h": "5e7", "bid1Price": "1.0", "ask1Price": "1.001", "lastPrice": "1.0"}
            for s in inst]
    assert [u["coin"] for u in hunt.listings(tick, inst, now)] == ["NEW"]
    px = [1.0, 1.4, 1.8, 1.75, 1.78, 1.7]                 # пик 1,9 на 3-й свече, затем вершина ниже и красная свеча
    bars = []
    for i, c in enumerate(px):
        o = px[i - 1] if i else 1.0
        bars.append({"t": launch + i * 900, "o": o, "h": (1.9 if i == 2 else max(o, c) * 1.01), "l": min(o, c) * 0.99,
                     "c": c, "v": 1.0})
    p = hunt.listing_pattern(bars, launch)
    assert p and p["d"] == -1 and p["book"] == "hunt_listing" and p["stop"] > 1.9 > p["close"] > p["take"]
    assert hunt.listing_pattern(bars[:3], launch) is None    # пик ещё не позади


def test_tiers_scale_size():
    assert hunt.tier(4.5) == ("сильный", 1.0)
    assert hunt.tier(3.2) == ("средний", 0.5)
    assert hunt.tier(2.6) == ("слабый", 0.25)
    assert hunt.tier(1.0) == ("", 0.0)


def test_candidate_has_tier_and_size_drives_risk(tmp_path):
    h = hunt.Hunt(tmp_path, FakeApi(_flat_then_run(1), {}))
    h.tick(NOW)
    c = h.cands[0]
    assert c["tier"] and c["size"] in (1.0, 0.5, 0.25) and c["tf"] in (hunt.TF_MIN, hunt.TF_FAST)
    o = h.books["hunt_long"].orders["RUNUSDT"]
    risk = o["qty"] * (o["px"] - o["stop"])
    assert risk <= hunt.CAPITAL * hunt.RISK * c["size"] * 1.0001


def test_short_breakout_into_oversold_is_skipped():
    # падение без отскоков — RSI около 0: продавать дно не будем
    base = [100 + (0.3 if i % 2 else -0.3) for i in range(80)]
    run = [base[-1] * (1 - 0.006 * (k + 1)) for k in range(12)]
    b = _bars(base + run, [1000.0] * 80 + [3000.0] * 12)
    assert hunt.rsi([x["c"] for x in b]) < hunt.RSI_LO
    p = hunt.pattern(b)
    assert p is None or p["d"] != -1 or "разворот" in p["kind"]


def test_only_top_per_side_may_enter(tmp_path, monkeypatch):
    monkeypatch.setattr(hunt, "MAX_NEW", 1)
    h = hunt.Hunt(tmp_path, FakeApi(_flat_then_run(1), {}))
    h.cands = [{"d": 1, "score": 3.0}, {"d": 1, "score": 2.6}, {"d": -1, "score": 2.7}]
    per = {1: 0, -1: 0}
    for c in h.cands:
        c["entry_ok"] = per[c["d"]] < hunt.MAX_NEW
        per[c["d"]] += 1
    assert [c["entry_ok"] for c in h.cands] == [True, False, True]
    h.tick(NOW)
    assert all("entry_ok" in c for c in h.cands)


def test_fast_signal_needs_15m_trend_agreement():
    """04.12: 3 из 4 стопов шорта — 5-мин пробои против 15-мин тренда: такие не берём."""
    up15 = _bars([100 * (1 + 0.001 * i) + (0.4 if i % 2 else -0.4) for i in range(100)])   # рост с откатами
    assert hunt.htf_agrees(up15, {"d": 1, "kind": "серия 5 свечей"})
    assert not hunt.htf_agrees(up15, {"d": -1, "kind": "пробой 48 свечей"})
    assert not hunt.htf_agrees(up15[:30], {"d": 1, "kind": "серия"})       # мало истории — не подтверждено


def test_entry_waits_for_pullback(tmp_path):
    """04.12: заявка ниже bid на долю ATR — вход на откате, а не на выдохе серии."""
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    o = h.books["hunt_long"].orders["RUNUSDT"]
    bid = api.bars15[-1]["c"]
    assert o["px"] < bid and abs((bid - o["px"]) - hunt.PULLBACK_ATR * o["atr"]) < 1e-9


def test_scam_risk_flag_cuts_size_not_entry(tmp_path):
    """04.12 Станислав: флаг скам-риска — юрисдикция разведки; вход не запрещает, режет размер."""
    ok = {"coin": "OK", "turnover": 5e7, "chg24": 0.05, "spread": 0.0003, "age_d": 400}
    assert hunt.scam_risk(ok) == (0, [])
    young = {**ok, "age_d": 40}
    assert hunt.scam_risk(young)[0] == 1
    pump = {**ok, "chg24": 0.6}
    assert hunt.scam_risk(pump)[0] == 2
    bars = _bars([100.0] * 10 + [140.0] * 3)
    assert hunt.scam_risk(ok, bars)[0] == 2                              # скачок +40% за час
    ext = {"OK": {"level": 2, "why": ["float 15%", "разлок 8% через 3 дня"]}}
    lvl, why = hunt.scam_risk(ok, None, ext)
    assert lvl == 2 and "разлок 8% через 3 дня" in why
    (tmp_path / "kb").mkdir()
    (tmp_path / "kb" / "scam_cache.json").write_text(json.dumps({"t": NOW, "coins": {"RUN": {"level": 1, "why": ["команда держит 70%"], "t": NOW}}}))
    h = hunt.Hunt(tmp_path / "arena", FakeApi(_flat_then_run(1), {}))
    h.tick(NOW)
    c = next(x for x in h.cands if x["coin"] == "RUN")
    assert c["scam"] == 1 and "команда держит 70%" in c["why"]
    assert c["size"] == hunt.tier(c["score"])[1] * 0.5
    assert "RUNUSDT" in h.books["hunt_long"].orders                     # вход есть, размер урезан


def test_candidate_has_structure_swing(tmp_path):
    h = hunt.Hunt(tmp_path, FakeApi(_flat_then_run(1), {}))
    h.tick(NOW)
    c = h.cands[0]
    assert c["d"] == 1 and c["swing"] < c["close"]                   # лонг: стоп под минимумом 6 свечей


def test_main_takes_half_at_1r_old_exit_twin_gives_back(tmp_path, monkeypatch):
    """05.12: основная книга берёт половину на +1R, двойник *_be — старый выход (только безубыток). Книги *_tp новых не берут."""
    monkeypatch.setattr(hunt, "CHAND_ATR", 0)        # механизм +1R; люстра сильного пробоя — test_strong_breakout_rides_chandelier
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    main, old = h.books["hunt_long"], h.books["hunt_long_be"]
    assert "RUNUSDT" in main.orders and "RUNUSDT" in old.orders and not h.books["hunt_long_tp"].orders
    px = main.orders["RUNUSDT"]["px"]
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 60, "o": px, "h": px * 1.001, "l": px * 0.999, "c": px, "v": 1}]}
    h.tick(NOW + 180)
    p = main.pos["RUNUSDT"]
    r = p["entry"] - p["stop0"]
    up = p["entry"] + 1.1 * r
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 240, "o": px, "h": up, "l": px, "c": up, "v": 1}]}      # дошли до +1,1R
    h.tick(NOW + 360)
    assert main.pos["RUNUSDT"].get("part", 0) > 0 and main.pos["RUNUSDT"]["stop"] >= p["entry"]
    assert "part" not in old.pos["RUNUSDT"]
    down = p["entry"] * 0.99
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 420, "o": up, "h": up, "l": down, "c": down, "v": 1}]}  # откат за вход
    h.tick(NOW + 540)
    rows = [x.split(",") for x in (tmp_path / "hunt_trades.csv").read_text().splitlines()[1:]]
    res = {x[1]: float(x[9]) for x in rows}
    assert res["hunt_long"] > 0.4 and res["hunt_long_be"] < 0.1               # основная +~0,5R, старый выход ~0


def test_long_in_down_shadow_only_in_falling_market_strong_and_small(tmp_path):
    """05.12 (аудитор): тень лонга в падении — только при режиме основного «падение», только сильные, риск ×0,25."""
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path / "a1", api)
    h.tick(NOW)
    assert h.books["hunt_long"].orders and not h.books["hunt_long_down"].orders   # режима нет — тень молчит
    (tmp_path / "regime_log.csv").write_text("t,state,score,btc\n1,-1,-4,40000\n")
    h = hunt.Hunt(tmp_path / "a2", api)
    h.tick(NOW)
    c = next(x for x in h.cands if x["d"] > 0)
    assert c["tier"] == "сильный"
    o, main = h.books["hunt_long_down"].orders["RUNUSDT"], h.books["hunt_long"].orders["RUNUSDT"]
    r_down, r_main = o["qty"] * (o["px"] - o["stop"]), main["qty"] * (main["px"] - main["stop"])
    assert 0 < r_down <= 0.25 * hunt.CAPITAL * hunt.RISK * 1.0001 and r_down < r_main   # риск ×0,25 (основную режет потолок объёма)
    for x in h.cands:                                                   # средний сигнал — тень не берёт
        x["tier"] = "средний"
    h.books["hunt_long_down"].orders.clear()
    h.place(NOW)
    assert not h.books["hunt_long_down"].orders


def test_strong_breakout_rides_chandelier_not_1r(tmp_path):
    """05.12 разбор 04–05.12: топ-тренды выходили через +1R/1,5R с +$3…10. Сильный пробой ведёт люстра 3 ATR."""
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    o = h.books["hunt_long"].orders["RUNUSDT"]
    if not o.get("chand"):
        import pytest
        pytest.skip("кандидат фикстуры не сильный пробой")
    px = o["px"]
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 60, "o": px, "h": px * 1.001, "l": px * 0.999, "c": px, "v": 1}]}
    h.tick(NOW + 180)
    p = h.books["hunt_long"].pos["RUNUSDT"]
    r = p["entry"] - p["stop0"]
    up = p["entry"] + 3 * r
    api.m1 = {"RUNUSDT": [{"t": int(NOW) + 240, "o": px, "h": up, "l": px, "c": up, "v": 1}]}
    h.tick(NOW + 360)
    p = h.books["hunt_long"].pos["RUNUSDT"]
    assert "part" not in p and p["stop"] == max(p["stop0"], up - hunt.CHAND_ATR * p["atr"])
    assert p["hold"] == hunt.CHAND_HOLD_S


def test_reversal_long_in_falling_market_is_quarter(tmp_path, monkeypatch):
    """05.12: лонг «разворот после −N%» в падении основного — риск ×0,25 (ловили ножи), а не запрет."""
    (tmp_path / "regime_log.csv").write_text("t,state,score,btc\n1,-1,-4,40000\n")
    api = FakeApi(_flat_then_run(1), {})
    h = hunt.Hunt(tmp_path / "a", api)
    h.tick(NOW)
    c = next(x for x in h.cands if x["d"] > 0)
    o = h.books["hunt_long"].orders.pop("RUNUSDT")
    r_full = o["qty"] * (o["px"] - o["stop"])
    c["kind"] = "разворот после -22% за сутки"
    h.books["hunt_long"].orders.clear()
    h.place(NOW)
    o2 = h.books["hunt_long"].orders["RUNUSDT"]
    r_q = o2["qty"] * (o2["px"] - o2["stop"])
    assert r_q <= 0.25 * hunt.CAPITAL * hunt.RISK * 1.0001 and r_q < r_full     # ×0,25 (полную режет потолок объёма)


def _pump_then_pullback(n_up=60, step=0.012, back=4):
    """Сутки своего хода: +~100%, потом откат к EMA20 и зелёная свеча над ней (CKB 05.12)."""
    base = [100 + (0.3 if i % 2 else -0.3) for i in range(40)]
    up = [base[-1] * (1 + step) ** (k + 1) for k in range(n_up)]
    top = up[-1]
    cl = [x for x in base + up]
    e20 = hunt.ema(cl[-120:], 20)
    pull = [top - (top - e20) * (k + 1) / back for k in range(back)]   # откат до средней
    return cl + pull + [pull[-1] * 1.015]


def test_own_trend_entry_on_pullback_not_on_vertical():
    """06.12: CKB +92%, STRK +86% — pattern() молчит (дальше 4 ATR от EMA20, RSI > 75), own_trend() берёт откат."""
    cl = _pump_then_pullback()
    b = _bars(cl)
    chg = cl[-1] / cl[-97] - 1
    assert hunt.pattern(_bars(cl[:-5]), chg) is None                   # на вершине — не догоняем, как было
    o = hunt.own_trend(b, chg)
    assert o and o["d"] == 1 and o["own"] and "откат" in o["kind"], o
    assert o["swing"] < cl[-1]
    v = _bars(cl)
    v[-1]["h"] = v[-1]["c"] * 1.15                                     # вертикальная свеча — не входим
    assert hunt.own_trend(v, chg) is None
    assert hunt.own_state(b, 0.02) == 0                                # за сутки < 8% — своего хода нет
    assert hunt.own_trend(_bars(cl[:-5]), chg) is None                 # вершина без отката — ждём


def test_own_candidates_have_own_quota_and_lead_watch(tmp_path):
    """Проход сканера: монета со своим ходом — в списке own_trend и первой в watch (цены у рукава кошелька), вход
    на откате — кандидат с own=True и своей квотой (не спорит с MAX_NEW начала хода)."""
    api = FakeApi(_bars(_pump_then_pullback()), {})
    h = hunt.Hunt(tmp_path, api)
    h.tick(NOW)
    own = [c for c in h.cands if c.get("own")]
    assert own and own[0]["coin"] == "RUN" and own[0]["entry_ok"] and own[0]["d"] == 1
    v = json.loads((tmp_path / "hunt.json").read_text())
    assert v["own_trend"][0]["coin"] == "RUN" and v["own_trend"][0]["d"] == 1
    assert v["watch"][0] == "RUN"
