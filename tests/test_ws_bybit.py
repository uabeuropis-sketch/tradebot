"""03.12: цены по WebSocket Bybit — закрытые минуты kline.1 (confirm), множитель 1000PEPE, тень-сверка."""
import json

from tradebot.crypto import market, ws_bybit
from tradebot.crypto.market import Bar

T0 = 1_796_270_400


def kline(sym, t, o, h, l, c, confirm=True):
    return json.dumps({"topic": f"kline.1.{sym}", "type": "snapshot", "ts": (t + 60) * 1000, "data": [
        {"start": t * 1000, "end": t * 1000 + 59999, "interval": "1", "open": str(o), "high": str(h), "low": str(l),
         "close": str(c), "volume": "1", "turnover": "1", "confirm": confirm, "timestamp": (t + 60) * 1000}]})


def _ws():
    syms = ws_bybit.resolve(["SOL", "PEPE", "XYZ"], {"SOLUSDT", "1000PEPEUSDT", "BTCUSDT"})
    assert syms == {"SOL": ("SOLUSDT", 1.0), "PEPE": ("1000PEPEUSDT", 1000.0)}
    w = ws_bybit.BybitWsBars(["SOL", "PEPE", "XYZ"], start=False, symbols=syms)
    w.feed(json.dumps({"success": True, "op": "subscribe"}), T0 - 5)
    return w


def test_only_confirmed_minutes_and_multiplier():
    w = _ws()
    w.feed(kline("SOLUSDT", T0, 100, 103, 99, 101, confirm=False), T0 + 30)
    assert w.bars == {}
    w.feed(kline("SOLUSDT", T0, 100, 103, 99, 101), T0 + 60.4)
    w.feed(kline("1000PEPEUSDT", T0, 0.01, 0.012, 0.009, 0.011), T0 + 61)
    assert w.bars["SOL"][T0] == [100, 103, 99, 101]
    assert abs(w.bars["PEPE"][T0][3] - 0.000011) < 1e-12
    s = w.stats(T0 + 62)
    assert s["lag_med"] in (0.4, 1.0) and s["no_symbol"] == ["XYZ"] and s["up"]


def test_shadow_compare_cover_and_close_diff():
    w = _ws()
    w.feed(kline("SOLUSDT", T0, 100, 103, 99, 101), T0 + 60.5)
    w.compare("SOL", [Bar(T0, 100, 103, 99, 101.05), Bar(T0 + 60, 1, 1, 1, 1)], T0 + 125)
    w.compare("XYZ", [Bar(T0, 1, 1, 1, 1)], T0 + 125)
    s = w.stats(T0 + 125)
    assert s["cmp"] == {"ok": 1, "missing": 1, "nosym": 1} and s["cover"] == 0.5
    w.feed(kline("SOLUSDT", T0 + 60, 1, 1, 1, 1.2), T0 + 121)
    w.compare("SOL", [Bar(T0 + 60, 1, 1, 1, 1)], T0 + 125)
    s = w.stats(T0 + 126)
    assert s["cmp"]["far"] == 1 and s["last_diffs"][0][:2] == ["SOL", T0 + 60]


def test_shadow_hook_never_breaks_trading():
    class Bad:
        def compare(self, *a):
            raise RuntimeError("boom")
    market._bybit_shadow(["SOL"], {"SOL": [Bar(T0, 1, 1, 1, 1)]}, ws=Bad())     # без исключения
    assert ws_bybit.get(["SOL"]) is None                                         # под pytest поток не стартует


def test_closed_all_minutes_or_none():
    w = _ws()
    w.feed(kline("SOLUSDT", T0, 100, 103, 99, 101), T0 + 60.5)
    assert w.closed("SOL", T0 - 60, T0 + 61) == [Bar(T0, 100, 103, 99, 101)]
    assert w.closed("SOL", T0 - 60, T0 + 121) is None                   # минуты T0+60 ещё нет — REST
    w.feed(kline("SOLUSDT", T0 + 60, 101, 102, 100, 102), T0 + 120.3)
    assert len(w.closed("SOL", T0 - 60, T0 + 121)) == 2
    assert w.closed("SOL", T0 - 60, T0 + 200) is None                   # поток молчит >30 с — не верим
    assert w.closed("XYZ", T0 - 60, T0 + 121) is None
