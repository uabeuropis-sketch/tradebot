import json

from tradebot.crypto import sentinel


def test_diagnose_playbook():
    assert sentinel.diagnose(300, True, False, 5000, "oom-kill") == "oom"
    assert sentinel.diagnose(300, False, False, None, "exit-code") == "crash"
    assert sentinel.diagnose(300, False, False, None, "success") == "down"
    assert sentinel.diagnose(300, True, True, 5000, "") == "catchup"
    assert sentinel.diagnose(300, True, False, 60, "") == "starting"
    assert sentinel.diagnose(300, True, False, 5000, "") == "hung"
    assert all(k in sentinel.PLAYBOOK for k in ("oom", "crash", "down", "starting", "catchup", "hung"))


def test_progressing_needs_history_and_movement(tmp_path):
    memo = {}
    t = 1_800_000_000.0
    w = lambda bar, at: (tmp_path / sentinel.PROGRESS).write_text(json.dumps({"wall": at, "bar": bar}))  # noqa: E731
    w(100, t)
    assert sentinel.progressing(tmp_path, t, memo) is False          # первое наблюдение
    w(160, t + 60)
    assert sentinel.progressing(tmp_path, t + 60, memo) is True       # свеча сдвинулась — догон
    w(160, t + 400)
    assert sentinel.progressing(tmp_path, t + 400, memo) is False     # стоит дольше 240 с — зависание
    assert sentinel.progressing(tmp_path, t + 900, memo) is False     # файл хода устарел — процесс мёртв


def test_catchup_no_restart_and_incident_logged(tmp_path, monkeypatch):
    t = 1_800_000_000.0
    (tmp_path / sentinel.GUARD).write_text(json.dumps({"wall": t - 600, "now": t - 600, "positions": []}))
    (tmp_path / "sentinel.json").write_text(json.dumps({"prog": [100, t - 120]}))
    (tmp_path / sentinel.PROGRESS).write_text(json.dumps({"wall": t - 5, "bar": 160}))
    monkeypatch.setattr(sentinel, "service_alive", lambda *a: True)
    monkeypatch.setattr(sentinel, "service_uptime", lambda *a: 5000)
    restarts = []
    sent = []
    msgs = sentinel.run_once(tmp_path, None, sent.append, now=t, restart=lambda: restarts.append(1) or True,
                             dump=lambda: True, restarts_probe=lambda: (0, "success"))
    assert not restarts
    assert any("catchup" in m for m in msgs)
    inc = sentinel.read_incidents(tmp_path, 0)
    assert inc and inc[-1]["diag"] == "catchup"


def test_oom_no_restart_hung_restarts(tmp_path, monkeypatch):
    t = 1_800_000_000.0
    (tmp_path / sentinel.GUARD).write_text(json.dumps({"wall": t - 600, "now": t - 600, "positions": []}))
    monkeypatch.setattr(sentinel, "service_alive", lambda *a: True)
    monkeypatch.setattr(sentinel, "service_uptime", lambda *a: 5000)
    restarts = []
    sentinel.run_once(tmp_path, None, lambda m: None, now=t, restart=lambda: restarts.append(1) or True,
                      dump=lambda: True, restarts_probe=lambda: (3, "oom-kill"))
    assert not restarts
    (tmp_path / "sentinel.json").unlink()
    sentinel.run_once(tmp_path, None, lambda m: None, now=t, restart=lambda: restarts.append(1) or True,
                      dump=lambda: True, restarts_probe=lambda: (0, "success"))
    assert restarts == [1]


def test_heartbeat_desk_summary(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"desk": {"t": 1, "state": -1, "cand_n": 0, "votes": {"x": 1}}}))
    d = sentinel._desk(tmp_path)
    assert d == {"t": 1, "state": -1, "cand_n": 0}
    assert sentinel._desk(tmp_path / "нет") == {}
