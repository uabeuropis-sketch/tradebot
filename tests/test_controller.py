"""05.12 контролёр модели: три уровня и предохранитель «служба режет стратегию» (docs/CONTROLLER_RU.md)."""
from types import SimpleNamespace

import pytest

from tradebot.crypto import controller as ctl
from tradebot.crypto import oversight
from tradebot.crypto.market import Bar


@pytest.fixture(autouse=True)
def _clean():
    ctl.CUTS.clear()
    ctl._SEEN.clear()
    yield
    ctl.CUTS.clear()
    ctl._SEEN.clear()


def _eng(now, prices):
    acc = SimpleNamespace(equity=lambda p: 10000.0, sleeves={})
    return SimpleNamespace(now=now, prices=prices, account=acc, hist={}, bot_paused={}, brain=None, arena_names=None)


def test_guard_service_cut_that_went_to_profit_is_red_call(tmp_path):
    """Сторож класса: служба урезала шорт, цена ушла вниз — через час красный вызов «контролёр», владелец — аудитор."""
    t0 = 1_800_000_000.0
    e = _eng(t0, {"DOGE": 0.10})
    ctl.note_decision(e, "breakout", "DOGE", -15000, 0.10, -2800, "урезано",
                      "гэп-стресс DOGE: обвал −40% ≤ 2% счёта → позиция ≤ 4.2% счёта [уровень B]")
    ctl.note_decision(e, "breakout", "DOGE", -15000, 0.10, -2800, "урезано", "гэп-стресс DOGE: обвал −40%")  # дубль 30 мин
    assert len(ctl.CUTS) == 1
    c = ctl.Controller(tmp_path)
    e.prices = {"DOGE": 0.09}                          # −10%: срезанный шорт $1220 упустил ~$122
    calls = c.step(e, t0 + 3700)
    assert calls and calls[0][2].startswith("контролёр: служба режет стратегию") and "гэп-стресс" in calls[0][2]
    k1 = oversight._key(calls[0][2])
    ctl.note_decision(e, "trend", "BTC", -0.1, 50000.0, 0.0, "отклонено", "зависимость от BTC: чистая бета книги")
    assert oversight._key(calls[0][2].replace("breakout", "trend, breakout")) == k1   # подробности не меняют ключ
    assert oversight.severity(calls[0][2]) == "red"
    assert (tmp_path / ctl.FILE).exists()
    import json
    rep = json.loads((tmp_path / ctl.FILE).read_text())
    assert any(x["id"] == "H5" and x["ok"] is False for x in rep["hybrid"])
    assert rep["line"].startswith("минимум") and "гибрид ✗" in rep["line"]


def test_cut_that_saved_money_and_laws_are_not_red(tmp_path):
    t0 = 1_800_000_000.0
    e = _eng(t0, {"BTC": 50000.0, "SOL": 100.0})
    ctl.note_decision(e, "trend", "BTC", 0.1, 50000.0, 0.0, "отклонено", "конфликт: другие боты держат шорт по BTC")
    ctl.note_decision(e, "trend", "SOL", 50, 100.0, 0, "отклонено", "закон: дневной стоп −3% счёта")
    e.prices = {"BTC": 45000.0, "SOL": 130.0}          # отказ лонгу BTC спас деньги; SOL — закон, справочно
    calls = ctl.Controller(tmp_path).step(e, t0 + 3700)
    assert not [c for c in calls if "служба режет" in c[2]]
    tab = ctl.cut_table(t0 + 3700)
    assert any(a["law"] and a["missed"] > 0 for a in tab)


def test_exit_by_service_counts_position_side():
    """Закрытие лонга не стратегией (qty < 0 — продажа): упущено, если цена потом выросла."""
    acc = SimpleNamespace(clock=lambda: __import__("datetime").datetime.fromtimestamp(1_800_000_000))
    ctl.note_exit(acc, "sch_cta15", "ETH", -0.5, 1500.0, "right", "Центр: 🧭 Центр вмешался")
    ctl.note_exit(acc, "trend", "ETH", -0.5, 1500.0, "strategy", "trail")          # своё закрытие — не срез
    assert len(ctl.CUTS) == 1 and ctl.CUTS[0][4] == 1
    ctl.evaluate({"ETH": 1650.0}, 1_800_000_000 + 7 * 3600)
    assert ctl.CUTS[0][9] == pytest.approx(75.0) and ctl.CUTS[0][10] == pytest.approx(75.0)


def test_three_levels_and_ideal_capture(tmp_path):
    t0 = 1_800_000_000.0
    e = _eng(t0, {"BTC": 45000.0, "ETH": 1500.0})
    e.hist = {"BTC": [Bar(int(t0 - 25 * 3600), 50000, 50000, 50000, 50000)],
              "ETH": [Bar(int(t0 - 25 * 3600), 1500, 1500, 1500, 1500)]}
    c = ctl.Controller(tmp_path)
    c.eq_hist = [(t0 - 24.5 * 3600, 9900.0)]
    c.step(e, t0)
    import json
    rep = json.loads((tmp_path / ctl.FILE).read_text())
    assert {x["id"] for x in rep["minimum"]} >= {"M1", "M4", "M5", "M7", "M8"}
    assert rep["ideal"]["took_usd"] == pytest.approx(100.0)
    assert rep["ideal"]["top"][0][0] == "BTC" and rep["ideal"]["capture"] > 0
    assert "идеал" in rep["line"]


def test_controller_is_wired_into_brain_exits_and_bot_loop():
    """Сторож проводки: срезы мозга и закрытия законом/правом доходят до контролёра, цикл ботов его зовёт."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert "controller as _ctl" in (root / "tradebot/crypto/brain.py").read_text()
    assert "_ctl.note_exit" in (root / "tradebot/crypto/exits.py").read_text()
    assert "ctl_mod.Controller" in (root / "scripts/run_crypto.py").read_text()
    assert "controller.json" in (root / "tradebot/crypto/export.py").read_text()


def test_h4_counts_brain_trail_and_ideal_falls_back_to_day_start(tmp_path):
    """05.12 чекапы (В12): H4 видел 0 заявок при 15–24 у надзора; идеал «0 ч, 0%» после перезапуска."""
    import json
    t0 = 1_800_000_000.0
    e = _eng(t0, {"BTC": 45000.0})
    e.day_start_equity = 9600.0
    e.hist = {"BTC": [Bar(int(t0 - 25 * 3600), 50000, 50000, 50000, 50000)]}
    from collections import deque
    e.brain = SimpleNamespace(trail={"grid": deque([(t0 - 600, True, "шок у BTC")] * 20),
                                     "trend": deque([(t0 - 2400, False, "")])}, recent=[])
    ctl.Controller(tmp_path).step(e, t0)
    rep = json.loads((tmp_path / ctl.FILE).read_text())
    h4 = next(x for x in rep["hybrid"] if x["id"] == "H4")
    assert h4["ok"] is True and "заявок за 30 мин 20" in h4["value"] and "прошли за час 1" in h4["value"]
    assert rep["ideal"]["took_usd"] == 400.0 and rep["ideal"]["hours"] > 0


def test_red_cuts_ignores_coin_flip_noise():
    """Сторож (05.12 вызов №660): 9 из 17 в плюс на $0,3 — монетка, не красный; явный перекос с деньгами — красный."""
    from tradebot.crypto import controller as c
    noise = {"cls": "кошелёк не дублирует ядро", "law": False, "n": 17, "plus": 9, "missed": 0.3}
    real = {"cls": "x", "law": False, "n": 8, "plus": 7, "missed": 6.0}
    big = {"cls": "y", "law": False, "n": 30, "plus": 10, "missed": 25.0}
    assert c.red_cuts([noise, real, big]) == [real, big]


def test_minimum_m2_m3_follow_learning_mode(monkeypatch):
    """Сторож (05.12 вызов №664): в режиме обучения M2/M3 меряют действующий закон (1,5% / 10%), вне его — 1% / 3%."""
    from types import SimpleNamespace
    from tradebot.crypto import controller as c
    for k in ("ALPACA_PAPER", "CRYPTO_MODE", "LIVE_TRADING_CONFIRMED"):
        monkeypatch.delenv(k, raising=False)
    eng = SimpleNamespace(account=SimpleNamespace(equity=lambda p: 10_000.0), prices={})
    u = {"dial": {"core": {"day_risk": 600.0}}}
    pos = [{"bot": "trend", "coin": "SOL", "side": "шорт", "risk_pct": 1.3, "stop": 1.0}]
    monkeypatch.setenv("LEARNING_MODE", "on")
    m = {x["id"]: x["ok"] for x in c.minimum(eng, u, pos)}
    assert m["M2"] is True and m["M3"] is True
    monkeypatch.setenv("LEARNING_MODE", "off")
    m = {x["id"]: x["ok"] for x in c.minimum(eng, u, pos)}
    assert m["M2"] is False and m["M3"] is False


def test_m7_center_pause_on_demo_is_half_not_pause(monkeypatch):
    """Сторож (05.12 11:30 NY): пауза Центра на демо идёт ×0,5 с тенью — M7 её паузой не считает; иная пауза — ✗."""
    from types import SimpleNamespace
    from tradebot.crypto import controller as c, fastmode
    monkeypatch.setattr(fastmode, "mode", lambda: "fast")
    eng = SimpleNamespace(account=SimpleNamespace(equity=lambda p: 10_000.0), prices={},
                          bot_paused={"sch_cta15": "Центр: 🧭 Центр вмешался"})
    m = {x["id"]: x["ok"] for x in c.minimum(eng, {}, [])}
    assert m["M7"] is True
    eng.bot_paused = {"sch_cta15": "серия убытков: стоп"}
    m = {x["id"]: x["ok"] for x in c.minimum(eng, {}, [])}
    assert m["M7"] is False


def test_m5_measures_law_against_budget_and_h6_parity():
    """05.12 п.19: тренд 93% риска книги при 34% дневного бюджета — закон соблюдён (M5 зелёный), недогруз соседей
    виден в H6; превышение доли бюджета — M5 красный."""
    from types import SimpleNamespace as NS
    eng = NS(account=NS(equity=lambda px: 10000.0), prices={}, bot_paused={}, brain=None)
    caps = {"trend": {"var": 358.0, "share_var": 0.934, "budget_share": 0.34, "cap": 0.5},
            "pairs": {"var": 25.0, "share_var": 0.066, "budget_share": 0.024, "cap": 0.5}}
    u = {"dial": {"core": {"capsules": caps, "day_risk": 380.0}}, "beta": {}}
    m5 = next(x for x in ctl.minimum(eng, u, []) if x["id"] == "M5")
    assert m5["ok"] is True and "34% бюджета" in m5["value"] and "93% риска книги" in m5["value"]
    h6 = next(x for x in ctl.hybrid(eng, u, [], [], [], 0.0) if x["id"] == "H6")
    assert h6["ok"] is False and "trend 93%" in h6["value"]
    caps["trend"]["budget_share"] = 0.7
    assert next(x for x in ctl.minimum(eng, u, []) if x["id"] == "M5")["ok"] is False
    caps["trend"]["cap"] = 0.9                       # обучение: сильный разложенный тренд до 90%
    assert next(x for x in ctl.minimum(eng, u, []) if x["id"] == "M5")["ok"] is True


def test_trend_checks_flag_tiny_trend_and_missing_reentry(monkeypatch):
    """Сторож (05.12 Станислав: «тренд торговал копейками, повторно не входит, доливок нет»): H7 краснеет, когда
    трендовая позиция ядра ≪ цели (риск 1,5% ÷ стоп 2 ATR), H9 — когда сильный тренд своей вселенной без позиции,
    H8 — когда позиция в сильном тренде ниже цели и пирамида пуста."""
    from types import SimpleNamespace
    from tradebot.crypto import controller as c
    from tradebot.crypto.market import Bar
    for k in ("ALPACA_PAPER", "CRYPTO_MODE", "LIVE_TRADING_CONFIRMED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LEARNING_MODE", "on")
    hist = [Bar(i * 3600, 100.0, 101.25, 98.75, 100.0) for i in range(80)]   # ATR4 ≈ 2,5 → стоп 5%
    eng = SimpleNamespace(account=SimpleNamespace(equity=lambda p: 10_000.0, sleeves={}), prices={"ETH": 100.0, "SOL": 100.0},
                          hist={"ETH": hist, "SOL": hist}, bots=[SimpleNamespace(name="trend", coins=["ETH", "SOL"])])
    pos = [{"bot": "trend", "coin": "ETH", "side": "шорт", "usd": 116.0}]
    moves = [("SOL", -0.20), ("ETH", -0.15)]
    m = {x["id"]: x for x in c.trend_checks(eng, pos, moves)}
    assert m["H7"]["ok"] is False                       # $116 против цели ≈ $3 000
    assert m["H9"]["ok"] is False and "SOL" in m["H9"]["value"]
    assert m["H8"]["ok"] is False
    pos = [{"bot": "trend", "coin": "ETH", "side": "шорт", "usd": 3000.0},
           {"bot": "trend", "coin": "SOL", "side": "шорт", "usd": 3000.0}]
    m = {x["id"]: x for x in c.trend_checks(eng, pos, moves)}
    assert m["H7"]["ok"] is True and m["H9"]["ok"] is True


def test_long_hybrid_red_calls_owner(monkeypatch):
    """Сторож: гибрид ✗ дольше 30 мин — вызов владельцам (раньше только строка чекапа и никого не звал)."""
    from types import SimpleNamespace
    from tradebot.crypto import controller as c
    monkeypatch.setattr(c, "on", lambda: True)
    monkeypatch.setattr(c, "minimum", lambda *a: [])
    monkeypatch.setattr(c, "hybrid", lambda *a: [])
    monkeypatch.setattr(c, "ideal", lambda *a: {})
    monkeypatch.setattr(c, "trend_checks", lambda *a: [
        {"id": "H7", "name": "размер тренда", "ok": False, "value": "медиана 4%", "owner": "Торговая модель"}])
    eng = SimpleNamespace(account=SimpleNamespace(equity=lambda p: 10_000.0, sleeves={}), prices={}, hist={}, bots=[])
    ctl = c.Controller(None)
    assert not any("гибрид ✗" in x[2] for x in ctl.step(eng, now=1_000_000.0))
    calls = ctl.step(eng, now=1_000_000.0 + 31 * 60)
    assert any(x[2].startswith("контролёр: гибрид ✗") and "H7" in x[2] for x in calls)
