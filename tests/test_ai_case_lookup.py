"""В-5: «основание входа в сделку 11441» — ИИ получает дело сделки и всю позицию от входа до выхода."""
import csv

from tradebot.crypto import assistant

HDR = ["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee", "reason", "brain"]


def _write(d, rows):
    d.mkdir(parents=True, exist_ok=True)
    with (d / "trades.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(HDR)
        w.writerows(rows)


def test_case_by_bare_number_finds_arena_position(tmp_path):
    _write(tmp_path, [["75", "2026-12-01T07:00:00+00:00", "grid", "SOL", "открыта", "шорт", "60", "70", "70", "0", "0.01",
                       "сетка шорт", "одобрено"]])
    _write(tmp_path / "arena", [
        ["А-100", "2026-11-30T15:33:00+00:00", "ladder_tight", "ARB", "открыта", "шорт", "195", "0.106", "0.106", "0",
         "0.1", "лесенка шорт: цена ниже 50-дневной средней", "одобрено: в пределах всех лимитов"],
        ["А-11441", "2026-12-01T18:48:00+00:00", "ladder_tight", "ARB", "закрыта", "шорт", "2674", "0.1197", "0.111",
         "-191.56", "1.3", "золотой стоп", "выход разрешён"]])
    t = assistant.cases_text(tmp_path, "Распиши какое было основание для входа в эту сделку 11441")
    assert "А-11441" in t and "ниже 50-дневной средней" in t and "золотой стоп" in t
    assert "сетка шорт" in assistant.cases_text(tmp_path, "что с №75?")
    assert assistant.cases_text(tmp_path, "рост 75% за 24 ч") == ""
    assert assistant.cases_text(tmp_path, "сделки за 75 ч") == ""
