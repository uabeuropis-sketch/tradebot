"""Ворота выкладки на сервере: тяжёлые прогоны истории не держат установку новой версии (01.12)."""
from pathlib import Path

import conftest


def test_slow_tests_exist_and_gate_only_on_server(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for nodeid in conftest.SLOW:                       # переименовали тест — список не должен молча устареть
        f, name = nodeid.split("::")
        assert f"def {name}(" in (root / f).read_text(encoding="utf-8"), nodeid
    monkeypatch.delenv("TRADEBOT_FULL_TESTS", raising=False)
    assert conftest.deploy_gate("tradebot-next")
    assert not conftest.deploy_gate("tradebot")
    monkeypatch.setenv("TRADEBOT_FULL_TESTS", "1")
    assert not conftest.deploy_gate("tradebot-next")
