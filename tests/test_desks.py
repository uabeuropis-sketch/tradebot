"""Отделы-аналитики, сводка мозга, база знаний, карта «режим → боты», виртуальные сделки, тренажёр (29.11.2026)."""
import csv

from tradebot.crypto import desks, virtual
from tradebot.crypto.market import Bar


def _rec(i, pnl=10.0, pct=0.02, side="лонг", regime=1, base="grid"):
    return {"id": str(i), "close_utc": "2026-11-29T10:00:00+00:00", "bot": base, "base": base, "coin": "SOL",
            "side": side, "pnl": pnl, "pnl_pct": pct, "fees": 0.5, "hold_h": 5, "avg_entry": 100.0, "stop": 98.0,
            "inside": {"mfe_pct": 0.03, "mae_pct": -0.01, "giveback_pct": 0.01},
            "context": {"atr_pct": 0.01, "coin_24h": 0.01, "btc_24h": 0.03, "regime": regime}}


def test_every_desk_reports_and_brain_sums(tmp_path):
    p = desks.Pipeline(tmp_path)
    out = p.process(_rec(1), {"tags": []})
    assert set(out["desks"]) == set(desks.DESKS)
    assert out["r"] == 1.0 and out["regime"] == "средне, BTC растёт" and out["entry_kind"] == "лонг по тренду"
    assert out["total"] > 0.3 and out["verdict"].startswith("сильная") and out["quality"] == 1.0
    rows = list(csv.DictReader((tmp_path / "reviews.csv").open()))
    assert len(rows) == 1 and rows[0]["d_вход"] and rows[0]["verdict"] == out["verdict"]
    assert "🧠 мозг:" in desks.caption_line(out)
    p2 = desks.Pipeline(tmp_path)                            # состояние переживает перезапуск
    assert p2.st["bot_r"]["grid"] == [1.0]


def test_desks_check_their_forecasts_and_lose_weight(tmp_path):
    p = desks.Pipeline(tmp_path, persist=False)
    for i in range(6):                                       # 01.12: отдел «вход» прогнозирует по прошлым таким входам
        p.process(_rec(i), {"tags": []})
    a = p.accuracy_table()["вход"]
    assert a["miss"] == 0 and a["hit"] == 0                  # первые 5 — без прогноза, 6-й — первый прогноз «плюс»
    p.process(_rec(9, pnl=-10, pct=-0.02), {"tags": []})     # следующая такая же — в минус: промах
    a = p.accuracy_table()["вход"]
    assert a["hit"] == 0 and a["miss"] == 1 and a["p"] < 0.5
    p.st["acc"]["вход"] = {"hit": 10, "miss": 50}
    assert desks.weight(p.st, "вход") == 1.0 and p.accuracy_table()["вход"]["weak"]   # 01.12: голос равный, экзамен виден


def test_math_and_knowledge_and_playbook():
    m = desks.math_of([1.0, -0.5] * 20)
    assert m["n"] == 40 and m["exp_r"] == 0.25 and m["p_pos"] > 0.9 and m["kelly_q"] > 0
    reviews = [{"base": "grid", "r": "1.0" if i % 3 else "-0.5", "regime": "тихо, BTC боком",
                "entry_kind": "лонг по тренду", "quality": "1"} for i in range(30)]
    hist = [{"base": "trend", "r": "-0.4", "regime": "тихо, BTC боком", "entry_kind": "шорт"} for _ in range(120)]
    kb = desks.knowledge(reviews, hist)
    g = next(e for e in kb if e["bot"] == "grid" and e["dim"] == "режим")
    t = next(e for e in kb if e["bot"] == "trend" and e["dim"] == "режим")
    assert g["status"] == "работает" and t["status"] == "вредит на истории"
    assert t["history"]["exp_r_haircut"] == -0.2
    pb = desks.playbook(kb)
    assert pb["тихо, BTC боком"]["включать"] == ["grid"] and pb["тихо, BTC боком"]["выключать"] == ["trend (история)"]
    assert "▶ тихо, BTC боком" in desks.playbook_text(pb, "тихо, BTC боком")


def test_knowledge_does_not_praise_blind_tail():
    """Аудит 01.12: 30 побед подряд без единого убытка — ещё не «работает»; история против — тоже не «работает»."""
    wins = [{"base": "ladder", "r": "0.3", "regime": "средне, BTC боком", "entry_kind": "шорт", "quality": "1"}
            for _ in range(30)]
    e = next(x for x in desks.knowledge(wins) if x["dim"] == "режим")
    assert e["status"] == "неясно: убытков ещё не было" and e["paper"]["losses"] == 0
    mixed = wins + [dict(wins[0], r="-0.5")]
    hist = [{"base": "ladder", "r": "-0.3", "regime": "средне, BTC боком", "entry_kind": "шорт"} for _ in range(150)]
    e = next(x for x in desks.knowledge(mixed, hist) if x["dim"] == "режим")
    assert e["status"] == "неясно: история против" and e["paper"]["worst_r"] == -0.5
    assert "ladder" in desks.playbook(desks.knowledge(mixed, hist))["средне, BTC боком"]["неясно"]


def test_virtual_book_saved_right_away(tmp_path):
    """Аудит 01.12: отказы мозга сохраняются сразу, иначе перезапуск сервера стирал их до первого закрытия."""
    vb = virtual.VirtualBook(tmp_path)
    assert vb.add(1_764_000_000, "grid", "SOL", 1, 100.0, "нет места: перекос в одну сторону", 0.01)
    assert len(virtual.load(tmp_path)) == 1


def test_virtual_trades_from_rejections(tmp_path):
    vb = virtual.VirtualBook(tmp_path)
    t0 = 1_764_000_000
    assert vb.add(t0, "grid", "SOL", 1, 100.0, "комиссия съест прибыль: ждём", 0.01)
    assert not vb.add(t0 + 60, "grid", "SOL", 2, 100.0, "комиссия съест прибыль: ждём", 0.01)   # тот же час
    assert not vb.add(t0, "grid", "SOL", 1, 100.0, "портфель на паузе (x)", 0.01)                # сбой — не учим
    assert vb.add(t0, "trend", "SOL", -1, 100.0, "нет места: лимит на одну монету", lambda: 0.01)
    bars = [Bar(t0 + 3600 * i, 100, 101, 99.5, 100 + 0.1 * i) for i in range(1, 25)]
    assert vb.tick({"SOL": bars}, t0 + 3600) == 0
    assert vb.tick({"SOL": bars}, t0 + 25 * 3600) == 2
    rows = virtual.load(tmp_path)
    lg = next(r for r in rows if r["bot"] == "grid")
    sh = next(r for r in rows if r["bot"] == "trend")
    assert lg["right"] == "нет" and float(lg["result_pct"]) > 0          # отказ отрезал прибыль
    assert sh["right"] == "да" and float(sh["result_pct"]) < 0           # отказ спас от убытка
    st = {e["reason"]: e for e in virtual.stats(rows)}
    assert st["нет места"]["right_share"] == 1.0
    assert "Виртуальные сделки" in virtual.text(rows)


def test_engine_runs_desks_and_virtual(tmp_path):
    from test_tradedb import _close_trade, _eng
    e, _ = _eng(tmp_path)
    _close_trade(e)
    assert (tmp_path / "tradedb" / "reviews.csv").exists() and e.desks is not None
    assert any("🧠 мозг:" in x for x in e.events + [c["text"] for c in e.charts])
    e.brain._log("grid", "SOL", 1.0, 120.0, 0.0, "отклонено", "нет места: общий лимит позиций", "грид")
    assert e.virtual.rows and e.virtual.rows[-1]["reason"] == "нет места"


def test_history_trainer(tmp_path):
    from test_lab import _market

    from tradebot.crypto import lab
    _market(tmp_path / "m")
    rows = lab.history_trades(str(tmp_path / "m"))
    assert rows and {"regime", "entry_kind", "r"} <= set(rows[0])
    assert {"grid", "trend"} & {r["base"] for r in rows}      # боты основного счёта тоже учатся на истории
    lab.write_history(tmp_path / "arena", rows)
    assert len(desks.load_history(tmp_path / "arena")) == len(rows)


def test_progress_report(tmp_path):
    from tradebot.crypto import progress
    from test_tradedb import _close_trade, _eng
    e, _ = _eng(tmp_path)
    _close_trade(e)
    day = __import__("datetime").datetime.fromtimestamp(e.now, __import__("datetime").timezone.utc)
    text = progress.daily(tmp_path, e.now)
    assert "Строим универсального солдата" in text and "Отделы-аналитики" in text and "Оценка Центра" in text
    names = [s[0] for s in progress.sections(tmp_path, day.strftime("%Y-%m-%d"))]
    assert len(names) == 8 and (tmp_path / "progress.json").exists()
    note = tmp_path / "c.md"
    note.write_text("# x\n\n## 2026-11-29\nдоволен\n\n## 2026-11-28\nстарое\n")
    assert progress.center_note("2026-11-29", note) == "доволен"


def test_main_freeze(tmp_path, monkeypatch):
    from tradebot.crypto import council
    monkeypatch.setenv("MAIN_FREEZE_UNTIL", "2026-12-28")
    t = 1_764_460_800                      # 2025-11-30 — до конца заморозки
    assert council.main_frozen(t) == "2026-12-28"
    assert council.main_frozen(1_830_000_000) == ""          # 2027 — заморозка кончилась
    monkeypatch.setenv("MAIN_FREEZE_UNTIL", "")
    assert council.main_frozen(t) == ""
    council.park_proposal(tmp_path, "поднять трейлинг", t)
    assert "поднять трейлинг" in (tmp_path / "council" / "frozen_proposals.md").read_text()
