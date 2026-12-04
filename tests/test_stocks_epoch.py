from tradebot.stocks import epoch


def test_snapshot_once_after_time(tmp_path):
    v = "2026-12-04T11:45:00Z"
    ts = epoch.start_ts(v)
    assert epoch.snap(tmp_path, ts - 60, 100_000, {"a": 50_000}, value=v) is None      # рано
    d = epoch.snap(tmp_path, ts + 5, 100_250, {"a": 50_100, "b": 50_150}, value=v)
    assert d and d["broker_equity"] == 100_250 and d["total"] == 100_250
    assert epoch.snap(tmp_path, ts + 600, 99_000, {"a": 1}, value=v) is None          # разово
    assert "+750$" in epoch.line(tmp_path, 101_000).replace(",", "")
    assert epoch.snap(tmp_path, ts + 5, 1, {}, value="") is None


def test_line_empty_without_snapshot(tmp_path):
    assert epoch.line(tmp_path, 100_000) == ""
