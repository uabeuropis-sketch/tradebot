"""03.12: ротация журналов состояния — файлы арены росли на 1–2 МБ/ч, служба падала по памяти."""
import csv
import gzip
import os
import threading
import time

from tradebot.crypto import logrotate as L


def _write(p, n, multiline=False):
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "id", "text"])
        for i in range(n):
            w.writerow([f"2026-12-03T{i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00", f"R{i}",
                        ("причина 1\nпричина 2\n2026 год" if multiline else "x" * 40)])


def _rows(p):
    with (gzip.open(p, "rt", newline="") if p.suffix == ".gz" else p.open(newline="")) as fh:
        return list(csv.reader(fh))


def test_rotation_keeps_every_record_and_tail_with_multiline_fields(tmp_path):
    p = tmp_path / "dossiers.csv"
    _write(p, 20000, multiline=True)
    full = _rows(p)
    msg = L.rotate_file(p, rotate_mb=0.5, keep_mb=0.2)
    assert "dossiers.csv" in msg and p.stat().st_size < 0.3 * (1 << 20)
    new = _rows(p)
    (arch,) = (tmp_path / "archive").glob("dossiers-*.csv.gz")
    old = _rows(arch)
    assert new[0] == full[0] and old[0] == full[0]               # заголовок и там, и там
    assert old + new[1:] == full                                  # ни одна запись не потеряна и не разорвана
    assert new[-1][1] == "R19999" and all(r[2].count("\n") == 2 for r in new[1:])


def test_small_files_and_ledgers_are_not_rotated(tmp_path):
    for name in ("trades.csv", "journal.csv", "decisions.csv"):
        _write(tmp_path / name, 3000)
    size = (tmp_path / "trades.csv").stat().st_size
    assert L.rotate_file(tmp_path / "trades.csv", rotate_mb=0.01, keep_mb=0.005) == ""      # учётная книга
    assert (tmp_path / "trades.csv").stat().st_size == size
    assert L.rotate_file(tmp_path / "decisions.csv", rotate_mb=50, keep_mb=20) == ""        # маленький файл
    assert not (tmp_path / "archive").exists()


def test_tick_hourly_under_locks_and_prunes_old_archives(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "ROTATE_MB", 0.1)
    monkeypatch.setattr(L, "KEEP_MB", 0.05)
    (tmp_path / "arena").mkdir()
    _write(tmp_path / "arena" / "chronicle.csv", 5000)
    old = tmp_path / "arena" / "archive"
    old.mkdir()
    stale = old / "chronicle-20261101-0000.csv.gz"
    stale.write_bytes(b"")
    os.utime(stale, (time.time() - 30 * 86400,) * 2)
    L._last.clear()
    lk_main, lk_arena = threading.RLock(), threading.RLock()
    out = L.tick(tmp_path, lk_main, lk_arena, now=time.time())
    assert len(out) == 1 and "arena/chronicle.csv" in out[0]
    assert not stale.exists() and len(list(old.glob("chronicle-*.gz"))) == 1
    assert L.tick(tmp_path, lk_main, lk_arena, now=time.time()) == []                # второй раз за час — нет
