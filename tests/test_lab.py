"""Отдел развития: ночной поиск улучшений на истории (29.11.2026)."""
import json
import random

from tradebot.crypto import lab
from tradebot.crypto.config import CryptoConfig


def _market(d, hours=2400):
    rnd = random.Random(5)
    d.mkdir(parents=True)
    for c in CryptoConfig().coins + [x for x in CryptoConfig().trend_coins if x not in CryptoConfig().coins]:
        px = 100.0
        with (d / f"{c}.csv").open("w") as fh:
            fh.write("t,open,high,low,close\n")
            for i in range(hours):
                o = px
                px *= 1 + rnd.gauss(0.0002, 0.012)
                fh.write(f"{1_700_000_400 + i * 3600},{o},{max(o, px) * 1.003},{min(o, px) * 0.997},{px}\n")


def test_pick_requires_both_halves_and_profit():
    res = {"base": "flush", "bots": {
        "flush": {"params": {}, "train_m": 0.01, "test_m": 0.00, "dd": -0.10, "trades": 50, "parts_m": [0.01, 0.01, 0.0]},
        "lab_a": {"params": {"trail_r": 1.5}, "train_m": 0.02, "test_m": 0.01, "dd": -0.12, "trades": 50,
                  "parts_m": [0.02, 0.02, 0.01]},
        "lab_b": {"params": {"trail_r": 0.75}, "train_m": 0.005, "test_m": 0.03, "dd": -0.08, "trades": 50},  # обучение хуже
        "lab_c": {"params": {"take_r": 2.0}, "train_m": 0.02, "test_m": 0.02, "dd": -0.30, "trades": 50}}}   # просадка
    c = lab.pick(res)
    assert c["params"] == {"trail_r": 1.5} and c["test_gain"] == 0.01
    res["bots"]["lab_a"]["parts_m"] = [0.0, 0.03, 0.01]           # в первой трети хуже базы — не годится
    assert lab.pick(res) is None
    res["bots"]["lab_a"]["parts_m"] = [0.02, 0.02, 0.01]
    res["bots"]["lab_a"]["test_m"] = -0.001
    assert lab.pick(res) is None


def test_nightly_writes_candidates_and_council_reads(tmp_path):
    _market(tmp_path / "m")
    arena = tmp_path / "arena"
    text = lab.nightly(str(tmp_path / "m"), arena, bases=("flush",), grid=[{"trail_r": 1.0}], trainer=False)
    assert "испробовано вариантов 1" in text
    d = json.loads((arena / "lab" / "candidates.json").read_text())
    assert d["tried"] == 1 and isinstance(d["candidates"], list)
    assert list((arena / "lab").glob("2*.md"))
    (arena / "lab" / "candidates.json").write_text(json.dumps({"day": d["day"], "tried": 1, "candidates": [
        {"base": "flush", "params": {"trail_r": 1.0}, "test_m": 0.02, "base_test_m": 0.0, "train_gain": 0.01,
         "test_gain": 0.02, "dd": -0.1, "base_dd": -0.1, "trades": 40}]}))
    assert lab.candidates(arena)[0]["base"] == "flush"
    from tradebot.crypto import council
    rep = {"защитник": {"rules": [], "giveback": []}, "стратег": {"early_exit": []}, "ревизор": {"copies": {}},
           "развитие": lab.candidates(arena)}
    acts = council.rule_chairman(rep)
    assert acts["add_copies"][0]["params"] == {"trail_r": 1.0} and "отдел развития" in acts["add_copies"][0]["why"]


def test_lab_news_sent_once_per_run(tmp_path):
    import os
    import time

    from tradebot.crypto import lab
    d = tmp_path / "lab"
    assert lab.news(tmp_path) is None              # прогона ещё не было
    d.mkdir()
    (d / "last_run.md").write_text("🔬 Отдел развития, ночь: кандидатов 1")
    assert "кандидатов 1" in lab.news(tmp_path)
    assert lab.news(tmp_path) is None              # второй раз то же самое не шлём
    (d / "last_run.md").write_text("🔬 следующая ночь")
    t = time.time() + 10
    os.utime(d / "last_run.md", (t, t))
    assert lab.news(tmp_path) == "🔬 следующая ночь"
