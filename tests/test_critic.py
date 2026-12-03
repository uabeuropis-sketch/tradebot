"""Д-1: ИИ-критик — сборка запроса и вывод без вызова модели."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("critic", Path(__file__).parents[1] / "scripts" / "critic.py")
critic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(critic)


def test_build_marks_cut_diff(monkeypatch):
    monkeypatch.setattr(critic, "MAX_CHARS", 10)
    u = critic.build("x" * 50, "", "законы")
    assert "показано 10 из 50" in u and "(описания нет)" in u


def test_render_verdict():
    r = {"verdict": "ОТКЛОНИТЬ", "summary": "s", "laws": "нарушен потолок 50%", "evidence_ok": False,
         "sections": [{"name": "Подгонка", "grade": "риск", "numbers": "IS +0,1, OOS −0,8 %/мес"}],
         "issues": [{"severity": "закон", "where": "a.py:1", "what": "доля 60%", "fix": "CAP"}]}
    md = critic.render(r, "7", 0.2)
    assert "🔴" in md and "a.py:1" in md and "PR #7" in md and "🟡 риск" in md


def test_build_has_context_and_prs():
    u = critic.build("d", "b", "L", "settings", "#9 x: a.py")
    assert "<что_торгует_сейчас>" in u and "#9 x" in u
