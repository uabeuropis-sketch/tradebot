"""Мозг думает через Claude (think.py) и книга трейдера (playbook.py)."""
import json
import time

from tradebot.crypto import deputy, drills, playbook, think
from tradebot.crypto.think import Thinker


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

# ---------- 02.12: ИИ обдумывает каждый вход, план режима, темп бюджета ----------


def _ans2(**kw):
    d = {"diagnosis": "д", "guilty": "никто", "lesson": "урок", "action": "ничего", "rule": None}
    d.update(kw)
    return json.dumps(d, ensure_ascii=False)


def _wait2(th):
    for _ in range(300):
        if not th.busy and (th.done or not th.q):
            return
        time.sleep(0.01)


def test_parse_entries_and_directive():
    a = think.parse(_ans2(entries=[{"n": 1, "verdict": "Урезать", "why": "x"}, {"n": "2", "verdict": "мусор"}],
                         directive={"bot": "*", "coin": "*", "kind": "half", "hours": 9, "why": "рынок рвёт стопы"}))
    assert a["entries"][0]["verdict"] == "урезать" and a["entries"][1]["verdict"] == "согласен"
    assert a["directive"]["hours"] == 4                       # ИИ даёт директиву не дольше 4 ч
    assert think.parse(_ans2(directive={"kind": "trail=1", "why": "длинная причина"}))["directive"] is None
    assert think.parse(_ans2(directive={"kind": "half", "why": "коротко"}))["directive"] is None


def test_pace_spreads_budget_over_day(monkeypatch):
    monkeypatch.setenv("THINK_BUDGET_USD", "4")             # тест про темп, не про базу бюджета
    t = Thinker(None, persist=False, call=lambda s, u: ("{}", 0.0))
    assert t.pace(0) < t.pace(12 * 3600) < t.pace(23.5 * 3600) <= t.budget * (1 - think.RESERVE) + 1e-9
    t.st.update(day="1970-01-01", spent=1.0)
    assert not t.ask("входы: разбор", "k", "c", 3600.0)       # в 1:00 темп ещё меньше $1
    assert t.ask("убыточная сделка", "k2", "c", 3600.0)      # срочное — из запаса


def test_batch_covers_entries_and_cuts(tmp_path, monkeypatch):
    monkeypatch.setenv("THINK_EXIT", "on")   # явное право ИИ закрывать (exits.py); по умолчанию — совет на размер
    assert drills.d_think(tmp_path)[0] == "ok"


def test_directive_from_plan_lands_in_book(tmp_path):
    from tradebot.crypto import directives
    e = drills._engine(tmp_path, persist=True)
    seen = []

    def fake(s, u):
        seen.append(u)
        return _ans2(directive={"bot": "*", "coin": "*", "kind": "no_long", "hours": 2,
                               "why": "ширина рынка развернулась вниз"}), 0.02
    th = e.thinker = Thinker(tmp_path, persist=False, call=fake)
    th.tick(e, e.now)
    _wait2(th)
    out = th.drain(e)
    assert seen and "План главного трейдера" in seen[0]
    assert any(d["why"].startswith("ИИ-мозг") for d in directives.get(e).active(e.now))
    assert any("Мозг принял директиву" in x for x in out)
    assert "план режима" in th.text(e.now)


def test_arena_entries_never_touch_positions(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    th = Thinker(tmp_path, persist=False,
                 call=lambda s, u: (_ans2(entries=[{"n": 1, "verdict": "закрыть", "why": "x"}]), 0.01))
    bot = e.bots[0].name
    coin = e.bots[0].coins[0]
    e.account.sleeves[bot].pos(coin).qty = 1.0
    th.note_entry("арена", "А-1", "решение", {"bot": bot, "coin": coin, "qty": 1.0}, e.now)
    th.last_plan = e.now                                      # план не мешает
    th.tick(e, e.now + 600)
    _wait2(th)
    th.drain(e)
    assert e.account.sleeves[bot].pos(coin).qty == 1.0
    assert th.st["thought"] == 1


def test_ai_directive_cannot_freeze_bot(tmp_path):
    """Ц-5 02.12: «не в лонг» сетке при шортах, закрытых фильтром BTC, заморозило бы сетку — становится «вдвое» со сроком."""
    from tradebot.crypto import directives
    e = drills._engine(tmp_path, persist=True)
    e.brain._btc_side = lambda coin: (1, "BTC растёт")          # шорты закрыты фильтром рынка
    bot = e.bots[0].name
    assert think.open_sides(e, bot) <= {1}
    th = Thinker(tmp_path, persist=False, call=lambda s, u: (_ans2(directive={
        "bot": bot, "coin": "*", "kind": "no_long", "hours": 3, "why": "пока не появятся шорты, лонги не открывать"}), 0.01))
    th.ask("план режима", "p1", "план", e.now, {"book": "основной"}, prio=1)
    _wait2(th)
    th.drain(e)
    act = [d for d in directives.get(e).active(e.now) if d["why"].startswith("ИИ-мозг")]
    assert act and act[0]["kind"] == "half" and "срок 3 ч" in act[0]["why"]
    assert act[0]["until"] - e.now <= 3 * 3600 + 1
    q, _, refuse = directives.get(e).apply(e.now, bot, e.bots[0].coins[0], 1.0, False)
    assert not refuse and q == 0.5                              # бот торгует, половиной


def test_ai_directive_side_ban_ok_when_other_side_open(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    e.brain._btc_side = lambda coin: (0, "")
    bot = e.bots[0].name
    if think.open_sides(e, bot) >= {1, -1}:
        assert think.vet_directive(e, bot, "no_long") == ("no_long", "")


def test_plan_not_repeated_after_restart(tmp_path):
    e = drills._engine(tmp_path, persist=True)
    th = Thinker(tmp_path, call=lambda s, u: (_ans2(), 0.01))
    th.tick(e, e.now)
    _wait2(th)
    th.save()
    th2 = Thinker(tmp_path, call=lambda s, u: (_ans2(), 0.01))
    th2.tick(e, e.now + 60)
    assert th2.last_plan == th.last_plan > 0 and not th2.q


def test_old_freezing_ai_directive_is_lifted(tmp_path):
    """Ц-8/Ц-10 02.12: директива ИИ «не в лонг», выданная до проверки, снимается, когда шорт у бота закрыт фильтром."""
    from tradebot.crypto import directives
    e = drills._engine(tmp_path, persist=True)
    e.brain._btc_side = lambda coin: (1, "BTC растёт")
    bot = e.bots[0].name
    directives.get(e).add("основной", bot, "*", "no_long", "3", "ИИ-мозг: лонги на паузе до появления шортов", e.now)
    th = Thinker(tmp_path, persist=False, call=lambda s, u: (_ans2(), 0.0))
    out = th.tick(e, e.now)
    assert any("снята" in x for x in out)
    assert not [d for d in directives.get(e).active(e.now) if d["kind"] == "no_long"]


def test_dossier_day_move_in_ranges_not_percent(tmp_path):
    """02.12: ход за сутки в часовых диапазонах (2.9) печатался как «+288.8%» — ИИ счёл цену BNB битой и закрыл сделку."""
    e = drills._engine(tmp_path)
    e.brain._run_atr = lambda coin: 2.888
    txt = think.dossier(e, "grid", "SOL")
    line = next(ln for ln in txt.splitlines() if "ход за сутки" in ln)
    assert "+2.9 часовых диапазона" in line and "%" not in line


def test_ai_side_ban_needs_where_capital_goes(tmp_path):
    """02.12 Станислав: мозг запрещает сторону, только если одновременно говорит, куда идёт капитал."""
    from tradebot.crypto import directives
    e = drills._engine(tmp_path, persist=True)
    e.brain._btc_side = lambda coin: (0, "")
    bot = next((b.name for b in e.bots if think.open_sides(e, b.name) >= {1, -1}
                and not e.brain._range_exempt(b.name)), None)
    if bot is None:
        return
    for inst, want in (("", "half"), ("в шорты от верхнего края коридора", "no_long")):
        th = Thinker(tmp_path, persist=False, call=lambda s, u, i=inst: (_ans2(directive={
            "bot": bot, "coin": "*", "kind": "no_long", "hours": 2, "why": "перекос в лонг", "instead": i}), 0.01))
        th.ask("план режима", f"p-{want}", "план", e.now, {"book": "основной"}, prio=1)
        _wait2(th)
        th.drain(e)
        act = [d for d in directives.get(e).active(e.now) if d["why"].startswith("ИИ-мозг") and d["bot"] == bot]
        assert act and act[-1]["kind"] == want


def test_ai_does_not_close_range_grid_lots(tmp_path, monkeypatch):
    """02.12: 5 из 6 убытков основного — ранние закрытия сетки ИИ-мозгом в боковике; сетка ведётся шагами и золотым стопом."""
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = drills._engine(tmp_path, persist=True)
    g = next((b for b in e.bots if b.name == "grid"), None)
    if g is None:
        return
    g.desk = 0
    e.brain._btc_side = lambda coin: (-1, "BTC падает")
    if not e.brain._range_exempt("grid"):
        return
    c = g.coins[0]
    e.account.sleeves["grid"].pos(c).qty = 1.0
    th = Thinker(tmp_path, persist=False, call=lambda s, u: (_ans2(), 0.0))
    assert th._act(e, {"bot": "grid", "coin": c, "qty": 1.0}, "закрыть", "x") == ""
    assert e.account.sleeves["grid"].pos(c).qty == 1.0


def test_late_trim_of_contested_entry_in_loss_is_held(tmp_path, monkeypatch):
    monkeypatch.setenv("THINK_EXIT", "on")
    """04.12 разбор sch_trend_cap BNB: «урезать спорный вход» через 44 мин на пике отскока зафиксировало убыток.
    Позднее урезание в минусе не исполняется; раннее, в плюсе и «закрыть» — как раньше."""
    e = drills._engine(tmp_path, persist=True)
    b = next(x for x in e.bots if not e.brain._range_exempt(x.name))
    c = b.coins[0]
    pos = e.account.sleeves[b.name].pos(c)
    pos.qty, pos.avg = -1.0, 100.0
    e.prices[c] = 101.7                                 # шорт в минусе
    th = Thinker(tmp_path, persist=False, call=lambda s, u: (_ans2(), 0.0))
    t = {"bot": b.name, "coin": c, "qty": -1.0}
    kind = "позиция: спорный вход"
    assert th._act(e, t, "урезать", "x", kind=kind, asked=e.now - 44 * 60) == ""
    assert pos.qty == -1.0 and th.st["late_held"] == 1
    assert "удержано 1" in th.text(e.now)
    assert th._act(e, t, "урезать", "x", kind=kind, asked=e.now - 5 * 60)      # сразу после входа — урезает
    assert abs(pos.qty + 0.5) < 1e-9
    e.prices[c] = 99.0                                  # в плюсе — урезает и поздно
    assert th._act(e, t, "урезать", "x", kind=kind, asked=e.now - 3600)
    e.prices[c] = 102.0
    assert th._act(e, t, "урезать", "x", kind="убыточная сделка", asked=e.now - 3600)   # другой случай — как раньше
    assert th._act(e, t, "закрыть", "x", kind=kind, asked=e.now - 3600) and pos.qty == 0
