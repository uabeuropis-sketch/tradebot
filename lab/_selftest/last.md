# Тесты новой версии на сервере

2026-12-01 14:45 UTC, итог pytest: 1, упало: 1

### tests/test_export_update.py::test_build_exports_only_whitelist_without_secrets (call)
```
tmp_path = PosixPath('/tmp/pytest-of-bot/pytest-62/test_build_exports_only_whitel0')

    def test_build_exports_only_whitelist_without_secrets(tmp_path):
        st, env = _state(tmp_path)
        (st / "secret.txt").write_text("не должен уехать")
        out = tmp_path / "repo"
        files = build(st, out, env, log_text=f"Traceback ... {TOKEN} ... ***")
>       assert set(files) == {"latest/journal.csv", "latest/decisions.csv", "latest/state.json",
                              "latest/summary.md", "latest/service_log.txt", "latest/settings.md"}
E       AssertionError: assert {'latest/deci...mary.md', ...} == {'latest/deci...t/summary.md'}
E         
E         Extra items in the left set:
E         'latest/update_log.txt'
E         Use -v to get more diff

tests/test_export_update.py:51: AssertionError
```