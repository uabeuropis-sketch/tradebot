"""Сторож «у каждого решения один владелец»: жёсткий отказ во входе — только закон, данные или мандат распределителя.
Класс ошибок 04.12: проверки копились в brain._check_open без владельца и уровня, совет резал здоровые сделки как закон,
а мозг «путался». Новый жёсткий отказ без строки в tradebot/crypto/owners.py — красный тест: впиши закон с владельцем
или сделай совет мягким (fastmode.soften — учебная ставка вместо отказа)."""
import pathlib
import re

from tradebot.crypto import owners


def _hard_reasons():
    s = (pathlib.Path(__file__).resolve().parents[1] / "tradebot" / "crypto" / "brain.py").read_text(encoding="utf-8")
    a = s.index("    def _check_open")
    b = s.index("\n    def ", a + 10)
    body = s[a:b]
    out = []
    for m in re.finditer(r'return 0\.0, "отклонено", \(?\s*f?"([^"]*)"', body):
        out.append(m.group(1))
    return out


def test_every_hard_entry_refusal_has_an_owner_and_level():
    reasons = _hard_reasons()
    assert len(reasons) >= 15
    keys = sorted(owners.HARD_GATES, key=len, reverse=True)
    orphan = [r for r in reasons if not any(r.startswith(k) for k in keys)]
    assert not orphan, f"жёсткий отказ без владельца (owners.HARD_GATES): {orphan}"
    for k, (lvl, owner, rule) in owners.HARD_GATES.items():
        assert lvl in (owners.LAW, owners.DATA, owners.MANDATE) and owner and rule, k


def test_each_decision_has_exactly_one_owner_entry():
    assert len(owners.DECISIONS) == len(set(owners.DECISIONS))
    for d, (owner, readers) in owners.DECISIONS.items():
        assert owner and readers, d


def test_every_hard_refusal_from_a_function_has_an_owner():
    s = (pathlib.Path(__file__).resolve().parents[1] / "tradebot" / "crypto" / "brain.py").read_text(encoding="utf-8")
    a = s.index("    def _check_open")
    body = s[a:s.index("\n    def ", a + 10)]
    for m in re.finditer(r'return 0\.0, "отклонено", ([a-zA-Z_][\w.]*)\s*$', body, re.M):
        v = m.group(1)
        d = re.findall(r"\n\s*" + re.escape(v) + r"\s*=\s*([^\n]+)", body[:m.start()])
        src = d[-1] if d else v
        assert any(src.startswith(k) or v == k for k in owners.VAR_GATES), f"жёсткий отказ без владельца: {v} = {src[:60]}"
