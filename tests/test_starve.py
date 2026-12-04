"""01.12 вечер: основной 13 ч без входов, а надзор молчал — теперь это вызов Центра."""
import csv

from tradebot.crypto import oversight

T = 1_796_160_000.0


def _write(p, rows):
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "bot", "coin", "side", "asked_usd", "approved_usd", "verdict", "why", "bot_basis"])
        for t, bot, v, why in rows:
            w.writerow([oversight._iso(t), bot, "SOL", "buy", 10, 0, v, why, ""])


def test_starved_bot_found_and_approved_bot_not(tmp_path):
    p = tmp_path / "decisions.csv"
    rows = [(T - 600 * i, "grid", "отклонено", "пауза после серии убытков") for i in range(5)]
    rows += [(T - 600, "trend", "отклонено", "нет места"), (T - 300, "trend", "одобрено", ""),
             (T - 200, "trend", "отклонено", "нет места"), (T - 100, "breakout", "выход", "")]
    rows += [(T - 5 * 3600, "breakout", "отклонено", "старое")] * 4
    _write(p, rows)
    out = oversight.starved(p, T, 3)
    assert set(out) == {"grid"}
    assert out["grid"] == (5, "пауза после серии убытков")


def test_no_capital_starve_is_quiet_not_a_call():
    """04.12 №570: «у бота нет капитала» — решение распределителя кошелька, не инцидент."""
    assert oversight.starve_level("нельзя поставить стоп: у бота нет капитала — без стопа не входим") == "watch"
    assert oversight.starve_level("пауза после серии убытков") == "call"


def test_mandate_refusals_are_quiet():
    """04.12 №607: отказ по мандату стороны/режима рукава — по устройству, не вызов Центра."""
    assert oversight.starve_level("учебный кошелёк: Выкуп пролива открывает только шорт") == "watch"
    assert oversight.starve_level("учебный кошелёк: Сетка в шорт не для режима «рост» — мозг её сейчас не включает") == "watch"
    assert oversight.starve_level("книга режимов: сетка не входит в режиме «падение»") == "watch"
    assert oversight.starve_level("директива Центра Ц-75: не входить в шорт — отсев по ожиданию") == "call"
