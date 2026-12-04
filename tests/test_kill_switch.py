"""Выключатель /kill (разбор фондов 03.12): закрывает всё и не пускает входы."""
import tempfile
from pathlib import Path

from tradebot.crypto import drills


def test_kill_switch_drill():
    with tempfile.TemporaryDirectory() as d:
        st, det = drills.d_kill_switch(Path(d))
    assert st == "ok", det


def test_kill_reports_what_was_not_closed():
    with tempfile.TemporaryDirectory() as d:
        e = drills._engine(Path(d))
        e.account.gate = None
        e.account.fill("trend", "BTC", 100 / e.prices["BTC"], e.prices["BTC"], False, "тест")
        e.prices.pop("BTC")
        msg = e.kill()
    assert "НЕ закрыто" in msg and "trend BTC" in msg and e.paused.startswith("kill")
