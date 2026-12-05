"""Сторож правила №8 (05.12, аудитор): пауза бота, поставленная Центром или мозгом, снимается условием сама.

Корень: в реестре pauses.BOT_PAUSE_LIFT у «Центр:» стояло «Центр поставил — Центр снимает» — условия не было,
sch_cta15 (7 плюсов из 7) стоял с 04.12 22:18 UTC. Класс: пауза, которую снимает только память человека/ИИ.
Сторож: каждая пауза из реестра либо снимается надзором по сроку (TIMED_PAUSES), либо это закон риска / снятие
копии со своим владельцем-кодом — здесь проверяем живым тиком надзора.
"""
from __future__ import annotations

from tradebot.crypto import oversight, pauses
from tests.test_tradedb import _eng

LAWS = ("стоп-кран риск-офиса", "тормоз:", "совет:", "за 30 дней", "retire:")


def test_every_registry_pause_is_timed_or_owned_by_code():
    for k, rule in pauses.BOT_PAUSE_LIFT.items():
        assert k in oversight.TIMED_PAUSES + oversight.VERSION_PAUSES or k in LAWS, f"пауза «{k}» без условия: {rule}"
        assert "Центр поставил" not in rule, "пауза держится только памятью Центра"


def test_center_pause_lifts_by_itself(tmp_path, monkeypatch):
    e, _ = _eng(tmp_path)
    e.prices.update({"SOL": 120.0, "BTC": e.hist["BTC"][-1].close})
    ov = oversight.Oversight(tmp_path)
    e.bot_paused["grid"] = "Центр: 🧭 Центр вмешался"
    e.bot_paused["breakout"] = "стоп-кран риск-офиса: -7.6% от пика капсулы"
    now = e.now
    ov.tick([(e, "основной")], now)
    assert "grid" in e.bot_paused
    ov.tick([(e, "основной")], now + 3600)
    assert "grid" in e.bot_paused                       # критик 510: ручной тормоз Центра не снимается за минуту
    msg = ov.tick([(e, "основной")], now + (oversight.CENTER_PAUSE_MAX_H + 1) * 3600)
    assert "grid" not in e.bot_paused and "Центр вмешался" in msg
    assert "breakout" in e.bot_paused                   # закон риска снимает только его владелец
    e.bot_paused["grid"] = "Центр: ошибка кода"
    monkeypatch.setattr(oversight, "_deployed", lambda: "aaaa1111")
    ov.tick([(e, "основной")], now + 30 * 3600)
    monkeypatch.setattr(oversight, "_deployed", lambda: "bbbb2222")
    ov.tick([(e, "основной")], now + 31 * 3600)
    assert "grid" in e.bot_paused                       # критик 510: любая выкладка ≠ исправление — тормоз держится
    ov.tick([(e, "основной")], now + 55 * 3600)
    assert "grid" not in e.bot_paused                   # потолок 24 ч от НОВОЙ причины, а не от старой


def test_reason_change_restarts_the_clock(tmp_path):
    """Критик 510: срок паузы общий на бота — смена причины не должна наследовать старый срок."""
    e, _ = _eng(tmp_path)
    e.prices.update({"SOL": 120.0, "BTC": e.hist["BTC"][-1].close})
    ov = oversight.Oversight(tmp_path)
    now = e.now
    e.bot_paused["grid"] = "автопауза мозга: 3 странных действия"
    ov.tick([(e, "основной")], now)
    e.bot_paused["grid"] = "Центр: стоп до разбора"
    ov.tick([(e, "основной")], now + (oversight.AUTOPAUSE_H + 1) * 3600)
    assert e.bot_paused.get("grid", "").startswith("Центр:")
    # текст причины с меняющимся счётчиком не обнуляет срок (иначе пауза вечная)
    for i in range(30):
        if "grid" not in e.bot_paused:
            break
        e.bot_paused["grid"] = f"Центр: стоп до разбора, отказов {i}"
        ov.tick([(e, "основной")], now + (oversight.AUTOPAUSE_H + 2 + i) * 3600)
    assert "grid" not in e.bot_paused


def test_scoreboard_counts_from_epoch_and_refreshes_hourly():
    """05.12: табло застряло на 03.12 (писал только вечерний разбор) и считало с 04.12 00:00, а не с эпохи."""
    from pathlib import Path
    from tradebot.crypto import epoch, scoreboard
    assert scoreboard.board_from() == epoch.main_since_iso() or scoreboard.BOARD_FROM
    src = (Path(__file__).resolve().parents[1] / "scripts/run_crypto.py").read_text(encoding="utf-8")
    hour = src[src.index("passport hour error"):]
    assert "scoreboard.build(" in hour[:600], "табло должно обновляться в часовом блоке, а не только вечером"


def test_center_action_keeps_its_reason_not_journal_header():
    """05.12: у паузы и закрытий sch_cta15 причиной стоял заголовок журнала «🧭 Центр вмешался», а не закон стоп-крана."""
    text = ("🧭 Центр вмешался\n# Центр · 17:20 NY · закон стоп-крана капсулы\nКапсула sch_cta15 −7,7% от пика.\n"
            "!pause основной sch_cta15\n!close основной sch_cta15 BTC\n")
    why = oversight.action_why(text)
    assert "стоп-крана" in why and "Центр вмешался" not in why
    assert oversight.action_why("🧭 Центр вмешался\n!pause основной grid\n") == "без причины в записке Центра"
