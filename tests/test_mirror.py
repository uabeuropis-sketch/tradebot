"""Зеркало сделок на демо Binance (02.12): ноги ордеров, символы, метки, округление и только демо-адреса."""
from tradebot.crypto import mirror


def test_legs_open_add_reduce_flip():
    assert mirror.legs({"qty": 2, "before_qty": 0, "after_qty": 2}) == [("BUY", "LONG", 2)]
    assert mirror.legs({"qty": -1, "before_qty": 2, "after_qty": 1}) == [("SELL", "LONG", 1)]
    assert mirror.legs({"qty": -3, "before_qty": 0, "after_qty": -3}) == [("SELL", "SHORT", 3)]
    assert mirror.legs({"qty": 3, "before_qty": -3, "after_qty": 0}) == [("BUY", "SHORT", 3)]
    assert mirror.legs({"qty": -5, "before_qty": 2, "after_qty": -3}) == [("SELL", "LONG", 2), ("SELL", "SHORT", 3)]


def test_symbols_and_tag():
    assert mirror.symbol_of("PEPE") == ("1000PEPEUSDT", 1000.0)
    assert mirror.symbol_of("SOL") == ("SOLUSDT", 1.0)
    cid = mirror.client_id("ladder", "698", "DOGE")
    assert cid == "mrc-ladder-698-DOGE" and len(mirror.client_id("x" * 40, "1", "SOL")) <= 36


class _Resp:
    def __init__(self, code=200, data=None):
        self.status_code, self._d = code, data or {}

    def json(self):
        return self._d


class _Http:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, timeout=None):
        self.calls.append(url)
        return _Resp()


def test_order_rounds_and_carries_rest(tmp_path):
    h = _Http()
    m = mirror.Mirror(tmp_path, "k", "s", "https://demo-fapi.binance.com", session=h)
    m.base = m.bases[0]
    m.rules["SOLUSDT"] = {"step": 0.01, "min_qty": 0.01, "min_usd": 5}
    m._order("SOLUSDT", "BUY", "LONG", 0.05, 70, "t1")          # $3.5 < $5 — копим
    assert not h.calls and m.stat["skipped"] == 1
    m._order("SOLUSDT", "BUY", "LONG", 0.057, 70, "t2")         # 0.107 → 0.10, остаток 0.007
    assert len(h.calls) == 1 and "quantity=0.10" in h.calls[0] and "positionSide=LONG" in h.calls[0]
    assert abs(m.rest[("SOLUSDT", "BUY", "LONG")] - 0.007) < 1e-9
    assert h.calls[0].startswith("https://demo-fapi.binance.com/")


def test_only_demo_urls(monkeypatch, tmp_path):
    monkeypatch.setenv("BINANCE_DEMO_API_KEY", "k")
    monkeypatch.setenv("BINANCE_DEMO_SECRET", "s")
    monkeypatch.setenv("BINANCE_DEMO_URL", "https://fapi.binance.com")       # живой адрес — зеркало не включается
    assert mirror.from_env(tmp_path) is None
    monkeypatch.delenv("BINANCE_DEMO_API_KEY")
    assert mirror.from_env(tmp_path) is None


# ---------- 03.12: стоп-ордера у биржи и несколько счетов ----------
def test_farthest_stops():
    pos = [{"coin": "SOL", "qty": 1, "stop": 90}, {"coin": "SOL", "qty": 2, "stop": 85},
           {"coin": "ETH", "qty": -1, "stop": 3100}, {"coin": "ETH", "qty": -1, "stop": 3200},
           {"coin": "ADA", "qty": 1, "stop": None}]
    assert mirror.farthest_stops(pos) == {("SOL", "LONG"): 85, ("ETH", "SHORT"): 3200}


class _BinHttp:
    """Демо Binance: позиции, открытые условные ордера, запись запросов."""

    def __init__(self, positions, algos):
        self.positions, self.algos, self.calls = positions, algos, []

    def request(self, method, url, headers=None, timeout=None):
        self.calls.append((method, url))
        if "positionRisk" in url:
            return _Resp(200, self.positions)
        if "openAlgoOrders" in url:
            return _Resp(200, self.algos)
        return _Resp(200, {})


def _bin(h, tmp_path):
    m = mirror.Mirror(tmp_path, "k", "s", "https://demo-fapi.binance.com", session=h)
    m.base = m.bases[0]
    m.rules["SOLUSDT"] = {"step": 0.01, "min_qty": 0.01, "min_usd": 5, "tick": 0.01}
    m.rules["1000PEPEUSDT"] = {"step": 1, "min_qty": 1, "min_usd": 5, "tick": 0.0000001}
    return m


def test_binance_places_missing_stop_via_algo(tmp_path):
    h = _BinHttp([{"symbol": "SOLUSDT", "positionSide": "LONG", "positionAmt": "1.5"}], [])
    m = _bin(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 84.567})
    post = [u for meth, u in h.calls if meth == "POST"]
    assert len(post) == 1 and "/fapi/v1/algoOrder" in post[0]
    assert "type=STOP_MARKET" in post[0] and "closePosition=true" in post[0] and "side=SELL" in post[0]
    assert "triggerPrice=84.56" in post[0] and "algoType=CONDITIONAL" in post[0]       # лонг: вниз по шагу цены
    assert m.stat["stops"] == 1 and not m.stat["unprotected"]


def test_binance_keeps_close_stop_moves_far_one_and_drops_orphan(tmp_path):
    algos = [{"symbol": "SOLUSDT", "positionSide": "LONG", "clientAlgoId": "mst-a", "triggerPrice": "84.5"},
             {"symbol": "1000PEPEUSDT", "positionSide": "SHORT", "clientAlgoId": "mst-b", "triggerPrice": "0.01"},
             {"symbol": "ETHUSDT", "positionSide": "LONG", "clientAlgoId": "mst-c", "triggerPrice": "3000"},
             {"symbol": "ETHUSDT", "positionSide": "LONG", "clientAlgoId": "user-own", "triggerPrice": "1"}]
    h = _BinHttp([{"symbol": "SOLUSDT", "positionSide": "LONG", "positionAmt": "1"},
                  {"symbol": "1000PEPEUSDT", "positionSide": "SHORT", "positionAmt": "-500"}], algos)
    m = _bin(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 84.55, ("PEPE", "SHORT"): 0.000012})
    dels = [u for meth, u in h.calls if meth == "DELETE"]
    assert any("clientAlgoId=mst-c" in u for u in dels)          # позиции ETH нет — стоп снят
    assert any("clientAlgoId=mst-b" in u for u in dels)          # PEPE ушёл далеко — переставлен
    assert not any("mst-a" in u or "user-own" in u for u in dels)
    post = [u for meth, u in h.calls if meth == "POST"]
    assert len(post) == 1 and "1000PEPEUSDT" in post[0] and "side=BUY" in post[0] and "triggerPrice=0.012" in post[0]


def test_binance_position_without_our_stop_is_flagged(tmp_path):
    h = _BinHttp([{"symbol": "SOLUSDT", "positionSide": "SHORT", "positionAmt": "-1"}], [])
    m = _bin(h, tmp_path)
    m.sync_stops({})
    assert m.stat["unprotected"] == ["SOLUSDT SHORT"] and "БЕЗ СТОПА" in m.text()


class _AlpHttp:
    def __init__(self, positions=(), orders=()):
        self.positions, self.orders, self.calls = list(positions), list(orders), []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, json))
        if url.endswith("/v2/positions"):
            return _Resp(200, self.positions)
        if url.endswith("/v2/orders") and method == "GET":
            return _Resp(200, self.orders)
        return _Resp(200, {})


def _alp(h, tmp_path):
    from tradebot.crypto.alpaca_mirror import AlpacaCryptoMirror
    m = AlpacaCryptoMirror(tmp_path, "k", "s", session=h)
    m.base = "x"
    m.rules["SOL/USD"] = {"step": 0.001, "min_qty": 0.001, "tick": 0.01}
    return m


def test_alpaca_longs_only_and_sell_capped(tmp_path):
    h = _AlpHttp(positions=[{"symbol": "SOLUSD", "qty": "0.5", "qty_available": "0.5"}])
    m = _alp(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "qty": -2, "before_qty": 0, "after_qty": -2}, "1")     # шорт — мимо
    assert m.stat["shorts_skipped"] == 1 and not [c for c in h.calls if c[0] == "POST"]
    m.handle({"coin": "SKY", "bot": "grid", "qty": 5, "before_qty": 0, "after_qty": 5}, "3")        # монеты нет
    assert m.stat["no_coin"] == 1 and not [c for c in h.calls if c[0] == "POST"]
    log = (tmp_path / "mirror_alpaca_crypto_orders.csv").read_text()
    assert "пропуск: шорт" in log and "монеты нет на Alpaca" in log
    m.handle({"coin": "SOL", "bot": "grid", "qty": -1, "before_qty": 1, "after_qty": 0}, "2")      # продать 1, есть 0.5
    post = [c for c in h.calls if c[0] == "POST"]
    assert len(post) == 1 and post[0][2]["side"] == "sell" and post[0][2]["qty"] == "0.500"
    assert post[0][1] == "https://paper-api.alpaca.markets/v2/orders"


def test_alpaca_stop_limit_for_held_coin(tmp_path):
    h = _AlpHttp(positions=[{"symbol": "SOLUSD", "qty": "0.5", "qty_available": "0.5"}])
    m = _alp(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 80.0, ("ETH", "SHORT"): 3000})
    post = [c for c in h.calls if c[0] == "POST"]
    assert len(post) == 1 and post[0][2]["type"] == "stop_limit" and post[0][2]["stop_price"] == "80.00"
    assert post[0][2]["limit_price"] == "79.20" and post[0][2]["qty"] == "0.500"


def test_alpaca_needs_separate_account(monkeypatch, tmp_path):
    from tradebot.crypto import alpaca_mirror
    monkeypatch.setenv("ALPACA_CRYPTO_API_KEY", "SAME")
    monkeypatch.setenv("ALPACA_CRYPTO_SECRET", "s")
    monkeypatch.setenv("ALPACA_API_KEY", "SAME")
    assert alpaca_mirror.from_env(tmp_path) is None


def test_mirror_set_fans_out():
    class M:
        def __init__(self):
            self.got = []

        def submit(self, f, tid, tag=""):
            self.got.append(tid)

        def set_stops(self, w):
            self.got.append(w)

        def text(self):
            return "x"
    a, b = M(), M()
    s = mirror.MirrorSet([a, b])
    s.submit({}, "7")
    s.set_stops({1: 2})
    assert a.got == b.got == ["7", {1: 2}] and s.text() == "x\nx"


# ---------- 03.12: демо Bybit ----------
class _BybHttp:
    def __init__(self, positions=()):
        self.positions, self.calls = list(positions), []

    def request(self, method, url, data=None, timeout=None, headers=None):
        import json as _j
        self.calls.append((method, url, _j.loads(data) if data else None, headers))
        if "/v5/position/list" in url:
            return _Resp(200, {"retCode": 0, "result": {"list": self.positions}})
        return _Resp(200, {"retCode": 0, "result": {}})


def _byb(h, tmp_path):
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    m = BybitDemoMirror(tmp_path, "k", "s", session=h)
    m.base = "x"
    m.rules["SOLUSDT"] = {"step": 0.1, "min_qty": 0.1, "min_usd": 5, "tick": 0.01}
    m.rules["SHIB1000USDT"] = {"step": 10, "min_qty": 10, "min_usd": 5, "tick": 0.000001}
    return m


def test_bybit_hedge_orders_demo_only_and_symbols(tmp_path):
    h = _BybHttp()
    m = _byb(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0}, "1")
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": -2.0, "before_qty": 1.0, "after_qty": -1.0}, "2")
    m.handle({"coin": "SHIB", "bot": "grid", "price": 0.00001, "qty": 1e6, "before_qty": 0, "after_qty": 1e6}, "3")
    m.handle({"coin": "SKYX", "bot": "grid", "price": 1, "qty": 10, "before_qty": 0, "after_qty": 10}, "4")
    posts = [c for c in h.calls if c[0] == "POST"]
    assert all(c[1] == "https://api-demo.bybit.com/v5/order/create" for c in posts)
    b = [c[2] for c in posts]
    assert b[0]["side"] == "Buy" and b[0]["positionIdx"] == 1 and b[0]["reduceOnly"] is False and b[0]["qty"] == "1.0"
    assert b[1]["side"] == "Sell" and b[1]["positionIdx"] == 1 and b[1]["reduceOnly"] is True     # закрыть лонг
    assert b[2]["side"] == "Sell" and b[2]["positionIdx"] == 2 and b[2]["reduceOnly"] is False    # открыть шорт
    assert b[3]["symbol"] == "SHIB1000USDT" and b[3]["qty"] == "1000"                             # 1e6 монет / 1000
    assert m.stat["no_coin"] == 1 and "монеты нет на Bybit" in (tmp_path / "mirror_bybit_orders.csv").read_text()
    assert all("X-BAPI-SIGN" in c[3] for c in h.calls)


def test_bybit_position_stop_set_kept_and_flagged(tmp_path):
    h = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1", "stopLoss": ""},
                  {"symbol": "SOLUSDT", "side": "Sell", "size": "2", "stopLoss": "80.10"},
                  {"symbol": "ETHUSDT", "side": "Buy", "size": "1", "stopLoss": ""}])
    m = _byb(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 60.567, ("SOL", "SHORT"): 80.0})
    posts = [c[2] for c in h.calls if c[0] == "POST"]
    assert posts == [{"category": "linear", "symbol": "SOLUSDT", "tpslMode": "Full", "positionIdx": 1,
                      "stopLoss": "60.56", "slTriggerBy": "MarkPrice"}]          # шорт 80.10 ≈ 80 — оставили
    assert m.stat["stops"] == 2 and m.stat["positions"] == 3 and m.stat["unprotected"] == ["ETHUSDT LONG"]
