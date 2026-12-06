"""02.12 аудит торговли: простой депозита ~12 ч. Исключение сетки/лесенки в боковике из фильтра BTC и жёсткая
тревога чекапа «весь депозит работает»."""
import json
from pathlib import Path

from tradebot.crypto import checkup, drills, utilization


def _eng(tmp, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = drills._engine(tmp, step=0.0)
    e.brain._btc_side = lambda coin: (-1, "BTC падает")
    return e


def test_main_grid_and_ladder_marked_range_exempt(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    names = {b.name for b in e.bots if getattr(b, "range_exempt", False)}
    assert "grid" in names
    assert not any(getattr(b, "range_exempt", False) for b in e.bots if b.name in ("trend", "breakout"))


def test_grid_buys_in_range_although_btc_falls(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    g.desk = 0
    c = g.coins[0]
    with drills._no_codex():
        _, _, why = e.brain._check_open("grid", c, 0.01, e.prices[c], False, maker=True)
    assert "против рынка: BTC" not in why


def test_no_exemption_when_desk_has_side_or_btc_moved_far(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    g.desk = -1                                         # отдел режима дал сторону — фильтр работает как раньше
    assert not e.brain._range_exempt("grid")
    g.desk = 0
    monkeypatch.setenv("RANGE_EXEMPT_MAX", "0.0")       # BTC «ушёл» дальше порога за сутки
    assert not e.brain._range_exempt("grid")


def test_main_range_exempt_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_RANGE_EXEMPT", "off")
    e = _eng(tmp_path, monkeypatch)
    assert not any(getattr(b, "range_exempt", False) for b in e.bots)


def test_idle_capital_hard_alarm_after_15_min(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    e.brain._log("grid", "SOL", 1.0, 100.0, 0.0, "отклонено", "против рынка: BTC падает", "x")
    utilization.snapshot(e, tmp_path)
    u = json.loads((tmp_path / "utilization.json").read_text())
    assert u["gross1"] == 0 and u["low_since"] == e.now
    c = checkup.check_utilization(tmp_path, e.now + 600)
    assert c["ok"]                                       # первые 10 минут — ещё норма (порог 15 мин)
    utilization.snapshot(e, tmp_path)                    # low_since сохраняется, не сбрасывается
    assert json.loads((tmp_path / "utilization.json").read_text())["low_since"] == e.now
    c = checkup.check_utilization(tmp_path, e.now + 16 * 60)
    assert not c["ok"] and not c.get("soft") and "против рынка" in c["detail"]


def test_idle_alarm_soft_on_pause(tmp_path):
    (tmp_path / "utilization.json").write_text(json.dumps({"gross1": 0.0, "low_since": 1, "paused": True}))
    c = checkup.check_utilization(Path(tmp_path), 10 * 3600)
    assert not c["ok"] and c["soft"]


def test_brain_plan_case_sees_idle_capital(tmp_path, monkeypatch):
    from tradebot.crypto import think
    e = _eng(tmp_path, monkeypatch)
    e.brain._log("grid", "SOL", 1.0, 100.0, 0.0, "отклонено", "против рынка: BTC падает", "x")
    case = think.plan_case(e)
    assert "загрузка:" in case and "НИЖЕ НОРМЫ" in case and "против рынка" in case


def test_lookout_idle_fires_in_30_min_and_brain_lifts_own_directives(tmp_path, monkeypatch):
    from tradebot.crypto import directives
    from tradebot.crypto.lookout import Lookout
    e = _eng(tmp_path, monkeypatch)
    bk = directives.get(e)
    bk.items.append({"id": "Ц-90", "book": "основной", "bot": "grid", "coin": "*", "kind": "half", "val": "",
                     "t": e.now, "until": e.now + 7200, "why": "ИИ-мозг: перекос", "used": 0, "off": False})
    bk.items.append({"id": "Ц-91", "book": "основной", "bot": "grid", "coin": "SOL", "kind": "no_add", "val": "",
                     "t": e.now, "until": e.now + 7200, "why": "ИИ-мозг: не усредняться", "used": 0, "off": False})
    lk = Lookout(tmp_path)
    assert not [k for k, _ in lk.signals(e, e.now) if k == "idle"]
    sig = dict(lk.signals(e, e.now + 31 * 60))
    assert "idle" in sig and "Ц-90" in sig["idle"]
    act = {d["id"] for d in bk.active(e.now + 31 * 60)}
    assert "Ц-90" not in act and "Ц-91" in act          # «вдвое» снята, запрет доборов против хода остался


def test_grid_start_lots_in_range(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    assert g.start_lots == 3
    monkeypatch.setenv("GRID_START_LOTS", "1")
    e2 = drills._engine(tmp_path / "x", step=0.0)
    assert next(b for b in e2.bots if b.name == "grid").start_lots == 1


def test_new_directive_replaces_old_entry_rule_of_same_bot(tmp_path):
    """02.12: Ц-12 «лесенка вдвое» не сняла Ц-2 «лесенке не в шорт» — 229 отказов. Новое слово заменяет старое."""
    from tradebot.crypto import directives
    bk = directives.Book(tmp_path)
    bk.add("основной", "ladder", "*", "no_short", "24", "лесенка: 5 сделок в минус", 1000.0)
    bk.add("основной", "ladder", "*", "no_add", "4", "не доливать против хода", 1000.0)
    msg = bk.add("основной", "ladder", "*", "half", "12", "лесенка снова в работе, вдвое", 2000.0)
    kinds = sorted(d["kind"] for d in bk.active(2001.0))
    assert kinds == ["half", "no_add"] and "Заменяет Ц-1" in msg
    bk.add("основной", "grid", "*", "no_long", "2", "другой бот — не трогаем лесенку", 2100.0)
    assert any(d["bot"] == "ladder" and d["kind"] == "half" for d in bk.active(2101.0))


def test_ai_side_ban_on_range_grid_becomes_half(tmp_path, monkeypatch):
    from tradebot.crypto import think
    e = _eng(tmp_path, monkeypatch)
    next(b for b in e.bots if b.name == "grid").desk = 0
    kind, note = think.vet_directive(e, "grid", "no_long")
    assert kind == "half" and "боковике" in note


def test_brain_prompt_knows_range_grid_is_neutral():
    from tradebot.crypto import think
    assert "рыночно-нейтральны" in think.SYSTEM and "куда идёт капитал" in think.SYSTEM


def test_scout_pool_scan_ranks_independent_swing(tmp_path):
    """02.12: разведка каждый час — монеты с качелями и слабой связью с BTC выше в карте пула."""
    import random
    from types import SimpleNamespace as B
    from tradebot.crypto import scout
    rnd = random.Random(1)
    btc, ind, twin = [100.0], [10.0], [50.0]
    for _ in range(400):
        m = rnd.gauss(0, 0.005)
        btc.append(btc[-1] * (1 + m))
        twin.append(twin[-1] * (1 + m * 1.01))
        ind.append(ind[-1] * (1 + rnd.gauss(0, 0.015)))
    bars = lambda xs, w: [B(close=x, high=x * (1 + w), low=x * (1 - w)) for x in xs]
    rows = scout.pool_scan({"BTC": bars(btc, .004), "IND": bars(ind, .015), "TWIN": bars(twin, .004)}, 1.0, tmp_path)
    assert rows[0]["coin"] == "IND" and rows[0]["corr"] < 0.3 < rows[1]["corr"]
    assert (tmp_path / "scout" / "pool.json").exists() and "IND" in scout.pool_text(rows)


def test_failed_drills_rerun_hourly(tmp_path):
    import os, time
    p = tmp_path / "drills.json"
    p.write_text(json.dumps({"fail": 1}))
    now = time.time()
    os.utime(p, (now - 4000, now - 4000))
    assert drills.due(tmp_path, now, hour_utc=25)
    p.write_text(json.dumps({"fail": 0}))
    os.utime(p, (now - 4000, now - 4000))
    assert not drills.due(tmp_path, now, hour_utc=25)


def test_heads_show_scout_facts(tmp_path):
    from tradebot.crypto import heads
    assert "не работает" in heads._scout(tmp_path, 1.0, None)[0]
    (tmp_path / "scout").mkdir()
    (tmp_path / "scout" / "pool.json").write_text(json.dumps({"t": 1.0, "rows": [
        {"coin": "SKY", "corr": 0.22, "swing": 0.021, "pos7": 0.6, "score": 0.016}]}))
    assert "SKY" in heads._scout(tmp_path, 1.0, None)[0]


def test_scout_pool_marks_thin_coins(tmp_path, monkeypatch):
    from types import SimpleNamespace as B
    from tradebot.crypto import budget, scout
    monkeypatch.setattr(budget, "vol24", lambda c: 1e6 if c == "THIN" else 5e8)
    import random
    rnd = random.Random(3)
    walk = lambda: [100 * (1 + 0.05 * rnd.random()) for _ in range(400)]
    bars = lambda xs, w: [B(close=x, high=x * (1 + w), low=x * (1 - w)) for x in xs]
    rows = scout.pool_scan({"BTC": bars(walk(), .004), "THIN": bars(walk(), .03), "FAT": bars(walk(), .01)}, 1.0)
    assert rows[0]["coin"] == "FAT" and next(r for r in rows if r["coin"] == "THIN")["thin"]
    assert "тонкие, не для сетки: THIN" in scout.pool_text(rows)


def _btc_bars(e, closes):
    from types import SimpleNamespace as B
    e.hist["BTC"] = [B(t=i * 3600, open=c, high=c * 1.002, low=c * 0.998, close=c) for i, c in enumerate(closes)]


def test_range_break_ends_exemption_and_lookout_cuts_against(tmp_path, monkeypatch):
    """02.12 защита полной загрузки: BTC закрыл час под коридором — сетка теряет исключение, половина лонгов снята."""
    from tradebot.crypto.lookout import Lookout
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if b.name == "grid")
    g.desk = 0
    _btc_bars(e, [100.0 + (i % 5) * 0.2 for i in range(180)])
    assert e.brain.range_break()[0] == 0 and e.brain._range_exempt("grid")
    _btc_bars(e, [100.0 + (i % 5) * 0.2 for i in range(179)] + [98.5])
    assert e.brain.range_break()[0] == -1 and not e.brain._range_exempt("grid")
    c = g.coins[0]
    e.account.sleeves["grid"].pos(c).qty = 2.0
    e.scout_pool = [{"coin": c, "corr": 0.9}]
    out = Lookout(tmp_path)._break(e, e.now)
    assert out and out[0][0] == "break"
    assert abs(e.account.sleeves["grid"].pos(c).qty - 1.0) < 1e-9
    # 03.12 (Т-403): перезапуск службы не снимает «половину» второй раз за тот же пробой
    assert Lookout(tmp_path)._break(e, e.now + 60) == []
    assert abs(e.account.sleeves["grid"].pos(c).qty - 1.0) < 1e-9
    lk = Lookout(tmp_path)                              # цена на минуты вернулась в коридор и снова вышла
    monkeypatch.setattr(e.brain, "range_break", lambda: (0, ""))
    assert lk._break(e, e.now + 120) == []
    monkeypatch.setattr(e.brain, "range_break", lambda: (-1, "снова ниже"))
    assert lk._break(e, e.now + 900) == []
    assert abs(e.account.sleeves["grid"].pos(c).qty - 1.0) < 1e-9


def test_vol_spike_and_corr_cap(tmp_path, monkeypatch):
    from types import SimpleNamespace as B
    e = _eng(tmp_path, monkeypatch)
    bars = [B(t=i, open=100, high=100.1, low=99.9, close=100) for i in range(30)]
    bars[-1] = B(t=30, open=100, high=101, low=99, close=100)
    e.hist["BTC"] = bars
    assert e.brain.vol_spike() >= 3
    c = next(x for x in e.prices if x != "BTC")
    e.scout_pool = [{"coin": c, "corr": 0.9}]
    eq = e.account.equity(e.prices)
    assert e.brain.corr_cap("grid", c, 0.7 * eq / e.prices[c], e.prices[c])
    assert not e.brain.corr_cap("grid", c, 0.1 * eq / e.prices[c], e.prices[c])


def test_event_calendar_cuts_size_never_pauses(tmp_path, monkeypatch):
    """02.12 Станислав: календарь — с оглядкой, без паузы: в окне новости вход меньше, но не отказ."""
    from datetime import datetime, timezone
    from tradebot.crypto import events
    t = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc).timestamp()
    w = events.window(t - 30 * 60)
    assert w and w["impact"] == "high" and w["mult"] == 0.5 and w["min"] == 30
    assert events.window(t - 3 * 3600) is None and events.window(t + 2 * 3600) is None
    assert events.window(datetime(2026, 12, 15, 13, 0, tzinfo=timezone.utc).timestamp())["mult"] == 0.75
    monkeypatch.setenv("EVENTS", "off")
    assert events.window(t) is None
    monkeypatch.delenv("EVENTS")
    assert events.upcoming(t - 3600, 2) and not events.runs_out(t, 30)
    e = _eng(tmp_path, monkeypatch)
    c = next(x for x in e.prices if x != "BTC")
    q0 = 100 / e.prices[c]
    e.now = t + 10 * 60
    q, verdict, why = e.brain._check_open("grid", c, q0, e.prices[c], False)
    assert verdict == "урезано" and "календарь" in why and abs(q - q0 * 0.5) < 1e-9


def test_corr_cap_trims_to_room_not_rejects(tmp_path, monkeypatch):
    """05.12 вызов №679: лимит связанных монет урезает заявку до остатка, отказ — только когда остатка нет."""
    e = _eng(tmp_path, monkeypatch)
    c = next(x for x in e.prices if x != "BTC")
    e.scout_pool = [{"coin": c, "corr": 0.9}]
    eq = e.account.equity(e.prices)
    room, why = e.brain.corr_room("grid", c, 0.7 * eq / e.prices[c], e.prices[c])
    assert why and abs(room - 0.6 * eq) < 1e-6 * eq          # пустая книга: остаток — весь лимит 60%
    assert e.brain.corr_room("grid", c, 0.1 * eq / e.prices[c], e.prices[c]) == (None, "")
    # сквозь весь _check_open: заявка 70% счёта урезается до остатка 60%, сумма связанных позиций ≤ 60%
    e.brain._corr = None
    a, v, why = e.brain._check_open("grid", c, -0.7 * eq / e.prices[c], e.prices[c], False)
    assert v != "одобрено"
    assert abs(a) * e.prices[c] <= 0.6 * eq + 1e-6
