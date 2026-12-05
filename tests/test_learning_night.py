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


def test_learner_crash_does_not_stop_growth_and_school(tmp_path, monkeypatch):
    """Д-12 (04.12): сбой ученика/совета обрывал всю пачку — табель роста и brain.db стояли 32 ч."""
    rc = _rc()
    from tradebot.crypto import growth, school, staff
    hit = []
    monkeypatch.setattr(rc, "_learn_council", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(school, "run", lambda *a, **k: hit.append("school") or "")
    monkeypatch.setattr(staff, "save_execution", lambda *a, **k: {})
    monkeypatch.setattr(staff, "roll_call", lambda *a, **k: [])
    monkeypatch.setattr(staff, "roll_text", lambda *a, **k: "")
    monkeypatch.setattr(staff, "execution_text", lambda *a, **k: "")
    monkeypatch.setattr(staff, "calls", lambda *a, **k: [])
    monkeypatch.setattr(growth, "record", lambda *a, **k: hit.append("growth") or [])
    panel = SimpleNamespace(digest=lambda *a, **k: None, send_photo=lambda *a, **k: None)
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path), now=calendar.timegm((2026, 12, 4, 1, 5, 0)))
    rc.learning(eng, panel, None)
    assert hit == ["growth", "school"]                       # 04.12: дешёвый табель — до тяжёлого центра обучения


def test_braindb_build_streams_rows(tmp_path):
    """04.12: brain.db собирается потоком (пачками в базу), счёт строк тот же, что у списков."""
    from tradebot.crypto import braindb
    (tmp_path / "arena").mkdir()
    rows = "time_utc,id,bot,coin,action,side,usd,price,result_usd,fee,reason,brain\n" + "".join(
        f"2026-12-04T00:{i % 60:02d}:00,{i},grid,BTC,сделка,лонг,10,100,0,0.01,x,\n" for i in range(12_345))
    (tmp_path / "arena" / "trades.csv").write_text(rows)
    braindb._Sink.BATCH = 1000
    try:
        counts = braindb.build(tmp_path)
    finally:
        braindb._Sink.BATCH = 5000
    assert counts["fills"] == 12_345 == len(braindb._rows(tmp_path)["fills"])


def test_learning_heals_when_growth_is_stale(tmp_path, monkeypatch):
    """П-037: отметки нет, табель роста стоит 34 ч — пачка запускается сама, раз в 12 ч и не во время сброса."""
    import os
    rc = _rc()
    calls = []
    monkeypatch.setattr(rc, "learning", lambda eng, panel, arena=None: calls.append(1))
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path))
    now = calendar.timegm((2026, 12, 4, 5, 20, 0))
    g = tmp_path / "growth.csv"
    g.write_text("x\n")
    os.utime(g, (now - 10 * 3600, now - 10 * 3600))
    assert rc.learning_night_tick(eng, None, None, now=now) is False and not calls          # свежий — не трогаем
    os.utime(g, (now - 34 * 3600, now - 34 * 3600))
    quiet = calendar.timegm((2026, 12, 4, 5, 50, 0))
    assert rc.learning_night_tick(eng, None, None, now=quiet) is False and not calls        # сброс счетов — ждём
    assert rc.learning_night_tick(eng, None, None, now=now) is True and calls == [1]
    assert rc.learning_night_tick(eng, None, None, now=now + 3600) is False and calls == [1]  # не чаще раза в 12 ч


def test_learning_heal_retries_after_crash(tmp_path, monkeypatch):
    """04.12: пачку самолечения убил OOM (learning не вернулся) — повтор через час, а не через 12 ч; дошла — хватит."""
    import json
    import os
    rc = _rc()
    calls = []
    monkeypatch.setattr(rc, "learning", lambda eng, panel, arena=None: calls.append(1))
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path))
    now = calendar.timegm((2026, 12, 4, 6, 40, 0))
    g = tmp_path / "growth.csv"
    g.write_text("x\n")
    os.utime(g, (now - 34 * 3600, now - 34 * 3600))
    (tmp_path / "learning_heal.json").write_text(json.dumps({"t": now - 3700, "n": 1, "done": False}))  # прошлую убили
    assert rc.learning_night_tick(eng, None, None, now=now) is True and calls == [1]
    assert json.loads((tmp_path / "learning_heal.json").read_text())["done"] is True
    assert rc.learning_night_tick(eng, None, None, now=now + 2 * 3600) is False and calls == [1]


def test_learning_heals_when_pack_files_stale_but_growth_fresh(tmp_path, monkeypatch):
    """05.12, вызов №670: часовой чекап держит growth.csv свежим, а пачка не шла 31 ч (execution.json, ученик,
    brain.db старые) — самолечение должно смотреть на файлы самой пачки, а не на табель роста."""
    import os
    rc = _rc()
    calls = []
    monkeypatch.setattr(rc, "learning", lambda eng, panel, arena=None: calls.append(1))
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path))
    now = calendar.timegm((2026, 12, 5, 14, 40, 0))
    g, ex = tmp_path / "growth.csv", tmp_path / "execution.json"
    g.write_text("x\n")
    ex.write_text("{}")
    os.utime(g, (now - 600, now - 600))                       # табель обновил часовой чекап
    os.utime(ex, (now - 31 * 3600, now - 31 * 3600))          # а пачка не доходила 31 ч
    assert rc.learning_night_tick(eng, None, None, now=now) is True and calls == [1]
    (tmp_path / "learning_heal.json").unlink()
    (tmp_path / rc.LEARN_DONE).write_text("{}")
    os.utime(tmp_path / rc.LEARN_DONE, (now - 3600, now - 3600))   # пачка дошла час назад — не трогаем
    assert rc.learning_night_tick(eng, None, None, now=now) is False and calls == [1]
