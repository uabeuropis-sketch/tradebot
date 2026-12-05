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


def _arena_eng(tmp_path, rows, now, bot="ladder_tight"):
    import csv
    from datetime import datetime, timezone
    from types import SimpleNamespace
    j = tmp_path / "journal.csv"
    with j.open("w", newline="") as fh:
        w = csv.DictWriter(fh, ["time_utc", "bot", "coin", "side", "realized_pnl", "fee"])
        w.writeheader()
        for t, pnl in rows:
            w.writerow({"time_utc": datetime.fromtimestamp(t, timezone.utc).isoformat(), "bot": bot, "coin": "ETH",
                        "side": "buy", "realized_pnl": pnl, "fee": 0})
    return SimpleNamespace(now=now, cfg=SimpleNamespace(state_dir=str(tmp_path)),
                           account=SimpleNamespace(journal=str(j)), arena_names=[bot], persist=True)


def test_c5_not_softer_when_fresh_trades_lose(tmp_path, monkeypatch):
    """05.12: граница эпохи сдвинута на сброс 07:45 NY. Бот с минусом до сброса и минусом после (мало сделок) — С-5
    судит окном с прежней границы; с плюсом после сброса — только свежими сделками (старый минус не держит)."""
    from tradebot.crypto import codex
    monkeypatch.setenv("EPOCH_UTC", "2026-12-04T12:45:00+00:00")
    monkeypatch.setenv("EPOCH_PREV_AT", "2026-12-04T06:00:00+00:00")
    ep, prev = epoch.global_since(), epoch.prev_since()
    old = [(prev + 60 * i, -3) for i in range(22)]
    eng = _arena_eng(tmp_path, old + [(ep + 60 * i, -2) for i in range(5)], ep + 7200)
    n, tot, _, _ = codex.expectancy(eng, "ladder_tight")
    assert n == 27 and tot < 0                                               # не мягче: судят с прежней границы
    eng = _arena_eng(tmp_path, old + [(ep + 60 * i, 2) for i in range(5)], ep + 7200)
    n, tot, _, _ = codex.expectancy(eng, "ladder_tight")
    assert n == 5 and tot > 0                                                # свежий плюс — старый минус не судит


def test_experiment_control_keeps_its_window(tmp_path, monkeypatch):
    """C5-TWIN: контроль судится окном с начала эксперимента, даже когда общая граница сдвинута позже."""
    from tradebot.crypto import codex
    monkeypatch.setenv("EPOCH_UTC", "2026-12-04T12:45:00+00:00")
    monkeypatch.setenv("EPOCH_EXPERIMENTS", "orig_ladder=2026-12-04T06:00:00+00:00")
    ep = epoch.global_since()
    x = epoch.experiment_since("orig_ladder")
    eng = _arena_eng(tmp_path, [(x + 60 * i, 1) for i in range(10)] + [(ep + 60, 1)], ep + 7200, bot="orig_ladder")
    assert codex.exp_since(eng, "orig_ladder") == x
    assert codex.expectancy(eng, "orig_ladder")[0] == 11
    assert epoch.experiment_since("grid_same") is None
