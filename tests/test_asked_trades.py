"""01.12: номер сделки из вопроса ищется и на арене («11441» → А-11441) с историей позиции."""
import csv
from types import SimpleNamespace

from tradebot.crypto import assistant

HEAD = ["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd", "fee", "reason", "brain"]


def _write(p, rows):
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEAD)
        w.writerows(rows)


def test_bare_number_finds_arena_trade_with_history(tmp_path):
    main, arena = tmp_path / "m", tmp_path / "a"
    main.mkdir(), arena.mkdir()
    _write(main / "trades.csv", [["75", "2026-12-01T07:00", "trend", "BTC", "закрыта", "шорт", "1000", "1", "1", "-12", "0.5", "x", ""]])
    _write(arena / "trades.csv", [
        ["А-3732", "2026-11-30T15:33", "ladder_tight", "ARB", "открыта", "шорт", "194", "0.10596", "0.10596", "0", "0.04",
         "лесенка шорт: цена ниже 50-дневной средней", "одобрено"],
        ["А-3924", "2026-11-30T16:19", "ladder_tight", "ARB", "добор", "шорт", "253", "0.1075", "0.1068", "0", "0.05", "добор 1 из 5", "одобрено"],
        ["А-11441", "2026-12-01T18:48", "ladder_tight", "ARB", "закрыта", "шорт", "2674", "0.1197", "0.1112", "-191.56", "1.3",
         "мозг: золотой стоп", "выход разрешён"]])
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=main), arena=SimpleNamespace(cfg=SimpleNamespace(state_dir=arena)))
    txt = assistant.asked_trades(eng, "Распиши какое было основание для входа в эту сделку 11441")
    assert "А-11441" in txt and "А-3732" in txt and "ниже 50-дневной" in txt and "золотой стоп" in txt
    assert "Сделка 75" in assistant.asked_trades(eng, "что по сделке 75?")
