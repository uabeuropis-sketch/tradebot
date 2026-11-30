"""Воскресный экзамен ботов на кризисах и урок недели по реальной сделке (30.11.2026)."""
import json
import math

from tradebot.crypto import exam, lesson
from tradebot.crypto.market import Bar


class FakeMkt:
    """Свечи с обвалом посередине кризиса; монеты NEW тогда «не было на бирже»."""
    def __init__(self):
        self.calls = 0

    def candles(self, coin, sec, start, end):
        self.calls += 1
        if coin == "NEW":
            raise RuntimeError("404")
        mid = end - 4 * 86400                    # обвал в самом кризисе, после разогрева
        out = []
        for t in range(start - start % 3600, end, 3600):
            p = 100 * (1 + 0.03 * math.sin(t / 3600 / 9)) * (0.6 if t > mid else 1.0) * (2 if coin == "BTC" else 1)
            out.append(Bar(t, p, p * 1.01, p * 0.99, p))
        return out


def test_exam_fetch_run_and_compare(tmp_path, monkeypatch):
    monkeypatch.setattr(exam, "EPISODES", [("crash", "Тестовый обвал", "2022-05-01", "2022-05-08")])
    mkt = FakeMkt()
    assert "скачано файлов 3" in exam.fetch(tmp_path, mkt, ["BTC", "SOL", "NEW"])
    calls = mkt.calls
    exam.fetch(tmp_path, mkt, ["BTC", "SOL", "NEW"])
    assert mkt.calls == calls                                      # второй раз ничего не качает
    bots = exam.exam_bots(None)
    assert "fastbo" in bots and "orig_grid" in bots and "fastbo_m15" not in bots
    res = exam.run(tmp_path, now=1_796_040_000)
    ep = res["episodes"]["crash"]
    assert ep["coins"] == ["BTC", "SOL"] and ep["btc_dd"] < -0.3 and set(bots) <= set(ep["bots"])
    v = ep["bots"]["coin"]
    assert {"ret", "dd", "trades", "survived"} <= set(v) and v["dd"] <= 0
    assert exam.ran_today(tmp_path / "arena", 1_796_040_000)
    hist = exam.load_history(tmp_path / "arena")
    txt = exam.text(res, hist)
    assert "Воскресный экзамен" in txt and "Тестовый обвал" in txt and "первый экзамен" in txt
    worse = json.loads(json.dumps(res))
    for b in worse["episodes"]["crash"]["bots"].values():
        b["dd"] -= 0.05
    worse["day"] = "2025-12-07"
    exam.save(tmp_path / "arena", worse)
    txt = exam.text(worse, exam.load_history(tmp_path / "arena"))
    assert "стали слабее" in txt


def _trade(d, tid, pnl, tags, png=False, day="2026-11-28"):
    from tradebot.crypto.tradedb import INDEX_HEADER, path_for
    t = f"{day}T10:00:00+00:00"
    rec = {"id": tid, "bot": "grid", "base": "grid", "coin": "SOL", "side": "лонг", "close_utc": t, "hold_h": 6,
           "pnl": pnl, "pnl_pct": pnl / 1000, "fees": 0.4, "avg_entry": 100, "exit_price": 101,
           "reason_in": "сетка: уровень", "reason_out": "сетка: продажа",
           "lesson": {"tags": tags, "process": "хорошо", "outcome": "хорошо" if pnl > 0 else "плохо",
                      "market": "BTC растёт", "lesson": "по плану", "apply": "оставляем"},
           "brain_review": {"r": pnl / 10, "verdict": "сильная: вход"}}
    from tradebot.crypto.tradedb import _ts
    p = path_for(d, tid, _ts(t))
    p.parent.mkdir(parents=True, exist_ok=True)
    if png:
        p.with_suffix(".png").write_bytes(b"PNG")
        rec["png"] = p.with_suffix(".png").name
    p.write_text(json.dumps(rec, ensure_ascii=False))
    idx = d / "tradedb" / "index.csv"
    if not idx.exists():
        idx.write_text(",".join(INDEX_HEADER) + "\n")
    with idx.open("a") as fh:
        fh.write(f"{tid},{t}" + "," * (len(INDEX_HEADER) - 2) + "\n")


def test_week_lesson_picks_main_trade_once(tmp_path):
    now = 1_796_040_000                         # 30.11.2026
    _trade(tmp_path, "1", 5.0, ["хороший_выход"])
    _trade(tmp_path, "2", -30.0, ["упустили_безубыток"], png=True)
    _trade(tmp_path, "3", 9.0, ["хороший_выход"], day="2026-11-01")          # старше недели
    _trade(tmp_path / "arena", "9", 80.0, ["отдали_прибыль"])
    text, png, c = lesson.build(tmp_path, now)
    assert c["key"] == "основной портфель:2" and png == b"PNG"
    assert text.startswith("📚 Урок недели: Безубыток") and "Сделка №2" in text and "-3.0R" in text
    lesson.remember(tmp_path, c)
    assert lesson.sent_today(tmp_path)
    text, _, c = lesson.build(tmp_path, now)
    assert c["key"] == "основной портфель:1"
    lesson.remember(tmp_path, c)
    _, _, c = lesson.build(tmp_path, now)
    assert c["key"] == "арена:9"
    lesson.remember(tmp_path, c)
    text, png, c = lesson.build(tmp_path, now)
    assert c is None and "пропускаем" in text


def test_week_lesson_ai_rewrite_and_fallback(tmp_path):
    _trade(tmp_path, "5", -12.0, ["по_правилам"])
    t1, _, _ = lesson.build(tmp_path, 1_796_040_000, ai=lambda p: "📚 Урок недели: Убыток по правилам\n" + "х" * 300)
    assert t1.startswith("📚 Урок недели: Убыток по правилам\nхх")
    t2, _, _ = lesson.build(tmp_path, 1_796_040_000, ai=lambda p: (_ for _ in ()).throw(RuntimeError("нет сети")))
    assert "💡 Понятие" in t2                     # ИИ упал — урок по шаблону


def test_exam_command(tmp_path):
    from types import SimpleNamespace

    from tradebot.crypto.panel import handle
    eng = SimpleNamespace(arena=SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path)), cfg=SimpleNamespace(state_dir=tmp_path))
    assert "Экзамена ещё не было" in handle(eng, "/exam", {})
    exam.save(tmp_path, {"day": "2026-11-29", "episodes": {"x": {"title": "Обвал", "coins": ["BTC"], "btc": -0.3,
                         "btc_dd": -0.4, "bots": {"coin": {"ret": -0.1, "dd": -0.2, "trades": 5, "survived": True}}}}})
    assert "Обвал" in handle(eng, "/exam", {})
