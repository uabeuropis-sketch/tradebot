"""База знаний ИИ-помощника: документы модели на месте и попадают в ответ (просьба 01.12: полные ответы по стратегии)."""
from tradebot.crypto import assistant


def test_all_knowledge_docs_exist():
    for name, _ in assistant.KNOWLEDGE_DOCS:
        assert (assistant.REPO / "docs" / name).exists(), name


def test_knowledge_has_strategy_rules_and_dates():
    t = assistant.knowledge_text()
    for must in ("Mercury 2.0", "v2", "золотой стоп", "стоп-кран", "8.12", "5–6.12", "Журнал решений"):
        assert must in t, must
    assert len(t) < 120_000                      # потолок: база не должна разрастаться без меры
    assert assistant.knowledge_text() is t       # без изменений документов — из кэша


def test_ask_sends_knowledge_as_cached_system(monkeypatch):
    import sys
    import types
    seen = {}

    class Msgs:
        def create(self, **kw):
            seen.update(kw)
            return types.SimpleNamespace(stop_reason="end_turn",
                                         content=[types.SimpleNamespace(type="text", text="ответ")])

    fake = types.ModuleType("anthropic")
    fake.Anthropic = lambda: types.SimpleNamespace(beta=types.SimpleNamespace(messages=Msgs()))
    fake.APIConnectionError = type("E1", (Exception,), {})
    fake.APIStatusError = type("E2", (Exception,), {})
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert assistant.ask("почему лесенка выключена?", "данные") == "🤖 ответ"
    sysb = seen["system"]
    assert sysb[0]["text"] == assistant.SYSTEM and "STRATEGY_V2_RU" in sysb[1]["text"]
    assert sysb[1]["cache_control"]["type"] == "ephemeral"
