import importlib.util
import calendar
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _rc():
    spec = importlib.util.spec_from_file_location("run_crypto_ln", ROOT / "scripts" / "run_crypto.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_learning_waits_for_night(tmp_path, monkeypatch):
    rc = _rc()
    calls = []
    monkeypatch.setattr(rc, "learning", lambda eng, panel, arena=None: calls.append(1))
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path))
    (tmp_path / rc.LEARN_MARK).write_text("{}")
    day = calendar.timegm((2026, 12, 3, 17, 30, 0))      # 17:30 UTC — торговые часы США
    assert rc.learning_night_tick(eng, None, None, now=day) is False and not calls
    night = calendar.timegm((2026, 12, 4, 1, 5, 0))
    assert rc.learning_night_tick(eng, None, None, now=night) is True and calls == [1]
    assert not (tmp_path / rc.LEARN_MARK).exists()
    assert rc.learning_night_tick(eng, None, None, now=night + 60) is False and calls == [1]   # один раз за ночь


def test_learning_does_not_wait_a_whole_day(tmp_path, monkeypatch):
    """П-037 (04.12): разбор прошёл в 17:30 UTC — отметка не ждёт следующей ночи больше LEARN_MAX_WAIT_H (6 ч)."""
    import json
    rc = _rc()
    calls = []
    monkeypatch.setattr(rc, "learning", lambda eng, panel, arena=None: calls.append(1))
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path))
    t0 = calendar.timegm((2026, 12, 3, 17, 30, 0))
    (tmp_path / rc.LEARN_MARK).write_text(json.dumps({"t": t0}))
    assert rc.learning_night_tick(eng, None, None, now=t0 + 3600) is False and not calls
    assert rc.learning_night_tick(eng, None, None, now=t0 + 6 * 3600 + 60) is True and calls == [1]
