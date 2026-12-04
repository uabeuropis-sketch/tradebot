"""Риск-офис: ширина стопов и доля издержек в риске (stopcheck.py, 04.12)."""
import csv
from datetime import datetime, timedelta, timezone

from tradebot.crypto import advisor, drills, stopcheck
from tradebot.crypto.market import Bar
from tradebot.crypto.riskoffice import RiskOffice


def _open(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout"))
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill(bot.name, coin, 100 / px, px, True, "тест: вход")
    return e, bot, coin, px


def test_day_range_from_hourly_bars():
    bars = [Bar(i * 3600, 100, 101, 99, 100) for i in range(24 * 8)]
    assert abs(stopcheck.day_range(bars) - 0.02) < 1e-9
    assert stopcheck.day_range(bars[:10]) == 0.0


def test_positions_measure_stop_and_cost(tmp_path):
    e, bot, coin, px = _open(tmp_path)
    rep = stopcheck.report(e, tmp_path)
    row = next(x for x in rep["positions"] if x["coin"] == coin and x["bot"] == bot.name)
    assert row["dist"] > 0 and abs(row["cost_share"] - stopcheck.COST_RT / row["dist"]) < 1e-3
    assert rep["n"] >= 1 and rep["median_dist"] is not None
    assert stopcheck.brief(rep).startswith("📏 Стопы и издержки")


def test_warnings_on_narrow_stops_costs_and_noise():
    rep = {"n": 3, "median_in_day": 0.6, "median_cost_share": 0.15,
           "noise": {"n": 10, "stops": 6, "early": 4, "share": 0.67}}
    w = stopcheck.warnings(rep)
    assert len(w) == 3 and "узкие" in w[0] and "издержки" in w[1] and "шумом" not in w[1] and "4 из 6" in w[2]
    assert stopcheck.warnings({"n": 3, "median_in_day": 1.5, "median_cost_share": 0.03,
                               "noise": {"stops": 2, "early": 2, "share": 1.0}}) == []


def test_noise_hits_counts_early_stops(tmp_path):
    d = tmp_path / "tradedb"
    d.mkdir()
    now = datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc)
    rows = [("1", 2, "золотой стоп мозга"), ("2", 30, "trend stop"), ("3", 1, "trend reversal"),
            ("4", 3, "СТОП 4%")]
    with (d / "index.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "close_utc", "hold_h", "reason_out"])
        for i, h, why in rows:
            w.writerow([i, (now - timedelta(hours=5)).isoformat(), h, why])
        w.writerow(["5", (now - timedelta(days=5)).isoformat(), 1, "стоп"])
    nz = stopcheck.noise_hits(tmp_path, now)
    assert nz == {"n": 4, "stops": 3, "early": 2, "share": 0.67}


def test_riskoffice_writes_stopcheck_and_advisor_sees_stop(tmp_path):
    e, bot, coin, px = _open(tmp_path)
    ro = RiskOffice(tmp_path)
    e.riskoffice = ro
    ro.tick([(e, "основной")], now=e.now or 1e9, every=0)
    assert (tmp_path / "stopcheck.json").exists() and ro.stops.get("n", 0) >= 1
    rep = advisor.risk_report(e, bot.name, coin, 1, 50 / px, px, scen=False)
    assert rep.get("stop_dist", 0) > 0 and "издержки" in advisor.risk_text(rep)
