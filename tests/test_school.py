"""Единая база мозга и центр обучения (30.11.2026)."""
import csv
import gzip
import json
import random
import sqlite3

from tradebot.crypto import braindb, school, tradedb


def _write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in header})


def _state(tmp_path, n=60):
    rnd = random.Random(3)
    closed, feats = [], []
    for i in range(n):
        h = 10 + i
        t_in = f"2026-11-{1 + h // 24:02d} {h % 24:02d}:00"
        rsi = rnd.uniform(20, 80)
        win = rsi < 45                       # прибыльны входы при низком RSI — это должна найти математика
        close = f"2026-11-{1 + (h + 2) // 24:02d}T{(h + 2) % 24:02d}:00:00"
        closed.append({"id": f"А-{i}", "close_utc": close, "bot": "fastbo", "base": "fastbo", "coin": "SOL",
                       "side": "лонг", "hold_h": "2", "pnl": "10" if win else "-10", "pnl_pct": "0.01" if win else "-0.01"})
        closed.append({"id": f"А-s{i}", "close_utc": close, "bot": "fastbo_trail", "base": "fastbo", "coin": "SOL",
                       "side": "лонг", "hold_h": "2", "pnl": "12" if win else "-9"})
        feats.append({"time_utc": t_in, "coin": "SOL", "close": "100", "rsi": f"{rsi:.2f}",
                      "adx": f"{rnd.uniform(10, 40):.2f}", "fwd_ret_1h": "0.01"})
    _write(tmp_path / "arena" / "tradedb" / "index.csv", tradedb.INDEX_HEADER, closed)
    _write(tmp_path / "features.csv", ["time_utc", "coin", "close", "rsi", "adx", "fwd_ret_1h"], feats)
    _write(tmp_path / "stocks" / "trades.csv", ["time_utc", "bot", "symbol", "qty", "price", "pnl", "reason"],
           [{"time_utc": "2026-11-30T15:00:00", "bot": "orb_4x", "symbol": "QQQ", "qty": "3", "price": "500", "pnl": "0"},
            {"time_utc": "2026-11-30T16:00:00", "bot": "orb_4x", "symbol": "QQQ", "qty": "-3", "price": "505", "pnl": "15"}])
    _write(tmp_path / "requests.csv", ["time_utc", "id", "from", "kind", "text", "status"],
           [{"time_utc": "2026-11-29T10:00:00", "id": "7", "from": "Сергей", "kind": "идея", "text": "усреднять SOL на −5%"}])


def test_build_keeps_own_tables_and_is_atomic(tmp_path):
    _state(tmp_path)
    c = braindb.build(tmp_path)
    assert c["closed"] == 120 and c["fills"] == 2 and c["features"] == 60 and c["messages"] == 1
    con = braindb.connect(tmp_path)
    con.execute("INSERT INTO lessons VALUES ('2026-11-29','x','a','b','c','d','e','{}')")
    con.commit()
    con.close()
    braindb.build(tmp_path)                                   # пересборка не теряет уроки
    con = sqlite3.connect(braindb.db_path(tmp_path))
    assert con.execute("SELECT COUNT(*) FROM lessons").fetchone()[0] == 1
    assert con.execute("SELECT pnl FROM fills WHERE source='stocks' AND action='закрыта'").fetchone()[0] == 15


def test_school_cycle_registry_math_and_journal(tmp_path):
    _state(tmp_path)

    class A:
        arena_names = ["fastbo", "fastbo_trail"]
    text = school.run(tmp_path, A(), stocks_text="Всего $10,000", council_text="совет", now=1_796_000_000, use_ai=False)
    con = sqlite3.connect(braindb.db_path(tmp_path))
    st = dict(con.execute("SELECT id, status FROM hypotheses").fetchall())
    assert st["тень:fastbo_trail"] == "подтверждена"              # 60 сделок, итог лучше базы
    assert st["идея:7"] == "новая"
    les = con.execute("SELECT found, understood, apply FROM lessons").fetchone()
    assert "rsi" in les[1] and "Подтверждены" in les[2]
    assert "Центр обучения" in text and "Выяснили" in text
    assert school.memory(tmp_path)[0]["day"] == "2026-11-30"


def test_backup_and_restore(tmp_path):
    _state(tmp_path)

    class A:
        arena_names = ["fastbo", "fastbo_trail"]
    school.run(tmp_path, A(), now=1_796_000_000, use_ai=False)
    files = braindb.backup(tmp_path, tmp_path / "out")
    assert "brain/brain.db.gz" in files and "Журнал обучения" in (tmp_path / "out" / "brain" / "lessons.md").read_text()
    braindb.db_path(tmp_path).unlink()                         # база пропала
    n = braindb.restore_own(tmp_path, tmp_path / "out" / "brain" / "brain.db.gz")
    assert n >= 3
