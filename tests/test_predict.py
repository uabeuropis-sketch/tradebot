"""04.12: капсула прогнозных рынков (Kalshi на бумаге Alpaca) — модель, отбор, размер, исход, калибровка, изоляция."""
import json
import time
from datetime import datetime, timezone

from tradebot.predict import desk as D
from tradebot.predict.feeds import price

NOW = 1_800_000_000.0


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def mk(tk, k, yes_ask, no_ask, hours=10, st="greater", ev="KXBTCD-E1"):
    return {"ticker": tk, "event_ticker": ev, "status": "active", "strike_type": st, "floor_strike": k,
            "close_time": iso(NOW + hours * 3600), "yes_ask_dollars": str(yes_ask), "no_ask_dollars": str(no_ask),
            "yes_bid": int(yes_ask * 100) - 2, "no_bid": int(no_ask * 100) - 2, "title": tk}


def test_price_dollars_and_cents():
    assert price({"yes_ask_dollars": "0.4500"}, "yes_ask") == 0.45
    assert price({"yes_ask": 45}, "yes_ask") == 0.45
    assert price({}, "yes_ask") is None


def test_model_probability_sane():
    assert abs(D.p_above(100, 100, 0.6, 1e-6) - 0.5) < 0.01
    assert D.p_above(110, 100, 0.6, 1 / 365) > 0.9
    m = mk("A", 100_000, 0.5, 0.5)
    p = D.model_p(m, 100_000, 0.6, NOW)
    assert 0.45 < p < 0.5


def test_pick_needs_edge_skips_longshots_one_per_event():
    spot, sg = 100_000, 0.5
    ms = [mk("deep_itm_cheap", 90_000, 0.60, 0.42),       # модель ~1.0 против 0.60 → перевес
          mk("same_event_less", 95_000, 0.70, 0.32),
          mk("longshot", 120_000, 0.03, 0.98, ev="E2"),   # дешёвая лотерея и «почти наверняка» — нет
          mk("fair", 100_000, 0.49, 0.53, ev="E3")]        # без перевеса — нет
    got = D.pick(ms, spot, sg, NOW)
    assert [g["ticker"] for g in got] == ["deep_itm_cheap"] and got[0]["side"] == "yes"


def test_kelly_caps_and_rejects_negative():
    assert D.kelly_qty(2000, 0.5, 0.55, 20) == 0
    q = D.kelly_qty(2000, 0.95, 0.60, 20)
    assert 1 <= q <= 20 // 0.62


class K:
    def __init__(self, markets):
        self.ms = markets
        self.result = {}

    def markets(self, series, status="open", pages=5):
        return self.ms if series == "KXBTCD" else []

    def market(self, tk):
        m = next(m for m in self.ms if m["ticker"] == tk)
        return dict(m, result=self.result.get(tk, ""))

    def series_list(self, category="Crypto"):
        return getattr(self, "sl", [])


class A:
    def __init__(self):
        self.orders = []

    def listed(self, ev):
        return set()

    def order(self, sym, outcome, side, qty, limit, wait_s=0):
        self.orders.append((sym, outcome, side, qty, limit))
        return qty, limit


def test_desk_enters_settles_and_calibrates(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENTS_SERIES", "KXBTCD:BTC")
    closes = [100_000 * (1 + 0.003 * ((-1) ** i)) for i in range(200)]
    k, a = K([mk("deep_itm_cheap", 90_000, 0.60, 0.42)]), A()
    d = D.EventsDesk(tmp_path, k, a, lambda c: closes)
    d.step(NOW)
    assert a.orders and a.orders[0][:3] == ("deep_itm_cheap", "yes", "buy")
    assert d.open_cost() <= d.capital * 0.01 + 1
    d.step(NOW + 60)                                      # то же событие — второй раз не входим
    assert len([o for o in a.orders if o[2] == "buy"]) == 1
    k.result["deep_itm_cheap"] = "yes"
    d.step(NOW + 11 * 3600)
    s = json.loads((tmp_path / "events.json").read_text())
    assert s["open"] == 0 and s["realized"] > 0 and s["calibration"]["n"] == 1


def test_capsule_pause_on_drawdown(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENTS_SERIES", "KXBTCD:BTC")
    d = D.EventsDesk(tmp_path, K([]), A(), lambda c: [])
    d.st["realized"] = -500
    d.step(NOW)
    assert "−20%" in d.st["paused"]


def test_evening_text_reads_file_only(tmp_path):
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "events.json").write_text(json.dumps(
        {"equity": 2010, "capital": 2000, "realized": 10, "fees": 0.4, "open": 1, "open_cost": 15,
         "calibration": {"n": 3, "brier": 0.1, "brier_market": 0.2, "hit": 0.67}}))
    t = D.evening_text(tmp_path)
    assert "Капсула событий" in t and "Brier 0.1" in t
    assert D.evening_text(tmp_path / "nope") == ""


def test_service_unit_is_isolated():
    txt = open("deploy/tradebot-events.service").read()
    assert "MemoryMax=" in txt and "User=bot" in txt
    assert time.time() > 0


def test_series_discovery_only_price_at_expiry():
    assert D.coin_of_series("Solana price today at 5pm EDT?") == "SOL"
    assert D.coin_of_series("XRP price range on Dec 5?") == "XRP"
    assert D.coin_of_series("Bitcoin price above or below at 5pm?") == "BTC"     # «below» не путаем с «low»
    for t in ("Bitcoin daily high price", "Will Ethereum reach price 5000", "Solana ETF approval price",
              "Bitcoin dominance", "Dogecoin up or down price in 15 min", "Bitcoin price hits by end of month",
              "Highest Bitcoin price this week"):
        assert D.coin_of_series(t) == "", t
    assert D.coin_of_series("Bitcoin price by date?", "KXBTCHITBY") == ""        # живой случай 05.12: касание


def test_discovered_type_half_size_and_coin_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENTS_SERIES", "KXBTCD:BTC")
    closes = [100_000 * (1 + 0.003 * ((-1) ** i)) for i in range(200)]
    k, a = K([]), A()
    k.sl = [{"ticker": "KXSOLD", "title": "Solana price today?"}, {"ticker": "KXBTCMAX", "title": "Bitcoin max price"}]
    d = D.EventsDesk(tmp_path, k, a, lambda c: closes)
    d.discover(NOW)
    assert d.st["found"] == {"KXSOLD": "SOL"}
    assert ("KXSOLD", "SOL") in d.series and d.type_mult("KXSOLD") == 0.5 and d.type_mult("KXBTCD") == 1.0
    # на монету не больше EVENTS_COIN_CAP капсулы деньгами, а не «3 события»
    k.ms = [mk(f"m{i}", 90_000, 0.60, 0.42, ev=f"KXBTCD-E{i}") for i in range(40)]
    d.step(NOW)
    buys = [o for o in a.orders if o[2] == "buy"]
    assert len(buys) > 3 and d.open_cost() <= d.capital * d.coin_cap + 1
    assert d.st["bets_day"] == len(buys)


def test_reentry_needs_double_fee_and_half_size(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENTS_SERIES", "KXBTCD:BTC")
    closes = [100_000 * (1 + 0.003 * ((-1) ** i)) for i in range(200)]
    k, a = K([mk("x", 90_000, 0.60, 0.42)]), A()
    d = D.EventsDesk(tmp_path, k, a, lambda c: closes)
    d.st["exited"] = {"KXBTCD-E1": NOW - 60}
    d.st["day"] = time.strftime("%Y-%m-%d", time.gmtime(NOW))
    d.step(NOW)
    q_re = a.orders[0][3]
    d2 = D.EventsDesk(tmp_path / "b", K([mk("x", 90_000, 0.60, 0.42)]), A(), lambda c: closes)
    d2.step(NOW)
    assert q_re <= d2.a.orders[0][3] // 2 + 1                 # перевес большой — вход есть, но вдвое меньше


def test_diag_explains_bets_per_type(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENTS_SERIES", "KXBTCD:BTC")
    closes = [100_000 * (1 + 0.003 * ((-1) ** i)) for i in range(200)]
    d = D.EventsDesk(tmp_path, K([mk("x", 90_000, 0.60, 0.42)]), A(), lambda c: closes)
    d.step(NOW)
    g = d.summary()["diag"]["KXBTCD"]
    assert g["edge"] >= 1 and g["bets"] == 1 and g["no_price"] == 0


def test_units_mismatch_gives_no_bets():
    """Страйки в других единицах (SHIB за 1 млн) — ложный перевес; серия пропускается целиком."""
    ms = [mk("s1", 9.0, 0.30, 0.72, ev="KXSHIBD-E1")]          # страйк 9 при цене 0,00001
    assert D.pick(ms, 0.00001, 0.8, NOW) == []
    assert D.units_ok([mk("b", 90_000, 0.6, 0.42)], 100_000)


def test_edge_threshold_lowers_only_for_proven_type(tmp_path, monkeypatch):
    monkeypatch.setenv("EVENTS_SERIES", "KXBTCD:BTC")
    d = D.EventsDesk(tmp_path, K([]), A(), lambda c: [])
    assert d.edge_min("KXBTCD") == D.EDGE_MIN
    for i in range(D.TYPE_MIN_N):
        d._csv("calib.csv", {"time": i, "ticker": f"KXBTCD-E{i}", "p": 0.9, "px": 0.7, "won": 1})
    assert d.edge_min("KXBTCD") == D.EDGE_PROVEN
    for i in range(D.TYPE_MIN_N):
        d._csv("calib.csv", {"time": i, "ticker": f"KXETHD-E{i}", "p": 0.9, "px": 0.7, "won": 0})
    assert d.edge_min("KXETHD") == D.EDGE_MIN
