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


def test_code_filter_and_hard_checks():
    d = "+++ b/config/settings.env\n+# комментарий\n+CAP = 0.6\n+ALPACA_PAPER=false\n-x = 1\n"
    n, files = critic.code_lines(d)
    assert n == 3 and files == ["config/settings.env"]
    h = critic.hard_checks(d)
    assert any("0,5" in x for x in h) and any("живых денег" in x for x in h)
    assert critic.hard_checks("+CAP = 0.5\n") == []


def test_value_mark_and_summary():
    import json
    import re
    import importlib.util
    from pathlib import Path
    m = critic.value_mark(0.2, {"claude": "ДОРАБОТАТЬ", "gpt": "ПРОПУСТИТЬ"},
                          [{"severity": "деньги"}], "крупная", [{"severity": "закон"}], 0.1)
    rec = json.loads(re.search(r"critic-value (\{.*?\}) -->", m).group(1))
    spec = importlib.util.spec_from_file_location("cv", Path(__file__).parents[1] / "scripts" / "critic_value.py")
    cv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cv)
    s = cv.summary([{"pr": 1, "at": "x", **rec}, {"pr": 2, "at": "x", "usd": 0, "kind": "техправка"}],
                   lambda pr, at: True)
    assert s["real"] == 1 and s["real_gpt"] == 1 and s["disagree"] == 1 and s["trivial"] == 1
    assert "Польза" in cv.text(s, 7)


def test_key_strips_newline_and_quotes(monkeypatch):
    """04.12: секрет с переводом строки → «Illegal header value» у Anthropic (PR 314)."""
    from scripts import critic
    monkeypatch.setenv("ANTHROPIC_API_KEY", ' "sk-test-123"\n')
    assert critic._key("ANTHROPIC_API_KEY") == "sk-test-123"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert critic._key("OPENAI_API_KEY") == ""
