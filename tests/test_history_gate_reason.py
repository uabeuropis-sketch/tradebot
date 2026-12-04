"""04.12: история — техосмотр; красная с записанной причиной проходит."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("history_gate", Path(__file__).parents[1] / "scripts" / "history_gate.py")
hg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hg)


def test_reason_found_and_short_ignored():
    body = "## Зачем\n...\n**Причина history-gate:** закрыта лазейка: шорты кошелька обходили дневной стоп\n"
    assert hg.reason(body).startswith("закрыта лазейка")
    assert hg.reason("Причина history-gate: да") == ""      # отговорка короче 10 знаков — не причина
    assert hg.reason("") == ""
