"""03.12 (сверка с фондами): MAIN_HARD_ONLY — на основном решают жёсткие проверки, отделы и ИИ-мозг советуют."""
from tradebot.crypto import directives, drills
from tests.test_advisor import _bucket_mem, _engine, _with_movement


def test_departments_advise_only_but_hard_checks_still_decide(tmp_path, monkeypatch):
    _with_movement(monkeypatch)
    monkeypatch.setenv("CODEX_HARD", "off")
    monkeypatch.setenv("TEXTBOOK_VOICE", "off")
    monkeypatch.setenv("MAIN_HARD_ONLY", "on")
    e = _engine(tmp_path, persist=True)
    assert e.hard_only and not e.brain_gates
    bot = next(b for b in e.bots if b.name == "ladder")
    coin = bot.coins[0]
    px = e.prices[coin]
    _bucket_mem(e, bot, coin, "лонг", [-0.01, -0.02, 0.005] * 8)     # обучение «против» — раньше урезало бы
    q = 50 / px
    assert e.brain.review("ladder", coin, q, px, True, "тест") == q
    assert "обучение: «против»" in e.brain.last_decision[("ladder", coin)]["full"]
    e.day_start_equity = e.account.equity(e.prices) * 10                # жёсткая проверка: дневной стоп
    assert e.brain.review("ladder", coin, q, px, True, "тест") == 0


def test_ai_directive_is_advice_but_center_directive_still_applies(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_HARD_ONLY", "on")
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name in ("grid", "trend", "breakout"))
    coin = bot.coins[0]
    bk = directives.get(e)
    bk.add("основной", bot.name, coin, "no_long", "4", "ИИ-мозг: тест", e.now or 0)
    q2, v, w = e.brain._directed(bot.name, coin, 1.0, "одобрено", "", False)
    assert q2 == 1.0 and any("совет" in n for n in e.brain._dir_notes)
    bk.add("основной", bot.name, coin, "no_add", "4", "Центр: тест", e.now or 0)   # другая директива, ИИ-шная живёт
    assert len(bk.active(e.now or 0, bot.name, coin)) == 2
    q3, v3, _ = e.brain._directed(bot.name, coin, 1.0, "одобрено", "", True)
    assert q3 == 0 and v3 == "отклонено"


def test_drill_main_hard_only(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_HARD_ONLY", "on")
    st, _ = drills.d_main_hard_only(tmp_path)
    assert st == "ok"
    monkeypatch.setenv("MAIN_HARD_ONLY", "off")
    assert drills.d_main_hard_only(tmp_path / "b")[0] == "off"
