"""03.12 (план «До фондов», В-3…В-6, Е-1): разбор ответов источников без сети и сборка признаков."""
import json

from tradebot.crypto import altdata, staff

FARSIDE = """<table><tr><th>Date</th><th>IBIT</th><th>Total</th></tr>
<tr><td>01 Dec 2026</td><td>120.5</td><td>150.0</td></tr>
<tr><td>02 Dec 2026</td><td>(80.0)</td><td>(95.4)</td></tr>
<tr><td>03 Dec 2026</td><td>-</td><td>-</td></tr>
<tr><td>Total</td><td>1,000</td><td>2,000</td></tr></table>"""


def test_parse_farside_outflow_in_brackets_and_pending_day_skipped():
    rows = altdata.parse_farside(FARSIDE)
    assert [r["day"] for r in rows] == ["2026-12-01", "2026-12-02"]
    assert rows[-1]["total"] == -95.4


def test_okx_liquidations_split_long_short_and_window():
    payload = {"code": "0", "data": [{"details": [
        {"posSide": "long", "side": "sell", "sz": "10", "bkPx": "100000", "ts": "2000000"},
        {"posSide": "short", "side": "buy", "sz": "2", "bkPx": "100000", "ts": "2000000"},
        {"posSide": "long", "side": "sell", "sz": "99", "bkPx": "100000", "ts": "10"}]}]}
    r = altdata.parse_okx_liq(payload, 0.01, 1_000_000)
    assert r["long"] == 10000.0 and r["short"] == 2000.0 and r["n"] == 2


def test_bybit_ratio_oi_yahoo_fred_and_positions():
    assert altdata.parse_bybit_ratio({"result": {"list": [{"buyRatio": "0.71", "sellRatio": "0.29"}]}}) == 0.71
    oi = {"result": {"list": [{"openInterest": "110"}] + [{"openInterest": "100"}] * 24}}
    assert abs(altdata.parse_bybit_oi(oi) - 0.1) < 1e-9
    y = {"chart": {"result": [{"meta": {"regularMarketPrice": 101.0},
                               "indicators": {"quote": [{"close": [99.0, 100.0, 101.0]}]}}]}}
    assert altdata.parse_yahoo(y) == {"value": 101.0, "chg_1d": 0.01}
    d = 86400                                            # 03.12: последний день дважды (итоговая и живая свеча)
    y2 = {"chart": {"result": [{"meta": {"regularMarketPrice": 101.0, "gmtoffset": 0},
                                "timestamp": [10 * d, 11 * d, 12 * d + 3600, 12 * d + 7200],
                                "indicators": {"quote": [{"close": [99.0, 100.0, 101.0, 101.0]}]}}]}}
    assert altdata.parse_yahoo(y2) == {"value": 101.0, "chg_1d": 0.01}
    assert altdata.parse_fred("d,DGS10\n2026-12-01,4.0\n2026-12-02,.\n2026-12-03,4.2\n")["value"] == 4.2
    pos = altdata.parse_positions({"assetPositions": [{"position": {"coin": "kPEPE", "szi": "-5", "positionValue": "2000000"}},
                                                      {"position": {"coin": "BTC", "szi": "1", "positionValue": "3000000"}}]})
    agg = altdata.aggregate([pos, pos, pos])
    assert agg["BTC"]["net_usd"] == 9_000_000 and agg["PEPE"]["bias"] == -1.0


def test_advisory_votes_and_feature_cols():
    alt = {"etf": {"btc": {"day": "2026-12-02", "flow": -95.4, "sum5": -600.0, "streak": -2}},
           "liq": {"BTC": {"long": 3e6, "short": 2e5, "n": 40, "full": True}},
           "pos": {"BTC": {"long_ratio": 0.7, "oi_chg_24h": 0.05}},
           "wallets": {"by_coin": {"BTC": {"net_usd": -5e6, "long": 1, "short": 5, "bias": -0.67}}},
           "macro": {"dxy": {"value": 104.2, "chg_1d": 0.003}}, "event": {"hours": 12.5, "name": "CPI"}}
    vs = dict((d, v) for d, v, _ in altdata.advisory_votes(alt, "BTC", 1))
    assert vs == {"кошельки лучших": -1, "деривативы": -1, "потоки ETF": -1}
    vs = dict((d, v) for d, v, _ in altdata.advisory_votes(alt, "BTC", -1))
    assert vs["кошельки лучших"] == 1
    row = altdata.feature_cols(alt, "BTC")
    assert row["etf_flow_btc"] == -95.4 and row["liq_long"] == 3000000 and row["dxy"] == 104.2 and row["event_h"] == 12.5
    assert set(altdata.ALT_COLS) <= set(row)
    assert "ETF BTC" in altdata.text(alt)


def test_check_and_snapshot_writes_file(tmp_path, monkeypatch):
    for name in ("etf_flows", "macro"):
        monkeypatch.setattr(altdata, name, lambda session=None: {"btc": {"day": "d", "flow": 1, "sum5": 1, "streak": 1}})
    monkeypatch.setattr(altdata, "okx_liquidations", lambda c, s=None, n=None: {"long": 1.0, "short": 2.0, "n": 1})
    monkeypatch.setattr(altdata, "bybit_positioning", lambda c, s=None: {"long_ratio": 0.5, "oi_chg_24h": 0.0})
    monkeypatch.setattr(altdata, "wallets_hourly", lambda sd, s=None: {})
    altdata.snapshot(tmp_path, ["SOL"])
    d = json.loads((tmp_path / "altdata.json").read_text())
    assert d["liq"]["BTC"]["short"] == 2.0 and "SOL" in d["pos"]
    ck = altdata.check(tmp_path)
    assert ck["ok"] and "кошельки" in ck["detail"]          # один раздел может лежать — видно в detail


def test_features_header_migrates_to_new_columns(tmp_path):
    from tradebot.crypto import insight
    p = tmp_path / "features.csv"
    p.write_text("time_utc,coin,close\n2026-12-01 00:00,BTC,100\n")
    insight.log_features(tmp_path, [{"time_utc": "2026-12-01 01:00", "coin": "BTC", "close": 101, "dxy": 104.0}])
    lines = p.read_text().splitlines()
    assert lines[0].split(",") == insight.FEATURE_COLS and len(lines) == 3
    import csv
    rows = list(csv.DictReader(p.open()))
    assert rows[0]["close"] == "100" and rows[1]["dxy"] == "104.0"


def test_execution_quality_per_fill(tmp_path):
    f = {"bot": "grid", "coin": "SOL", "qty": 1.0, "price": 100.1, "decided": 100.0, "fee": 0.04, "maker": False}
    staff.log_execq(tmp_path, "1", "2026-12-03T10:00:00+00:00", f)
    staff.log_execq(tmp_path, "2", "2026-12-03T10:01:00+00:00", dict(f, qty=-1.0, price=101.0, decided=101.0, maker=True))
    q = staff.execq(tmp_path, now=1796342400)["основной"]
    assert q["fills"] == 2 and 0.45 < q["maker_share"] < 0.55 and q["slip_bps"] > 0
    assert q["bots"]["grid"]["fills"] == 2
