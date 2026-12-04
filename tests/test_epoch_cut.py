"""04.12 эпоха: одна граница «новый счёт» для всего, что наказывает по итогам сделок."""
import json

from tradebot.crypto import epoch


def test_cut_reset_and_main_epoch(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_EPOCH_UTC", "2026-12-04T06:00:00+00:00")
    monkeypatch.setenv("EPOCH_UTC", "2000-01-01T00:00:00+00:00")
    assert epoch.cut(tmp_path) == epoch.global_since()                      # арена без сброса — общая эпоха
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


def test_global_epoch_binds_every_book(tmp_path, monkeypatch):
    """Правило №9: арена без своего сброса тоже не судит сделками до общей эпохи."""
    monkeypatch.setenv("EPOCH_UTC", "2026-12-04T06:00:00+00:00")
    assert epoch.cut(tmp_path) == epoch.global_since()


def test_arena_codex_c5_ignores_trades_before_epoch(tmp_path, monkeypatch):
    """Разбор 04.12: С-5 арены отклонял grid_same (+$23 после эпохи) по минусу 7 дней до неё."""
    import csv
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from tradebot.crypto import codex
    monkeypatch.setenv("EPOCH_UTC", "2026-12-04T06:00:00+00:00")
    ep = epoch.global_since()
    j = tmp_path / "journal.csv"
    with j.open("w", newline="") as fh:
        w = csv.DictWriter(fh, ["time_utc", "bot", "coin", "side", "realized_pnl", "fee"])
        w.writeheader()
        for i in range(30):                                                  # старые минусы до эпохи
            t = datetime.fromtimestamp(ep - 86400 + i * 60, timezone.utc).isoformat()
            w.writerow({"time_utc": t, "bot": "grid_same", "coin": "ETH", "side": "buy", "realized_pnl": -5, "fee": 0})
        for i in range(3):                                                   # плюсы после
            t = datetime.fromtimestamp(ep + 3600 + i * 60, timezone.utc).isoformat()
            w.writerow({"time_utc": t, "bot": "grid_same", "coin": "ETH", "side": "buy", "realized_pnl": 2, "fee": 0})
    eng = SimpleNamespace(now=ep + 7200, cfg=SimpleNamespace(state_dir=str(tmp_path)),
                          account=SimpleNamespace(journal=str(j)), arena_names=["grid_same"], persist=True)
    n, tot, _, _ = codex.expectancy(eng, "grid_same")
    assert n == 3 and tot > 0


def test_no_module_takes_reset_boundary_around_epoch_cut():
    """Класс ошибок: наказание берёт свою границу «нового счёта» мимо epoch.cut (так арена осталась без эпохи)."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parents[1] / "tradebot"
    bad = []
    for p in root.rglob("*.py"):
        if p.name == "epoch.py":
            continue
        txt = p.read_text(encoding="utf-8")
        if re.search(r"epoch\.reset_ts\(", txt):
            bad.append(str(p.relative_to(root)))
    assert not bad, f"граница эпохи мимо epoch.cut: {bad}"
