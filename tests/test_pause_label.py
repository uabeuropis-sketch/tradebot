"""Сторож (05.12, координатор): пауза Центра на демо в отчётах — «×0,5 (Центр)», не «пауза» (правило 8, PR 549)."""
from tradebot.crypto import fastmode, pauses


def test_center_pause_on_demo_is_labelled_half(monkeypatch):
    monkeypatch.setattr(fastmode, "mode", lambda: "fast")
    assert pauses.label("Центр: 🧭 Центр вмешался") == "×0,5 (Центр)"
    assert pauses.label("сбой кода: KeyError").startswith("⏸")


def test_center_pause_careful_stays_pause(monkeypatch):
    monkeypatch.setattr(fastmode, "mode", lambda: "careful")
    assert pauses.label("Центр: стоп").startswith("⏸")
