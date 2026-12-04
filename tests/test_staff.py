"""Штатное расписание, перекличка, отдел исполнения, поправка на множественные проверки (01.12)."""
import csv
import os
import time

from tradebot.crypto import growth, learn, staff


def test_roll_call_sees_who_worked(tmp_path):
    now = time.time()
    (tmp_path / "arena" / "lab").mkdir(parents=True)
    (tmp_path / "risk.csv").write_text("x")
    (tmp_path / "arena" / "lab" / "candidates.json").write_text("{}")
    old = tmp_path / "scenarios.json"
    old.write_text("{}")
    os.utime(old, (now - 5 * 3600, now - 5 * 3600))           # сценарии не обновлялись 5 часов
    rc = staff.roll_call(tmp_path, now)
    risk = next(r for r in rc if r["dept"] == "Риск-офис")
    assert any("снимок риска" in d for d in risk["done"])
    assert any("сценарии" in m and "5 ч" in m for m in risk["missed"])
    lab = next(r for r in rc if r["dept"] == "Отдел развития")
    assert lab["done"] and not lab["missed"]
    exam = next(r for r in rc if r["dept"] == "Экзаменационная комиссия")
    assert not any("экзамен" in m for m in exam["missed"]) or time.strftime("%Y-%m-%d") >= "2026-12-07"
    ex = next(r for r in rc if r["dept"] == "Отдел исполнения")
    assert ex["vacancies"]                                      # вакансии видны честно
    calls = staff.calls(rc)
    assert calls and all(c[0] == "call" for c in calls)
    share, n = staff.share_done(rc)
    assert 0 < share < 1 and n > 10
    assert "Перекличка" in staff.roll_text(rc)


def test_execution_cost(tmp_path):
    with (tmp_path / "trades.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee",
                    "reason", "brain"])
        t = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        w.writerow(["1", t, "grid", "ETH", "открыта", "лонг", "1000", "1", "1", "0", "0.2", "", ""])
        w.writerow(["2", t, "grid", "ETH", "закрыта", "лонг", "1000", "1", "1", "4.6", "0.2", "", ""])
    ex = staff.execution(tmp_path)
    m = ex["основной"]
    assert m["fills"] == 2 and m["fee_rate"] == 0.0002 and abs(m["fee_share"] - 0.2 / 5.0) < 1e-9
    assert "Отдел исполнения" in staff.execution_text(ex)
    assert growth._fmt(0.0002, "комиссия, доля оборота") == "0.020%"


def test_learner_rules_pass_multiple_testing():
    st = [{"bot": "grid", "feature": "все", "value": "все", "n": 1000, "t": 0.0, "avg_pct": 0.0}]
    st += [{"bot": "grid", "feature": f"f{i}", "value": "x", "n": 40, "t": 0.0, "avg_pct": 0.0} for i in range(200)]
    st.append({"bot": "grid", "feature": "lucky", "value": "x", "n": 40, "t": -2.6, "avg_pct": -0.01})
    assert learn.find_rules(st, "2026-12-01") == []           # одна «плохая» ячейка из 201 — случайность
    st.append({"bot": "grid", "feature": "real", "value": "x", "n": 60, "t": -5.0, "avg_pct": -0.02})
    rules = learn.find_rules(st, "2026-12-01")
    assert [r["feature"] for r in rules] == ["real"]


def test_growth_call_clears_same_day_when_dept_catches_up(tmp_path, monkeypatch):
    """Класс (№605, 04.12): суточный вызов надзору снимали раз в сутки — утренний снимок после сброса висел
    тревогой весь день. Табель обновляется каждый час (growth.refresh в часовом чекапе) — вызов уходит в тот же
    день, как только отдел отработал."""
    from tradebot.crypto import growth, staff
    (tmp_path / "growth.csv").write_text("day,dept,metric,value,n\n2026-12-03,Штат,обязанности выполнены,1.0,21\n")
    now = 1796380000.0                                       # 2026-12-04
    vals = {"v": 0.9048}
    monkeypatch.setattr(growth, "snapshot", lambda sd: [("Штат", "обязанности выполнены", vals["v"], 21)])
    monkeypatch.setattr(staff, "roll_call", lambda sd, now=None: [])
    assert any("Штат" in c[2] for c in growth.refresh(tmp_path, now))
    vals["v"] = 1.0                                          # к обеду отдел отработал
    assert not any("Штат" in c[2] for c in growth.refresh(tmp_path, now + 3600))


def test_growth_refreshed_by_hourly_checkup():
    """Сторож: часовой проход чекапа (departments_hour) обновляет табель и перекличку, а не только ночная пачка."""
    import inspect
    import scripts.run_crypto as rc
    assert "growth.refresh(" in inspect.getsource(rc.departments_hour)
