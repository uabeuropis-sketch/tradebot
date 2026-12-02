"""2.12 аудит: урезания мозга по причинам. «Ученик» резал сделки, выигравшие в 94%, «решение мозга» — в 81%,
при обычных 61%. Урезание, которое режет победителей, мозг перестаёт применять, но продолжает экзаменовать."""
from types import SimpleNamespace

from tradebot.crypto.advisor import Trust, check, cut_useful
from tradebot.crypto.brain import Brain


def _trust(cut_wins, cut_losses, base_wins=61, base_losses=39):
    t = Trust(None)
    t.st["решения мозга"] = {"hit": base_wins, "miss": base_losses}
    t.st["урезания: ученик"] = {"hit": cut_losses, "miss": cut_wins}
    return t


def test_cut_useful_rules():
    assert cut_useful(_trust(3, 2), "ученик")[0]                 # 5 сделок — судить рано
    assert not cut_useful(_trust(30, 2), "ученик")[0]            # 94% урезанных выиграли — режет победителей
    assert cut_useful(_trust(6, 14), "ученик")[0]                # 30% — режет правильно


def test_check_marks_each_cut_source_even_skipped():
    t = Trust(None)
    check(t, {"verdict": "одобрено", "learn": "", "cuts": ["ученик", "решение мозга"]}, 5.0)
    assert t.st["урезания: ученик"] == {"hit": 0, "miss": 1}     # сделка выиграла → урезание ошиблось
    assert t.st["урезания: решение мозга"] == {"hit": 0, "miss": 1}


def test_brain_skips_cut_that_cuts_winners():
    b = Brain.__new__(Brain)
    b._cuts, b._cut_notes = [], []
    b.advisor = SimpleNamespace(trust=_trust(30, 2))
    assert not b._cut_allowed("ученик", 0.5)
    assert b._cuts == ["ученик"] and "пропущено" in b._cut_notes[0]
    b.advisor = SimpleNamespace(trust=_trust(6, 14))
    assert b._cut_allowed("ученик", 0.5)
    b.advisor = None
    assert b._cut_allowed("решение мозга", 0.5)                  # без справки — как раньше
