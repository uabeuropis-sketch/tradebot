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


def test_service_restarts_reads_systemd(monkeypatch):
    """03.12 15:40 UTC: в модуле не было import subprocess — service_restarts падал NameError каждую минуту,
    и проверка «служба падает по кругу» молча не работала."""
    import subprocess as sp
    from tradebot.crypto import sentinel

    class R:
        stdout = "NRestarts=4\nResult=oom-kill\n"
    monkeypatch.setattr(sp, "run", lambda *a, **k: R())
    assert sentinel.service_restarts() == (4, "oom-kill")
