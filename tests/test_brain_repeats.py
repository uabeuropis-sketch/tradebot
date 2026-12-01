"""1.12: одна и та же заявка сетки каждую минуту при «нет места» — одна запись в час и честная сводка простоя."""
import csv

from tradebot.crypto import review


def test_no_room_repeats_logged_once_per_hour(tmp_path):
    from test_tradedb import _eng
    e, _ = _eng(tmp_path)
    f = e.cfg.state_dir / "decisions.csv"
    before = len(list(csv.DictReader(f.open()))) if f.exists() else 0
    t0 = (int(e.now or 0) // 3600 + 1) * 3600
    for i in range(30):                               # 30 минут подряд одна и та же заявка
        e.now = t0 + 60 * i
        e.brain._log("grid", "SOL", -1.0, 70.0, 0.0, "отклонено", "нет места: перекос в одну сторону", "сетка шорт")
    e.now = t0 + 3600
    e.brain._log("grid", "SOL", -1.0, 70.0, 0.0, "отклонено", "нет места: перекос в одну сторону", "сетка шорт")
    rows = list(csv.DictReader(f.open()))
    assert len(rows) - before == 2                    # первая минута и следующий час
    assert e.brain.day["отклонено"] >= 31             # счётчик дня видит все


def test_digest_counts_idle_coin_hours(tmp_path):
    p = tmp_path / "decisions.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"])
        for m in range(20):
            for c in ("SOL", "ETH"):
                w.writerow([f"2026-12-01T02:{m:02d}:00+00:00", "grid", c, "sell", "64", "0", "отклонено",
                            "нет места: перекос в одну сторону", "сетка"])
    text = review.digest(tmp_path, "2026-12-01T00:00")
    assert "2 монет, 2 монето-часов простоя (записей 40)" in text
