"""Книга прибыли и уровни инцидентов С1/С2 (регламент Mercury, 01.12)."""
from tradebot.crypto import alertq, pnlbook
from tests.test_crane import main_engine


def test_pnl_book_splits_sources(tmp_path):
    e = main_engine(tmp_path)
    rows, snap = pnlbook.close_day(e, "основной", None, tmp_path, 1_700_000_000)
    assert rows == [] and (tmp_path / "pnl_snap.json").exists()
    sl = e.account.sleeves["grid"]
    sl.realized += 120.0
    sl.fees += 20.0
    sl.funding += 5.0
    rows, _ = pnlbook.close_day(e, "основной", snap, tmp_path, 1_700_086_400)
    g = next(r for r in rows if r["bot"] == "grid")
    assert g["trades"] == 120 and g["fees"] == -20 and g["funding"] == -5 and g["pnl"] == 95
    assert (tmp_path / "pnl_book.csv").read_text().count("grid") == 1
    t = pnlbook.text(rows, e.names)
    assert "Кормят счёт" in t and "+95" in t


def test_incident_levels(tmp_path):
    now = 1_700_000_000
    out = alertq.capture(tmp_path, "🛡 Риск-офис · стоп-кран: «trend» −8% от пика. Позиции закрыты, капсула выключена.", now)
    assert "С1" in out
    out2 = alertq.capture(tmp_path, "⏸ trend: 5 убытков подряд, пауза", now)
    assert "С2" in out2
    calls = alertq.extra(tmp_path, now)
    assert any("С1" in c[2] for c in calls)
    q = alertq.load(tmp_path)
    t1 = next(r["id"] for r in q["rows"] if r["sev"] == "С1")
    alertq.apply_acks(tmp_path, f"!ack {t1} понял, смотрю", now + 600)
    assert alertq.incidents_overdue(alertq.load(tmp_path), now + 25 * 3600)      # нет причины и исправления
    alertq.capture(tmp_path, "⏸ trend: 5 убытков подряд, пауза", now)
    q = alertq.load(tmp_path)
    for r in q["rows"]:
        if r["id"] == t1:
            r.update(answer="причина: стоп сетки широкий; исправление: золотой стоп 0,5%")
    alertq.save(tmp_path, q)
    late = alertq.incidents_overdue(alertq.load(tmp_path), now + 25 * 3600)
    assert all(r["id"] != t1 for r in late)
