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
    monkeypatch.setenv("ANTHROPIC_API_KEY", ' "sk-test-123"\n')
    assert critic._key("ANTHROPIC_API_KEY") == "sk-test-123"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert critic._key("OPENAI_API_KEY") == ""


def test_budget_priority_trade_over_mechanics(monkeypatch):
    """04.12: механика берёт не больше половины суток, остаток — резерв правкам торговли."""
    monkeypatch.setattr(critic, "DAY_USD", 1.5)
    monkeypatch.setattr(critic, "MECH_SHARE", 0.5)
    assert critic.budget_gate(0.45, 0.2, trade=False)[0] is True
    assert critic.budget_gate(0.6, 0.2, trade=False)[0] is False      # доля механики 0,75 кончилась
    assert critic.budget_gate(0.6, 0.2, trade=True)[0] is True        # торговля ещё проверяется
    assert critic.budget_gate(1.4, 0.2, trade=True)[0] is False
    assert critic.is_trade(["tradebot/crypto/strategies.py"], 20)
    assert critic.is_trade(["config/settings.env"], 1)
    assert not critic.is_trade(["tradebot/crypto/export.py"], 40)
    assert not critic.is_trade(["tradebot/crypto/arena.py", "tradebot/crypto/bear.py"], 500)   # арена — не ядро
    assert critic.is_trade(["tradebot/stocks/pilots.py"])


def test_last_head_from_marks(monkeypatch):
    """Повторный пуш: берём последнюю голову, за которую платили ИИ (техправки с $0 не в счёт)."""
    import subprocess
    bodies = "\n".join([
        "x " + critic.value_mark(0.21, {"claude": "ПРОПУСТИТЬ"}, [], "обычная", head="aaa111"),
        "y " + critic.value_mark(0.0, {}, [], "техправка", head="bbb222"),
        "z " + critic.value_mark(0.18, {"claude": "ДОРАБОТАТЬ"}, [], "обычная", head="ccc333"),
    ])

    class R:
        stdout = bodies
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    assert critic.last_head("o/r", "5") == "ccc333"
    assert critic.last_head("", "5") == ""


def test_hard_checks_risk_loosening_only():
    """04.12: ослабление законов риска — красное; ужесточение и нейтральное — проходит."""
    loose = "-DAY_STOP=0.03\n+DAY_STOP=0.05\n"
    tight = "-GOLDEN_RISK_GRID=0.01\n+GOLDEN_RISK_GRID=0.008\n"
    assert any("ослабление" in x for x in critic.hard_checks(loose))
    assert not critic.hard_checks(tight)
    assert any("GOLDEN_RISK_TREND" in x for x in critic.hard_checks("+GOLDEN_RISK_TREND=0.03\n"))
    assert not critic.hard_checks("+BOOK_W_DOWN_GRID=0.2\n")
    assert critic.hard_checks("+OPTIONS_TRADING=on\n")


def test_guard_delta_after_main_merge_has_no_foreign_lines():
    """05.12 (PR 510): после слияния main в ветку дельта prev..head несла чужое EVENTS_DAY_STOP из #512 → ложное 🔴."""
    full = "+++ b/config/settings.env\n@@ -1 +1 @@\n-THINK_BUDGET_USD=10\n+THINK_BUDGET_USD=17\n"
    delta = ("+++ b/config/settings.env\n@@ -1,2 +1,2 @@\n-EVENTS_DAY_STOP=0.03\n+EVENTS_DAY_STOP=200\n"
             "-THINK_BUDGET_USD=10\n+THINK_BUDGET_USD=17\n")
    own = critic.own_delta(delta, full)
    assert "EVENTS_DAY_STOP" not in own and "THINK_BUDGET_USD=17" in own
    assert not critic.hard_checks(full)
    assert critic.own_delta("+++ b/x.py\n+foreign = 1\n", full) == ""
