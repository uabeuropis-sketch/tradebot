"""Мозг-заместитель (deputy.py): карта решений, быстрый цикл обучения, спор отделов, поток ошибок."""
import math
from pathlib import Path

from tradebot.crypto import deputy, drills
from tradebot.crypto.advisor import Trust, check


T0 = 1_760_000_000


def test_fast_loop_trial_keep_and_rollback(tmp_path):
    fl = deputy.FastLoop(tmp_path)
    rows = drills._fast_rows(8, T0)
    now = T0 + 8 * 86400
    msgs = fl.step(rows, now)
    k = "fastbo|волатильность|средняя"
    assert k in fl.st["trial"] and any("🧪" in m for m in msgs)
    assert ("волатильность", "средняя") in fl.lookup()["fastbo"]
    # мало новых сделок — вердикта нет
    fl.step(rows + drills._fast_rows(1, now + 60), now + 86400)
    assert k in fl.st["trial"]
    # 24 новых убыточных сделки в ячейке — подтверждено, сохранено на диск
    fl.step(rows + drills._fast_rows(4, now + 60), now + 5 * 86400)
    assert k in fl.st["kept"] and fl.st["kept"][k]["oos_gain"] > 0
    again = deputy.FastLoop(tmp_path)
    assert k in again.st["kept"] and (tmp_path / "fast_log.csv").exists()


def test_fast_loop_rolls_back_rule_that_hurts(tmp_path):
    fl = deputy.FastLoop(tmp_path)
    rows = drills._fast_rows(8, T0)
    now = T0 + 8 * 86400
    fl.step(rows, now)
    good = drills._fast_rows(4, now + 60, bad=0.02)          # после рождения ячейка стала прибыльной
    msgs = fl.step(rows + good, now + 5 * 86400)
    k = "fastbo|волатильность|средняя"
    assert k in fl.st["rolled"] and k not in fl.lookup().get("fastbo", set())
    assert any("откат" in m for m in msgs)
    # откатанное правило сутки не испытываем заново
    fl.step(rows + good, now + 5 * 86400 + 3600)
    assert k not in fl.st["trial"]


def test_fast_loop_tick_once_an_hour(tmp_path, monkeypatch):
    class A:
        class cfg:
            state_dir = tmp_path
    fl = deputy.FastLoop(tmp_path)
    fl.st["last"] = 1000.0
    assert fl.tick(A, 1000.0 + 100) == []
    monkeypatch.setenv("FAST_LOOP", "off")
    assert fl.tick(A, 1000.0 + 7200) == []


def test_votes_tally_and_score():
    vs = [("обучение", 1, "a"), ("книга ситуаций", -1, "b"), ("сценарии", 1, "c"), ("режим рынка", 0, "d"),
          ("ширина рынка", 1, "e"), ("тренд монеты", -1, "f")]
    side, line = deputy.tally(vs)
    assert side == 1 and "за 3, против 2, воздержались 1" in line
    t = Trust(None)
    out = check(t, {"verdict": "урезано", "learn": "неясно", "votes": vs}, -10.0)
    assert t.n("спор: обучение") == 1 and t.p("спор: обучение") < 0.5         # говорило «за», сделка в минус
    assert t.p("спор: книга ситуаций") > 0.5 and t.n("спор: режим рынка") == 0  # воздержался — не проверяется
    assert t.n("спор: большинство") == 1 and t.n("урезания мозга") == 1 and t.p("урезания мозга") > 0.5
    assert any("спор отделов" in x for x in out)
    assert "книга ситуаций" in deputy.debate_table(t)


def test_brain_writes_debate_on_entry(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("trend", "breakout", "grid"))
    coin = bot.coins[0]
    px = e.prices[coin]
    e.brain.review(bot.name, coin, 50 / px, px, True, "проверка спора")
    rec = e.brain.last_decision[(bot.name, coin)]
    assert "спор отделов" in rec["full"]
    assert (tmp_path / "debate.csv").exists()
    dec = e.brain.advisor.decisions[rec["id"]]
    assert len(dec["votes"]) == len(deputy.VOICES)


def test_decision_map_reads_real_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = drills._engine(tmp_path, persist=True)
    rows = {r["решение"]: r for r in deputy.decision_map(e)}
    assert rows["вход и размер по справке обучения/риск-офиса"]["основной"] == "сам"
    assert rows["ведение: безубыток после хода в плюс"]["основной"] == "выкл"      # MAIN_GUARD_BE_TREND не задан
    assert rows["принудительное закрытие застрявшей позиции"]["основной"] == "центр"
    monkeypatch.setenv("BRAIN_MAIN_GATES", "off")
    e2 = drills._engine(tmp_path / "x", persist=True)
    assert {r["решение"]: r for r in deputy.decision_map(e2)}["вход и размер по справке обучения/риск-офиса"]["основной"] == "пишет"
    assert "Карта решений" in deputy.map_text(deputy.decision_map(e))


def test_error_flow_honest_deadline():
    day = 86400
    rows = [{"found_utc": "2026-12-01T10:00:00+00:00", "fixed_utc": "2026-12-01T12:00:00+00:00",
             "found_by": "Станислав", "dept": "мозг", "repeat": ""}]
    f = deputy.error_flow(rows, deputy._ts("2026-12-01T20:00:00+00:00"))
    assert f["user"] == 1 and f["fix_median_h"] == 2 and f["slope"] is None
    assert "дату пока не назвать" in deputy.flow_text(f)
    # 10 дней, поток падает: 16, 8, 4, ... — прогноз есть и пересчитывается
    rows = []
    for d in range(10):
        for _ in range(max(0, int(16 / 2 ** d))):
            rows.append({"found_utc": f"2026-12-{d + 1:02d}T10:00:00+00:00", "found_by": "Центр", "dept": "x"})
    f = deputy.error_flow(rows, deputy._ts("2026-12-10T20:00:00+00:00"))
    assert f["slope"] < 0 and f["forecast"] is not None and "прогноз" in deputy.flow_text(f)
    # растущий поток — дату не называем
    rows = [{"found_utc": f"2026-12-{d + 1:02d}T10:00:00+00:00", "found_by": "Центр", "dept": "x"}
            for d in range(8) for _ in range(d)]
    f = deputy.error_flow(rows, deputy._ts("2026-12-08T20:00:00+00:00"))
    assert f["slope"] > 0 and "не падает" in deputy.flow_text(f)


def test_error_registry_in_repo_is_valid():
    p = Path(__file__).resolve().parents[1] / "config" / "errors.csv"
    rows = deputy.errors_load(p)
    assert len(rows) >= 20
    for r in rows:
        assert deputy._ts(r["found_utc"]) > 0 and r["dept"] and r["text"]
    f = deputy.error_flow(rows, deputy._ts("2026-12-01T23:00:00+00:00"))
    assert f["total"] == len(rows) and not math.isnan(f["user_share"])


def test_error_registry_rows_have_exact_columns():
    """Класс: строка реестра, дописанная руками, с запятой без кавычек или пропущенной
    колонкой — поля съезжают (номер PR попадает в текст, отдел в «кто нашёл»), и честный
    срок готовности считается по мусору. Каждая строка — ровно столько полей, сколько в шапке."""
    import csv
    p = Path(__file__).resolve().parents[1] / "config" / "errors.csv"
    with open(p, encoding="utf-8") as f:
        rows = list(csv.reader(f))
    head = rows[0]
    bad = [(i + 1, len(r)) for i, r in enumerate(rows[1:], 1) if r and len(r) != len(head)]
    assert not bad, f"строки errors.csv с неверным числом полей (строка, полей): {bad}"


def test_deputy_text(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    e.fast_loop = deputy.FastLoop(tmp_path / "arena")
    s = deputy.text(e, None, now=deputy._ts("2026-12-01T23:00:00+00:00"))
    assert "Карта решений" in s and "Быстрый цикл" in s and "Поток ошибок" in s and "Рост мозга" in s


def test_fast_loop_reacts_to_closed_trade(tmp_path):
    """01.12: закрытая сделка арены — проход в ту же минуту, без сделок — ждём часа."""
    from types import SimpleNamespace
    from tradebot.crypto import deputy
    fl = deputy.FastLoop(tmp_path)
    now = 1_760_000_000.0
    fl.st["last"] = now - 120
    arena = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path), closed_n=0)
    fl.tick(arena, now)
    assert fl.st["last"] == now - 120            # сделок не было, час не прошёл — не ходим
    arena.closed_n = 1
    fl.tick(arena, now)
    assert fl.st["last"] == now                  # новая закрытая сделка — проход сразу
    fl.tick(arena, now + 30)
    assert fl.st["last"] == now                  # та же сделка — повторно не ходим


def test_memory_add_rec_instant():
    from tradebot.crypto.advisor import Memory
    m = Memory()
    m.add_rec({"base": "grid", "side": "лонг", "pnl_pct": -0.01, "id": "А-1", "close_utc": "2026-12-01T10:00:00+00:00",
               "context": {"regime": 1, "atr_pct": 0.006, "btc_24h": 0.0}})
    (k, g), = m.groups.items()
    assert k[0] == "grid" and g["бумага"] == [-0.01] and m.last[k][0]["id"] == "А-1"


def test_drill_live_brain(tmp_path):
    from tradebot.crypto import drills
    st, why = drills.d_live_brain(tmp_path)
    assert st == "ok", why


def test_situation_vote_against_movement_even_if_book_says_hold():
    """01.12 обход 22:04: шорт BNB при «ширина рынка повернула вверх» шёл с голосом «вход не против движения»."""
    risk = {"situation": "ширина рынка повернула вверх против режима", "against": False, "contra": True, "dir": 1,
            "reaction": "держать", "worst5_usd": None}
    v = dict((n, (s, w)) for n, s, w in deputy.votes(None, None, "grid", "BNB", -1, {}, risk))
    assert v["книга ситуаций"][0] == -1 and "против движения" in v["книга ситуаций"][1]
    risk.update(contra=False)
    v = dict((n, (s, w)) for n, s, w in deputy.votes(None, None, "grid", "BNB", 1, {}, risk))
    assert v["книга ситуаций"][0] == 1 and "по движению" in v["книга ситуаций"][1]


def test_risk_report_marks_contra_without_book_row(tmp_path):
    from tradebot.crypto import advisor
    e = drills._engine(tmp_path, persist=False)
    e.situ_book = {}
    r = advisor.risk_report(e, "grid", "BNB", -1, 1.0, 100.0, kind="breadth_up", scen=False)
    assert r["contra"] is True and r["dir"] == 1 and r["against"] is False
