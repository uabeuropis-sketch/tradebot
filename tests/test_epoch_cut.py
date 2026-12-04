"""04.12 эпоха: одна граница «новый счёт» для всего, что наказывает по итогам сделок."""
import json

from tradebot.crypto import epoch


def test_cut_reset_and_main_epoch(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_EPOCH_UTC", "2026-12-04T06:00:00+00:00")
    assert epoch.cut(tmp_path) == 0.0                                       # арена без сброса — без границы
    assert epoch.cut(tmp_path, main=True) == epoch.main_since()
    (tmp_path / "reset_a.json").write_text(json.dumps({"phase": "done", "t_begin": 1_900_000_000}))
    (tmp_path / "reset_b.json").write_text(json.dumps({"phase": "fresh", "t_begin": 1_950_000_000}))
    assert epoch.cut(tmp_path) == 1_900_000_000                             # незавершённый сброс не считается
    assert epoch.cut(tmp_path, main=True) == 1_900_000_000


def test_booktilt_ignores_snapshots_before_reset(tmp_path):
    from tradebot.crypto import booktilt
    snaps = [{"t": 100.0, "pnl": {"trend": -300.0}, "eq": {"trend": 1000.0}, "n": {"trend": 40}},
             {"t": 200.0, "pnl": {"trend": 0.0}, "eq": {"trend": 1000.0}, "n": {"trend": 0}}]
    (tmp_path / "reset_x.json").write_text(json.dumps({"phase": "done", "t_begin": 150}))
    cut = epoch.cut(tmp_path)
    kept = [s for s in snaps if s["t"] >= cut]
    assert booktilt.multipliers(kept) == ({}, {})                           # старый счёт долю тренда не режет
