"""04.12: не-крипто перпы Bybit (золото, нефть, валюта, индексы) на арене — tradfi.py."""
from tradebot.crypto import tradfi
from tradebot.crypto.bybit_mirror import candidates


def test_tickers_map_to_bybit_symbols():
    syms = {c: candidates(c)[0][0] for c in tradfi.KINDS}
    assert syms["XAU"] == "XAUUSDT" and syms["CL"] == "CLUSDT" and syms["EURUSD"] == "EURUSDUSDT"
    assert syms["USDJPY"] == "USDJPYUSDT" and syms["QQQ"] == "QQQUSDT"


def test_flags_and_switch(monkeypatch):
    monkeypatch.delenv("ARENA_TRADFI", raising=False)
    monkeypatch.delenv("TRADFI_COINS", raising=False)
    assert tradfi.is_tradfi("XAU") and not tradfi.is_tradfi("BTC") and not tradfi.is_tradfi("PAXG")
    assert tradfi.market_of("CL") == "oil" and tradfi.market_of("EURUSD") == "forex" and tradfi.market_of("SOL") == "crypto"
    assert "XAU" in tradfi.coins()
    monkeypatch.setenv("ARENA_TRADFI", "off")
    assert tradfi.coins() == []


def test_history_market_only_for_tradfi():
    sentinel = object()
    assert tradfi.history_market("SOL", sentinel) is sentinel
    assert type(tradfi.history_market("XAU", sentinel)).__name__ == "BybitMarket"


def test_arena_default_has_tradfi_and_no_btc_link():
    from tradebot.crypto import arena, codex_audit
    if tradfi.on():
        assert "XAU" in arena.ARENA_EXTRA_DEFAULT.split(",")
    assert {"XAU", "CL", "EURUSD"} <= codex_audit.NO_BTC_LINK


def test_tradfi_not_in_crypto_breadth():
    from tradebot.crypto import strategies
    strategies.BREADTH.clear()

    class B(strategies.Bot):
        pass
    b = B.__new__(B)
    b.reg_fast, b.breadth_key = (2, 1), "t"
    from tradebot.crypto.market import Bar
    h = [Bar(i * 3600, 1, 1, 1, 1 + i) for i in range(5)]
    b._fast_regime(h, "XAU")
    assert "XAU" not in strategies.BREADTH.get("t", {}).get("coins", {})
    b._fast_regime(h, "SOL")
    assert "SOL" in strategies.BREADTH["t"]["coins"]


def test_market_side_guard_skips_tradfi(monkeypatch):
    from types import SimpleNamespace
    from tradebot.crypto.brain import Brain
    from tradebot.crypto.market import Bar
    monkeypatch.setenv("MARKET_SIDE_GUARD", "on")
    h = [Bar(i * 3600, 1, 1, 1, 100 + i) for i in range(100)]          # BTC растёт
    br = Brain.__new__(Brain)
    br.eng = SimpleNamespace(hist={"BTC": h, "XAU": h, "SOL": h}, ADAPT_REG=(72, 24))
    assert br._btc_side("XAU")[0] == 0
    assert br._btc_side("BTC")[0] == 1
