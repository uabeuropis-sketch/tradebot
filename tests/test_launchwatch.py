"""04.12: минутный сторож запуска модели — окно, отклонения, красный вызов Центра."""
from types import SimpleNamespace

from tradebot.crypto import launchwatch as lw
from tradebot.crypto import oversight

T0 = lw.start_ts()


def test_window_first_hour_then_until_score(monkeypatch):
    assert not lw.active(T0 - 60, None)
    assert lw.active(T0 + 600, 90)                  # первые 3 часа — всегда, даже при хорошем балле
    assert lw.active(T0 + 2 * 3600, 90)             # 01:00–04:00 NY — всегда
    assert lw.active(T0 + 4 * 3600, 60)             # потом — пока балл < 75
    assert not lw.active(T0 + 4 * 3600, 80)
    assert not lw.active(T0 + 30 * 3600, 10)        # не дольше суток
    monkeypatch.setenv("LAUNCH_WATCH", "off")
    assert not lw.active(T0 + 600, None)


def test_deviations_money_risk_stop_rejects_errors():
    ok = {"gross1": 0.8, "risk_use": 0.7, "equity": 10000, "pnl_30m": -10, "asked_30m": 10, "rejected_30m": 2}
    assert lw.deviations(ok, T0 + 3600) == []
    bad = {"gross1": 0.15, "risk_use": 0.62, "why": "grid: закон С-5 ×4", "equity": 10000, "pnl_30m": -120,
           "no_stop": "Грид BTC шорт $50", "asked_30m": 10, "rejected_30m": 9, "errors": ["биржа: таймаут"]}
    d = lw.deviations(bad, T0 + 3600)
    assert len(d) == 5
    assert "риск-бюджет занят на 62%, в сделках 15% денег" in d[0]
    assert lw.deviations({"gross1": 0.1}, T0 + 300) == []   # первые 15 мин — разгон, загрузку не судим


def test_launch_call_is_red_and_step_returns_calls(tmp_path, monkeypatch):
    assert oversight.severity(f"{lw.PREFIX}: загрузка: в сделках 15% денег") == "red"
    w = lw.LaunchWatch(tmp_path)
    w.score_t = 1e18                                  # балл не считаем в тесте
    w.born = 0.0                                      # процесс давно жив (прогрев после перезапуска позади)
    monkeypatch.setattr(lw.LaunchWatch, "snapshot", lambda self, eng, now, pulse=None: {"gross1": 0.1, "equity": 1})
    calls = w.step(SimpleNamespace(), T0 + 3000)
    assert calls and calls[0][0] == "call" and calls[0][2].startswith(lw.PREFIX)
    assert (tmp_path / lw.FILE).exists()


def test_launch_announce_once_after_ten_checks(tmp_path, monkeypatch):
    """04.12: после 10 минутных проверок окна — одно сообщение «версия запущена», повтора нет (и после перезапуска)."""
    from tradebot.crypto import launchwatch as lw
    monkeypatch.setenv("LAUNCH_WATCH_FROM", "2026-12-04T06:00:00+00:00")
    t0 = lw.start_ts()
    w = lw.LaunchWatch(tmp_path)
    monkeypatch.setattr(w, "snapshot", lambda eng, now, pulse=None: {"t": now, "gross1": 0.9, "equity": 10000.0,
                                                                    "asked_30m": 4, "rejected_30m": 1})
    monkeypatch.setattr(lw, "deviations", lambda s, now: [])
    got = []
    for i in range(12):
        w.step(None, t0 + 60 * (i + 1))
        a = w.pop_announce()
        if a:
            got.append((i, a))
    assert len(got) == 1 and got[0][0] == 9
    assert "запущена" in got[0][1] and "90%" in got[0][1]
    w2 = lw.LaunchWatch(tmp_path)
    assert w2.announced


def test_rejects_with_full_risk_budget_are_not_a_deviation():
    """04.12 вызов №574: мозг отклонил 164 из 194 заявок, риск-бюджет занят на 95% — отказы законны."""
    from tradebot.crypto import launchwatch as lw
    s = {"asked_30m": 194, "rejected_30m": 164, "risk_use": 0.95}
    assert not any("отклонил" in d for d in lw.deviations(s, 0))
    s["risk_use"] = 0.4
    assert any("отклонил" in d for d in lw.deviations(s, 0))


def test_price_jump_check_is_not_a_service_failure():
    """04.12 вызов №575: «BLESS: скачок больше 30% за час — проверить свечу» — не сбой службы."""
    from types import SimpleNamespace
    from tradebot.crypto.launchwatch import LaunchWatch
    eng = SimpleNamespace(watchdog=SimpleNamespace(open={"a": "основной: BLESS: скачок больше 30% за час (4 раз)",
                                                         "b": "биржа не отвечает"}), brain=None, account=None,
                          prices={})
    s = LaunchWatch(None).snapshot(eng, 0)
    assert s["errors"] == ["биржа не отвечает"]


def test_util_call_key_stable_across_reasons():
    """04.12 вызовы №578–580: загрузка с разными причинами звонила каждую минуту — ключ беды один."""
    from tradebot.crypto import launchwatch as lw
    from tradebot.crypto.oversight import _key
    a = lw.deviations({"gross1": 0.17, "risk_use": 0.4, "why": "grid: нет места ×116"}, 10 ** 10)
    b = lw.deviations({"gross1": 0.11, "risk_use": 0.58, "why": "sch_grid_short: пауза ×15"}, 10 ** 10)
    assert _key(f"{lw.PREFIX}: {a[0]}") == _key(f"{lw.PREFIX}: {b[0]}")


def test_launch_norm_by_risk_budget(monkeypatch):
    """04.12 06:26 UTC решение Станислава: загрузка 100% = 100% риск-бюджета; доллары — вторая цифра."""
    monkeypatch.setenv("UTIL_MEASURE", "risk")
    full = {"gross1": 0.2, "risk_use": 0.95, "equity": 10000}
    assert lw.deviations(full, T0 + 3600) == []                  # риск занят — норма, хоть денег в сделках 20%
    low = {"gross1": 0.2, "risk_use": 0.4, "equity": 10000}
    d = lw.deviations(low, T0 + 3600)
    assert d and "риск-бюджет занят на 40%" in d[0]


def test_no_util_call_right_after_restart(tmp_path, monkeypatch):
    """04.12 вызов №593: сразу после перезапуска установкой «риск-бюджет 0%, в сделках 0%» — не беда."""
    import time as _t
    from tradebot.crypto import launchwatch as lw
    w = lw.LaunchWatch(tmp_path)
    monkeypatch.setattr(lw, "active", lambda now, score: True)
    monkeypatch.setattr(w, "snapshot", lambda eng, now, pulse=None: {"gross1": 0.0, "risk_use": 0.0})
    assert not any("загрузка" in c[2] for c in w.step(None, _t.time() + 10 ** 6))


def test_lawful_rejects_are_not_a_launch_deviation():
    """05.12 вызов №625: «мозг отклонил 200 из 200» — все отказы законные мандаты (шок у BTC, кошелёк не дублирует
    ядро). Сторож запуска судит отказы тем же списком законных, что надзор: законные — не отклонение, сбой цены — да."""
    from datetime import datetime, timezone
    from tradebot.crypto.launchwatch import LaunchWatch
    now = 1_796_445_000.0
    iso = datetime.fromtimestamp(now - 60, timezone.utc).isoformat()

    def snap(why):
        rows = [[iso, "grid", "SOL", "sell", 10, 0, "отклонено", why] for _ in range(20)]
        eng = SimpleNamespace(watchdog=None, brain=SimpleNamespace(recent=rows), account=None, prices={})
        return LaunchWatch(None).snapshot(eng, now)

    s = snap("шок у BTC: SOL — свой ход 5 диапазона")
    assert s["asked_30m"] == 20 and s["rejected_30m"] == 0 and s["lawful_30m"] == 20
    assert not any("отклонил" in d for d in lw.deviations(s, now))
    s = snap("нет свежих цен")
    assert s["rejected_30m"] == 20
