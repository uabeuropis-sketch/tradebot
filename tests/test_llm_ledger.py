from types import SimpleNamespace

from tradebot import llm_ledger as L


def test_note_and_summary_split_trading_and_other(tmp_path):
    u = SimpleNamespace(input_tokens=1_000_000, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0)
    now = 1796265600.0   # 2026-12-03
    L.note("мозг", L.TRADING, "claude-opus-5-5", u, tmp_path, now)
    L.note("ответы людям", L.OTHER, "claude-haiku-5-5", u, tmp_path, now)
    s = L.summary(tmp_path, "2026-12-03")
    assert s[L.TRADING]["calls"] == 1 and abs(s[L.TRADING]["usd"] - 4.0) < 1e-6
    assert abs(s[L.OTHER]["usd"] - 1.0) < 1e-6
    assert "торговля" in L.text(tmp_path, "2026-12-03")


def test_note_never_raises(tmp_path):
    assert L.note("x", L.OTHER, "m", None, tmp_path / "nope" / "deeper") == 0.0
