"""03.12: цены по WebSocket — свечи из сделок, покрытие минут, запасной REST, сверка в режиме shadow."""
import json

from tradebot.crypto import market, ws_prices
from tradebot.crypto.market import Bar

T0 = 1_796_270_400                      # ровно начало минуты UTC


def iso(t: float) -> str:
    import time as _t
    whole = int(t)
    return _t.strftime("%Y-%m-%dT%H:%M:%S", _t.gmtime(whole)) + f".{int(round((t - whole) * 1e6)):06d}123Z"


def trades(seq, *rows):
    return json.dumps({"channel": "market_trades", "sequence_num": seq, "events": [{"type": "update", "trades": [
        {"trade_id": str(i), "product_id": f"{c}-USD", "price": str(p), "size": "1", "side": "BUY", "time": iso(t)}
        for i, (c, p, t) in enumerate(rows)]}]})


def hb(seq):
    return json.dumps({"channel": "heartbeats", "sequence_num": seq, "events": [{"heartbeat_counter": seq}]})


def test_parse_time_any_fraction_and_zone():
    assert ws_prices.parse_time("2026-12-03T04:00:00Z") == T0
    assert abs(ws_prices.parse_time("2026-12-03T04:00:00.123456789Z") - (T0 + 0.123456789)) < 1e-6
    assert ws_prices.parse_time("2026-12-03T07:00:00+03:00") == T0


def _ws():
    w = ws_prices.WsBars(["SOL", "ETH"], start=False)
    w.feed(hb(1), T0 - 5)                                           # связь живая до начала минуты
    return w


def test_bars_from_trades_ohlc_and_coverage():
    w = _ws()
    w.feed(trades(2, ("SOL", 100, T0 + 1), ("SOL", 103, T0 + 20), ("SOL", 99, T0 + 40), ("SOL", 101, T0 + 59.9)), T0 + 60)
    w.feed(hb(3), T0 + 61)
    assert w.closed("SOL", T0 - 60, T0 + 61) is None                # пауза на поздние сделки ещё не прошла
    got = w.closed("SOL", T0 - 60, T0 + 62.5)
    assert got == [Bar(T0, 100, 103, 99, 101)]
    assert w.closed("ETH", T0 - 60, T0 + 62.5) == []                # сделок нет — пустая минута, как у Coinbase


def test_gap_in_sequence_or_late_connect_falls_back_to_rest():
    w = ws_prices.WsBars(["SOL"], start=False)
    w.feed(hb(1), T0 + 10)                                          # подключились посреди минуты — минута не наша
    assert w.closed("SOL", T0 - 60, T0 + 63) is None
    w2 = _ws()
    w2.feed(hb(5), T0 + 30)                                         # пропуск номеров — покрытие сначала
    assert w2.closed("SOL", T0 - 60, T0 + 63) is None


def test_on_mode_uses_ws_and_rest_only_for_uncovered(monkeypatch):
    monkeypatch.setenv("WS_PRICES", "on")
    w = _ws()
    w.feed(trades(2, ("SOL", 100, T0 + 1)), T0 + 30)
    w.feed(hb(3), T0 + 62)
    asked = []

    def rest(c):
        asked.append(c)
        return [Bar(T0, 1, 1, 1, 1)]
    last = {"SOL": T0 - 60, "BTC": T0 - 60}
    w.coins.append("BTC")
    w.up_since = T0 - 5
    got = market._with_ws(["SOL", "BTC"], last, 1, T0 + 63, None, ws=w, rest=rest, clock=lambda: T0 + 63)
    assert got["SOL"] == [Bar(T0, 100, 100, 100, 100)] and got["BTC"] == []
    assert asked == [] and w.used["ws"] == 2
    w.up_since = None                                               # связь упала — всё по REST
    got = market._with_ws(["SOL"], last, 1, T0 + 63, None, ws=w, rest=rest, clock=lambda: T0 + 63)
    assert asked == ["SOL"] and got["SOL"] == [Bar(T0, 1, 1, 1, 1)]


def test_shadow_mode_trades_by_rest_and_compares(monkeypatch):
    monkeypatch.setenv("WS_PRICES", "shadow")
    w = _ws()
    w.feed(trades(2, ("SOL", 100, T0 + 1), ("SOL", 102, T0 + 50)), T0 + 55)
    w.feed(hb(3), T0 + 62)
    last = {"SOL": T0 - 60, "ETH": T0 - 60}
    rest = {"SOL": [Bar(T0, 100, 102, 100, 102)], "ETH": [Bar(T0, 5, 5, 5, 5)]}
    got = market._with_ws(["SOL", "ETH"], last, 1, T0 + 63, None, ws=w, rest=lambda c: rest[c], clock=lambda: T0 + 63)
    assert got == rest                                              # торговля по REST
    s = w.stats(T0 + 63)
    assert s["cmp"] == {"ok": 1, "missing": 1} and s["match"] == 0.5 and s["mode"] == "shadow"
    w.compare("SOL", [Bar(T0, 100, 103, 100, 102)], T0 + 64)       # REST видит хай выше — расхождение по h
    s = w.stats(T0 + 64)
    assert s["fields"] == {"h": 1} and s["age_diff_med"] == 4.0 and s["last_diffs"][0][0] == "SOL"


def test_off_in_tests_and_by_flag(monkeypatch):
    assert ws_prices.get(["SOL"]) is None                           # под pytest поток не стартует
    monkeypatch.setenv("WS_PRICES", "off")
    assert ws_prices.mode() == "off"


def test_usdc_trades_ignored_and_ties_ordered_by_trade_id():
    w = _ws()
    raw = json.dumps({"channel": "market_trades", "sequence_num": 2, "events": [{"type": "update", "trades": [
        {"trade_id": "11", "product_id": "SOL-USD", "price": "101", "size": "1", "side": "BUY", "time": iso(T0 + 59)},
        {"trade_id": "10", "product_id": "SOL-USD", "price": "100", "size": "1", "side": "BUY", "time": iso(T0 + 59)},
        {"trade_id": "7", "product_id": "SOL-USDC", "price": "120", "size": "1", "side": "BUY", "time": iso(T0 + 30)},
    ]}]})
    w.feed(raw, T0 + 60)
    w.feed(hb(3), T0 + 62)
    assert w.closed("SOL", T0 - 60, T0 + 63) == [Bar(T0, 100, 101, 100, 101)]   # без USDC; закрытие — сделка №11
    assert w.stats(T0 + 63)["other"] == {"SOL-USDC": 1}
