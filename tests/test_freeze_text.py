"""04.12: заморозка Р-5 снята 01.12 — экзамен и совет не должны писать «заморожен до 28.12»."""
from tradebot.crypto import council, exam

RES = {"day": "2026-12-06", "episodes": {"x": {"title": "Крах", "btc": -0.3, "btc_dd": -0.4, "coins": ["BTC"],
                                              "bots": {"grid": {"ret": 0.01, "dd": -0.05, "survived": True,
                                                                "trades": 3}}}}}


def test_exam_text_not_frozen(monkeypatch):
    monkeypatch.delenv("MAIN_FREEZE_UNTIL", raising=False)
    t = exam.text(RES, [])
    assert "заморожен до 28.12" not in t
    assert "не заморожен" in t


def test_exam_text_frozen_when_flag(monkeypatch):
    monkeypatch.setenv("MAIN_FREEZE_UNTIL", "2099-01-01")
    assert "заморожен до 2099-01-01" in exam.text(RES, [])


def test_council_main_frozen_flag(monkeypatch):
    monkeypatch.delenv("MAIN_FREEZE_UNTIL", raising=False)
    assert council.main_frozen() == ""
