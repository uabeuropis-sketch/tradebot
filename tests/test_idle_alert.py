"""03.12: тревога о простое — через 5 мин низкой загрузки (не через час), повтор не чаще 30 мин, ложные паузы снимаются."""
from tradebot.crypto import drills, idle


def test_low_utilization_alerts_after_5_min_then_quiet(tmp_path):
    e = drills._engine(tmp_path)
    st = {}
    t0 = 1_000_000.0
    assert idle.tick(e, t0, st) is None                     # пустой счёт: простой только начался
    assert idle.tick(e, t0 + 200, st) is None               # 3 мин — ещё рано
    msg = idle.tick(e, t0 + idle.IDLE_ALERT_S, st)
    assert msg and "Простой капитала" in msg and "Держат" in msg
    assert idle.tick(e, t0 + idle.IDLE_ALERT_S + 600, st) is None      # повтор не раньше 30 мин
    assert idle.tick(e, t0 + idle.IDLE_ALERT_S + idle.IDLE_REPEAT_S, st)


def test_full_stop_alerts_after_1_min(tmp_path):
    e = drills._engine(tmp_path)
    e.paused = "тест"
    st = {}
    assert idle.tick(e, 0.0, st) is None
    msg = idle.tick(e, float(idle.STOP_ALERT_S), st)
    assert msg and "стоит" in msg


def test_false_golden_pause_lifted_before_alert(tmp_path):
    e = drills._engine(tmp_path)
    b = e.bots[0]
    k = f"{b.name}|{b.coins[0]}"
    e.pilot.pause[k] = e.now + 72 * 3600
    st = {"low_since": 0.0}
    msg = idle.tick(e, float(idle.IDLE_ALERT_S), st)
    assert "Сам снял ложных пауз: 1" in msg
    assert e.pilot.pause[k] < e.now + 72 * 3600
