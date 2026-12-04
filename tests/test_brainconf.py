"""04.12: уверенность мозга для riskdial — живое доказательство, доводы отца, proven."""
from types import SimpleNamespace as NS

from tradebot.crypto import brainconf, riskdial


def test_registered_by_engine(tmp_path):
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    assert riskdial.BRAIN_CONF and riskdial.BRAIN_CONF[0] is brainconf.conf


def test_conf_by_live_evidence(monkeypatch):
    from tradebot.kb import live as kblive
    from tradebot.crypto import toolkit, pessimist
    monkeypatch.setattr(kblive, "strategy_of", lambda b, ids=None: "trend_tsmom")
    monkeypatch.setattr(toolkit, "regime", lambda e: "down")
    monkeypatch.setattr(pessimist, "objections", lambda *a: [("поздно: вход на 90%", 1)])
    lv = {"strategies": {"trend_tsmom": {"by": {"down": {"n": 40, "wins": 31, "pnl": 120.0, "gw": 300, "gl": 180,
                                                          "pf": 1.67, "verdict": "работает"}}}}}
    e = NS(now=3600, account=NS(sleeves={}), prices={}, brain=None)
    e._bconf_live = (1, lv)
    r = brainconf.conf(e, "trend", "SOL", -1)
    assert r["conf"] == 1.5 and r["proven"] and r["objections"] == 1 and "отец" in r["why"]
    lv["strategies"]["trend_tsmom"]["by"]["down"].update(pnl=-200.0, gw=100, gl=300, verdict="не работает")
    r = brainconf.conf(e, "trend", "SOL", -1)
    assert r["conf"] == 0.5 and not r["proven"]


def test_unproven_is_neutral(monkeypatch):
    from tradebot.kb import live as kblive
    from tradebot.crypto import toolkit, pessimist
    monkeypatch.setattr(kblive, "strategy_of", lambda b, ids=None: "trend_tsmom")
    monkeypatch.setattr(toolkit, "regime", lambda e: "down")
    monkeypatch.setattr(pessimist, "objections", lambda *a: [])
    e = NS(now=3600, account=NS(sleeves={}), prices={}, brain=None)
    e._bconf_live = (1, {})
    r = brainconf.conf(e, "trend", "SOL", -1)
    assert r["conf"] == 1.0 and not r["proven"] and r["objections"] == 0
