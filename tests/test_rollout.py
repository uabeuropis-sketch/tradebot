"""Выкладка как у фондов (разбор фондов 03.12): правило основного — двойник на арене ≥24 ч, ожидание заранее,
вливание после комитета. Тест читает настоящий реестр: PR с правилом без двойника не пройдёт CI."""
from tradebot.crypto import validate


def _row(**kw):
    r = {"kind": "правило", "decision": "влито", "id": "X", "expected": "лучше", "check_on": "2026-12-14",
         "date": "2026-12-06T18:00", "twin": "grid_x 2026-12-05T10:00"}
    r.update(kw)
    return r


def test_good_rule_passes():
    assert validate.rollout_issues([_row()]) == []


def test_twin_too_short_and_no_expected():
    bad = validate.rollout_issues([_row(twin="grid_x 2026-12-06T12:00", expected="")])
    assert any("двойник" in b for b in bad) and any("ожидаем" in b for b in bad)


def test_outside_committee_needs_stanislav():
    assert any("комитета" in b for b in validate.rollout_issues([_row(date="2026-12-09T18:00", twin="g 2026-12-08T10:00")]))
    assert validate.rollout_issues([_row(date="2026-12-09T18:00", twin="без двойника: авария",
                                         decision="влито по «да» Станислава")]) == []


def test_before_start_and_fixes_not_checked():
    assert validate.rollout_issues([_row(date="2026-12-03T10:00", twin="")]) == []
    assert validate.rollout_issues([_row(kind="исправление", twin="")]) == []


def test_repo_registry_follows_rollout():
    assert validate.rollout_issues(validate.load()) == []
