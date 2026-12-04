"""Риск-офис: весь портфель сразу (29.11.2026)."""
from tradebot.crypto import braindb, riskoffice
from tradebot.crypto.market import Bar
from tests.test_tradedb import _eng


def test_beta_and_stress(tmp_path, monkeypatch):
    monkeypatch.setenv("BETA_CAP", "off")      # тест замера; потолок беты 30% (factor.room) урезал бы лонг до $1500
    e, t0 = _eng(tmp_path)
    n = len(e.hist["BTC"])
    e.hist["BTC"] = [Bar(t0 + i * 3600, 1, 1, 1, 100 * (1.01 if i % 2 else 0.99)) for i in range(n)]
    e.hist["SOL"] = [Bar(t0 + i * 3600, 1, 1, 1, 50 * (1.02 if i % 2 else 0.98)) for i in range(n)]
    assert abs(riskoffice.beta(e.hist["SOL"], e.hist["BTC"]) - 2.0) < 0.05
    e.prices.update({"SOL": 50.0, "BTC": 100.0})
    e.account.fill("grid", "SOL", 40, 50.0, True, "вход")             # лонг $2000 с бетой 2
    s = riskoffice.snapshot(e, "основной")
    assert s["n_long"] == 1 and s["long_usd"] == 2000
    assert abs(s["stress_down_pct"] * s["equity"] + 400) < 5           # BTC −10% → SOL −20% → −$400
    assert s["stress_up_pct"] > 0


def test_tick_alerts_once(tmp_path):
    e, t0 = _eng(tmp_path)
    for i, c in enumerate(["SOL", "BTC"]):
        e.prices[c] = e.hist[c][-1].close
    eq = e.account.equity(e.prices)
    g, e.account.gate = e.account.gate, None   # проверяем риск-офис на крупной позиции: мозг (Т-3 «не догонять») её бы урезал
    e.account.fill("trend", "BTC", eq * 0.6 / e.prices["BTC"], e.prices["BTC"], True, "вход")
    e.account.gate = g
    ro = riskoffice.RiskOffice(tmp_path)
    msg = ro.tick([(e, "основной"), (None, "арена")], 10_000)
    assert msg and "больше дневного лимита" in msg
    assert ro.tick([(e, "основной")], 10_000 + 3600) is None          # та же беда — без повтора
    assert "Риск-офис" in ro.status()
    assert braindb.build(tmp_path)["risk"] == 2
    rep = riskoffice.council_report(tmp_path)
    assert rep["основной"]["hours"] == 2 and rep["основной"]["worst_stress"] < -0.03


def test_training_fills_after_24h(tmp_path):
    e, t0 = _eng(tmp_path)
    for c in ("SOL", "BTC"):
        e.prices[c] = e.hist[c][-1].close
    eq = e.account.equity(e.prices)
    g, e.account.gate = e.account.gate, None   # проверяем риск-офис на крупной позиции: мозг (Т-3 «не догонять») её бы урезал
    e.account.fill("trend", "BTC", eq * 0.6 / e.prices["BTC"], e.prices["BTC"], True, "вход")
    e.account.gate = g
    ro = riskoffice.RiskOffice(tmp_path)
    t = 1_764_000_000
    for h in range(26):
        ro.tick([(e, "основной")], t + h * 3600)
    tr = riskoffice.track_record(tmp_path)
    assert tr["основной"]["n"] >= 1
    assert "проверка тревог" in riskoffice.council_report(tmp_path)["основной"]
    assert "задним числом" in ro.status()
