"""05.12 цикл исправления вместо наказания (Станислав 22:41–22:47 NY): ×0,5 ситуации, а не бота; спорно — довод лучших
кошельков; правка корня влита — полный размер сразу и журнал «ошибка → правка → результат»."""
import csv
import json
from types import SimpleNamespace

from tradebot.crypto import brain, inquest, remedy


def _write(d, rows):
    p = d / "tradedb"
    p.mkdir(parents=True, exist_ok=True)
    with (p / "inquest.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=inquest.HEADER)
        w.writeheader()
        for i, (coin, side, brk) in enumerate(rows):
            w.writerow({"id": i, "close_utc": f"2026-12-05T0{i}:00:00+00:00", "bot": "grid", "coin": coin,
                        "side": side, "pnl": -5, "break": brk, "dept": "Сетка"})


def _eng(tmp_path):
    return SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path), persist=True, now=1_796_500_000,
                           loss_run={"grid": 5}, cooldown={"grid": 1_796_600_000})


def test_strategy_series_cuts_only_similar_situation(tmp_path):
    _write(tmp_path, [("SOL", "шорт", "стратегия"), ("SOL", "шорт", "стратегия"), ("ETH", "лонг", "стратегия"),
                      ("SOL", "шорт", "стратегия")])
    e = _eng(tmp_path)
    c = brain._series_culprit(e, "grid")
    assert c and c["break"] == "стратегия"
    assert not brain._situation_pass(e, "grid", c, "SOL", -1.0)       # как проигравшие — ×0,5 + тень
    assert brain._situation_pass(e, "grid", c, "BNB", 1.0)            # другая монета и сторона — полный размер
    assert e.loss_run["grid"] == 5                                     # серия не обнулена: следующий SOL-шорт снова ×0,5


def test_side_majority_cuts_whole_side(tmp_path):
    _write(tmp_path, [("SOL", "шорт", "стратегия"), ("ETH", "шорт", "стратегия"), ("ADA", "шорт", "стратегия"),
                      ("XRP", "шорт", "стратегия"), ("DOT", "шорт", "стратегия")])
    e = _eng(tmp_path)
    c = brain._series_culprit(e, "grid")
    assert not brain._situation_pass(e, "grid", c, "BNB", -1.0)       # вся серия в шорте — режем сторону


def test_disputed_series_uses_best_wallets_as_argument(tmp_path):
    _write(tmp_path, [("SOL", "шорт", "стратегия"), ("SOL", "шорт", "решение"), ("SOL", "шорт", "исполнение"),
                      ("SOL", "шорт", "данные")])
    e = _eng(tmp_path)
    c = brain._series_culprit(e, "grid")
    assert c is None                                                   # большинства нет — спорно
    (tmp_path / "altdata.json").write_text(json.dumps({"wallets": {"by_coin": {"SOL": {"bias": -0.6}}}}))
    assert brain._situation_pass(e, "grid", c, "SOL", -1.0)           # лучшие тоже в шорте — не режем, решит тень
    assert not brain._situation_pass(e, "grid", c, "SOL", 1.0)        # лучшие против — ×0,5
    assert remedy.wallets_vote(tmp_path, "BTC", 1.0) == 0              # нет данных — нет довода


def test_merged_fix_resets_series_and_logs(tmp_path):
    _write(tmp_path, [("SOL", "шорт", "стратегия")] * 4)
    e = _eng(tmp_path)
    rows = [{"fixed_utc": "2026-12-05T09:00:00+00:00", "pr": "PR 999", "text": "сетка grid ставила лот без стопа"}]
    assert remedy.fix_for("grid", remedy._ts("2026-12-05T00:00:00+00:00"), rows)
    assert not remedy.fix_for("grid", remedy._ts("2026-12-05T10:00:00+00:00"), rows)   # правка раньше серии — не она
    assert not remedy.fix_for("trend", 0, rows)
    import tradebot.crypto.remedy as rm
    old = rm._errors
    rm._errors = lambda: rows
    try:
        assert brain._series_skip(e, "grid", brain._series_culprit(e, "grid"), "серия 5", "SOL", -1.0)
    finally:
        rm._errors = old
    assert e.loss_run["grid"] == 0 and "grid" not in e.cooldown
    with (tmp_path / remedy.FIXES).open() as fh:
        r = list(csv.DictReader(fh))
    assert r and r[0]["bot"] == "grid" and r[0]["pr"] == "PR 999"
    assert "Ошибка → правка → результат" in remedy.text(tmp_path)


def test_remedy_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("REMEDY", "off")
    _write(tmp_path, [("SOL", "шорт", "стратегия")] * 4)
    e = _eng(tmp_path)
    assert not brain._situation_pass(e, "grid", brain._series_culprit(e, "grid"), "BNB", 1.0)
