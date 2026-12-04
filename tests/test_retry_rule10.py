"""Правило №10 (04.12): после сбоя повтор через минуты (1 → 2 → 5 → 10), тревога на 3-й неудаче подряд."""
import json
import os
import time

from tradebot.crypto import drills, retry


def test_delays_grow_and_cap():
    assert [retry.delay(n) for n in (1, 2, 3, 4, 9)] == [60, 120, 300, 600, 600]


def test_retry_alerts_on_third_fail():
    r = retry.Retry()
    assert r.due(0)
    assert not r.failed(0) and not r.failed(100)
    assert r.failed(300)
    assert not r.due(400) and r.due(300 + 300)
    r.ok()
    assert r.due(301)


def test_failed_drills_rerun_in_minutes_not_hour(tmp_path):
    p = tmp_path / "drills.json"
    p.write_text(json.dumps({"fail": 2}))
    (tmp_path / "drills_runs.json").write_text(json.dumps({"fail_runs": 1}))
    now = time.time() + 600                      # файл новее кода: проверяем именно паузу
    os.utime(p, (now - 90, now - 90))
    assert drills.due(tmp_path, now, hour_utc=25)            # 90 с после первого провала — уже пора (пауза 60 с)
    (tmp_path / "drills_runs.json").write_text(json.dumps({"fail_runs": 3}))
    assert not drills.due(tmp_path, now, hour_utc=25)        # третий провал подряд — ждём 5 мин


def test_ok_drills_wait_for_schedule(tmp_path):
    p = tmp_path / "drills.json"
    p.write_text(json.dumps({"fail": 0}))
    assert not drills.due(tmp_path, time.time() + 30, hour_utc=25)


def test_run_counts_failed_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(drills, "SIGNALS", [("x", "y", "z", lambda tmp: ("fail", "нет"))])
    drills.run(tmp_path)
    drills.run(tmp_path)
    assert json.loads((tmp_path / "drills_runs.json").read_text())["fail_runs"] == 2
    monkeypatch.setattr(drills, "SIGNALS", [("x", "y", "z", lambda tmp: ("ok", ""))])
    drills.run(tmp_path)
    assert json.loads((tmp_path / "drills_runs.json").read_text())["fail_runs"] == 0
