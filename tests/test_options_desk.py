"""Отдел опционов (04.12): греки, цепочки, сборка конструкций, законы мозга, правила выхода, бумажный счёт."""
import math
import time

from tradebot.options import bs
from tradebot.options import brain as B
from tradebot.options.book import Book
from tradebot.options.chain import Opt, parse_bybit, parse_deribit, parse_name, by_delta, pick_exp
from tradebot.options.desk import OptionsDesk
from tradebot.options.strategies import CATALOG, build, exit_reason

NOW = 1796380000.0          # 2026-12-04


def synth_chain(und=100000.0, iv=0.5, now=NOW, venue="deribit", under="BTC", lot=0.1, spread=0.02, ivs=None):
    out = []
    for days in (3, 7, 14, 30):
        exp = now + days * 86400
        v = (ivs or {}).get(days, iv)
        for k in [und * (0.6 + 0.02 * i) for i in range(41)]:
            k = round(k, -2)
            for kind in ("C", "P"):
                t = days / 365
                p = bs.price(und, k, t, v, kind)
                o = Opt(f"{under}-{days}-{k:g}-{kind}", venue, under, exp, k, kind, max(p * (1 - spread), 0),
                        p * (1 + spread) if p > 0 else 0, p, v, und, lot=lot)
                o.delta = bs.delta(und, k, t, v, kind)
                out.append(o)
    return out


def closes(n=80, start=100000.0, drift=0.0, vol=0.02, seed=3):
    import random
    random.seed(seed)
    c, px = [], start
    for _ in range(n):
        px *= 1 + drift + random.gauss(0, vol)
        c.append(px)
    return c


def test_bs_parity_and_delta():
    s, k, t, v = 100.0, 95.0, 0.1, 0.6
    c, p = bs.price(s, k, t, v, "C"), bs.price(s, k, t, v, "P")
    assert abs((c - p) - (s - k)) < 1e-9                    # паритет пут-колл при r=0
    assert 0 < bs.delta(s, k, t, v, "C") < 1 and -1 < bs.delta(s, k, t, v, "P") < 0
    assert bs.theta_day(s, k, t, v, "C") < 0


def test_parse_names_and_deribit_inverse():
    assert parse_name("BTC-27DEC26-100000-C")["strike"] == 100000
    assert parse_name("SOL_USDC-5DEC26-200-P")["under"] == "SOL"
    assert parse_name("BTC-27DEC26-100000-C-USDT")["kind"] == "C"
    items = [{"instrument_name": "BTC-27DEC26-100000-P", "bid_price": 0.01, "ask_price": 0.012, "mark_price": 0.011,
              "mark_iv": 50, "underlying_price": 95000}]
    o = parse_deribit(items, NOW)[0]
    assert abs(o.bid - 950) < 1e-6 and abs(o.iv - 0.5) < 1e-9 and o.delta < 0   # цена в монете → доллары
    b = parse_bybit([{"symbol": "ETH-27DEC26-4000-C-USDT", "bid1Price": "100", "ask1Price": "110", "markPrice": "105",
                      "markIv": "0.6", "underlyingPrice": "3800", "delta": "0.4"}], NOW)[0]
    assert b.delta == 0.4 and b.ask == 110


def test_build_all_strategies_defined_risk():
    ch = synth_chain(ivs={3: 0.75, 7: 0.7, 14: 0.55, 30: 0.5})
    m = B.market("BTC", ch, closes(), NOW)
    for bot in CATALOG:
        p = build(bot, ch, NOW, m)
        assert p is not None, bot
        assert p.risk_unit > 0
        if bot in ("opt_pcs", "opt_ccs", "opt_ic"):
            assert p.credit_unit > 0 and p.risk_unit < p.width_unit       # ограниченный риск: ширина − премия
            assert sum(s for _, s in p.legs) == 0                       # каждая проданная нога закрыта купленной


def test_gate_laws():
    ch = synth_chain()
    book = Book(100000.0)
    g = B.Gate(None)
    m = B.market("BTC", ch, closes(), NOW)
    m.regime, m.rv30, m.iv = "range", 0.40, 0.55
    plan = build("opt_pcs", ch, NOW, m)
    v = g.decide(plan, m, book, NOW, [])
    assert v.ok and plan.risk_unit * v.units <= 0.01 * 100000 + 1e-6          # риск ≤ 1%
    # волатильность дешёвая — продавать нельзя
    m.iv = 0.30
    assert not g.decide(plan, m, book, NOW, []).ok
    m.iv = 0.55
    # режим против стратегии
    m.regime = "down"
    assert not g.decide(plan, m, book, NOW, []).ok
    m.regime = "range"
    # день −3%
    book.day_start = 100000.0
    book.cash = 96500.0
    assert not g.decide(plan, m, book, NOW, []).ok
    book.cash = 100000.0
    # пауза
    assert not g.decide(plan, m, book, NOW, [], paused="тест").ok
    # три убытка подряд — размер вдвое
    v2 = g.decide(plan, m, book, NOW, [-1, -1, -1])
    assert v2.ok and v2.mult == 0.5


def test_credit_exits_take_profit_roll_and_stop():
    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    plan = build("opt_pcs", ch, NOW, m)
    book = Book(100000.0)
    p = book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    assert exit_reason(p, NOW) is None
    for lg in p.legs:                                        # опционы подешевели на 70% — премия собрана
        lg.bid, lg.ask, lg.mark = lg.entry * 0.1, lg.entry * 0.1, lg.entry * 0.1
    why, roll = exit_reason(p, NOW)
    assert "фиксирую" in why and roll
    for lg in p.legs:                                        # цена ушла под короткий страйк — стоп
        lg.bid = lg.ask = lg.mark = lg.entry * 1.0
    short = min(lg.strike for lg in p.legs if lg.qty < 0)
    p.und = short * 0.99
    why, roll = exit_reason(p, NOW)
    assert why.startswith("стоп") and not roll
    # за сутки до экспирации в минусе — выход, в плюсе — перекат
    p.und = p.und0
    late = p.exp - 3600 * 10
    for lg in p.legs:
        lg.bid, lg.ask, lg.mark = lg.entry * 1.2, lg.entry * 1.2, lg.entry * 1.2
    assert exit_reason(p, late) is not None


def test_long_vol_trailing_profit_not_timer():
    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    plan = build("opt_strad", ch, NOW, m)
    book = Book(100000.0)
    p = book.open("opt_strad", "opt_strad", [(o, s * 0.1) for o, s in plan.legs], plan.risk_unit * 0.1, NOW)
    debit = -p.entry_cf
    for lg in p.legs:                                        # растёт: +60% — держим, не закрываем
        lg.bid = lg.ask = lg.mark = lg.entry * 1.6
    book.mark({}, {})
    book.mark({}, {})                                        # лучший результат — по двум минутам подряд
    assert exit_reason(p, NOW + 86400) is None and p.peak > 0.3 * debit
    for lg in p.legs:                                        # откат ниже половины лучшего — стоп прибыли
        lg.bid = lg.ask = lg.mark = lg.entry * 1.2
    book.mark({}, {})
    book.mark({}, {})
    why, _ = exit_reason(p, NOW + 2 * 86400)
    assert "стоп прибыли" in why


def test_quote_glitch_one_minute_does_not_move_peak_or_stop():
    """04.12 7:50 UTC: одна рваная котировка ETH дала календарю «+13 624$» и выбила колл-спред на падающем ETH."""
    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    plan = build("opt_strad", ch, NOW, m)
    book = Book(100000.0)
    p = book.open("opt_strad", "opt_strad", [(o, s * 0.1) for o, s in plan.legs], plan.risk_unit * 0.1, NOW)
    book.mark({}, {})
    for lg in p.legs:                                        # одна минута: котировка х10 — всплеск
        lg.bid = lg.ask = lg.mark = lg.entry * 10
    book.mark({}, {})
    assert p.peak < 0.3 * -p.entry_cf                        # не поверили одной минуте
    for lg in p.legs:
        lg.bid = lg.ask = lg.mark = lg.entry
    book.mark({}, {})
    assert exit_reason(p, NOW + 3600) is None                # нет ложного «стопа прибыли»
    # кредитный спред: один скачок ask — не стоп; держится две минуты — стоп
    plan = build("opt_pcs", ch, NOW, m)
    q = book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    book.mark({}, {})
    short = [lg for lg in q.legs if lg.qty < 0][0]
    e = short.entry
    short.bid, short.ask, short.mark = e, e * 40, e * 40
    assert exit_reason(q, NOW + 60) is None                  # прошлая минута была спокойной — не стоп
    book.mark({}, {})
    assert exit_reason(q, NOW + 120)[0].startswith("стоп")


def test_wide_quote_uses_exchange_mark():
    from tradebot.options.book import Leg
    lg = Leg("X", "C", 100, NOW, -1, 5.0, bid=1.0, ask=40.0, mark=5.0)
    assert lg.mid() == 5.0
    lg = Leg("X", "C", 100, NOW, -1, 5.0, bid=4.9, ask=5.1, mark=5.0)
    assert abs(lg.mid() - 5.0) < 1e-9


def test_book_accounting_settle():
    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    plan = build("opt_pcs", ch, NOW, m)
    book = Book(100000.0)
    p = book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    assert p.kind == "credit" and book.cash > 100000.0
    p.und = p.und0 * 1.2                                     # обе ноги истекли без стоимости
    rec = book.close(p.id, p.exp + 1, "экспирация", settle=True)
    assert abs(rec["pnl"] - (p.entry_cf - p.fees)) < 0.01
    p2 = book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    p2.und = 1.0                                             # обвал — убыток не больше ширины − премии
    rec2 = book.close(p2.id, p2.exp + 1, "экспирация", settle=True)
    assert rec2["pnl"] >= -plan.risk_unit - p2.fees - 1e-6


class FakeSrc:
    def __init__(self, ch):
        self.ch, self.errors = ch, {}

    def get(self, u, now=None):
        return [o for o in self.ch if o.under == u]

    def daily_closes(self, u):
        return closes()


def test_desk_step_opens_and_persists(tmp_path, monkeypatch):
    monkeypatch.setenv("OPT_COINS", "BTC")
    monkeypatch.setenv("OPT_US", "")
    ch = synth_chain(iv=0.7)
    d = OptionsDesk(tmp_path, 100000.0, crypto=FakeSrc(ch), us=None)
    d.step(NOW)
    assert (tmp_path / "status.json").exists() and (tmp_path / "decisions.csv").exists()
    n = len(d.book.pos)
    for p in d.book.pos.values():
        assert p.risk <= 0.01 * 100000 + 1e-6 and p.decision.startswith("ОП-Р-")
    d2 = OptionsDesk(tmp_path, 100000.0, crypto=FakeSrc(ch), us=None)
    assert len(d2.book.pos) == n
    assert "Отдел опционов" in d2.text()


def test_desk_dd_stop_closes_all(tmp_path, monkeypatch):
    monkeypatch.setenv("OPT_COINS", "BTC")
    monkeypatch.setenv("OPT_US", "")
    d = OptionsDesk(tmp_path, 100000.0, crypto=FakeSrc(synth_chain(iv=0.7)), us=None)
    d.step(NOW)
    d.book.cash -= 25000                                    # просадка больше 20%
    d.step(NOW + 60)
    assert not d.book.pos and (tmp_path / "PAUSED").exists()
    d.step(NOW + 400)
    assert not d.book.pos                                    # на паузе новых входов нет


def test_every_position_has_stop_rule():
    for k, v in CATALOG.items():
        ex = v["exits"]
        assert ex.stop_x > 0, k                               # золотое правило: у каждой стратегии есть стоп


class FakeBybit:
    """Демо Bybit без сети: инструменты, стакан, заявки исполняются полностью."""

    def __init__(self, free=0.9):
        self.orders, self.free = [], free

    def __call__(self, method, path, params=None):
        p = params or {}
        if path == "/v5/market/instruments-info":
            return {"list": [{"symbol": f"BTC-X-{k:g}-{c}-USDT", "deliveryTime": str(int((NOW + d * 86400) * 1000)),
                              "lotSizeFilter": {"qtyStep": "0.01", "minOrderQty": "0.01"}, "priceFilter": {"tickSize": "5"}}
                             for d in (3, 7, 14, 30) for k in [round(100000 * (0.6 + 0.02 * i), -2) for i in range(41)]
                             for c in ("C", "P")] if p.get("baseCoin") == "BTC" else []}
        if path == "/v5/account/wallet-balance":
            return {"list": [{"totalEquity": "10000", "totalAvailableBalance": str(10000 * self.free)}]}
        if path == "/v5/market/tickers":
            return {"list": [{"bid1Price": "100", "ask1Price": "110"}]}
        if path == "/v5/order/create":
            self.orders.append(p)
            return {}
        if path == "/v5/order/realtime":
            o = next(x for x in self.orders if x["orderLinkId"] == p["orderLinkId"])
            return {"list": [{"orderStatus": "Filled", "cumExecQty": o["qty"]}]}
        return {}


def test_bybit_mirror_buys_protection_first_and_closes_shorts_first(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    from tradebot.options.bybit_exec import BybitOptions
    fb = FakeBybit()
    bx = BybitOptions(tmp_path, "k", "s", scale=0.1, req=fb)
    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    plan = build("opt_pcs", ch, NOW, m)
    book = Book(100000.0)
    p = book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    note = bx.open(p)
    assert "2 из 2" in note
    assert [o["side"] for o in fb.orders] == ["Buy", "Sell"]               # страховка раньше продажи
    assert all(o["qty"] == "0.1" for o in fb.orders)                       # масштаб 0,1
    fb.orders.clear()
    bx.close(p.id)
    assert fb.orders[0]["side"] == "Buy" and fb.orders[0]["reduceOnly"]    # сначала откуп проданного
    assert fb.orders[0]["orderType"] == "Market"                           # выход не ждёт стакана


def test_bybit_mirror_respects_main_margin(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    from tradebot.options.bybit_exec import BybitOptions
    fb = FakeBybit(free=0.2)
    bx = BybitOptions(tmp_path, "k", "s", scale=0.1, req=fb)
    ch = synth_chain()
    plan = build("opt_pcs", ch, NOW, B.market("BTC", ch, closes(), NOW))
    p = Book(100000.0).open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    assert "основной счёт главнее" in bx.open(p) and not fb.orders


def test_desk_adopts_open_positions_on_bybit_once_per_hour(tmp_path):
    class M:
        def __init__(self):
            self.legs, self.calls = {}, []

        def open(self, p):
            self.calls.append(p.id)
            self.legs[p.id] = [("X", 1.0)]
            return "демо Bybit: 2 из 2 ног исполнено"

    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    plan = build("opt_pcs", ch, NOW, m)
    d = OptionsDesk(tmp_path, 100000.0, crypto=None, us=None, notify=lambda t: None, mirror=M())
    p = d.book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    d.adopt(NOW)
    d.adopt(NOW + 60)
    assert d.mirror.calls == [p.id]                          # повторили один раз, дальше уже в мосте
    q = d.book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    d.adopt(q.exp - 86400)                                   # меньше 2 суток до экспирации — не догоняем
    assert q.id not in d.mirror.calls
    d.mirror.open = lambda p: "демо Bybit: нет опциона X — не повторяю"
    d.mirror.save = lambda: None
    r = d.book.open("opt_pcs", "opt_pcs", [(o, s * 1.0) for o, s in plan.legs], plan.risk_unit, NOW)
    d.adopt(NOW + 7200)
    assert d.mirror.legs[r.id] == []                         # нет такой ноги на Bybit — не долбим каждые 10 минут


def test_condor_outside_range_half_size_and_dirty_quotes_block(tmp_path):
    ch = synth_chain()
    m = B.market("BTC", ch, closes(), NOW)
    m.regime, m.rv30 = "down", (m.iv or 0.5) / 1.25
    plan = build("opt_ic", ch, NOW, m)
    g = B.Gate(None)
    v = g.decide(plan, m, Book(100000.0), NOW, [])
    assert v.ok and v.mult == 0.5                           # IV дорогая → продаём премию малым размером
    m.rv30 = (m.iv or 0.5) / 1.15
    assert not g.decide(plan, m, Book(100000.0), NOW + 1, []).ok   # вне боковика нужно IV/RV ≥ 1,2
    m.rv30, m.clean = (m.iv or 0.5) / 1.25, 0.4
    v = g.decide(plan, m, Book(100000.0), NOW + 2, [])
    assert not v.ok and "рваные" in v.reasons[-1]
    m.clean = 1.0
    g.stopped("opt_ic", "BTC", NOW)                          # после стопа — пауза не дольше минуты
    assert g.cool["opt_ic|BTC"] - NOW <= 60


def test_calendar_half_size_in_trend():
    ch = synth_chain(ivs=None)
    m = B.market("BTC", ch, closes(), NOW)
    m.iv_front, m.iv_back, m.regime = 0.9, 0.7, "down"
    plan = build("opt_cal", ch, NOW, m)
    v = B.Gate(None).decide(plan, m, Book(100000.0), NOW, [])
    assert v.ok and v.mult == 0.5
