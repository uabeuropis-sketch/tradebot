"""Сторож класса «тревога зеркала есть, а в минутном пульсе её нет» (дежурство Центра 04.12)."""
import json

from tradebot.crypto import sentinel


def test_alarm_fields_of_mirror_reach_pulse(tmp_path):
    stat = {"connected": True, "positions": 2, "stops": 2, "equity": 9900.0,
            "track": {"exchange_pct": -0.01, "paper_pct": 0.004, "gap_pct": -0.014, "gap_usd": -140.0, "alarm": True},
            "secret_like_field": "не в пульс"}
    (tmp_path / "mirror_bybit.json").write_text(json.dumps(stat))
    row = sentinel._mirrors(tmp_path)["bybit"]
    # любое поле-словарь с тревогой должно доехать до пульса
    for k, v in stat.items():
        if isinstance(v, dict) and "alarm" in v:
            assert k in row, f"поле зеркала с тревогой «{k}» не попадает в минутный пульс"
    assert row["track"]["alarm"] is True
    assert "secret_like_field" not in row
