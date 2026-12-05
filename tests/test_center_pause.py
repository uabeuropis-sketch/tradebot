"""05.12 аудитор п. 9: sch_cta15 стоял на паузе Центра без условия. Правило 8: на демо пауза Центра — размер ×0,5
с тенью полного размера, а не стоп; живые деньги — пауза как была."""
from types import SimpleNamespace

from tradebot.crypto import pauses, rulebook


def test_center_pause_on_demo_is_half_not_block(monkeypatch):
    monkeypatch.delenv("CENTER_PAUSE_HALF", raising=False)
    monkeypatch.setenv("BRAIN_MODE", "fast")
    e = SimpleNamespace(bot_paused={"sch_cta15": "Центр: 🧭 Центр вмешался", "grid": "сбой кода: KeyError"})
    assert pauses.center_half(e, "sch_cta15") and not pauses.blocks(e, "sch_cta15")
    assert pauses.blocks(e, "grid")                     # другие паузы не трогаем
    assert not pauses.blocks(e, "trend")
    assert rulebook.key_of("пауза Центра: 🧭 Центр вмешался") == "пауза Центра"


def test_center_pause_stays_block_when_careful_or_off(monkeypatch):
    e = SimpleNamespace(bot_paused={"sch_cta15": "Центр: пауза"})
    monkeypatch.setenv("BRAIN_MODE", "careful")
    assert pauses.blocks(e, "sch_cta15")
    monkeypatch.setenv("BRAIN_MODE", "fast")
    monkeypatch.setenv("CENTER_PAUSE_HALF", "off")
    assert pauses.blocks(e, "sch_cta15")
