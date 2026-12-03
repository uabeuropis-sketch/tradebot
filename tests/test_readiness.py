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
