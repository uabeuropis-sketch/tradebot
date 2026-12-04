"""04.12 честная мерка мозга: урезания в $ против той же сделки полным размером, голоса — по наклону итога."""
from datetime import datetime, timezone

from tradebot.crypto import advisor as a
from tradebot.crypto.decide import _w


def test_cut_that_wins_small_and_loses_big_is_useful():
    # как Т-3 на основном 01–03.12: урезанные сделки чаще в плюсе, но проигрывают крупно — старая мерка «ошибка 75%»
    t = a.Trust(None)
    for pnl in (5, 5, 5, -30):
        a.check(t, {"verdict": "урезано", "why": "решение мозга: «войти половиной» — Т-3 не догонять: SOL",
                    "asked": 1000, "approved": 500}, pnl)
    assert t.p("урезания мозга") < 0.5                    # старая мерка: «ошибается»
    sh, _ = t.share("урезания $")
    assert sh > 0.5 and t.edge("урезания $: мозг: Т-3 не догонять")[0] > 0   # в деньгах — сберегло


def test_voice_that_says_yes_to_everything_gets_no_credit_or_blame():
    t = a.Trust(None)
    for i in range(40):
        p = -0.02 if i % 2 else 0.01                      # рынок плохой и хороший вперемешку
        good = 1 if p > 0 else -1                         # этот голос угадывает
        a.check(t, {"verdict": "одобрено", "votes": [("всегда за", 1, ""), ("умный", good, ""), ("вредный", -good, "")]},
                p * 1000, p)
    assert _w(t, "всегда за") == 1.0                      # нет информации — вес обычный, рынок ему не в вину
    assert _w(t, "умный") == 1.5 and _w(t, "вредный") == 0.0   # вредный молчит, но не переворачивается


def test_law_silent_counts_as_abstain():
    t = a.Trust(None)
    for i in range(40):
        law = [("закон Т-9", -1, "")] if i % 2 else []
        p = -0.02 if i % 2 else 0.01                      # закон звучит именно на плохих сделках
        a.check(t, {"verdict": "одобрено", "votes": [("x", 0, "")], "laws": law}, p * 1000, p)
    assert _w(t, "закон Т-9") == 1.5


def test_seed_from_tradedb(tmp_path):
    (tmp_path / "tradedb").mkdir()
    rows = ["id,close_utc,bot,pnl,pnl_pct,brain_in"]
    for i in range(40):
        p = 0.01 if i % 2 else -0.02
        v = "за" if p > 0 else "против"
        rows.append(f'{i + 1},2026-12-0{2 + i // 24}T{i % 24:02d}:00:00+00:00,grid,{p * 500},{p},'
                    f'"решение М-0312-{i:04d}-grid-ETH: одобрено.\n     • обучение: {v} — x\n     • критик: за — y"')
    (tmp_path / "tradedb" / "index.csv").write_text("\n".join(rows) + "\n")
    t = a.Trust(None)
    assert a.seed(t, tmp_path, now=datetime(2026, 12, 4, tzinfo=timezone.utc)) == 40
    assert _w(t, "обучение") == 1.5 and _w(t, "критик") == 1.0 and _w(t, "режим рынка") == 1.0
    assert "обучение" in a.skill_map(t)


def test_cut_kinds():
    assert a.cut_kinds("риск-офис (Р-17): худшие 5%; директива Центра: размер вдвое") == [
        "риск-офис: сценарии", "директива Центра"]
    assert a.cut_kinds("что-то новое") == ["другое"]


def test_weak_link_keeps_normal_weight_and_bot_quality_is_not_voice_fault():
    t = a.Trust(None)
    for i in range(60):                                   # плохой бот всегда «за» по режиму — не вина голоса
        a.check(t, {"verdict": "одобрено", "votes": [("ширина рынка", 1 if i % 3 else -1, "")]}, -10, -0.02, "trend")
        a.check(t, {"verdict": "одобрено", "votes": [("ширина рынка", 0, "")]}, 5, 0.01, "grid")
    assert _w(t, "ширина рынка") == 1.0


def test_law_voice_never_silenced():
    t = a.Trust(None)
    for i in range(60):
        law = [("закон Т-2", -1, "")] if i % 2 else []
        p = 0.02 if i % 2 else -0.01                      # закон «против» на хороших сделках
        a.check(t, {"verdict": "одобрено", "votes": [("x", 0, "")], "laws": law}, p * 1000, p, "grid")
    assert _w(t, "закон Т-2") == 1.0


def test_seed_runs_once(tmp_path):
    from types import SimpleNamespace
    test_seed_from_tradedb(tmp_path)
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path), persist=True)
    n1 = a.Advisor(eng).trust.st["вклад: большинство"]["n"]
    n2 = a.Advisor(eng).trust.st["вклад: большинство"]["n"]
    assert n1 == n2 > 0


def test_heavy_weights_never_raise_size_above_full():
    from tradebot.crypto import decide as dc
    t = a.Trust(None)
    for i in range(60):
        p = 0.02 if i % 2 else -0.02
        a.check(t, {"verdict": "одобрено", "votes": [("умный", 1 if p > 0 else -1, "")]}, p * 1000, p)
    assert _w(t, "умный") == 1.5
    d = dc.decide({"bot": "grid", "coin": "ETH", "side": "лонг", "price": 1.0, "atr": 0.01, "trust": t,
                   "votes": [("умный", 1, "x"), ("b", 1, "y"), ("c", 1, "z")], "learn": {}, "risk": {}})
    assert d["mult"] <= 1.0


def test_time_decay_and_hours_not_trades():
    t = a.Trust(None)
    for i in range(200):                                  # 200 сделок в один час — это один час, не 200 проверок
        p = 0.02 if i % 2 else -0.02
        a.check(t, {"verdict": "одобрено", "votes": [("шумный", 1 if p > 0 else -1, "")]}, p * 1000, p, t=1e9 + i)
    assert t.slope("вклад: шумный")[2] <= 1.5 and _w(t, "шумный") == 1.0
