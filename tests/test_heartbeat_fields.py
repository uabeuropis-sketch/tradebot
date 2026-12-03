import json

from tradebot.crypto import sentinel


def test_speed_and_util_go_to_pulse_without_rows(tmp_path):
    (tmp_path / "speed.json").write_text(json.dumps({"t": 1, "price_s": 3.0, "price_med_1h": 2.0, "rows": [[1, 2, 3]]}))
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.7, "why": ["ladder: конфликт ×3"]}))
    sp = sentinel._speed(tmp_path)
    assert sp["price_med_1h"] == 2.0 and "rows" not in sp
    assert sentinel._util(tmp_path)["gross1"] == 0.7


def test_missing_files_are_empty(tmp_path):
    assert sentinel._speed(tmp_path) == {} and sentinel._util(tmp_path) == {}
