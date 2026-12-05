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


def test_stretch_blocks_far_from_mean(monkeypatch):
    from tradebot.crypto.brain import stretch_why
    monkeypatch.setenv("CODEX_STRETCH_ATR", "2")
    e = _eng(-1.0)                          # цена на ~11 пунктов ниже средней за сутки при диапазоне ~1.5
    assert "далеко от средней" in stretch_why(e, "trend", "ETH", -1)
    assert "далеко от средней" in stretch_why(e, "cta", "ETH", -1)
    assert stretch_why(e, "breakout", "ETH", -1) == ""
    assert stretch_why(e, "grid", "ETH", -1) == ""
    assert stretch_why(e, "trend", "ETH", +1) == ""
    monkeypatch.setenv("CODEX_STRETCH_ATR", "0")
    assert stretch_why(e, "trend", "ETH", -1) == ""


def test_cta_only_with_extra(monkeypatch):
    monkeypatch.setenv("CODEX_T3_BLOCK", "5")
    monkeypatch.delenv("CODEX_T3_EXTRA", raising=False)
    e = _eng(-1.0)
    assert t3_block_why(e, "cta", "ETH", -1) == ""
    monkeypatch.setenv("CODEX_T3_EXTRA", "cta")
    assert "Т-3 жёсткий" in t3_block_why(e, "cta", "ETH", -1)


def test_add_to_winner_not_blocked(monkeypatch):
    """05.12: доливка в прибыльную позицию той же стороны — мягкий Т-3 (вдвое), не отказ; новый вход — отказ."""
    from tradebot.crypto.paper import Position
    monkeypatch.setenv("CODEX_T3_BLOCK", "5")
    monkeypatch.delenv("CODEX_T3_ADDS", raising=False)
    e = _eng(-1.0)
    last = e.hist["ETH"][-1].close
    pos = {"ETH": Position(qty=-1.0, avg=last + 10)}           # шорт в плюсе
    sl = SimpleNamespace(pos=lambda c: pos.get(c, Position()))
    e.account = SimpleNamespace(sleeves={"trend": sl}); e.prices = {"ETH": last}
    assert t3_block_why(e, "trend", "ETH", -1) == ""
    pos["ETH"] = Position(qty=-1.0, avg=last - 10)              # шорт в минусе — усреднение, не доливка
    assert "Т-3 жёсткий" in t3_block_why(e, "trend", "ETH", -1)
    pos["ETH"] = Position(qty=-1.0, avg=last + 10)
    monkeypatch.setenv("CODEX_T3_ADDS", "block")
    assert "Т-3 жёсткий" in t3_block_why(e, "trend", "ETH", -1)
