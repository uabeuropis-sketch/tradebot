import json
from pathlib import Path

from scripts import readiness as r


def test_weights_sum_100():
    assert sum(w for _, w, _ in r.DIRECTIONS) == 100
    for name, w, crits in r.DIRECTIONS:
        assert sum(p for _, p, _ in crits) == w, name


def test_no_data_gives_low_score_not_pretty_number(tmp_path):
    res = r.score(r.read_dir(tmp_path))
    # без файлов сервера баллы только за заранее известные частичные пункты
    assert res["total"] <= 10
    facts = [x["fact"] for d in res["directions"] for x in d["rows"]]
    assert any("не подтверждено" in f for f in facts)


def test_utilization_parsed(tmp_path):
    (tmp_path / "checkup.json").write_text(json.dumps({"checks": [
        {"name": "весь депозит работает (основной)", "ok": False, "detail": "в рынке 14% капитала"}]}))
    d = r.read_dir(tmp_path)
    assert r.utilization(d) == 14
    assert r.c_util(d, 6)[0] == 0


def test_no_positions_is_not_scenario_failure():
    # П-038: при нуле позиций сценарии портфеля отдают {"n": 0} — это не провал риск-офиса
    d = {"scenarios.json": {"основной": {"portfolio": {"n": 0}}}}
    assert r.c_scenarios(d, 2)[0] == 2
    assert r.c_one_bet(d, 2)[0] == 2
    d = {"scenarios.json": {"основной": {"portfolio": {"n": 3, "paths": 100, "worst": -0.01}}}}
    assert r.c_scenarios(d, 2)[0] == 0


def test_regime_fresh_counts_closed_candle():
    def d(h):
        return {"promises.json": {"rows": [{"id": "Д-2", "status": "ok", "evidence": f"пересчитал режим {h} ч назад"}]}}
    assert r.c_regime_fresh(d(1.9), 2)[0] == 2
    assert r.c_regime_fresh(d(2.6), 2)[0] == 1
    assert r.c_regime_fresh(d(3.5), 2)[0] == 0


def test_ai_budget_follows_think_budget(tmp_path, monkeypatch):
    # 04.12: лимит ИИ поднят до $10 (#387), а балл судил по зашитым $4
    (tmp_path / "think.json").write_text(json.dumps({"spent": 6.0}))
    d = r.read_dir(tmp_path)
    monkeypatch.setenv("THINK_BUDGET_USD", "10")
    assert r.c_ai_budget(d, 1)[0] == 1
    monkeypatch.setenv("THINK_BUDGET_USD", "4")
    got, fact = r.c_ai_budget(d, 1)
    assert got == 0 and "из $4" in fact


def test_pf_ignores_pre_reset_trades():
    """04.12: табло без сделок эпохи показывало 7 дней до сброса (−$558) — балл не должен их считать."""
    from scripts.readiness import c_pf
    sb = {"note": "сделок эпохи с 04.12 ещё нет — показаны последние 7 дней", "rows": [{"sum": 500.0}]}
    got, fact = c_pf({"scoreboard.json": sb}, 2)
    assert got == 0 and "после сброса" in fact
    h = {"main": {"grid": {"total": 3.0}, "trend": {"total": -4.3}}}
    got, fact = c_pf({"scoreboard.json": sb, "honest.json": h}, 2)
    assert got == 0 and "-1$" in fact
    h["main"]["grid"]["total"] = 9.0
    assert c_pf({"honest.json": h}, 2)[0] == 2


def test_ai_budget_single_owner_think_json(tmp_path, monkeypatch):
    """04.12 (пакет к аудиту): балл сравнивал расход со своим умолчанием $4 при лимите $16. Сторож класса «у числа
    два владельца»: потолок пишет think.py в think.json, читатели берут его оттуда, а не из своих умолчаний."""
    from tradebot.crypto import think
    monkeypatch.setenv("THINK_BUDGET_USD", "16")
    th = think.Thinker(tmp_path, call=lambda s, u: ("{}", 0.0))
    th.st["spent"] = 11.0
    th.save()
    assert json.loads((tmp_path / "think.json").read_text())["budget"] == 16.0
    monkeypatch.delenv("THINK_BUDGET_USD")                   # читатель не видит окружения сервера
    d = r.read_dir(tmp_path)
    got, fact = r.c_ai_budget(d, 1)
    assert got == 1 and "из $16" in fact
