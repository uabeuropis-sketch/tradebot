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
            import re as _re
            m = _re.search(r"symbol=([A-Z0-9]+)", url)
            lst = [p for p in self.positions if not m or p["symbol"] == m.group(1)]
            return _Resp(200, {"retCode": 0, "result": {"list": lst}})
        return _Resp(200, {"retCode": 0, "result": {}})


def _byb(h, tmp_path):
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    m = BybitDemoMirror(tmp_path, "k", "s", session=h)
    m.maker_check_s = 0
    m.base = "x"
    m.rules["SOLUSDT"] = {"step": 0.1, "min_qty": 0.1, "min_usd": 5, "tick": 0.01}
    m.rules["SHIB1000USDT"] = {"step": 10, "min_qty": 10, "min_usd": 5, "tick": 0.000001}
    return m


def test_bybit_hedge_orders_demo_only_and_symbols(tmp_path):
    h = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0"}])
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
    assert b[1]["qty"] == "1.0"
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


def test_bybit_stop_already_past_mark_closes_at_market(tmp_path):
    """05.12 10:31 (дежурство): «10001 StopLoss 789.79 set for Buy position should lower than base_price 784.91» —
    марка уже прошла стоп бота, биржа такой стоп не принимает, позиция оставалась без нового стопа. Стоп по смыслу
    сработал — как у фондов, закрываем по рынку (reduceOnly), стоп дальше не переставляем."""
    h = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1", "stopLoss": "", "markPrice": "70.00"},
                  {"symbol": "SOLUSDT", "side": "Sell", "size": "2", "stopLoss": "", "markPrice": "70.00"}])
    m = _byb(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 71.5, ("SOL", "SHORT"): 69.0})
    posts = [c[2] for c in h.calls if c[0] == "POST"]
    assert not [x for x in posts if "stopLoss" in x]                     # стоп за маркой не ставим
    closes = {(x["side"], x["positionIdx"]): x for x in posts if x.get("reduceOnly")}
    assert closes[("Sell", 1)]["orderType"] == "Market" and closes[("Sell", 1)]["qty"] == "1.0"
    assert closes[("Buy", 2)]["orderType"] == "Market" and closes[("Buy", 2)]["qty"] == "2.0"
    assert m.stat["stops_hit_market"] == 2 and m.stat["unprotected"] == [] and "SOLUSDT" in m.last_fill
    h2 = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1", "stopLoss": "", "markPrice": "70.00"}])
    m2 = _byb(h2, tmp_path)
    m2.sync_stops({("SOL", "LONG"): 65.0})                           # обычный случай — стоп бота как есть
    assert [c[2]["stopLoss"] for c in h2.calls if c[0] == "POST"] == ["65.00"]


class _BybScaleHttp(_BybHttp):
    def __init__(self, positions=(), equity="50000"):
        super().__init__(positions)
        self.equity = equity

    def request(self, method, url, data=None, timeout=None, headers=None):
        if "/v5/account/wallet-balance" in url:
            self.calls.append((method, url, None, headers))
            return _Resp(200, {"retCode": 0, "result": {"list": [{"totalEquity": "160904",      # с BTC/ETH демо
                                                                   "coin": [{"coin": "USDT", "equity": self.equity}]}]}})
        return super().request(method, url, data, timeout, headers)


def test_bybit_auto_scale_entries_and_fraction_closes(tmp_path):
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    h = _BybScaleHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "5.0"}])
    m = BybitDemoMirror(tmp_path, "k", "s", session=h, auto=True)
    m.base = "x"
    m.rules["SOLUSDT"] = {"step": 0.1, "min_qty": 0.1, "min_usd": 5, "tick": 0.01}
    assert m.current_scale() == 1.0                       # капитал основного ещё неизвестен — 1:1
    m.set_ref_equity(10000)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0}, "1")
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": -0.5, "before_qty": 1.0, "after_qty": 0.5}, "2")
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": -0.5, "before_qty": 0.5, "after_qty": 0}, "3")
    b = [c[2] for c in h.calls if c[0] == "POST"]
    assert b[0]["qty"] == "5.0" and m.stat["scale"] == 5.0              # 50k / 10k = ×5
    assert b[1]["qty"] == "2.5" and b[1]["reduceOnly"] is True          # закрыл половину — половина позиции биржи
    assert b[2]["qty"] == "5.0" and b[2]["reduceOnly"] is True          # закрыл целиком — вся позиция биржи
    assert "масштаб ×5" in m.text()
    m.set_ref_equity(1)                                                 # пределы 0,1–20
    assert m.current_scale() == 20.0


def test_bybit_close_without_exchange_position_skipped(tmp_path):
    h = _BybHttp()
    m = _byb(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": -1.0, "before_qty": 1.0, "after_qty": 0}, "1")
    assert not [c for c in h.calls if c[0] == "POST"] and m.stat["skipped"] == 1


def test_bybit_scale_env(tmp_path, monkeypatch):
    from tradebot.crypto import bybit_mirror as bm
    monkeypatch.setenv("BYBIT_DEMO_API_KEY", "k")
    monkeypatch.setenv("BYBIT_DEMO_SECRET", "s")
    monkeypatch.delenv("BYBIT_SCALE", raising=False)
    assert bm.from_env(tmp_path).auto is True
    monkeypatch.setenv("BYBIT_SCALE", "2")
    m = bm.from_env(tmp_path)
    assert m.auto is False and m.current_scale() == 2.0


# ---------- 03.12: масштаб на всех счетах, доля закрытия от позиции всех ботов ----------
def test_side_total_before_two_bots_share_coin():
    from types import SimpleNamespace as NS
    acc = NS(sleeves={"grid": NS(positions={"SOL": NS(qty=0.0)}),            # grid только что закрыл свой лонг 1.0
                      "trend": NS(positions={"SOL": NS(qty=3.0)}),           # лонг trend остаётся
                      "brk": NS(positions={"SOL": NS(qty=-2.0)})})           # шорт другой стороны не считаем
    f = {"coin": "SOL", "qty": -1.0, "before_qty": 1.0, "after_qty": 0.0}
    assert mirror.side_total_before(acc, f) == 4.0
    assert mirror.close_fraction(1.0, dict(f, side_total_before=4.0)) == 0.25   # на бирже закрыть четверть, не всё
    assert mirror.close_fraction(1.0, f) == 1.0                                 # без суммы — по позиции бота
    assert mirror.side_total_before(acc, {"coin": "SOL", "qty": 1.0, "before_qty": 1.0}) == 0.0   # добор — не закрытие


def test_binance_auto_scale_and_fraction_close(tmp_path):
    class H(_BinHttp):
        def request(self, method, url, headers=None, timeout=None):
            if "/fapi/v2/account" in url:
                self.calls.append((method, url))
                return _Resp(200, {"totalMarginBalance": "20000"})
            return super().request(method, url, headers, timeout)
    h = H([{"symbol": "SOLUSDT", "positionSide": "LONG", "positionAmt": "4"}], [])
    m = mirror.Mirror(tmp_path, "k", "s", "https://demo-fapi.binance.com", session=h, auto=True)
    m.base = m.bases[0]
    m.rules["SOLUSDT"] = {"step": 0.01, "min_qty": 0.01, "min_usd": 5, "tick": 0.01}
    m.set_ref_equity(10000)
    m.q.put(({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0}, "1"))
    m.q.put(({"coin": "SOL", "bot": "grid", "price": 70, "qty": -1.0, "before_qty": 1.0, "after_qty": 0,
              "side_total_before": 2.0}, "2"))
    import threading
    m.thread = threading.Thread(target=m._run, daemon=True)
    m.thread.start()
    import time as _t
    for _ in range(100):
        if m.q.empty() and m.stat["sent"] >= 2:
            break
        _t.sleep(0.02)
    post = [u for meth, u in h.calls if meth == "POST" and "/fapi/v1/order" in u]
    assert "quantity=2.00" in post[0] and "positionSide=LONG" in post[0]        # 20k / 10k = ×2
    assert "quantity=2.00" in post[1] and "side=SELL" in post[1]               # половина суммы ботов → половина 4
    assert "масштаб ×2" in m.text()


def test_alpaca_auto_scale_sell_fraction_and_no_leverage_cap(tmp_path):
    from tradebot.crypto.alpaca_mirror import AlpacaCryptoMirror

    class H(_AlpHttp):
        def request(self, method, url, params=None, json=None, headers=None, timeout=None):
            if url.endswith("/v2/account"):
                self.calls.append((method, url, None))
                return _Resp(200, {"equity": "100000", "cash": "100000", "non_marginable_buying_power": "500"})
            return super().request(method, url, params, json, headers, timeout)
    h = H(positions=[{"symbol": "SOLUSD", "qty": "8", "qty_available": "8"}])
    m = AlpacaCryptoMirror(tmp_path, "k", "s", session=h, auto=True)
    m.base = "x"
    m.rules["SOL/USD"] = {"step": 0.001, "min_qty": 0.001, "tick": 0.01}
    m.set_ref_equity(10000)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0}, "1")
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": -1.0, "before_qty": 2.0, "after_qty": 1.0}, "2")
    post = [c[2] for c in h.calls if c[0] == "POST"]
    assert m.stat["scale"] == 10.0                                    # $100k / $10k
    assert post[0]["side"] == "buy" and post[0]["qty"] == "7.000"    # хотели 10 SOL = $700, денег $500 → 500·0,98/70
    assert m.stat["capped"] == 1 and "нет плеча" in (tmp_path / "mirror_alpaca_crypto_orders.csv").read_text()
    assert post[1]["side"] == "sell" and post[1]["qty"] == "4.000"   # закрыл половину — половина из 8 на счёте


def test_equity_visible_in_state(tmp_path):
    import json as _j
    h = _BybScaleHttp(equity="50000")
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    m = BybitDemoMirror(tmp_path, "k", "s", session=h, auto=True)
    m.set_ref_equity(9630.5)
    m._refresh_equity(force=True)
    m._save()
    st = _j.loads((tmp_path / "mirror_bybit.json").read_text())
    assert st["equity"] == 50000 and st["equity_main"] == 9630.5


def test_alpaca_crypto_mirror_switch(monkeypatch, tmp_path):
    from tradebot.crypto import alpaca_mirror as am
    monkeypatch.setenv("ALPACA_CRYPTO_API_KEY", "CRYPTOKEY")
    monkeypatch.setenv("ALPACA_CRYPTO_SECRET", "s")
    monkeypatch.setenv("ALPACA_CRYPTO_MIRROR", "off")
    assert am.from_env(tmp_path) is None
    monkeypatch.setenv("ALPACA_CRYPTO_MIRROR", "on")
    assert am.from_env(tmp_path) is not None


def test_side_targets_sum_bots():
    t = mirror.side_targets([{"coin": "NEAR", "qty": 2.0}, {"coin": "NEAR", "qty": 1.0}, {"coin": "NEAR", "qty": -4.0},
                             {"coin": "SKY", "qty": 0}], {"NEAR": 3.1})
    assert t == {("NEAR", "LONG"): (3.0, 3.1), ("NEAR", "SHORT"): (4.0, 3.1)}


def test_bybit_reconcile_catch_up_trim_and_orphan(tmp_path):
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    pos = [{"symbol": "SOLUSDT", "side": "Buy", "size": "15", "markPrice": "70"},      # втрое больше нужного
           {"symbol": "ETHUSDT", "side": "Buy", "size": "1", "markPrice": "3000"}]     # у основного ETH нет
    h = _BybScaleHttp(pos, equity="50000")
    m = BybitDemoMirror(tmp_path, "k", "s", session=h, auto=True)
    m.base = "x"
    for sym, step in (("SOLUSDT", 0.1), ("ETHUSDT", 0.01), ("NEARUSDT", 0.1)):
        m.rules[sym] = {"step": step, "min_qty": step, "min_usd": 5, "tick": 0.001}
    m.set_ref_equity(10000)
    m.set_targets({("SOL", "LONG"): (1.0, 70.0), ("NEAR", "LONG"): (100.0, 3.1)})
    assert m.reconcile(pos) == 0 and not [c for c in h.calls if c[0] == "POST"]     # первая сверка — только отметка
    assert m.reconcile(pos) == 3
    b = {c[2]["symbol"]: c[2] for c in h.calls if c[0] == "POST"}
    assert b["NEARUSDT"]["side"] == "Buy" and b["NEARUSDT"]["qty"] == "500.0" and b["NEARUSDT"]["reduceOnly"] is False
    assert b["SOLUSDT"]["side"] == "Sell" and b["SOLUSDT"]["reduceOnly"] is True and b["SOLUSDT"]["qty"] == "10.0"
    assert b["ETHUSDT"]["side"] == "Sell" and b["ETHUSDT"]["reduceOnly"] is True and b["ETHUSDT"]["qty"] == "1.00"
    assert m.stat["synced"] == 3 and "сверка позиций: 3" in m.text()
    n = len(h.calls)
    m.reconcile(pos)
    m.reconcile(pos)
    assert not [c for c in h.calls[n:] if c[0] == "POST"]          # 3 минуты после своей заявки — не трогаем


def test_bybit_reconcile_waits_after_mirrored_fill(tmp_path):
    h = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0"}])
    m = _byb(h, tmp_path)
    m.set_ref_equity(10000)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0}, "1")
    m.set_targets({("SOL", "LONG"): (5.0, 70.0)})
    n = len(h.calls)
    m.reconcile([])
    m.reconcile([])
    assert not [c for c in h.calls[n:] if c[0] == "POST"]


def test_bybit_reconcile_closes_everything_when_main_is_flat(tmp_path):
    """03.12: основной без позиций (после /kill) — пустая цель тоже цель, остатки на бирже закрываются."""
    h = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0", "markPrice": "70"}])
    m = _byb(h, tmp_path)
    m.set_ref_equity(10000)
    m.sync_stops({})
    assert not [c for c in h.calls if c[0] == "POST" and "order/create" in c[1]]   # цель ещё не известна — не трогаем
    m.set_targets({})
    m.sync_stops({})
    m.sync_stops({})
    posts = [c[2] for c in h.calls if c[0] == "POST" and c[2].get("reduceOnly")]
    assert posts and posts[0]["symbol"] == "SOLUSDT" and posts[0]["side"] == "Sell"


def test_close_all_closes_every_position_and_mirrorset(tmp_path):
    from tradebot.crypto.mirror import MirrorSet
    h = _BybHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0"},
                  {"symbol": "SHIB1000USDT", "side": "Sell", "size": "100"},
                  {"symbol": "SOLUSDT", "side": "Sell", "size": "0"}])
    m = _byb(h, tmp_path)
    res = MirrorSet([m, object()]).close_all()
    assert res == {"bybit": 2}
    posts = {(c[2]["symbol"], c[2]["side"]): c[2] for c in h.calls if c[0] == "POST"}
    assert posts[("SOLUSDT", "Sell")]["reduceOnly"] is True and posts[("SOLUSDT", "Sell")]["positionIdx"] == 1
    assert posts[("SHIB1000USDT", "Buy")]["qty"] == "100" and posts[("SHIB1000USDT", "Buy")]["positionIdx"] == 2
    assert m.targets == {}


class _BybBookHttp(_BybHttp):
    """Стакан и статус лимиток: status — что биржа ответит на /v5/order/realtime."""
    def __init__(self, positions=(), status="New", done="0"):
        super().__init__(positions)
        self.status, self.done = status, done

    def request(self, method, url, data=None, timeout=None, headers=None):
        if "/v5/market/orderbook" in url:
            import json as _j
            self.calls.append((method, url, None, headers))
            return _Resp(200, {"retCode": 0, "result": {"b": [["69.95", "10"]], "a": [["70.05", "10"]]}})
        if "/v5/order/realtime" in url:
            self.calls.append((method, url, None, headers))
            return _Resp(200, {"retCode": 0, "result": {"list": [{"orderStatus": self.status, "cumExecQty": self.done}]}})
        return super().request(method, url, data, timeout, headers)


def test_bybit_maker_fill_goes_postonly_limit_at_best_price(tmp_path):
    """03.12: сетка/тейк лесенки (maker в модели) — лимитка PostOnly по бид/аск, стоп и обычный выход — рынок."""
    h = _BybBookHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0"}])
    m = _byb(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": True}, "1")
    m.handle({"coin": "SOL", "bot": "grid", "price": 71, "qty": -1.0, "before_qty": 1.0, "after_qty": 0.0,
              "side_total_before": 1.0, "maker": True}, "2")
    m.handle({"coin": "SOL", "bot": "trend", "price": 69, "qty": -1.0, "before_qty": 1.0, "after_qty": 0.0,
              "side_total_before": 1.0, "maker": False}, "3")
    posts = [c[2] for c in h.calls if c[0] == "POST"]
    assert posts[0]["orderType"] == "Limit" and posts[0]["timeInForce"] == "PostOnly" and posts[0]["price"] == "69.95"
    assert posts[0]["side"] == "Buy" and posts[0]["reduceOnly"] is False
    assert posts[1]["orderType"] == "Limit" and posts[1]["price"] == "70.05" and posts[1]["reduceOnly"] is True
    assert posts[2]["orderType"] == "Market"
    assert len(m.pending) == 2 and m.stat["maker_sent"] == 2 and "лимитками maker: 2" in m.text()


def test_bybit_maker_falls_back_to_market(tmp_path):
    h = _BybBookHttp(status="New", done="0.4")
    m = _byb(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": True}, "1")
    (cid, o), = m.pending.items()
    assert m.check_pending(now=o["t"] + 10) == 0 and m.pending               # ещё ждём
    assert m.check_pending(now=o["t"] + 61) == 1 and not m.pending           # не исполнилась за минуту
    posts = [c[2] for c in h.calls if c[0] == "POST"]
    assert posts[-2] == {"category": "linear", "symbol": "SOLUSDT", "orderLinkId": cid}       # снята
    assert posts[-1]["orderType"] == "Market" and posts[-1]["qty"] == "0.6"                   # остаток
    h2 = _BybBookHttp(status="Cancelled", done="0")                          # PostOnly пересёк цену — сразу рынок
    m2 = _byb(h2, tmp_path)
    m2.maker_retries = 1                                                     # старое поведение: без перестановки
    m2.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": True}, "1")
    assert m2.check_pending() == 1
    assert [c[2] for c in h2.calls if c[0] == "POST"][-1]["orderType"] == "Market"
    h3 = _BybBookHttp(status="Filled", done="1.0")
    m3 = _byb(h3, tmp_path)
    m3.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": True}, "1")
    assert m3.check_pending() == 0 and not m3.pending


def test_bybit_reduce_limit_remainder_never_exceeds_live_position(tmp_path):
    """05.12 (дежурство, ошибка зеркала 110017 «current position is zero»): лимитка закрытия не исполнилась, а позицию
    тем временем закрыл стоп биржи — остаток по рынку не больше живой позиции; нет позиции — ничего не шлём."""
    h = _BybBookHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0"}], status="New", done="0")
    m = _byb(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "price": 71, "qty": -1.0, "before_qty": 1.0, "after_qty": 0.0,
              "side_total_before": 1.0, "maker": True}, "2")
    (cid, o), = m.pending.items()
    assert o["reduce"] is True
    h.positions = []                                                          # стоп биржи закрыл позицию
    n_post = len([c for c in h.calls if c[0] == "POST"])
    assert m.check_pending(now=o["t"] + 61) == 0 and not m.pending
    posts = [c[2] for c in h.calls if c[0] == "POST"][n_post:]
    assert posts == [{"category": "linear", "symbol": "SOLUSDT", "orderLinkId": cid}]   # только снятие лимитки
    h2 = _BybBookHttp([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.0"}], status="New", done="0")
    m2 = _byb(h2, tmp_path)
    m2.handle({"coin": "SOL", "bot": "grid", "price": 71, "qty": -1.0, "before_qty": 1.0, "after_qty": 0.0,
               "side_total_before": 1.0, "maker": True}, "2")
    (cid2, o2), = m2.pending.items()
    h2.positions = [{"symbol": "SOLUSDT", "side": "Buy", "size": "0.3"}]      # часть закрыта стопом
    assert m2.check_pending(now=o2["t"] + 61) == 1
    last = [c[2] for c in h2.calls if c[0] == "POST"][-1]
    assert last["orderType"] == "Market" and last["qty"] == "0.3" and last["reduceOnly"] is True


class _BybSeqHttp(_BybBookHttp):
    """Статусы лимиток по очереди: первые отклонены PostOnly, потом встала."""
    def __init__(self, statuses, execs=(), positions=()):
        super().__init__(positions)
        self.statuses, self.execs = list(statuses), list(execs)

    def request(self, method, url, data=None, timeout=None, headers=None):
        if "/v5/order/realtime" in url:
            self.status = self.statuses.pop(0) if self.statuses else "New"
        if "/v5/execution/list" in url:
            self.calls.append((method, url, None, headers))
            return _Resp(200, {"retCode": 0, "result": {"list": self.execs, "nextPageCursor": ""}})
        return super().request(method, url, data, timeout, headers)


def test_bybit_maker_requotes_after_postonly_reject(tmp_path):
    """04.12: отклонённая PostOnly сразу переставляется по свежему стакану, рынок — только если отклонены все попытки."""
    h = _BybSeqHttp(["Cancelled", "New"])
    m = _byb(h, tmp_path)
    m.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": True}, "1")
    posts = [c[2] for c in h.calls if c[0] == "POST"]
    assert [p["orderType"] for p in posts] == ["Limit", "Limit"]
    assert posts[1]["orderLinkId"].endswith("-r1") and m.stat["maker_requote"] == 1 and len(m.pending) == 1
    h2 = _BybSeqHttp(["Cancelled"] * 3)
    m2 = _byb(h2, tmp_path)
    m2.handle({"coin": "SOL", "bot": "grid", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": True}, "1")
    posts = [c[2] for c in h2.calls if c[0] == "POST"]
    assert [p["orderType"] for p in posts] == ["Limit", "Limit", "Limit", "Market"]
    assert not m2.pending and m2.stat["maker_market"] == 1


def test_bybit_maker_first_for_calm_orders_not_for_stops(tmp_path):
    """04.12: несрочный вход тренда/CTA — лимиткой maker; стоп, защита, пробой — по рынку."""
    h = _BybSeqHttp([], positions=[{"symbol": "SOLUSDT", "side": "Buy", "size": "5.0"}])
    m = _byb(h, tmp_path)
    base = {"coin": "SOL", "price": 70, "qty": 1.0, "before_qty": 0, "after_qty": 1.0, "maker": False}
    m.handle(dict(base, bot="trend", _tag="trd.in.full.dn"), "1")           # вход тренда — maker
    m.handle(dict(base, bot="breakout", _tag="brk.in.full.dn"), "2")        # пробой — рынок
    ex = {"coin": "SOL", "price": 69, "qty": -1.0, "before_qty": 1.0, "after_qty": 0.0, "side_total_before": 1.0,
          "maker": False}
    m.handle(dict(ex, bot="trend", _tag="trd.out.sl.dn"), "3")              # стоп — рынок
    m.handle(dict(ex, bot="trend", _tag="trd.out.risk.dn"), "4")            # защита счёта — рынок
    m.handle(dict(ex, bot="ladder", _tag="lad.out.tp.flat"), "5")           # тейк — maker
    types = [c[2]["orderType"] for c in h.calls if c[0] == "POST"]
    assert types == ["Limit", "Market", "Market", "Market", "Limit"]
    m.maker_first = False
    assert not m.wants_maker(dict(base, _tag="trd.in.full.dn"))


def test_bybit_tca_real_fees(tmp_path):
    """04.12: настоящие комиссии и доля maker с биржи (TCA) — в mirror_bybit.json и в тексте пульта."""
    ex = [{"execType": "Trade", "execFee": "0.02", "execValue": "100", "isMaker": True, "orderLinkId": "mrc-1-SOL-grd.in.half.flat"},
          {"execType": "Trade", "execFee": "0.055", "execValue": "100", "isMaker": False, "orderLinkId": "mrc-2-SOL-trd.out.sl.dn"},
          {"execType": "Funding", "execFee": "0.01", "execValue": "100", "isMaker": False, "orderLinkId": ""}]
    h = _BybSeqHttp([], execs=ex)
    m = _byb(h, tmp_path)
    t = m.tca(now=1_800_000_000)
    assert t["fills"] == 2 and t["maker_share"] == 0.5 and t["fees"] == 0.07 and t["fee_rate_bp"] == 3.75
    assert t["by"]["grd"]["maker"] == 1 and t["by"]["trd"]["fills"] == 1
    assert "maker 50%" in m.text()


class _Byb34040Http(_BybHttp):
    """Биржа отвечает 34040 «not modified» на первую попытку стопа по символу (03.12, PEPE)."""
    def __init__(self, positions=(), fail_first=1, sl_orders=()):
        super().__init__(positions)
        self.fail, self.sl_orders = {}, list(sl_orders)
        self.fail_first = fail_first

    def request(self, method, url, data=None, timeout=None, headers=None):
        import json as _j
        if "/v5/order/realtime" in url:
            self.calls.append((method, url, None, headers))
            return _Resp(200, {"retCode": 0, "result": {"list": self.sl_orders}})
        if "trading-stop" in url:
            b = _j.loads(data)
            self.calls.append((method, url, b, headers))
            n = self.fail.get(b["symbol"], 0)
            self.fail[b["symbol"]] = n + 1
            if n < self.fail_first:
                return _Resp(200, {"retCode": 34040, "retMsg": "not modified"})
            return _Resp(200, {"retCode": 0, "result": {}})
        return super().request(method, url, data, timeout, headers)


def test_bybit_stop_not_modified_retries_one_tick_farther(tmp_path):
    """03.12 08:41: 1000PEPEUSDT LONG без стопа — биржа ответила 34040, позиция осталась голой. Теперь повтор."""
    h = _Byb34040Http([{"symbol": "SOLUSDT", "side": "Buy", "size": "1", "stopLoss": "", "markPrice": "70"}])
    m = _byb(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 60.56})
    stops = [c[2] for c in h.calls if c[0] == "POST" and "trading-stop" in c[1]]
    assert [s["stopLoss"] for s in stops] == ["60.56", "60.55"] and stops[1]["tpslMode"] == "Full"
    assert m.stat["stops"] == 1 and m.stat["unprotected"] == []


def test_bybit_stop_not_modified_twice_falls_back_to_partial(tmp_path):
    h = _Byb34040Http([{"symbol": "SOLUSDT", "side": "Buy", "size": "1.5", "stopLoss": "", "markPrice": "70"}],
                      fail_first=2)
    m = _byb(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 60.56})
    stops = [c[2] for c in h.calls if c[0] == "POST" and "trading-stop" in c[1]]
    assert stops[-1]["tpslMode"] == "Partial" and stops[-1]["slSize"] == "1.5" and stops[-1]["slOrderType"] == "Market"
    assert m.stat["unprotected"] == []


def test_bybit_partial_stop_order_counts_as_protected(tmp_path):
    h = _Byb34040Http([{"symbol": "SOLUSDT", "side": "Buy", "size": "1", "stopLoss": "", "markPrice": "70"}],
                      sl_orders=[{"symbol": "SOLUSDT", "positionIdx": 1, "stopOrderType": "PartialStopLoss",
                                  "reduceOnly": True}])
    m = _byb(h, tmp_path)
    m.sync_stops({("SOL", "LONG"): 60.56})
    assert not [c for c in h.calls if c[0] == "POST"]                   # повторно не ставим, дублей нет
    assert m.stat["stops"] == 1 and m.stat["unprotected"] == []


def test_bybit_grid_position_without_bot_stop_gets_fallback_stop(tmp_path):
    """03.12 08:55: BNB и SUI лонги сетки (у сетки стопа нет) стояли на бирже без стопа — золотое правило."""
    h = _Byb34040Http([{"symbol": "SOLUSDT", "side": "Buy", "size": "1", "stopLoss": "", "markPrice": "70"},
                       {"symbol": "SOLUSDT", "side": "Sell", "size": "1", "stopLoss": "", "markPrice": "70"}],
                      fail_first=0)
    m = _byb(h, tmp_path)
    m.sync_stops({})
    stops = {c[2]["positionIdx"]: c[2]["stopLoss"] for c in h.calls if c[0] == "POST" and "trading-stop" in c[1]}
    assert stops == {1: "59.50", 2: "80.50"}                            # 15% от цены маркировки (как EXCH_STOP_MAX)
    assert m.stat["stops"] == 2 and m.stat["unprotected"] == []


def test_derivs_backoff_after_failure(monkeypatch):
    """03.12: после 429 источник не дёргается снова 5 мин (раньше — каждый проход, цены тормозили)."""
    import requests

    from tradebot.crypto import derivs
    calls = []

    def bad():
        calls.append(1)
        raise requests.HTTPError("429")
    derivs._cache.pop("t:x", None)
    derivs._failed.pop("t:x", None)
    assert derivs._cached("t:x", bad, ttl=60) is None
    assert derivs._cached("t:x", bad, ttl=60) is None
    assert len(calls) == 1


def test_farthest_stops_capped_for_exchange():
    """03.12: золотой стоп мелкой позиции сетки ушёл ниже нуля (PEPE) и на −52% (BNB) — Bybit такой стоп не ставит.
    У биржи стоп не дальше EXCH_STOP_MAX от входа, и у позиции без стопа он тоже есть."""
    pos = [{"coin": "PEPE", "qty": 1e6, "avg": 3.3e-06, "stop": -1.5e-06},
           {"coin": "BNB", "qty": 0.03, "avg": 540.0, "stop": 262.0},
           {"coin": "ADA", "qty": 10, "avg": 1.0, "stop": None},
           {"coin": "ETH", "qty": -0.1, "avg": 2000.0, "stop": 2100.0}]
    out = mirror.farthest_stops(pos)
    cap = 1 - mirror.EXCH_STOP_MAX
    assert abs(out[("PEPE", "LONG")] - 3.3e-06 * cap) < 1e-15
    assert abs(out[("BNB", "LONG")] - 540.0 * cap) < 1e-9
    assert abs(out[("ADA", "LONG")] - cap) < 1e-12
    assert out[("ETH", "SHORT")] == 2100.0                     # близкий стоп бота не трогаем


def test_main_loss_cap_from_env(monkeypatch):
    """04.12: предохранитель позиции сетки и лесенки основного — из MAIN_LOSS_CAP_<БОТ>, у прочих ботов нет."""
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("MAIN_LOSS_CAP_LADDER", "0.005")
    monkeypatch.setenv("MAIN_LOSS_CAP_GRID", "0.005")
    monkeypatch.setenv("MAIN_LOSS_CAP_TREND", "0.005")
    from tradebot.crypto.config import CryptoConfig
    from tradebot.crypto.engine import Engine
    e = Engine(CryptoConfig())
    caps = {b.name: getattr(b, "loss_cap", 0) for b in e.bots}
    assert caps["ladder"] == 0.005 and caps["grid"] == 0.005 and not caps.get("trend")


def test_bybit_reconcile_trims_size_drift_above_band(tmp_path):
    """05.12, вызов №671: шорты биржи на 8% больше бумаги на всех монетах (полоса ±50% их не трогала), на отскоке
    разрыв −$90. Отклонение больше полосы (10%) и ≥ $10 — урезать; мелкое отклонение — не трогать."""
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    pos = [{"symbol": "SOLUSDT", "side": "Sell", "size": "12", "markPrice": "55"},     # нужно 10: +20%, $110
           {"symbol": "NEARUSDT", "side": "Sell", "size": "105", "markPrice": "2.6"}]  # нужно 100: +5% — в полосе
    h = _BybScaleHttp(pos, equity="10000")
    m = BybitDemoMirror(tmp_path, "k", "s", session=h, auto=True)
    m.base = "x"
    for sym, step in (("SOLUSDT", 0.1), ("NEARUSDT", 0.1)):
        m.rules[sym] = {"step": step, "min_qty": step, "min_usd": 5, "tick": 0.001}
    m.set_ref_equity(10000)
    m.set_targets({("SOL", "SHORT"): (10.0, 55.0), ("NEAR", "SHORT"): (100.0, 2.6)})
    m.reconcile(pos)
    assert m.reconcile(pos) == 1
    b = {c[2]["symbol"]: c[2] for c in h.calls if c[0] == "POST"}
    assert set(b) == {"SOLUSDT"} and b["SOLUSDT"]["side"] == "Buy" and b["SOLUSDT"]["reduceOnly"] is True


class _BybAgreementHttp(_BybScaleHttp):
    """Биржа отвечает 110126 на заявки по USDJPYUSDT (соглашение TradFi не подписано)."""
    def request(self, method, url, data=None, timeout=None, headers=None):
        if method == "POST" and "order/create" in url and data and "USDJPY" in data:
            import json as _j
            self.calls.append((method, url, _j.loads(data), headers))
            return _Resp(200, {"retCode": 110126, "retMsg": "You must sign the required agreement before trading this contract."})
        return super().request(method, url, data, timeout, headers)


def test_bybit_blocks_symbol_after_agreement_error(tmp_path):
    """05.12: сверка каждую минуту пыталась догнать USDJPY и получала 110126 — ошибка висела часами (В5).
    После первого 110126 символ закрыт для зеркала: сверка его не трогает, остальные монеты — как обычно."""
    from tradebot.crypto.bybit_mirror import BybitDemoMirror
    pos = [{"symbol": "SOLUSDT", "side": "Sell", "size": "20", "markPrice": "55"}]
    h = _BybAgreementHttp(pos, equity="10000")
    m = BybitDemoMirror(tmp_path, "k", "s", session=h, auto=True)
    m.base = "x"
    for sym, step in (("SOLUSDT", 0.1), ("USDJPYUSDT", 0.01)):
        m.rules[sym] = {"step": step, "min_qty": step, "min_usd": 5, "tick": 0.001}
    m.set_ref_equity(10000)
    m.set_targets({("USDJPY", "LONG"): (1.0, 160.0), ("SOL", "SHORT"): (10.0, 55.0)})
    m.reconcile(pos)
    try:
        m.reconcile(pos)
    except RuntimeError:
        pass
    assert "USDJPYUSDT" in m.blocked and m.resolve("USDJPY") is None
    n = len([c for c in h.calls if c[0] == "POST" and "USDJPY" in str(c[2])])
    m.reconcile(pos)
    m.reconcile(pos)
    assert len([c for c in h.calls if c[0] == "POST" and "USDJPY" in str(c[2])]) == n     # больше не шлём
