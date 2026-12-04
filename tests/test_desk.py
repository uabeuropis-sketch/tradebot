"""Общий каркас всех рынков: мозг-привратник, план, разбор, тени, цена ошибки; акции подключены; пилоты."""
import csv
import json

import pytest

from tradebot.desk.gate import Ask, Gatekeeper
from tradebot.desk.review import TradeReview, cost_level
from tradebot.desk.spec import CRYPTO, SPECS, STOCKS
from tradebot.stocks import earnings
from tradebot.stocks.engine import MacroRotationBot, ORBBot, RSI2Bot, SideAvgBot, StockEngine, rsi
from tests.test_stocks import FakeAPI, corridor_bars, engine, orb_setup, ts


def ask(**kw):
    base = dict(bot="b", symbol="X", side=1, price=100.0, stop=95.0, now=ts(1, 12, 0), overnight=True,
                equity=10_000, peak=10_000)
    base.update(kw)
    return Ask(**base)


def test_specs_cover_markets():
    assert {"crypto", "stocks", "etf_macro"} <= set(SPECS)
    assert STOCKS.pdt and STOCKS.earnings and STOCKS.overnight_lev == 2.0 and not CRYPTO.pdt


def test_gate_rules(tmp_path):
    g = Gatekeeper(STOCKS, tmp_path, "АК")
    d = g.decide(ask())
    assert d.verdict == "одобрено" and d.id == "АК-1"
    assert g.decide(ask(day_pnl=-250)).verdict == "отказ"                 # бот −2.5% за день
    assert g.decide(ask(earnings_days=1)).verdict == "отказ"              # отчётность завтра, держим через ночь
    assert g.decide(ask(earnings_days=1, overnight=False)).ok              # внутри дня отчётность не мешает
    assert g.decide(ask(min_from_open=5)).verdict == "отказ"              # первые минуты сессии
    assert g.decide(ask(overnight=False, daytrades_left=0)).verdict == "отказ"
    assert g.decide(ask(recent=[-1, -2, -3])).mult == 0.5
    assert g.decide(ask(equity=9_500)).mult == 0.5                        # −5% от пика
    d = g.decide(ask(bench_day=-0.02, trend=-1))
    assert d.mult == 0.5 and len(d.critic) >= 2
    rows = list(csv.DictReader((tmp_path / "decisions.csv").open()))
    assert len(rows) == 9 and json.loads((tmp_path / "gate.json").read_text())["seq"] == 9
    assert Gatekeeper(STOCKS, tmp_path, "АК").decide(ask()).id == "АК-10"  # номер переживает перезапуск


def test_review_plan_track_close_shadow(tmp_path):
    r = TradeReview(tmp_path, "stocks", "SPY", "САК")
    d = Gatekeeper(STOCKS, None, "АК").decide(ask())
    txt = r.open("b", "X", 1, 100.0, 95.0, ts(1, 12, 0), d, 0.02, target=110)
    assert "План" in txt and r.plans["b|X"]["be_at"] == pytest.approx(102)
    r.track({"X": 103}, ts(1, 13, 0))
    r.track({"X": 99.5}, ts(1, 14, 0))
    p = r.plans["b|X"]
    assert p["armed"] and p["be_hit"] and p["best"] == 103
    fills = [{"time_utc": "2026-12-01T17:00:00+00:00", "action": "открыта", "price": "100", "usd": "1000", "reason": "вход"},
             {"time_utc": "2026-12-01T20:00:00+00:00", "action": "закрыта", "price": "96", "usd": "960", "reason": "стоп"}]
    out = r.close("b", "X", fills, -40.0, 96.0, ts(1, 15, 0), 10_000, 40_000)
    assert "Разбор САК-1" in out and "тень безубытка" in out and "капля" in out
    assert "упустили_безубыток" in out or "была в плюсе" in out
    idx = list(csv.DictReader((tmp_path / "tradedb" / "index.csv").open()))
    assert idx[0]["coin"] == "X" and float(idx[0]["mfe_pct"]) == pytest.approx(0.03)
    assert (tmp_path / "tradedb" / "lessons.csv").exists() and (tmp_path / "shadows.csv").exists()
    assert not r.plans


def test_cost_levels():
    assert cost_level(0.01) == "в плюс" and "капля" in cost_level(-0.005)
    assert "1%" in cost_level(-0.015) and "5%" in cost_level(-0.06)


def test_engine_entry_gets_decision_plan_and_close_gets_review(tmp_path):
    api, bot, _ = orb_setup()
    e = engine(api, [bot], tmp_path)
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    assert any("Решение АК-1" in x and "План" in x for x in e.events)
    api.px["QQQ"] = 498.9
    e.step(ts(1, 9, 52))
    assert "QQQ" not in e.sleeves["orb"].pos
    closing = [j["text"] for j in e.charts] + e.events
    assert any("Разбор САК-1" in x for x in closing)
    assert (tmp_path / "tradedb" / "index.csv").exists()


def test_brain_blocks_bot_after_day_loss(tmp_path):
    api, bot, e = orb_setup()
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    e.sleeves["orb"].day_eq = e.sleeves["orb"].equity(e.prices) + 3_000   # бот уже −3% за день
    bot.done = set()
    e.sleeves["orb"].pos.clear()
    api.px["QQQ"] = 502.0
    n = len(api.orders)
    e.step(ts(1, 9, 53))
    assert len(api.orders) == n and any("отказ" in x for x in e.events)


def test_exits_never_blocked_by_brain(tmp_path):
    api, bot, e = orb_setup()
    api.px["QQQ"] = 501.5
    e.step(ts(1, 9, 51))
    e.sleeves["orb"].day_eq = 10 ** 9                                     # мозг сказал бы «отказ» на любой вход
    api.px["QQQ"] = 498.0
    e.step(ts(1, 9, 52))
    assert "QQQ" not in e.sleeves["orb"].pos


def test_account_reset_clears_positions(tmp_path):
    api = FakeAPI(equity=10_000)
    bot = SideAvgBot("sa", "Усреднение", 2.0, symbols=["AAA"])
    e = engine(api, [bot], tmp_path)
    api.daily["AAA"] = corridor_bars()
    api.px["AAA"] = 93.0
    e.step(ts(1, 15, 50))
    assert e.sleeves["sa"].pos
    api.equity, api.pos = 100_000, {}
    e2 = StockEngine(api, tmp_path, bots=[SideAvgBot("sa", "Усреднение", 2.0, symbols=["AAA"])])
    e2.start()
    assert not e2.sleeves["sa"].pos and e2.sleeves["sa"].capital == 100_000
    assert any("сброшен" in x for x in e2.events)


def daily(prices, start_day=1):
    return [(ts(1, 16, 0) - (len(prices) - i) * 86400, p, p * 1.01, p * 0.99, p) for i, p in enumerate(prices)]


def test_rsi():
    assert rsi([10, 9, 8]) == 0 and rsi([1, 2, 3]) == 100


def test_rsi2_pilot_buys_dip_in_uptrend_and_exits():
    api = FakeAPI()
    bot = RSI2Bot("r", "Откат", 1.0, symbols=["AAA"])
    e = engine(api, [bot])
    up = [100 + i * 0.5 for i in range(230)] + [210, 205]
    api.daily["AAA"] = daily(up)
    api.px["AAA"] = 200.0
    e.step(ts(1, 15, 50))
    p = e.sleeves["r"].pos["AAA"]
    assert p["qty"] > 0 and p["stop"] < 200
    bot.day = ""
    api.px["AAA"] = 215.0
    e.step(ts(1, 15, 52))
    assert "AAA" not in e.sleeves["r"].pos and e.sleeves["r"].realized > 0


def test_macro_rotation_holds_top_trending_funds():
    api = FakeAPI()
    syms = ["GLD", "TLT", "UUP", "USO"]
    bot = MacroRotationBot("m", "Ротация", 1.0, symbols=syms)
    e = engine(api, [bot])
    for k, slope in zip(syms, (1.0, 0.5, -0.3, 0.2)):
        api.daily[k] = daily([100 + slope * i for i in range(150)])
        api.px[k] = api.daily[k][-1][4] * (1 + 0.001 * slope)
    fri = ts(4, 15, 50)                                   # 4 декабря 2026 — пятница
    api.now = fri
    e.step(fri)
    held = set(e.sleeves["m"].pos)
    assert held == {"GLD", "TLT", "USO"}
    n = len(api.orders)
    e.step(ts(4, 15, 55))
    assert len(api.orders) == n                           # раз в неделю


def test_earnings_days(tmp_path, monkeypatch):
    earnings._cache.update(t=0.0, dates={})
    monkeypatch.setattr(earnings, "CSV", tmp_path / "e.csv")
    (tmp_path / "e.csv").write_text("symbol,date\nNVDA,2026-12-03\n")
    assert earnings.days_to("NVDA", ts(1, 12, 0)) == 2
    assert earnings.days_to("MSFT", ts(1, 12, 0)) is None


def test_stocks_in_roster():
    from tradebot.crypto import roster
    api, bot, e = orb_setup()
    rep = roster.build(None, None, stocks=e.roster_rows())
    assert rep["rows"][0]["book"] == "акции" and rep["rows"][0]["brain"] and not rep["problems"]
    assert "Акции" in roster.text(rep)


def test_brain_moves_stop_to_breakeven_then_trails_and_orders_exit(tmp_path):
    r = TradeReview(tmp_path, "stocks", "SPY", "САК")
    r.open("b", "X", 1, 100.0, 95.0, ts(1, 12, 0), None, 0.02)          # единица хода $2
    assert not r.track({"X": 102.5}, ts(1, 12, 1))
    assert r.plans["b|X"]["bstop_why"] == "безубыток" and r.plans["b|X"]["bstop"] == pytest.approx(100.2)
    r.track({"X": 106}, ts(1, 12, 2))
    assert r.plans["b|X"]["bstop_why"] == "скользящий за прибылью" and r.plans["b|X"]["bstop"] == pytest.approx(103)
    r.track({"X": 104}, ts(1, 12, 3))
    assert r.plans["b|X"]["bstop"] == pytest.approx(103)                 # стоп не отодвигается назад
    o = r.track({"X": 102.9}, ts(1, 12, 4))
    assert o and o[0]["bot"] == "b" and "скользящий" in o[0]["why"]


def test_control_bot_not_managed_and_golden_rule(tmp_path):
    r = TradeReview(tmp_path, "stocks", "SPY", "САК")
    txt = r.open("c", "X", 1, 100.0, 0, ts(1, 12, 0), None, 0.02, managed=False)
    assert "аварийный" in txt and r.plans["c|X"]["stop"] == pytest.approx(96)
    r.track({"X": 106}, ts(1, 12, 1))
    assert not r.track({"X": 90}, ts(1, 12, 2))                           # контроль: мозг не командует


def test_gate_reward_to_risk():
    g = Gatekeeper(STOCKS, None, "АК")
    assert g.decide(ask(target=102)).mult == 0.5                           # прибыль 2 при риске 5
    assert g.decide(ask(target=120)).mult == 1


def test_engine_executes_brain_exit():
    api = FakeAPI()
    bot = RSI2Bot("r", "Откат", 1.0, symbols=["AAA"])
    e = engine(api, [bot])
    up = [100 + i * 0.5 for i in range(230)] + [210, 205]
    api.daily["AAA"] = daily(up)
    api.px["AAA"] = 200.0
    e.step(ts(1, 15, 50))
    assert "AAA" in e.sleeves["r"].pos
    p = e.review.plans["r|AAA"]
    api.px["AAA"] = 200 + 3 * p["unit"]
    e.step(ts(1, 15, 51))
    api.px["AAA"] = 200.0
    e.step(ts(1, 15, 52))
    assert "AAA" not in e.sleeves["r"].pos and api.orders[-1][2] < 0


def test_rsi2_pool_rules_sector_cap_cluster_and_atr():
    """Пул RSI-2 с 04.12: не больше 2 на отрасль, одна бумага из группы SPY/QQQ/DIA/XLK/SMH, ATR 1,5–7%."""
    api = FakeAPI()
    syms = ["AAPL", "MSFT", "NVDA", "SPY", "QQQ", "JPM", "TSLA"]
    bot = RSI2Bot("r", "Откат", 1.0, symbols=syms)
    e = engine(api, [bot])
    up = [100 + i * 0.5 for i in range(230)] + [210, 205]
    for k in syms:
        api.daily[k] = daily(up)
        api.px[k] = 200.0
    # TSLA: ATR ~12% цены — гэпы мимо стопа, в пул не берём
    api.daily["TSLA"] = [(t, c, c * 1.06, c * 0.94, c) for t, _, _, _, c in api.daily["TSLA"]]
    e.step(ts(1, 15, 50))
    held = set(e.sleeves["r"].pos)
    assert "TSLA" not in held
    assert len(held & {"AAPL", "MSFT", "NVDA"}) == 2          # техи: не больше двух
    assert len(held & {"SPY", "QQQ"}) == 1                   # почти одна бумага — только одна
    assert "JPM" in held and len(held) == 4


def test_orb_off_money_by_default_and_sleeves_resplit(tmp_path, monkeypatch):
    from tradebot.stocks import engine as E
    monkeypatch.delenv("STOCK_ORB", raising=False)
    monkeypatch.delenv("STOCK_BOTS", raising=False)
    monkeypatch.setenv("STOCK_OPTIONS", "off")
    names = [b.name for b in E.default_bots()]
    assert "orb_4x" not in names and len(names) == 8 and "pairs_stk" in names and "etf_trend" in names and "last30" in names
    monkeypatch.setenv("STOCK_ORB", "on")
    assert "orb_4x" in [b.name for b in E.default_bots()]
    api = FakeAPI(10_000)
    old = StockEngine(api, tmp_path, bots=[ORBBot("orb_4x", "Пробой", 4.0), RSI2Bot("r", "Откат", 1.0)])
    old.start()
    assert old.sleeves["r"].capital == 5_000
    new = StockEngine(api, tmp_path, bots=[RSI2Bot("r", "Откат", 1.0), SideAvgBot("s", "Усреднение", 1.0)])
    new.start()
    assert set(new.sleeves) == {"r", "s"} and new.sleeves["r"].capital == 5_000 == new.sleeves["s"].capital


def test_desk_ignores_unclosed_hour(tmp_path, monkeypatch):
    """03.12: незакрытая свеча после перезапуска не засчитывается отделом режима."""
    from tradebot.crypto import drills
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, drills._bars(1500))
    last = e.hist["BTC"][-1].t
    e.now = last + 1800                     # последний час ещё идёт
    assert e._closed_hist()["BTC"][-1].t == last - 3600
    e.now = last + 3600                     # час закрылся
    assert e._closed_hist()["BTC"][-1].t == last


def test_desk_catches_up_missed_hours(tmp_path, monkeypatch):
    """03.12: после простоя отдел засчитывает каждый пропущенный закрытый час, а не один."""
    from tradebot.crypto import drills
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, drills._bars(1500))
    e._v2_hour()
    d = e.desk
    last = e.hist["BTC"][-1].t
    d.t = last - 5 * 3600                   # служба «простояла» 5 часов
    d.state, d.cand, d.cand_n = 9, 9, 0     # ни один реальный счёт не равен 9 — каждый час идёт в кандидаты
    calls = []
    orig = d.update
    d.update = lambda h, c, ext=None: calls.append(h["BTC"][-1].t) or orig(h, c, ext=ext)
    e._desk_catchup()
    assert calls == [last - 4 * 3600, last - 3 * 3600, last - 2 * 3600, last - 3600, last]
    assert d.t == last


def test_desk_waits_for_btc_hour_close(tmp_path, monkeypatch):
    """03.12: час начался, а свеча BTC ещё не закрыта — отдел ждёт её, а не теряет час."""
    from tradebot.crypto import drills
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    for c in e.all_coins:
        e.seed_history(c, drills._bars(1500))
    e._v2_hour()
    t0 = e.desk.t
    assert not e._desk_due()
    e.now += 3600                           # новый час, а BTC ещё без новой закрытой свечи
    assert not e._desk_due()
    b = e.hist["BTC"][-1]
    e.hist["BTC"].append(type(b)(b.t + 3600, b.close, b.close, b.close, b.close))
    assert e._desk_due()
    e.end_of_slice(1 / 60)
    assert e.desk.t == t0 + 3600 and not e._desk_due()
