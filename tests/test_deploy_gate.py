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


def test_gate_tests_yield_to_bots_on_memory(monkeypatch):
    """02.12 (В-11): тесты ворот не душат ботов — мало памяти или убиты потолком службы → «сервер занят»."""
    import importlib.util
    import subprocess
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("self_update_t", Path(__file__).resolve().parents[1] / "scripts" / "self_update.py")
    su = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(su)
    calls = []
    monkeypatch.setattr(su, "free_mb", lambda: 120.0)
    monkeypatch.setattr(su, "run", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    assert su.run_tests() is None and calls == []                     # памяти мало — тесты не запускаем
    monkeypatch.setattr(su, "free_mb", lambda: 800.0)
    monkeypatch.setattr(su, "run", lambda *a, **k: subprocess.CompletedProcess(a, -9, "", ""))
    assert su.run_tests() is None                                     # убиты потолком памяти — не вина версии
    monkeypatch.setattr(su, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "", ""))
    r = su.run_tests()
    assert r.returncode == 0 and r.args[:3] == ["nice", "-n", "19"]


def test_bot_service_has_memory_cap():
    """02.12: без потолка памяти боты вешали всю машину вместе со сторожем и стоп-дублёром."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "deploy"
    bots = (root / "tradebot-crypto.service").read_text()
    upd = (root / "tradebot-update.service").read_text()
    cap = lambda t: int(re.search(r"^MemoryMax=(\d+)M$", t, re.M).group(1))
    brain = (root / "tradebot-brain.service").read_text()
    # 04.12: сервер 8 ГБ + swap 2 ГБ (mercury-ams); боты ≥1600 (пик 0,9 ГБ на сбросе), обновление ≤1,2 ГБ,
    # боты + обновление + мозг ≤ 6,5 ГБ — остаток системе и арене
    assert cap(bots) >= 1600 and cap(upd) <= 1200 and cap(bots) + cap(upd) + cap(brain) <= 6500
    assert "Restart=always" in bots
