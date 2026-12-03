"""03.12 А-6: жёсткий Т-3 (CODEX_T3_BLOCK) — тренд и пробой не догоняют ход ≥ N диапазонов, остальные боты как раньше."""
from types import SimpleNamespace

from tradebot.crypto.brain import t3_block_why
from tradebot.crypto.market import Bar


def _eng(step: float) -> SimpleNamespace:
    bars, px = [], 100.0
    for i in range(40):
        px += step
        bars.append(Bar(i * 3600, px - step, px + 0.5, px - 0.5, px))
    return SimpleNamespace(hist={"ETH": bars}, desk_base={}, bot_base={})


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("CODEX_T3_BLOCK", raising=False)
    assert t3_block_why(_eng(-1.0), "trend", "ETH", -1) == ""


def test_blocks_chasing_trend_short(monkeypatch):
    monkeypatch.setenv("CODEX_T3_BLOCK", "5")
    e = _eng(-1.0)                          # падение 24 пункта за сутки при диапазоне ~1.5 — далеко за порогом
    assert "Т-3 жёсткий" in t3_block_why(e, "trend", "ETH", -1)
    assert "Т-3 жёсткий" in t3_block_why(e, "breakout", "ETH", -1)
    assert t3_block_why(e, "trend", "ETH", +1) == ""       # против хода — не догонялка, решает Т-2
    assert t3_block_why(e, "grid", "ETH", -1) == ""        # сетку и лесенку правило не трогает
    assert t3_block_why(e, "trend", "BTC", -1) == ""       # нет свечей — нет отказа


def test_small_move_passes(monkeypatch):
    monkeypatch.setenv("CODEX_T3_BLOCK", "5")
    assert t3_block_why(_eng(-0.02), "trend", "ETH", -1) == ""
