"""Д-1: вечерний разбор критика «прогноз → факт» — числа, бюджет, один раз в сутки."""
import json

from tradebot.crypto import fcheck


def test_run_once_with_budget(tmp_path, monkeypatch):
    (tmp_path / "regime_accuracy.json").write_text(json.dumps({"24h": [3, 5], "7d": [10, 20],
                                                               "desk": {"text": "Точность режима …"}}))
    (tmp_path / "brain_trust.json").write_text(json.dumps({"обучение": {"hit": 5, "miss": 7}}))
    (tmp_path / "tradedb").mkdir()
    (tmp_path / "tradedb" / "index.csv").write_text("id,close_utc,bot,coin,pnl\n1,2026-12-03T10:00,grid,SOL,-5\n"
                                                    "2,2026-12-03T11:00,trend,ETH,8\n3,2026-12-03T11:00,grid·v1,ETH,9\n")
    now = 1796328000  # 2026-12-03 20:00 UTC
    seen = []
    ln = fcheck.run(tmp_path, now, call=lambda u: seen.append(u) or "Режим ошибся 2 раза из 5.")
    assert "прогноз → факт" in ln and "Сделки основного: 2, итог +3.00$" in seen[0]
    assert (tmp_path / "critic_daily.md").exists()
    assert fcheck.run(tmp_path, now, call=lambda u: "x") == ""          # второй раз за сутки — нет
    monkeypatch.setattr(fcheck, "spent_today", lambda sd: 1.0)
    (tmp_path / "critic_daily").joinpath("2026-12-03.md").unlink()
    ln = fcheck.run(tmp_path, now, call=lambda u: 1 / 0)
    assert "бюджет" in ln
