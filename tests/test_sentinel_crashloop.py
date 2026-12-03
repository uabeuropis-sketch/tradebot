from tradebot.crypto import sentinel


def test_crashloop_alerts_once_with_reason(tmp_path):
    n = {"v": 10}
    probe = lambda: (n["v"], "oom-kill")   # noqa: E731
    t = 1_800_000_000.0
    assert sentinel.crashloop(tmp_path, t, probe) is None
    n["v"] = 12
    assert sentinel.crashloop(tmp_path, t + 180, probe) is None
    n["v"] = 13
    msg = sentinel.crashloop(tmp_path, t + 270, probe)
    assert msg and "падает по кругу" in msg and "OOM" in msg and "сбой" in msg
    n["v"] = 16
    assert sentinel.crashloop(tmp_path, t + 400, probe) is None          # повтор — не чаще раза в час


def test_crashloop_quiet_when_stable_or_no_systemd(tmp_path):
    t = 1_800_000_000.0
    for i in range(10):
        assert sentinel.crashloop(tmp_path, t + i * 60, lambda: (5, "success")) is None
    assert sentinel.crashloop(tmp_path, t, lambda: (None, "")) is None
