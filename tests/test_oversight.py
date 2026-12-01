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


def test_arena_cooldown_is_live_and_brain_rejects(tmp_path):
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
