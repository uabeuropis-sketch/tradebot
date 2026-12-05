"""Паспорт стратегии и правило снятия (разбор фондов 03.12)."""
import csv
import json
from datetime import datetime, timezone

from tradebot.crypto import passport, tradedb

PP = "bot,family,backtest,oos,paper_since,status,metric,note\n"


def _trades(tmp, bot, pnls):
    d = tmp / "tradedb"
    d.mkdir(exist_ok=True)
    p = d / "index.csv"
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(tradedb.INDEX_HEADER)
        for i, x in enumerate(pnls):
            r = dict.fromkeys(tradedb.INDEX_HEADER, "")
            r.update(id=f"{bot}{i}", close_utc=f"2026-12-04T{i % 24:02d}:00:00+00:00", bot=bot, pnl=x)
            w.writerow([r[k] for k in tradedb.INDEX_HEADER])


def test_retire_after_sample_with_negative_average(tmp_path):
    pp = tmp_path / "pp.csv"
    pp.write_text(PP + "grid,сетка,да,да,2026-12-01,боевая,,\ntrend,тренд,да,да,2026-12-01,боевая,,\n")
    _trades(tmp_path, "trend", [-1.0] * 30)
    _trades(tmp_path, "grid", [2.0] * 10)
    rep = passport.run(tmp_path, ["grid", "trend", "pilot"], since="2026-12-04T00:00:00+00:00", path=pp)
    by = {r["bot"]: r for r in rep["rows"]}
    assert by["trend"]["verdict"] == "снять на арену"
    assert by["grid"]["verdict"] == "держать" and "10 из 30" in by["grid"]["why"]
    assert by["pilot"]["verdict"] == "без паспорта"
    assert rep["retire"] == ["trend"] and "только по «да»" in passport.text(rep)


def test_crane_off_retires_and_missing_fields(tmp_path):
    pp = tmp_path / "pp.csv"
    pp.write_text(PP + "grid,сетка,да,,2026-12-01,боевая,,\nladder,лесенка,да,да,2026-12-02,боевая,,\n")
    (tmp_path / "crane.json").write_text(json.dumps({"level": {"ladder": 2}}))
    rep = passport.run(tmp_path, [], since="2026-12-04T00:00:00+00:00", path=pp)
    by = {r["bot"]: r for r in rep["rows"]}
    assert by["ladder"]["verdict"] == "снять на арену" and "стоп-кран" in by["ladder"]["why"]
    assert by["grid"]["verdict"] == "без паспорта" and "oos" in by["grid"]["why"]


def test_repo_passports_cover_main_bots():
    pp = passport.load()
    for b in ("grid", "trend", "breakout", "ladder"):
        assert b in pp, b


def test_every_school_sleeve_in_catalog_has_passport():
    """04.12 Ж4: рукава sch_relval и sch_pairs_rev пришли в кошелёк (#321) без паспорта — чекап красный."""
    from tradebot.crypto import passport, toolkit
    pp = passport.load()
    need = [f"sch_{c['id']}" for c in toolkit.CATALOG if c.get("status") == "school" and c.get("bot")]
    assert [b for b in need if b not in pp] == []


def test_school_arm_has_wallet_passport(tmp_path):
    """04.12 Ж4: новый рукав кошелька (отборщик базы) не красит «без паспорта» — его паспорт — паспорт кошелька."""
    from tradebot.crypto import passport
    rep = passport.run(tmp_path, ["sch_liq_snap", "brand_new_core"], path=tmp_path / "none.csv")
    v = {r["bot"]: r for r in rep["rows"]}
    assert v["sch_liq_snap"]["verdict"] == "держать" and v["sch_liq_snap"]["status"] == "учебная"
    assert v["brand_new_core"]["verdict"] == "без паспорта"


def test_every_core_sleeve_has_a_passport():
    """05.12 (чекап после заливки 496): рукав hedge вошёл пачкой без паспорта — Ж4 красный. Сторож класса: каждый
    рукав ядра основного, который заводит код (стратегии v2 и служебные рукава вроде хеджа беты), имеет паспорт."""
    from tradebot.crypto import betahedge
    pp = passport.load()
    for b in ("grid", "trend", "breakout", "ladder", "cta", "relval", betahedge.NAME):
        assert b in pp, b
