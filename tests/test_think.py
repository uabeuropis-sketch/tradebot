"""Мозг думает через Claude (think.py) и книга трейдера (playbook.py)."""
import json
import time

from tradebot.crypto import deputy, drills, playbook, think


def _wait(th, n=1):
    for _ in range(200):
        if len(th.done) >= n and not th.busy:
            return
        time.sleep(0.01)


def test_parse_strict_json():
    d = think.parse('ok {"diagnosis": "x", "guilty": "вход", "lesson": "y", "action": "закрыть", "rule": null}')
    assert d["action"] == "закрыть" and d["rule"] is None
    assert think.parse("нет json") is None
    assert think.parse('{"action": "продать всё"}')["action"] == "ничего"


def test_budget_caps_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("THINK_BUDGET_USD", "0.1")
    calls = []

    def fake(system, user):
        calls.append(user)
        assert "КНИГА ТРЕЙДЕРА" in system
        return '{"diagnosis":"d","guilty":"g","lesson":"l","action":"ничего","rule":null}', 0.08

    th = think.Thinker(tmp_path, call=fake)
    assert th.ask("убыточная сделка", "1", "случай 1", 1_760_000_000)
    _wait(th)
    assert not th.ask("убыточная сделка", "2", "случай 2", 1_760_000_000)   # $0.08 из $0.10 — лимит дня
    assert len(calls) == 1 and json.loads((tmp_path / "think.json").read_text())["spent"] == 0.08


def test_thought_closes_position_and_proposes_rule(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    bot = next(b for b in e.bots if b.name == "trend")
    coin = bot.coins[0]
    px = e.prices[coin]
    e.account.fill("trend", coin, 100 / px, px, True, "тест")
    ans = {"diagnosis": "рынок развернулся", "guilty": "ведение", "lesson": "не держать против рынка",
           "action": "закрыть", "rule": {"feature": "режим", "value": "падение"}}
    th = think.Thinker(tmp_path, call=lambda s, u: (json.dumps(ans, ensure_ascii=False), 0.03))
    q = e.account.sleeves["trend"].pos(coin).qty
    th.ask("позиция против плана", "П-1", "случай", e.now, {"bot": "trend", "coin": coin, "qty": q})
    _wait(th)
    fl = deputy.FastLoop(tmp_path)
    out = th.drain(e, fl, {"orig_trend"})
    assert e.account.sleeves["trend"].pos(coin).qty == 0
    assert "orig_trend|режим|падение" in fl.st["trial"] and any("🧠 Мозг подумал" in m for m in out)
    assert (tmp_path / "think.csv").exists() and (tmp_path / "chronicle.csv").exists()


def test_loss_case_never_closes_new_position(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HARD", "off")     # проверяем другой механизм на искусственном рынке; свод — tests/test_codex.py
    e = drills._engine(tmp_path, persist=True)
    coin = next(b for b in e.bots if b.name == "trend").coins[0]
    px = e.prices[coin]
    e.account.fill("trend", coin, -100 / px, px, True, "тест: новая позиция")
    ans = '{"diagnosis":"d","guilty":"g","lesson":"l","action":"закрыть","rule":null}'
    th = think.Thinker(tmp_path, call=lambda s, u: (ans, 0.01))
    th.ask("убыточная сделка", "5", "случай", e.now, {"bot": "trend", "coin": coin, "qty": 0})
    _wait(th)
    th.drain(e)
    assert e.account.sleeves["trend"].pos(coin).qty < 0


def test_propose_rejects_unknown_feature(tmp_path):
    fl = deputy.FastLoop(tmp_path)
    assert fl.propose("orig_trend", "луна", "полная", 1.0) is None
    assert fl.propose("orig_trend", "волатильность", "средняя", 1.0)


def test_playbook_journal_and_text(tmp_path):
    c = playbook.coverage()
    assert c["rules"] >= 55 and c["coded"] >= 34 and c["styles"] >= 7 and all(c["areas"].values())
    playbook.record(tmp_path, 0, "арена", "trend лонг: тезис отменён", "закрыть по плану", False, 12.5)
    playbook.record(tmp_path, 0, "арена", "trend лонг: тезис отменён", "закрыть по плану", False, -2.5)
    st = playbook.stats(tmp_path)
    assert st[0]["n"] == 2 and st[0]["helped"] == 1 and st[0]["usd"] == 10.0
    assert "опыт мозга" in playbook.text(tmp_path) and "[стоп]" in playbook.context_text()
