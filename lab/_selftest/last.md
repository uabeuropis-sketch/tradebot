# Тесты новой версии на сервере

2026-12-02 18:57 UTC, итог pytest: 1, упало: 1

### tests/test_knowledge.py::test_knowledge_has_strategy_rules_and_dates (call)
```
def test_knowledge_has_strategy_rules_and_dates():
        t = assistant.knowledge_text()
        for must in ("Mercury 2.0", "v2", "золотой стоп", "стоп-кран", "8.12", "5–6.12", "Журнал решений"):
            assert must in t, must
>       assert len(t) < 120_000                      # потолок: база не должна разрастаться без меры
        ^^^^^^^^^^^^^^^^^^^^^^^
E       AssertionError: assert 120088 < 120000
E        +  where 120088 = len('БАЗА ЗНАНИЙ MERCURY (документы модели, обновляются с каждым выпуском):\n\n===== docs/BOT_KNOWLEDGE_RU.md =====\n# Баз...ьшее из шага 2% и 2 часовых диапазонов. Контроль orig_grid. Скальп арены: не больше 2 позиций в одну сторону (#158). |')

tests/test_knowledge.py:14: AssertionError
```