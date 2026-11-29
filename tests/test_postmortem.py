"""Разбор каждой закрытой сделки с уроком (правило 29.11.2026)."""
import json

from tradebot.crypto import braindb, postmortem, school, tradedb
from tests.test_tradedb import _close_trade, _eng


def _rec(pnl, mfe, mae, give, regime=1, side="лонг", fees=0.5, atr=0.01, hold=5):
    return {"id": "1", "bot": "trend", "base": "trend", "coin": "SOL", "side": side, "pnl": pnl, "fees": fees,
            "pnl_pct": pnl / 1000, "hold_h": hold, "close_utc": "2026-11-29T10:00:00+00:00",
            "inside": {"mfe_pct": mfe, "mae_pct": mae, "giveback_pct": give},
            "context": {"atr_pct": atr, "regime": regime, "coin_24h": 0.02, "btc_24h": 0.01}}


def test_instant_cases():
    good = postmortem.instant(_rec(20, 0.025, -0.003, 0.005))
    assert good["outcome"] == good["process"] == "хорошо" and "хороший_выход" in good["tags"]
    give = postmortem.instant(_rec(5, 0.06, -0.002, 0.05))
    assert "отдали_прибыль" in give["tags"] and give["process"] == "нормально"
    be = postmortem.instant(_rec(-15, 0.03, -0.02, 0.045))
    assert "упустили_безубыток" in be["tags"] and be["process"] == "плохо" and "безубыток" in be["apply"]
    fee = postmortem.instant(_rec(-0.2, 0.002, -0.001, 0.001, fees=0.6))
    assert "съела_комиссия" in fee["tags"]
    bad = postmortem.instant(_rec(-10, 0.001, -0.02, 0.0, regime=1, side="шорт"))
    assert {"против_тренда", "неудачный_вход"} <= set(bad["tags"]) and "подтвержд" in bad["lesson"]
    plan = postmortem.instant(_rec(-10, 0.003, -0.012, 0.0))
    assert plan["process"] == "нормально" and "по_правилам" in plan["tags"]       # убыток по плану — не ошибка
    assert "🎓 урок:" in postmortem.caption_lines(plan)


def test_after_early_exit_and_on_time():
    r = _rec(10, 0.02, 0, 0.002)
    r["after_exit"] = {"best_pct": 0.05, "close_24h_pct": 0.03}
    assert "рано_вышли" in postmortem.after(r)["tags"]
    r["after_exit"] = {"best_pct": 0.001, "close_24h_pct": -0.03}
    assert "выход_вовремя" in postmortem.after(r)["tags"]
    assert postmortem.after(_rec(1, 0, 0, 0)) is None


def test_engine_writes_lesson_caption_and_after(tmp_path):
    e, _ = _eng(tmp_path)
    _close_trade(e)
    p = list((tmp_path / "tradedb").glob("*/*.json"))[0]
    rec = json.loads(p.read_text())
    assert rec["lesson"]["lesson"] and rec["lesson"]["stage"] == "сразу"
    rows = postmortem.load(tmp_path / "tradedb")
    assert len(rows) == 1 and rows[0]["id"] == rec["id"] and rows[0]["lesson"] == rec["lesson"]["lesson"]
    assert "🎓 урок:" in e.charts[0]["text"] and "вывод:" not in e.charts[0]["text"]
    tradedb.fill_after([p], e.hist, int(e.now) + 25 * 3600)
    rows = postmortem.load(tmp_path / "tradedb")
    assert [r["stage"] for r in rows] == ["сразу", "через 24ч"]
    assert "lesson_after" in json.loads(p.read_text())


def _lessons(tmp_path, n=25, tag="отдали_прибыль"):
    d = tmp_path / "arena" / "tradedb"
    for i in range(n):
        r = _rec(5, 0.06, -0.002, 0.05) | {"id": f"А-{i}", "bot": "c_trend_x", "base": "trend"}
        postmortem.save(d, r, postmortem.instant(r))
    return d


def test_stats_repeat_goes_to_registry_and_council(tmp_path):
    d = _lessons(tmp_path)
    st = postmortem.stats(postmortem.load(d))
    top = st[0]
    assert top["bot"] == "trend" and top["tag"] == "отдали_прибыль" and top["repeat"] and top["n"] == 25
    assert "Повторяется" in postmortem.summary_text(postmortem.load(d))
    counts = braindb.build(tmp_path)
    assert counts["trade_lessons"] == 25
    text = school.run(tmp_path, use_ai=False, now=1_764_400_000)
    assert "Разборы сделок арены: 25" in text
    con = braindb.connect(tmp_path)
    kinds = [r[0] for r in con.execute("SELECT kind FROM hypotheses WHERE id LIKE 'урок:%'")]
    con.close()
    assert kinds == ["урок сделок"]
    from tradebot.crypto import council
    rep = council.departments(tmp_path / "arena", today="2026-11-29")
    assert rep["уроки сделок"] and rep["уроки сделок"][0]["repeat"]
