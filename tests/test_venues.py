"""04.12: монеты «только Alpaca» — та же крипто-книга, исполнение на Alpaca, только лонг (venues.py)."""
import json

from tradebot.crypto import venues
from tradebot.crypto.alpaca_mirror import AlpacaCryptoMirror


BYBIT = {"BTCUSDT", "ETHUSDT", "1000PEPEUSDT", "SHIB1000USDT", "AAVEUSDT", "XTZUSDT"}


def test_diff_respects_multiplier_symbols_and_stables():
    got = venues.diff(["BTC", "ETH", "PEPE", "SHIB", "AAVE", "XTZ", "BAT", "MKR", "USDC", "USDT"], BYBIT)
    assert got == ["BAT", "MKR"]


def test_refresh_writes_file_and_keeps_old_on_error(tmp_path, monkeypatch):
    monkeypatch.delenv("ALPACA_ONLY_COINS", raising=False)
    monkeypatch.delenv("ALPACA_ONLY", raising=False)
    d = venues.refresh(tmp_path, force=True, alpaca=["BTC", "BAT", "USDC"], bybit=BYBIT)
    assert d["alpaca_only"] == ["BAT"]
    assert venues.alpaca_only(tmp_path) == ["BAT"]
    assert venues.long_only("BAT", tmp_path) and not venues.long_only("BTC", tmp_path)
    d2 = venues.refresh(tmp_path, force=True, alpaca=["BTC"], bybit=set())    # пустой Bybit — ошибка, список прежний
    assert d2["alpaca_only"] == ["BAT"] and d2["error"]
    monkeypatch.setenv("ALPACA_ONLY", "off")
    assert venues.alpaca_only(tmp_path) == []


class _Http:
    def __init__(self):
        self.posts = []

    def request(self, method, url, params=None, json=None, timeout=None, headers=None):
        class R:
            status_code = 200

            def __init__(self, body):
                self.body = body

            def json(self):
                return self.body
        if method == "POST":
            self.posts.append(json)
            return R({"id": "1"})
        if url.endswith("/v2/positions"):
            return R([{"symbol": "BATUSD", "qty": "100"}, {"symbol": "ETHUSD", "qty": "1"}, {"symbol": "SPY", "qty": "5"}])
        if url.endswith("/v2/account"):
            return R({"equity": "10000", "cash": "10000"})
        return R([])


def test_missing_mode_trades_only_alpaca_coins_and_never_shorts(tmp_path):
    http = _Http()
    m = AlpacaCryptoMirror(tmp_path, "k", "s", session=http, name="alpaca_only")
    m.base = "x"
    m.rules = {"BAT/USD": {"step": 1.0, "min_qty": 1, "tick": 0.0001},
               "ETH/USD": {"step": 0.001, "min_qty": 0.001, "tick": 0.01}}
    m.only = {"BAT"}
    m.handle({"coin": "ETH", "side": "BUY", "qty": 1, "price": 3000, "bot": "cta"}, "1")   # есть на Bybit — не дублируем
    assert not http.posts
    assert set(m._held()) == {"BAT/USD"}                                   # акции и чужая крипта не наши
    m.sync_stops({("BAT", "LONG"): 0.1, ("ETH", "LONG"): 2500.0})
    assert [p["symbol"] for p in http.posts] == ["BAT/USD"] and http.posts[0]["type"] == "stop_limit"


def test_cta_long_only_coin_never_shorts():
    """Монета «только Alpaca» в тренде CTA ядра: падение — не шорт (на Alpaca нельзя), рост — лонг со стопом."""
    from tradebot.crypto import arena  # noqa: F401 — порядок импорта как в движке
    from tradebot.crypto.bear import CtaTrendBot
    from tradebot.crypto.strategies import Bar

    class _Acc:
        sleeves = {"cta_trend": type("S", (), {"pos": lambda self, c: type("P", (), {"qty": 0})()})()}

    ctx = type("C", (), {"account": _Acc()})()
    down = [Bar(t=i * 3600, open=200 - i * 0.05, high=200 - i * 0.05 + 0.5, low=200 - i * 0.05 - 0.5,
                close=200 - i * 0.05) for i in range(1300)]
    up = [Bar(t=i * 3600, open=100 + i * 0.05, high=100 + i * 0.05 + 0.5, low=100 + i * 0.05 - 0.5,
              close=100 + i * 0.05) for i in range(1300)]
    b = CtaTrendBot(["BAT"], side=0)
    b.long_only = {"BAT"}
    b.st["BAT"] = {}
    b.on_hour("BAT", down, ctx)
    assert "sig" not in b.st["BAT"]
    b.on_hour("BAT", up, ctx)
    d, stop, _, _ = b.st["BAT"]["sig"]
    assert d == 1 and stop < up[-1].close
