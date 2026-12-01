# Тесты новой версии на сервере

2026-12-01 10:57 UTC, итог pytest: 1, упало: 1

### tests/test_advisor.py::test_brain_listens_to_learning_only_on_gated_bots (call)
```
tmp_path = PosixPath('/tmp/pytest-of-bot/pytest-57/test_brain_listens_to_learning0')

    def test_brain_listens_to_learning_only_on_gated_bots(tmp_path):
        e = _engine(tmp_path, persist=True)
>       bot = next(b for b in e.bots if b.name == "ladder")
              ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
E       StopIteration

tests/test_advisor.py:88: StopIteration
```