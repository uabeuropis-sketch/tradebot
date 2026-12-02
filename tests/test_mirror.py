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
