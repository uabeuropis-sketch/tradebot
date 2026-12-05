"""04.12 права главного трейдера у мозга (rights.py)."""
from tradebot.crypto import rights
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def _eng(tmp_path, monkeypatch, on=True):
    monkeypatch.setenv("BRAIN_RIGHTS", "on" if on else "off")
    monkeypatch.setenv("CRYPTO_MODE", "paper")
    monkeypatch.setenv("ALPACA_PAPER", "true")
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    e.now = 1_800_000_000
    return e


def _r(**kw):
    d = {"why": "рынок в боковике, тренду здесь места нет", "hours": 4}
    d.update(kw)
    return d


def test_off_by_default_and_on_live(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch, on=False)
    assert rights.get(e).grant(e, _r(kind="bot_off", bot="trend"), e.now).startswith("⛔")
    monkeypatch.setenv("BRAIN_RIGHTS", "on")
    monkeypatch.setenv("CRYPTO_MODE", "live")
    assert not rights.enabled()


def test_bot_off_refuses_entries_and_gap(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    msg = rights.get(e).grant(e, _r(kind="bot_off", bot="trend"), e.now)
    assert msg.startswith("✅ П-1")
    c = e.cfg.coins[0]
    e.prices = {c: 100.0}
    q, _, why = e.brain._check_open("trend", c, 1.0, 100.0, False)
    assert abs(q) <= 0.5 + 1e-9 and "мозг выключил бота" in why   # 05.12 правило 8: ×0,5 + тень (ядро демо тоже)
    assert rights.get(e).grant(e, _r(kind="boost", bot="trend", val=1.5), e.now + 60).startswith("⛔")   # одна за 2 ч


def test_param_corridor_and_rollback(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    old = g.step
    msg = rights.get(e).grant(e, _r(kind="param", bot="grid", param="step", val=old * 10), e.now)
    assert msg.startswith("✅") and abs(g.step - old * 2) < 1e-12               # коридор ×2
    it = rights.get(e).items[0]
    it["eq0"] = 1000.0
    sl = e.account.sleeves["grid"]
    monkeypatch.setattr(type(sl), "equity", lambda self, p: 970.0)             # −3% после правки
    out = rights.get(e).tick(e, e.now + 60)
    assert out and "откат" in out[0] and g.step == old


def test_zero_param_is_new_rule_not_tuning(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    g.stop = 0.0
    assert rights.get(e).grant(e, _r(kind="param", bot="grid", param="stop", val=0.1), e.now).startswith("⛔")


def test_share_tilt_respects_caps():
    r = rights.Rights(None)
    r.items = [{"kind": "share", "bot": "trend", "val": 2.0, "until": 10, "t": 0}]
    w = r.tilt({"trend": 0.4, "grid": 0.3, "breakout": 0.3}, 5)
    assert abs(sum(w.values()) - 1) < 1e-9 and w["trend"] <= 0.5 + 1e-9 and w["trend"] > 0.4


def test_task_missed_halves_vote(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    rg = rights.get(e)
    rg.dir = tmp_path
    msg = rg.grant(e, {"kind": "task", "dept": "Отдел данных", "why": "проверь свежесть цен, расхождение с Bybit",
                       "hours": 1}, e.now)
    assert msg.startswith("✅")
    out = rg.tick(e, e.now + 2 * 3600)
    assert out and "не сдал" in out[0]
    assert rg.dept_mult("Отдел данных", e.now + 2 * 3600) == 0.5
    assert rg.dept_mult("режим рынка", e.now + 2 * 3600) == 1.0


def test_no_why_refused(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    assert rights.get(e).grant(e, {"kind": "bot_on", "bot": "trend", "why": "надо"}, e.now).startswith("⛔")


def test_pulse_code_boosts_unblocked_book_bots_on_low_load(tmp_path, monkeypatch):
    """04.12: Т4 красный — код сам даёт boost ботам ядра из книги отборщика, которых мозг не блокирует."""
    from tradebot.crypto import pulse
    from tradebot.kb import live as kblive
    e = _eng(tmp_path, monkeypatch)
    names = [b.name for b in e.bots if not b.name.startswith("sch_")][:2]
    assert len(names) == 2
    sid = {n: kblive.strategy_of(n) or n for n in names}
    monkeypatch.setattr(kblive, "strategy_of", lambda b: sid.get(b, b))
    e._kb_select = {"picks": [{"sid": sid[n]} for n in names]}
    e.brain.blocked = lambda: {names[1]: "закон Т-2"}
    txt = pulse.code_act(e, "Т4", e.now)
    assert names[0] in txt and names[1] not in txt
    assert rights.boost_for(e, names[0]) > 1 or any(x in names[0] for x in ("grid", "ladder", "dca"))
    assert pulse.code_act(e, "Т7", e.now) == ""


def test_bot_off_lifted_by_condition_not_clock(tmp_path, monkeypatch):
    """04.12 единая модель (аудитор, П-69): выключение снимается сменой режима или учебными сделками в плюсе."""
    e = _eng(tmp_path, monkeypatch)
    rg = rights.get(e)
    assert rg.grant(e, _r(kind="bot_off", bot="trend", hours=12), e.now).startswith("✅")
    assert rg.active(e.now, "bot_off", "trend")
    sl = e.account.sleeves["trend"]
    sl.wins += 3
    sl.realized += 5.0
    rg.tick(e, e.now + 60)
    assert not rg.active(e.now + 60, "bot_off", "trend")


def test_bot_off_lifted_when_regime_changes(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    rg = rights.get(e)
    rg.grant(e, _r(kind="bot_off", bot="grid", hours=12), e.now)
    it = rg.active(e.now, "bot_off", "grid")
    it["desk0"] = 1
    monkeypatch.setattr(rights, "_desk_state", lambda eng: -1)
    rg.tick(e, e.now + 60)
    assert not rg.active(e.now + 60, "bot_off", "grid")


def test_bot_off_is_training_bet_for_school_arm(tmp_path, monkeypatch):
    """Совет не отказывает: на демо рукав кошелька, выключенный мозгом, торгует учебной ставкой."""
    monkeypatch.setenv("SCHOOL", "on")
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = _eng(tmp_path, monkeypatch)
    arm = next(b.name for b in e.bots if b.name.startswith("sch_"))
    rights.get(e).grant(e, _r(kind="bot_off", bot=arm), e.now)
    c = e.cfg.coins[0]
    e.prices = {c: 100.0}
    q, _, why = e.brain._check_open(arm, c, 1.0, 100.0, False)
    assert "мозг выключил бота" not in why or q != 0 or "учебн" in why
