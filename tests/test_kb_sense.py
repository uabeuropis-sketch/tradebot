"""Органы чувств мозга (04.12): полки, которые раньше не узнавались, узнаются по данным, календарю и метке."""
import time
import types

import tradebot.kb as kb
from tradebot.kb import sense
from tradebot.crypto.market import Bar


def _ids(f):
    return {h["id"] for h in kb.detect_features(f, n=40)}


def test_coverage_grew_from_42():
    c = sense.coverage()
    assert c["auto"] >= 70, c
    assert len(c["only_tag"]) <= 15


def test_numbers_to_shelves():
    f = {"hour": 12, "wday": 2, "fng": 8, "oi_chg_24h": 0.12, "ret24": 0.005, "basis_ann": 0.3, "vix": 34,
         "vix_chg": 0.25, "spx_chg": -0.035, "etf_flow": -800, "etf_sum5": -2000}
    ids = _ids(f)
    for s in ("fear_extreme", "oi_build_up", "basis_wide", "stocks_vix_spike", "risk_off_macro", "etf_flows_big"):
        assert s in ids, (s, ids)
    assert "deleveraging" in _ids({"oi_chg_24h": -0.2, "ret24": -0.05})
    assert "basis_negative" in _ids({"basis_ann": -0.02})


def test_calendar_words_and_tags(tmp_path):
    now = 1796200000
    assert "token_unlock" in _ids({"now": now, "ev_names": ["Разблокировка ARB 1,1 млрд"]})
    assert "regulation" in _ids({"now": now, "ev_names": ["SEC: решение по делу"]})
    msg = sense.add_tag(tmp_path, "hack_exchange", 12, "взлом биржи X", now=now)
    assert "Взлом" in msg or "взлом" in msg
    tg = sense.tags(tmp_path, now + 3600)
    assert tg and tg[0]["shelf"] == "hack_exchange"
    assert "hack_exchange" in _ids({"now": now, "tags": tg})
    assert sense.tags(tmp_path, now + 13 * 3600) == []          # срок вышел
    assert "нет в базе" in sense.add_tag(tmp_path, "nope", 1, "x", now=now)


def _bars(closes, t0=1796000000):
    return [Bar(t0 + i * 3600, c, c * 1.002, c * 0.998, c) for i, c in enumerate(closes)]


def test_price_shapes_overextended_and_crash():
    n = 300
    btc = [100.0] * n
    alt = [10.0 * (1 + 0.001 * ((i % 7) - 3)) for i in range(n - 6)] + [10.0, 9.5, 9.0, 8.5, 8.0, 7.8]
    e = types.SimpleNamespace(hist={"BTC": _bars(btc), "AAA": _bars(alt)}, now=1796000000 + n * 3600)
    f = {}
    sense.features(e, f, e.now)
    assert f.get("coin_crash") and "AAA" in f["coin_crash"][0]
    assert f.get("overextended")
    ids = _ids(dict(f, hour=12, wday=2))
    assert "coin_leverage_crash" in ids and "overextended" in ids


def test_detect_stays_fast_and_safe():
    e = types.SimpleNamespace(hist={}, now=time.time(), cfg=types.SimpleNamespace(state_dir=None))
    assert kb.detect(e) is not None
