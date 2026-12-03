"""03.12: цены крипты с Bybit, Coinbase — тихий запасной (решение Станислава)."""
import json

import pytest

from tradebot.crypto import market
from tradebot.crypto.market import Bar, BybitMarket, NoSymbol, SourceMarket


class _Resp:
    def __init__(self, j, code=200):
        self._j, self.status_code = j, code

    def json(self):
        return self._j

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _Sess:
    def __init__(self, syms, bars):
        self.syms, self.bars, self.calls = syms, bars, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params)))
        if url.endswith("instruments-info"):
            return _Resp({"retCode": 0, "result": {"list": [{"symbol": s, "status": "Trading"} for s in self.syms]}})
        a, b = params["start"] // 1000, params["end"] // 1000
        rows = [[str(t * 1000), str(o), str(o + 2), str(o - 2), str(o + 1), "1", "1"]
                for t, o in self.bars if a <= t <= b]
        return _Resp({"retCode": 0, "result": {"list": rows[::-1]}})     # Bybit: новые первыми


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    market._SYMS.update(t=0.0, set=set())
    market._LAST_CMP.clear()
    for k, v in {"primary": 0, "backup": 0, "no_symbol": [], "errors": 0, "last_error": "", "compare": {}}.items():
        market.STATS[k] = v
    monkeypatch.setattr(market.BYBIT_PACE, "gap", 0.0)


def test_bybit_candles_sorted_half_open_and_scaled():
    s = _Sess(["1000PEPEUSDT"], [(60 * i, 1000.0 * (1 + i)) for i in range(5)])
    bars = BybitMarket(s).candles("PEPE", 60, 60, 240)
    assert [b.t for b in bars] == [60, 120, 180]                 # [start, end): свеча на 240 не входит
    assert bars[0].open == pytest.approx(2.0) and bars[0].close == pytest.approx(2.001)   # цена / 1000
    kl = [p for u, p in s.calls if u.endswith("kline")][0]
    assert kl["category"] == "linear" and kl["symbol"] == "1000PEPEUSDT" and kl["interval"] == "1"


def test_bybit_closed_minutes_skip_forming_bar():
    s = _Sess(["BTCUSDT"], [(60 * i, 100.0) for i in range(10)])
    bars = BybitMarket(s).closed_minutes("BTC", since=120, now=60 * 5 + 30)
    assert [b.t for b in bars] == [180, 240]


def test_bybit_no_symbol_raises():
    with pytest.raises(NoSymbol):
        BybitMarket(_Sess(["BTCUSDT"], [])).candles("XMR", 60, 0, 120)


class _Fake:
    def __init__(self, bars=None, exc=None, px=100.0):
        self.bars, self.exc, self.px, self.n = bars, exc, px, 0

    def candles(self, coin, seconds, start, end):
        self.n += 1
        if self.exc:
            raise self.exc
        return [Bar(t, self.px, self.px, self.px, self.px) for t in range(start, end, seconds)]


def test_backup_quietly_takes_over_missing_coin_and_errors(tmp_path):
    m = SourceMarket(_Fake(exc=NoSymbol("XMR")), _Fake(px=150.0))
    assert m.candles("XMR", 3600, 0, 7200)[0].close == 150.0
    m2 = SourceMarket(_Fake(exc=RuntimeError("timeout")), _Fake())
    assert len(m2.candles("BTC", 60, 0, 180)) == 3
    market.write_stats(tmp_path)
    d = json.loads((tmp_path / "price_source.json").read_text())
    assert d["backup"] == 2 and d["no_symbol"] == ["XMR"] and d["errors"] == 1 and "timeout" in d["last_error"]


def test_compare_with_backup_in_basis_points_and_throttled(tmp_path):
    clock = [1000.0]
    bk = _Fake(px=100.0)
    m = SourceMarket(_Fake(px=100.1), bk, clock=lambda: clock[0])
    m.candles("ETH", 60, 0, 180)
    m.candles("ETH", 60, 180, 240)                               # чаще COMPARE_S — без второго запроса
    assert bk.n == 1
    market.write_stats(tmp_path)
    c = json.loads((tmp_path / "price_source.json").read_text())["compare"]["ETH"]
    assert c["n"] == 3 and c["avg_bp"] == pytest.approx(10.0, abs=0.01) and c["miss"] == 0
    assert m.candles("ETH", 3600, 0, 3600) and bk.n == 1         # часовые не сверяем


def test_default_source_is_bybit(monkeypatch):
    monkeypatch.delenv("PRICE_SOURCE", raising=False)
    m = market.make_market()
    assert isinstance(m.primary, BybitMarket) and isinstance(m.backup, market.CoinbaseMarket)
    monkeypatch.setenv("PRICE_SOURCE", "coinbase")
    assert isinstance(market.make_market().primary, market.CoinbaseMarket)


def test_heartbeat_shows_price_source(tmp_path):
    from tradebot.crypto import sentinel
    (tmp_path / "price_source.json").write_text(json.dumps({"source": "bybit", "primary": 10, "backup": 1,
        "no_symbol": ["XMR"], "errors": 0, "compare": {"BTC": {"n": 5, "avg_bp": 2.0, "max_bp": 6.0, "miss": 0}}}))
    p = sentinel._prices(tmp_path)
    assert p["source"] == "bybit" and p["avg_bp"] == 2.0 and p["max_bp"] == 6.0 and p["no_symbol"] == ["XMR"]


def test_bybit_retcode_10006_is_retried_not_fallback(monkeypatch):
    """03.12: лимит Bybit приходит как retCode 10006 при HTTP 200 — повторяем, а не уходим на запасной Coinbase."""
    monkeypatch.setattr(market.time, "sleep", lambda s: None)
    sess = _Sess(["BTCUSDT"], [(600, 100), (660, 101)])
    real, n = sess.get, {"k": 0}

    def flaky(url, params=None, timeout=None):
        if url.endswith("kline") and n["k"] == 0:
            n["k"] += 1
            return _Resp({"retCode": 10006, "retMsg": "Too many visits. Exceeded the API Rate Limit."})
        return real(url, params, timeout)
    sess.get = flaky
    bars = BybitMarket(sess).candles("BTC", 60, 600, 720)
    assert [b.t for b in bars] == [600, 660] and n["k"] == 1


def test_limit_wait_uses_reset_header(monkeypatch):
    monkeypatch.setattr(market.time, "time", lambda: 1000.0)
    r = _Resp({})
    r.headers = {"X-Bapi-Limit-Reset-Timestamp": "1000300"}
    assert abs(market._limit_wait(r, 0) - 0.3) < 1e-9
    r.headers = {"X-Bapi-Limit-Reset-Timestamp": "1099000"}
    assert market._limit_wait(r, 0) == 2.0
    assert market._limit_wait(_Resp({}), 1) == 1.0
