"""05.12 (Станислав): серия убытков — вопрос к слою, который открыл или впустил сделку, а не наказание бота."""
import csv
from types import SimpleNamespace

from tradebot.crypto import brain, inquest, protocols


def _write(d, rows):
    p = d / "tradedb"
    p.mkdir(parents=True, exist_ok=True)
    with (p / "inquest.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=inquest.HEADER)
        w.writeheader()
        for i, (bot, pnl, brk, dept) in enumerate(rows):
            w.writerow({"id": i, "bot": bot, "pnl": pnl, "break": brk, "dept": dept})


def _eng(tmp_path):
    return SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path), persist=True, now=1000, loss_run={"grid": 5})


def test_decision_layer_series_does_not_cut_bot(tmp_path):
    _write(tmp_path, [("grid", -5, "решение", "Мозг")] * 4 + [("grid", -3, "стратегия", "Сетка")])
    e = _eng(tmp_path)
    c = brain._series_culprit(e, "grid")
    assert c["break"] == "решение" and c["rows"] == 5
    assert brain._series_skip(e, "grid", c, "серия 5")
    assert e.series_owner["grid"]["dept"] == "Мозг"
    assert any(p["key"] == "series_blame" for p in protocols.active(e))


def test_strategy_break_keeps_rule8_cut(tmp_path):
    _write(tmp_path, [("grid", -5, "стратегия", "Сетка")] * 4 + [("grid", -3, "решение", "Мозг")])
    e = _eng(tmp_path)
    assert not brain._series_skip(e, "grid", brain._series_culprit(e, "grid"), "серия 5")


def test_few_reviews_or_no_majority_keep_cut(tmp_path):
    _write(tmp_path, [("grid", -5, "решение", "Мозг")] * 2)
    e = _eng(tmp_path)
    assert brain._series_culprit(e, "grid") is None
    _write(tmp_path, [("grid", -5, "решение", "Мозг"), ("grid", -5, "стратегия", "С"),
                      ("grid", -5, "исполнение", "И"), ("grid", -5, "данные", "Д")])
    inquest._CULPRIT_CACHE.clear()
    assert brain._series_culprit(e, "grid") is None


def test_off_switch_and_no_state_dir(tmp_path, monkeypatch):
    _write(tmp_path, [("grid", -5, "нет обрыва", "Рынок")] * 5)
    e = _eng(tmp_path)
    c = brain._series_culprit(e, "grid")
    assert inquest.series_not_bot(c)                       # рынок не дал хода — цена торговли, не вина бота
    monkeypatch.setenv("SERIES_CULPRIT", "off")
    assert not inquest.series_not_bot(c)
    assert brain._series_culprit(SimpleNamespace(cfg=None, persist=False), "grid") is None
