"""Перепись модулей (разбор фондов 03.12)."""
import csv
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

spec = importlib.util.spec_from_file_location("census", Path(__file__).resolve().parents[1] / "scripts" / "census.py")
census = importlib.util.module_from_spec(spec)
spec.loader.exec_module(census)


def test_census_classifies_and_counts(tmp_path):
    dec = tmp_path / "d.csv"
    now = datetime.now(timezone.utc).isoformat()
    with dec.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"])
        w.writerow([now, "grid", "SOL", "buy", 1, 0, "отклонено", "против рынка: BTC падает", ""])
        w.writerow([now, "grid", "SOL", "buy", 1, 0, "отклонено", "директива Центра Ц-9: не входить в лонг — ИИ-мозг: x", ""])
        w.writerow([now, "grid", "SOL", "buy", 1, 1, "одобрено", "в пределах всех лимитов", ""])
    rows, meta = census.build(dec, 3)
    by = {r["module"]: r for r in rows}
    assert by["brain"]["where"] == "путь заявки" and by["brain"]["hits"] == 1
    assert by["think"]["hits"] == 1 and meta["decisions"] == 2 and meta["hard"] == 1 and meta["soft"] == 1
    assert by["export"]["where"] == "рядом"
    assert "| brain |" in census.render(rows, meta)
