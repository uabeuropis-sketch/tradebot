"""04.12 аудитор: ревизия сделок раз в час отдельным потоком, без параллельных прогонов."""
import importlib.util
import sys
import types
from pathlib import Path


def _load():
    p = Path(__file__).resolve().parents[1] / "scripts" / "run_crypto.py"
    spec = importlib.util.spec_from_file_location("run_crypto_t", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_audit_runs_hourly_once(monkeypatch, tmp_path):
    rc = _load()
    calls = []
    from tradebot.crypto import audit
    monkeypatch.setattr(audit, "run", lambda sd, now: calls.append(now))
    eng = types.SimpleNamespace(cfg=types.SimpleNamespace(state_dir=tmp_path))
    assert rc.audit_hourly(eng, 10_000.0) is True
    rc._AUDIT_T.join(5)
    assert rc.audit_hourly(eng, 10_000.0 + 1800) is False     # через полчаса — нет
    assert rc.audit_hourly(eng, 10_000.0 + 3700) is True      # через час — снова
    rc._AUDIT_T.join(5)
    assert calls == [10_000.0, 13_700.0]
