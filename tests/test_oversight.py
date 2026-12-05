"""Надзор Центра (01.12.2026): сводка, вызовы, права мозга, быстрые решения Центра."""
import csv
import json

from tradebot.crypto import oversight
from tradebot.crypto.arena import ArenaEngine
from tradebot.crypto.config import CryptoConfig
from tests.test_tradedb import _eng


def _trades(path, rows):
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd",
                    "fee", "reason", "brain"])
        for i, (t, bot, coin, action, res) in enumerate(rows, 1):
            w.writerow([i, t, bot, coin, action, "лонг", 100, 1, 1, res, 0, "", ""])


def test_loss_streaks_counts_from_latest():
    rows = [{"time_utc": f"2026-12-01T0{i}:00:00+00:00", "bot": "grid", "action": "закрыта", "result_usd": r}
            for i, r in enumerate(["5", "-1", "-2", "-3"])]
    assert oversight.loss_streaks(rows)["grid"][:2] == (3, -6.0)
    since = {"grid": oversight._ts("2026-12-01T02:00:00+00:00")}
    assert oversight.loss_streaks(rows, since)["grid"][0] == 1      # после паузы мозга серия с нуля


def test_main_streak_is_a_call_once_and_brain_only_shadows(tmp_path, monkeypatch):
    monkeypatch.setenv("OVERSIGHT_COOLDOWN_MAIN", "off")              # режим «в тени» (до 01.12 — по умолчанию)
    e, t0 = _eng(tmp_path)
    _trades(tmp_path / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", "grid", "SOL", "закрыта", -10)
                                      for i in range(6)])
    ov = oversight.Oversight(tmp_path)
    msg = ov.tick([(e, "основной")], 10_000)
    assert "📞 Вызов Центра №1" in msg and "в тени" in msg            # в тени: мозг только пишет
    assert not getattr(e, "cooldown", {})
    rep = json.loads((tmp_path / "oversight.json").read_text())
    assert rep["level"] == "call" and rep["call_no"] == 1
    assert ov.tick([(e, "основной")], 10_400) is None                  # тот же вызов не повторяется
    assert "Надзор Центра" in ov.status()


def test_arena_cooldown_is_live_and_brain_rejects(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_MODE", "careful")   # 04.12: в боевом режиме — учебная ставка (tests/test_fastmode.py)
    a = ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path))
    sd = a.cfg.state_dir
    sd.mkdir(parents=True, exist_ok=True)
    bot = a.bots[0].name
    _trades(sd / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", bot, "SOL", "закрыта", -5) for i in range(5)])
    ov = oversight.Oversight(tmp_path)
    a.now = 1_800_000_000
    msg = ov.tick([(a, "арена")], a.now)
    assert "Новые входы на паузе" in msg and a.cooldown[bot] > a.now
    a.prices["SOL"] = 100.0
    q, verdict, why = a.brain._check_open(bot, "SOL", 1.0, 100.0, False)
    assert q == 0 and why == "пауза после серии убытков"
    assert not a.brain.anomalies.get(bot)                               # это не аномалия: бот исправен
    ov2 = oversight.Oversight(tmp_path)                                 # после перезапуска пауза возвращается
    a.cooldown = {}
    ov2.restore([(a, "арена")], a.now)
    assert bot in a.cooldown


def test_stuck_position_and_one_side(tmp_path):
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 100.0, "BTC": e.hist["BTC"][-1].close})
    e.account.gate = None                                               # без мозга: цена теста вне свечей
    e.account.fill("grid", "SOL", 10, 110.0, True, "вход")              # лонг, цена против −9%
    ov = oversight.Oversight(tmp_path)
    ov.mem["seen"] = {"основной|grid|SOL|1": 0}
    ov.tick([(e, "основной")], e.now + 30 * 3600)
    texts = [i["text"] for i in ov.report["items"]]
    assert any("застрял" in x for x in texts)


def test_center_actions_whitelist(tmp_path):
    e, t0 = _eng(tmp_path)
    e.prices["SOL"] = 120.0
    e.account.gate = None
    e.account.fill("grid", "SOL", 2, 120.0, True, "вход")
    ov = oversight.Oversight(tmp_path)
    text = ("Грид застрял, закрываю и даю остыть\n!close основной grid SOL\n!cooldown основной grid 6\n"
            "!leverage основной grid 10\n!pause арена grid")
    res = oversight.apply_actions(ov, {"основной": e, "арена": None}, text, 1000)
    assert len(res) == 3                                                 # !leverage не из белого списка
    assert res[0].startswith("✂️") and not e.account.sleeves["grid"].positions["SOL"].qty
    assert e.cooldown["grid"] == 1000 + 6 * 3600
    assert res[2].startswith("❌")                                       # арены нет
    acts = ov.mem["actions"]
    assert acts[-1]["freeze_intervention"] and acts[-1]["why"].startswith("Грид застрял")


def test_heartbeat_carries_oversight(tmp_path, monkeypatch):
    import subprocess
    from tradebot.crypto import sentinel
    monkeypatch.setattr(sentinel, "service_alive", lambda name="tradebot-crypto": True)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    sd = tmp_path / "state"
    sd.mkdir()
    (sd / "guard.json").write_text(json.dumps({"wall": 1000.0, "positions": []}))
    (sd / "oversight.json").write_text(json.dumps({"level": "call", "call_no": 3}))
    assert sentinel.push_heartbeat(tmp_path / "w", str(remote), None, sd, 1100) == "пульс отправлен"
    body = subprocess.run(["git", "-C", str(remote), "show", "heartbeat:oversight.json"], capture_output=True, text=True)
    assert json.loads(body.stdout)["call_no"] == 3


def test_call_pushed_only_when_new(tmp_path):
    import subprocess
    from tradebot.crypto import sentinel
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    sd = tmp_path / "state"
    sd.mkdir()
    w = tmp_path / "calls"
    (sd / "oversight.json").write_text(json.dumps({"level": "call", "call_no": 3, "calls": []}))
    assert sentinel.push_call(w, str(remote), None, sd) == "линия связи: начало отсчёта"   # старые не звоним
    assert sentinel.push_call(w, str(remote), None, sd) == "новых вызовов нет"
    (sd / "oversight.json").write_text(json.dumps({"level": "call", "call_no": 4, "calls": [{"no": 4}]}))
    assert sentinel.push_call(w, str(remote), None, sd) == "вызов №4 отправлен в линию связи"
    show = lambda f: subprocess.run(["git", "-C", str(remote), "show", f"center-calls:{f}"],   # noqa: E731
                                    capture_output=True, text=True).stdout
    assert json.loads(show("oversight.json"))["call_no"] == 4
    assert "branches: [center-calls]" in show(".github/workflows/center-call.yml")
    assert sentinel.push_call(w, str(remote), None, sd) == "новых вызовов нет"


def test_main_cooldown_live_by_default_since_freeze_lifted(tmp_path, monkeypatch):
    monkeypatch.delenv("OVERSIGHT_COOLDOWN_MAIN", raising=False)
    e, t0 = _eng(tmp_path)
    _trades(tmp_path / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", "grid", "SOL", "закрыта", -10)
                                      for i in range(6)])
    msg = oversight.Oversight(tmp_path).tick([(e, "основной")], 10_000)
    assert "Новые входы на паузе" in msg and e.cooldown.get("grid", 0) > 10_000


def test_idle_bot_and_low_deposit_use_are_flagged(tmp_path):
    """01.12: на обучении работать должен весь депозит — простой бота и недогрузка видны в сводке."""
    e, t0 = _eng(tmp_path)
    e.prices.update({c: e.hist[c][-1].close for c in e.hist})
    ov = oversight.Oversight(tmp_path)
    ov.tick([(e, "основной")], 10_000)                                  # первый взгляд: отсчёт простоя пошёл
    ov.tick([(e, "основной")], 10_000 + 13 * 3600)
    texts = [i["text"] for i in ov.report["items"]]
    assert any("простой" in x for x in texts) and any("депозит работает" in x for x in texts)
    assert ov.report["books"]["основной"]["idle_bots"]
    # пауза по решению Центра — не простой
    for b in e.account.sleeves:
        ov.mem["cooldown"][f"основной|{b}"] = 10_000 + 20 * 3600
    ov.tick([(e, "основной")], 10_000 + 14 * 3600)
    assert not any("простой" in i["text"] for i in ov.report["items"])


def test_losses_during_pause_do_not_start_next_series(tmp_path):
    """Вызов №26 (01.12): во время паузы бот закрывал старые позиции в минус. Когда пауза кончилась, новая серия
    считается с её конца: нет мгновенной повторной паузы и ложной тревоги «защита опоздала»."""
    a = ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path))
    sd = a.cfg.state_dir
    sd.mkdir(parents=True, exist_ok=True)
    bot = a.bots[0].name
    t0 = oversight._ts("2026-12-01T00:00:00+00:00")
    rows = [(f"2026-12-01T0{i}:00:00+00:00", bot, "SOL", "закрыта", -5) for i in range(5)]
    _trades(sd / "trades.csv", rows)
    ov = oversight.Oversight(tmp_path)
    ov.tick([(a, "арена")], t0 + 5 * 3600)
    until = a.cooldown[bot]
    rows += [(f"2026-12-01T0{i}:30:00+00:00", bot, "ETH", "закрыта", -5) for i in range(5, 10)]  # старые позиции
    rows += [("2026-12-01T10:10:00+00:00", bot, "SOL", "открыта", 0)]                          # вход после паузы
    _trades(sd / "trades.csv", rows)
    later = max(until, t0 + 10 * 3600) + 1200
    msg = ov.tick([(a, "арена")], later) or ""
    assert "Новые входы на паузе" not in msg and "опоздала" not in msg
    assert a.cooldown.get(bot, 0) <= later


# ---------- 01.12: тишина книги, отказы мозга, сроки пауз, отставание версии (13 ч без входов на основном) ----------
def test_main_silence_is_a_call_with_reasons_even_when_paused(tmp_path):
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 120.0, "BTC": e.hist["BTC"][-1].close})
    e.account.gate = None
    e.account.fill("grid", "SOL", 1, 120.0, True, "вход")             # последний вход
    e.account.fill("grid", "SOL", -1, 121.0, True, "выход")
    ov = oversight.Oversight(tmp_path)
    ov.mem["cooldown"] = {"основной|trend": e.now + 30 * 3600}       # пауза мозга — раньше прятала простой
    e.bot_paused["grid"] = "автопауза мозга: 3 странных действия"
    msg = ov.tick([(e, "основной")], e.now + 5 * 3600)
    txt = [i["text"] for i in ov.report["items"]]
    sil = next(x for x in txt if "тишина" in x)
    assert "нет новых входов 5 ч" in sil and "на паузе" in sil and "без входов" in sil
    assert "📞 Вызов Центра" in msg
    pz = ov.report["books"]["основной"]["pauses"]
    assert "до " in pz["grid"] and "серия убытков" in pz["trend"]     # у каждой паузы есть срок и причина
    assert "⏸ Паузы" in e.report()


def test_brain_autopause_expires_and_version_change_lifts_old_pauses(tmp_path, monkeypatch):
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 120.0, "BTC": e.hist["BTC"][-1].close})
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    ov = oversight.Oversight(tmp_path)
    e.bot_paused["grid"] = "автопауза мозга: 3 странных действия"
    now = e.now
    ov.tick([(e, "основной")], now)
    assert "grid" in e.bot_paused
    msg = ov.tick([(e, "основной")], now + (oversight.AUTOPAUSE_H + 1) * 3600)
    assert "grid" not in e.bot_paused and "срок автопаузы" in msg
    ov.mem["cooldown"]["основной|trend"] = now + 100 * 3600
    e.cooldown = {"trend": now + 100 * 3600}
    monkeypatch.setenv("MAIN_STRATEGY", "v3")
    msg = ov.tick([(e, "основной")], now + 20 * 3600)
    assert "новая версия стратегии v3" in msg and not e.cooldown and "основной|trend" not in ov.mem["cooldown"]


def test_brain_rejecting_almost_everything_is_a_call(tmp_path):
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 120.0, "BTC": e.hist["BTC"][-1].close})
    from datetime import datetime, timezone
    t = datetime.fromtimestamp(e.now, timezone.utc).isoformat(timespec="seconds")
    for i in range(10):
        e.brain.recent.append([t, "grid", f"C{i}", "buy", "100", "0", "отклонено", "перекос: шорты", ""])
    ov = oversight.Oversight(tmp_path)
    ov.tick([(e, "основной")], e.now)
    assert any("мозг отклонил 10 из 10" in i["text"] and "перекос ×10" in i["text"] for i in ov.report["items"])


def test_deploy_lag_calls_center(tmp_path):
    f = tmp_path / "u.json"
    f.write_text(json.dumps({"main": "a" * 40, "main_ts": 1000, "deployed": "b" * 40, "checked": 4000}))
    assert oversight.deploy_lag(1000 + 20 * 60, f) == []
    assert oversight.deploy_lag(1000 + 40 * 60, f) == []      # 04.12: проверка каждые 10 мин + тесты — 45 мин норма
    out = oversight.deploy_lag(1000 + 50 * 60, f)
    assert out and out[0][0] == "call" and "отстаёт от main 50 мин" in out[0][2]
    f.write_text(json.dumps({"main": "a", "main_ts": 1000, "deployed": "a", "checked": 1000}))
    assert oversight.deploy_lag(1000 + 80 * 60, f) == []
    assert "не проверяло" in oversight.deploy_lag(1000 + 100 * 60, f)[0][2]


def test_alerts_go_to_center_not_group(tmp_path, monkeypatch):
    from tradebot.crypto.panel import CryptoPanel as Panel
    e, t0 = _eng(tmp_path)
    p = Panel.__new__(Panel)
    p.eng, p.enabled = e, False
    sent = []
    p.send = lambda text: sent.append(text)
    p.alert("№12 Сетка купила SOL\n\n🧠⏸ Мозг (основной): «Тренд» 5 убытков подряд. Новые входы на паузе 4 ч")
    assert sent == ["№12 Сетка купила SOL"]                          # сделка — в группу, тревога — нет
    assert "убытков подряд" in (tmp_path / "center_feed.log").read_text()
    assert oversight.json.loads((tmp_path / "alert_queue.json").read_text())["rows"]
    p.alert("📞 Вызов Центра №1: тишина", whole=True)
    assert len(sent) == 1


def test_promise_center_pass_reads_act_file_time(tmp_path, monkeypatch):
    from tradebot.crypto import promises
    monkeypatch.setenv("HOME", str(tmp_path))
    d = tmp_path / "journal_repo" / "outbox"
    d.mkdir(parents=True)
    (d / "2026-12-01-2102-act.md").write_text("x")
    from datetime import datetime, timezone
    now = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc).timestamp()
    assert "доставленного" in promises.p_center_pass({"now": now})[1]       # без отчёта в группе — красный
    assert promises.p_center_pass({"now": now + 3600})[0] == "red"
    # на сервере журнал без рабочей копии: имена берутся из journal_seen.txt
    (d / "2026-12-01-2102-act.md").unlink()
    sd = tmp_path / "state"
    sd.mkdir()
    (sd / "journal_seen.txt").write_text("outbox/2026-12-01-2240-report.md\noutbox/2026-12-01-2236-act.md\n")
    # 01.12 23:33: обход без доставленного отчёта — красный; доказательство — номер сообщения в группе
    st, why = promises.p_center_pass({"now": now + 3600, "sd": sd})
    assert st == "red" and "доставленного отчёта" in why
    promises.mark_report(sd, "2026-12-01-2240-report.md", False, None, now + 3000)
    st, why = promises.p_center_pass({"now": now + 3600, "sd": sd})
    assert st == "red" and "не доставлен" in why
    promises.mark_report(sd, "2026-12-01-2240-report.md", True, 4321, now + 3300)
    st, why = promises.p_center_pass({"now": now + 3600, "sd": sd})
    assert st == "ok" and "№4321" in why
    assert promises.p_center_pass({"now": now + 3300 + 80 * 60, "sd": sd})[0] == "red"


# ---------- 01.12 21:50: мозг сам «стучится» к Центру — пакет за 30 мин и опасные сделки сразу ----------
def test_center_pack_and_danger(tmp_path):
    from tradebot.crypto import center_pack
    e, t0 = _eng(tmp_path)
    btc = e.hist["BTC"][-1].close
    e.prices.update({"SOL": 100.0, "BTC": btc})
    e.account.gate = None
    e.account.fill("grid", "SOL", 30, 100.0, True, "вход")             # $3 000 лонг
    e.prices["SOL"] = 97.0                                             # −$90 — около 0,9% счёта
    d = center_pack.danger(e, "основной")
    assert any("открытый убыток" in t for _, _, t in d)
    assert all(lvl == "call" for lvl, _, _ in d)
    pack, md = center_pack.build(e, None, e.now)
    assert "Открытые позиции" in md and "SOL лонг" in md and "Опасное сейчас" in md
    assert pack["main"]["positions"][0]["stop"] is not None             # золотое правило: стоп есть всегда
    assert center_pack.write(e, None, e.now) and not center_pack.write(e, None, e.now + 60)   # раз в 30 мин
    assert (tmp_path / "center_pack.md").exists()


def test_law_risk_is_measured_from_entry_not_from_price(tmp_path, monkeypatch):
    """05.12 вызов №658 (контролёр M2): шорт пробоя SOL в плюсе — убыток от входа до стопа 0,58% счёта, а риск
    «от текущей цены» 1,06% (прибавлялась открытая прибыль) звал Центра как нарушение закона ≤1%. Закон меряет убыток
    от цены входа; отдача прибыли до стопа — отдельное поле, не нарушение."""
    from tradebot.crypto import center_pack, pilot
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 100.0, "BTC": e.hist["BTC"][-1].close})
    e.account.gate = None
    eq = e.account.equity(e.prices)
    q = round(0.006 * eq / 8.0, 6)                                     # убыток на стопе от входа — 0,6% счёта
    e.account.fill("breakout", "SOL", -q, 100.0, True, "вход")
    monkeypatch.setattr(pilot, "protective_stop", lambda eng, b, coin, qty, avg: (108.0, "стоп"))
    e.bots = [type("B", (), {"name": "breakout"})()]
    e.prices["SOL"] = 90.0                                             # шорт в плюсе, до стопа 18 = 1,35% счёта
    p = next(x for x in center_pack.positions(e) if x["coin"] == "SOL")
    assert p["risk_pct"] <= 1.0 and abs(p["risk_pct"] - 0.6) < 0.05
    assert p["giveback_pct"] > 0.5                                     # отдача прибыли видна отдельно
    assert not any("риск до стопа" in t for _, _, t in center_pack.danger(e, "основной"))
    e.prices["SOL"] = 104.0                                            # против нас: закон меряет весь убыток от входа
    p = next(x for x in center_pack.positions(e) if x["coin"] == "SOL")
    assert abs(p["risk_pct"] - 0.6) < 0.05 and p["giveback_pct"] == 0


def test_center_pack_quiet_when_small(tmp_path):
    from tradebot.crypto import center_pack
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 100.0, "BTC": e.hist["BTC"][-1].close})
    e.account.gate = None
    e.account.fill("grid", "SOL", 1, 100.0, True, "вход")
    e.prices["SOL"] = 99.5
    assert center_pack.danger(e, "основной") == []                     # мелочь — не шум


def test_restore_rebuilds_loss_run_from_trades(tmp_path):
    import csv
    from types import SimpleNamespace
    from tradebot.crypto import oversight
    with (tmp_path / "trades.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "time_utc", "bot", "coin", "action", "side", "usd", "price", "avg_entry", "result_usd",
                    "fee", "reason", "brain"])
        for i in range(7):
            w.writerow([i, f"2026-12-02T0{i}:00:00+00:00", "grid_a15", "SOL", "закрыта", "лонг", 10, 1, 1, -1, 0, "", ""])
    eng = SimpleNamespace(cfg=SimpleNamespace(state_dir=tmp_path))
    ov = oversight.Oversight(tmp_path / "ov")
    ov.restore([(eng, "арена")], 1_900_000_000)
    assert eng.loss_run.get("grid_a15") == 7


def test_danger_grid_long_in_range_is_not_against_market(tmp_path, monkeypatch):
    """02.12 (вызовы №136–139): лонг сетки в боковике при BTC −2.5% за сутки — рыночно-нейтральная сделка, не вызов.
    Вне боковика тот же лонг — вызов."""
    from types import SimpleNamespace
    from tradebot.crypto import center_pack
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 100.0, "BTC": e.hist["BTC"][-1].close})
    e.account.gate = None
    e.account.fill("grid", "SOL", 1, 100.0, True, "вход")
    e.prices["SOL"] = 99.5
    monkeypatch.setattr(center_pack, "_btc_24h", lambda eng: -0.025)
    e.desk = SimpleNamespace(state=0)
    assert not any("против BTC" in t for _, _, t in center_pack.danger(e, "основной"))
    e.desk = SimpleNamespace(state=-1)
    assert any("против BTC" in t for _, _, t in center_pack.danger(e, "основной"))


def test_idle_call_key_ignores_changing_reasons():
    """03.12 вызовы №238–247: простой депозита с новым списком отказов звонил Центру каждые 3 минуты."""
    from tradebot.crypto.oversight import _key
    a = "дозор: депозит простаивает 50.1 мин: в рынке 70% (норма ≥ 90%). Отказы за час: grid: против рынка ×37"
    b = ("дозор: депозит простаивает 17.2 мин: в рынке 69% (норма ≥ 90%). Отказы за час: ladder: закон Т-2 ×9; "
         "ladder: конфликт ×8. Мозг снял свои директивы Ц-30")
    assert _key(a) == _key(b)
    c = "чекап: «весь депозит работает (основной)» не выполнено — в рынке 64% капитала уже 2.6 ч. Главные причины отказов за 2 ч: x"
    d = "чекап: «весь депозит работает (основной)» не выполнено — в рынке 18% капитала уже 1.7 ч. Главные причины отказов за 2 ч: y ×9"
    assert _key(c) == _key(d)
    assert _key("основной: PEPE застрял") != _key("основной: DOGE застрял")


def test_short_streak_without_new_losses_is_not_a_hanging_call(tmp_path, monkeypatch):
    """04.12 вызов №378: «Пробой 3 убытка подряд» висел вызовом 11 ч без единой новой сделки — теперь наблюдение."""
    from datetime import datetime
    e, t0 = _eng(tmp_path)
    _trades(tmp_path / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", "grid", "SOL", "закрыта", -10)
                                      for i in range(3)])
    now = datetime.fromisoformat("2026-12-01T02:30:00+00:00").timestamp()
    ov = oversight.Oversight(tmp_path)
    ov.tick([(e, "основной")], now)
    assert json.loads((tmp_path / "oversight.json").read_text())["level"] == "call"     # свежая серия — вызов
    ov.tick([(e, "основной")], now + 3 * 3600)
    rep = json.loads((tmp_path / "oversight.json").read_text())
    assert not any(i["level"] == "call" and "подряд" in i["text"] for i in rep["items"])


def test_long_streak_without_new_losses_stops_calling(tmp_path, monkeypatch):
    """04.12 вызов №463: «Зеркальная сетка в шорт 11 убытков подряд» висел 6 ч — пауза стоит, новых убытков нет."""
    from datetime import datetime
    e, t0 = _eng(tmp_path)
    _trades(tmp_path / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", "grid", "SOL", "закрыта", -10)
                                      for i in range(7)])
    now = datetime.fromisoformat("2026-12-01T06:30:00+00:00").timestamp()
    ov = oversight.Oversight(tmp_path)
    ov.tick([(e, "основной")], now)
    rep = json.loads((tmp_path / "oversight.json").read_text())
    assert any(i["level"] == "call" and "подряд" in i["text"] for i in rep["items"])
    ov.tick([(e, "основной")], now + 3 * 3600)
    rep = json.loads((tmp_path / "oversight.json").read_text())
    assert not any(i["level"] == "call" and "подряд" in i["text"] for i in rep["items"])


def test_law_c5_starve_is_quiet():
    """04.12 вызовы №438/№571: простой из-за закона С-5 (ожидание отрицательное) — закон работает, не вызов."""
    assert oversight.starve_level("закон С-5: ожидание отрицательное: за 7 дн. 95 закрытий дали -61$") == "watch"
    assert oversight.starve_level("закон Т-2: против рынка") == "call"


def test_streak_block_starve_is_quiet():
    """04.12 вызов №572: простой из-за серии убытков (мозг перекрыл входы, закон П-4) — закон работает, не вызов."""
    assert oversight.starve_level("11 убытков подряд — мозг перекрыл входы сразу, ставлю паузу") == "watch"


def test_streak_on_pennies_is_not_a_call(tmp_path):
    """04.12 вызов №573: «3 убыточных сделок подряд (убыток $0)» после сброса — серия на копейках, не вызов."""
    from datetime import datetime
    e, t0 = _eng(tmp_path)
    _trades(tmp_path / "trades.csv", [(f"2026-12-01T0{i}:00:00+00:00", "grid", "SOL", "закрыта", -0.1)
                                      for i in range(3)])
    now = datetime.fromisoformat("2026-12-01T02:30:00+00:00").timestamp()
    oversight.Oversight(tmp_path).tick([(e, "основной")], now)
    rep = json.loads((tmp_path / "oversight.json").read_text())
    assert not any(i["level"] == "call" and "подряд" in i["text"] for i in rep["items"])


def test_code_fault_pause_lifts_on_new_code_version(tmp_path, monkeypatch):
    """04.12 карта №8: «сбой кода» снимается условием — вышла новая версия кода, а не ручным /resume_bot."""
    e, t0 = _eng(tmp_path)
    e.prices.update({"SOL": 120.0, "BTC": e.hist["BTC"][-1].close})
    ver = ["aaaa1111"]
    monkeypatch.setattr(oversight, "_deployed", lambda: ver[0])
    ov = oversight.Oversight(tmp_path)
    e.bot_paused["grid"] = "сбой кода: KeyError"
    e.bot_errors = {"grid": 3}
    ov.tick([(e, "основной")], e.now)
    assert "grid" in e.bot_paused
    assert "новой версии кода" in ov.report["books"]["основной"]["pauses"]["grid"]
    ver[0] = "bbbb2222"
    msg = ov.tick([(e, "основной")], e.now + 600)
    assert "grid" not in e.bot_paused and "новая версия кода" in msg and e.bot_errors["grid"] == 0
