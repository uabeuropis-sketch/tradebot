"""05.12 контролёр №654: мандат стороны не противоречит природе стратегии (класс «мандат против стратегии»)."""
from pathlib import Path

from tradebot.crypto import codex, rulebook, toolkit


def test_guard_mean_reversion_sleeves_get_both_sides_in_every_regime():
    """Любой учебный рукав семьи возврата к среднему (пролив, сетка, лесенка, DCA) входит против хода по устройству:
    мандат режима не может оставить ему одну сторону — ни из каталога, ни из отборщика, ни с арены."""
    names = ["sch_flush", "sch_dca_x", "sch_ladder_x"]        # не каталожные (отборщик, арена): природа стратегии
    for n in names:
        for key in ("up", "down", "range", "shock"):
            assert toolkit.sides(n, key) == [-1, 1], (n, key)
    assert toolkit.sides("sch_grid_short", "down") == [-1]        # каталожная шорт-сетка — шорт по устройству


def test_wallet_side_mandate_is_half_gate_not_ban():
    assert rulebook.key_of("кошелёк: сторона — Выкуп пролива открывает только шорт") == "кошелёк: сторона"
    assert "кошелёк: сторона" in rulebook.HALF
    src = (Path(__file__).resolve().parents[1] / "tradebot/crypto/brain.py").read_text()
    assert 'wallet_side = rb.startswith("учебный кошелёк:") and (" открывает только " in rb or " не для режима " in rb)' in src


def test_wallet_regime_mandate_is_half_gate_not_ban():
    """05.12 09:55 NY (Станислав: «шок — тоже рынок»): режим учебного рукава — ×0,5 с тенью, а не отказ."""
    assert rulebook.key_of("кошелёк: режим — Сетка в шорт не для режима «шок» — мозг её сейчас не включает") == "кошелёк: режим"
    assert "кошелёк: режим" in rulebook.HALF
