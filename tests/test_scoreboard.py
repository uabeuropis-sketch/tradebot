"""Табло основного по стратегиям (разбор фондов 03.12)."""
import csv
import json
from datetime import datetime, timezone

from tradebot.crypto import scoreboard, tradedb


def _write(tmp, rows):
    d = tmp / "tradedb"
    d.mkdir()
    with (d / "index.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(tradedb.INDEX_HEADER)
        for t, bot, pnl in rows:
            r = dict.fromkeys(tradedb.INDEX_HEADER, "")
            r.update(id=f"{bot}{t}", close_utc=t, bot=bot, coin="BTC", pnl=pnl)
            w.writerow([r[k] for k in tradedb.INDEX_HEADER])


def test_max_dd():
    assert scoreboard.max_dd([10, -5, -20, 30]) == -25
    assert scoreboard.max_dd([1, 2]) == 0


def test_board_epoch_per_bot_and_recon(tmp_path):
    _write(tmp_path, [("2026-12-03T10:00:00+00:00", "grid", 99),     # до эпохи — не считается
                      ("2026-12-04T01:00:00+00:00", "grid", 10), ("2026-12-04T02:00:00+00:00", "grid", -4),
                      ("2026-12-04T03:00:00+00:00", "trend", -7)])
    (tmp_path / "recon.json").write_text(json.dumps({"ok": True, "detail": "счёт сходится с журналом исполнений"}))
    now = datetime(2026, 12, 5, tzinfo=timezone.utc).timestamp()
    rep = scoreboard.build(tmp_path, now=now, since="2026-12-04T00:00:00+00:00")
    by = {r["bot"]: r for r in rep["rows"]}
    assert by["grid"]["trades"] == 2 and by["grid"]["sum"] == 6 and by["grid"]["avg"] == 3 and by["grid"]["dd"] == -4
    assert by["trend"]["sum"] == -7 and rep["closed_total"] == -1 and not rep["note"]
    t = scoreboard.text(rep)
    assert "grid" in t and "✅" in t
    assert (tmp_path / "scoreboard.json").exists()


def test_board_falls_back_to_last_week_before_epoch(tmp_path):
    _write(tmp_path, [("2026-12-02T10:00:00+00:00", "grid", 5)])
    now = datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp()
    rep = scoreboard.build(tmp_path, now=now, since="2026-12-04T00:00:00+00:00")
    assert rep["trades"] == 1 and "последние 7 дней" in rep["note"]
