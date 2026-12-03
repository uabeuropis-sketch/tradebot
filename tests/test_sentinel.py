"""Сторож и стоп-дублёр (30.11.2026): уровни стопов у ботов, снимок позиций, исполнение стопа при зависшем боте,
закрытие позиции, когда бот оживает, тревоги один раз на простой, перезапуск службы, пульс."""
import json
import subprocess

from tradebot.crypto import sentinel
from tradebot.crypto.arena import ArenaEngine, FastBreakoutBot
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
from tradebot.crypto.strategies import BreakoutBot, GridBot, LadderBot, TrendBot

T0 = 1_764_000_000 - 1_764_000_000 % 3600


class FakeMkt:
    def __init__(self, bars):
        self.bars, self.calls = bars, 0

    def candles(self, coin, sec, start, end):
        self.calls += 1
        return [b for b in self.bars.get(coin, []) if start <= b.t < end]


def test_bots_report_their_own_stop_levels():
    t = TrendBot(["SOL"], stop_atr=2.0)
    t.st["SOL"] = {"entry": 100.0, "atr": 1.5}
    assert t.guard_stop("SOL", 1.0) == 97.0 and t.guard_stop("SOL", -1.0) == 103.0
    t.st["SOL"]["be"] = True
    assert abs(t.guard_stop("SOL", 1.0) - 100.2) < 1e-9
    lad = LadderBot(["SOL"])
    lad.st["SOL"] = {"last": 90.0, "k": 2}
    assert lad.guard_stop("SOL", 1.0) is None                 # стоп лесенки включается только после всех доборов
    lad.st["SOL"]["k"] = lad.nmax
    assert abs(lad.guard_stop("SOL", 1.0) - 90 * (1 - lad.stop)) < 1e-9
    g = GridBot(["SOL"])
    g.st["SOL"] = {"lots": [[100.0, 1], [98.0, 1]]}
    assert g.guard_stop("SOL", 2.0) is None                   # у сетки стопа нет (GRID_STOP=0)
    g.stop = 0.05
    assert abs(g.guard_stop("SOL", 2.0) - 98 * 0.95) < 1e-9
    b = BreakoutBot(["SOL"])
    b.st["SOL"] = {"ll": 95.0, "hh2": 110.0}
    assert b.guard_stop("SOL", 1.0) == 95.0 and b.guard_stop("SOL", -1.0) == 110.0
    f = FastBreakoutBot(["SOL"])
    f.st["SOL"] = {"stop": 99.5}
    assert f.guard_stop("SOL", 1.0) == 99.5


def _arena(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_EXTRA_COINS", "")
    e = ArenaEngine(CryptoConfig(coins=["SOL", "ETH"], trend_coins=["SOL", "ETH"], state_dir=tmp_path),
                    bots=["fastbo"])
    e.prices = {"SOL": 100.0, "ETH": 100.0}
    e.now = T0
    e.account.fill("fastbo", "SOL", 10.0, 100.0, True, "тест: вход")
    e.bots[0].st["SOL"] = {"stop": 98.0, "entry": 100.0}
    return e


def test_snapshot_and_stale_check(tmp_path, monkeypatch):
    e = _arena(tmp_path, monkeypatch)
    sentinel.write_snapshot(e)
    d = e.cfg.state_dir
    g = json.loads((d / "guard.json").read_text())
    assert g["positions"] == [{"bot": "fastbo", "coin": "SOL", "qty": 10.0, "avg": 100.0, "stop": 98.0}]
    mkt = FakeMkt({"SOL": [Bar(int(g["wall"]) // 60 * 60 + 60 * i, 99, 99.5, 98.5 - i * 0.2, 99) for i in range(10)]})
    assert not sentinel.check(d, mkt, g["wall"] + 60)["stale"] and mkt.calls == 0     # бот жив — сторож не вмешивается
    r = sentinel.check(d, mkt, g["wall"] + 600)
    assert r["stale"] and len(r["fills"]) == 1 and r["fills"][0]["price"] == 98.0
    assert sentinel.check(d, mkt, g["wall"] + 660)["fills"] == []                        # второй раз не исполняет


def test_gap_fills_at_open_like_the_bot():
    assert sentinel.crossed(98.0, 1.0, [Bar(0, 97.0, 97.5, 96.0, 97.0)]) == (97.0, 0)
    assert sentinel.crossed(102.0, -1.0, [Bar(0, 101, 101.5, 100, 101), Bar(60, 103, 104, 102.5, 103)]) == (103.0, 60)
    assert sentinel.crossed(98.0, 1.0, [Bar(0, 99, 100, 98.5, 99)]) is None


def test_engine_closes_position_when_alive_again(tmp_path, monkeypatch):
    e = _arena(tmp_path, monkeypatch)
    sentinel.write_snapshot(e)
    g = json.loads((e.cfg.state_dir / "guard.json").read_text())
    mkt = FakeMkt({"SOL": [Bar(int(g["wall"]) // 60 * 60 + 60, 99, 99, 97.5, 98)]})
    sentinel.check(e.cfg.state_dir, mkt, g["wall"] + 600)
    e.end_of_slice(1 / 60)
    assert not e.account.sleeves["fastbo"].pos("SOL").qty
    assert any("Стоп-дублёр" in x for x in e.events)
    last = list(e.account.trades)[-1] if hasattr(e.account, "trades") else None
    assert last is None or "стоп-дублёр" in str(last)
    assert not (e.cfg.state_dir / "guard_fills.json").exists()


def test_fill_dropped_if_bot_closed_itself(tmp_path, monkeypatch):
    e = _arena(tmp_path, monkeypatch)
    sentinel.write_snapshot(e)
    g = json.loads((e.cfg.state_dir / "guard.json").read_text())
    sentinel.check(e.cfg.state_dir, FakeMkt({"SOL": [Bar(int(g["wall"]) // 60 * 60 + 60, 99, 99, 97, 98)]}),
                   g["wall"] + 600)
    e.account.close("fastbo", "SOL", 97.9, "бот сам: стоп")
    p = e.account.sleeves["fastbo"].pos("SOL")                             # бот вошёл заново: другая позиция
    p.qty, p.avg = 5.0, 97.0
    msgs = sentinel.apply_fills(e)
    assert e.account.sleeves["fastbo"].pos("SOL").qty == 5.0 and "отброшена" in msgs[0]


def test_run_once_alerts_once_restarts_and_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel, "service_alive", lambda name="tradebot-crypto": True)
    monkeypatch.setattr(sentinel, "service_uptime", lambda name="tradebot-crypto": 3600.0)
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path))
    e.prices = {"SOL": 100.0}
    sentinel.write_snapshot(e)
    wall = json.loads((tmp_path / "guard.json").read_text())["wall"]
    sent, restarts, dumps = [], [], []
    mk = FakeMkt({})
    dump = lambda: dumps.append(1) or True                                      # noqa: E731
    assert sentinel.run_once(tmp_path, mk, sent.append, wall + 30, dump=dump) == []
    m = sentinel.run_once(tmp_path, mk, sent.append, wall + 200, restart=lambda: restarts.append(1) or True, dump=dump)
    assert m[0].startswith("🚨 Сторож: боты не отвечают 3 мин (служба работает, цикл завис)") and not restarts
    assert dumps == [1]                                                         # 03.12: снимок стеков при зависании
    assert sentinel.run_once(tmp_path, mk, sent.append, wall + 230, restart=lambda: True, dump=dump) == []   # без повторов
    m = sentinel.run_once(tmp_path, mk, sent.append, wall + 250, restart=lambda: restarts.append(1) or True, dump=dump)
    assert restarts == [1] and "перезапускаю" in m[0] and dumps == [1, 1]       # 03.12: перезапуск через 4 мин, не 10
    assert sentinel.run_once(tmp_path, mk, sent.append, wall + 400, restart=lambda: restarts.append(1), dump=dump) == []   # < 10 мин с перезапуска
    sentinel.write_snapshot(e)                                                  # бот ожил
    wall2 = json.loads((tmp_path / "guard.json").read_text())["wall"]
    m = sentinel.run_once(tmp_path, mk, sent.append, wall2 + 10)
    assert m and m[0].startswith("✅ Сторож: боты снова работают")
    assert sentinel.run_once(tmp_path, mk, sent.append, wall2 + 20) == []


def test_arena_off_is_not_an_alarm(tmp_path):
    (tmp_path / "arena").mkdir()
    (tmp_path / "arena" / "guard.json").write_text(json.dumps({"wall": 0, "positions": []}))
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path))
    sentinel.write_snapshot(e)
    wall = json.loads((tmp_path / "guard.json").read_text())["wall"]
    assert sentinel.run_once(tmp_path, FakeMkt({}), print, wall + 30) == []


def test_heartbeat_push_is_single_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel, "service_alive", lambda name="tradebot-crypto": True)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    sd = tmp_path / "state"
    sd.mkdir()
    (sd / "guard.json").write_text(json.dumps({"wall": 1000.0, "positions": []}))
    for t in (1100, 1400):
        assert sentinel.push_heartbeat(tmp_path / "w", str(remote), None, sd, t) == "пульс отправлен"
    log = subprocess.run(["git", "-C", str(remote), "log", "--oneline", "heartbeat"], capture_output=True, text=True)
    assert len(log.stdout.strip().splitlines()) == 1                    # ветка не растёт
    body = subprocess.run(["git", "-C", str(remote), "show", "heartbeat:heartbeat.json"], capture_output=True, text=True)
    d = json.loads(body.stdout)
    assert d["epoch"] == 1400 and d["bots_age_s"]["main"] == 400 and d["service_active"] is True


def test_heartbeat_carries_mirror_summary(tmp_path, monkeypatch):
    """03.12: сводка зеркал бирж в пульсе — сверка демо-счетов раз в 5 мин без ожидания часового отчёта."""
    monkeypatch.setattr(sentinel, "service_alive", lambda name="tradebot-crypto": True)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    sd = tmp_path / "state"
    sd.mkdir()
    (sd / "mirror_bybit.json").write_text(json.dumps({
        "connected": True, "positions": 6, "stops": 6, "unprotected": [], "stops_t": 1390, "errors": 0,
        "maker_sent": 2, "maker_market": 1, "equity": 49790.9, "queue": 0, "base": "secret-url-not-needed"}))
    (sd / "mirror_broken.json").write_text("{not json")
    assert sentinel.push_heartbeat(tmp_path / "w", str(remote), None, sd, 1400) == "пульс отправлен"
    body = subprocess.run(["git", "-C", str(remote), "show", "heartbeat:heartbeat.json"], capture_output=True, text=True)
    m = json.loads(body.stdout)["mirrors"]
    assert set(m) == {"bybit"}
    assert m["bybit"]["positions"] == 6 and m["bybit"]["stops"] == 6 and m["bybit"]["maker_sent"] == 2
    assert "base" not in m["bybit"] and "queue" not in m["bybit"]       # только белый список полей


def test_close_order_does_not_reopen_after_brain_closed_position(tmp_path):
    """30.11 (найдено экзаменом): мозг во время проверки заявки на закрытие ставит бота на автопаузу и сам закрывает
    позицию — исходная заявка не должна открыть встречную позицию без стопа."""
    from tradebot.crypto.paper import PaperAccount
    acc = PaperAccount({"b": 10_000.0}, 0.0004, 0.0012, 0.0005)
    acc.fill("b", "SOL", -5.0, 100.0, True, "вход шорт")

    def gate(bot, coin, qty, price, maker, reason):
        if reason == "тейк":
            acc.gate = None
            acc.close(bot, coin, 60.0, "мозг: автопауза")       # закрыл сам внутри проверки
            acc.gate = gate
        return qty
    acc.gate = gate
    acc.fill("b", "SOL", 5.0, 94.0, True, "тейк")
    assert acc.sleeves["b"].pos("SOL").qty == 0 and acc.last_filled == 0


def test_dead_service_restarted_at_once(tmp_path, monkeypatch):
    """02.12 (В-11): служба упала и не поднялась — сторож не ждёт 5 минут зависания, перезапускает сразу."""
    monkeypatch.setattr(sentinel, "service_alive", lambda name="tradebot-crypto": False)
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path))
    e.prices = {"SOL": 100.0}
    sentinel.write_snapshot(e)
    wall = json.loads((tmp_path / "guard.json").read_text())["wall"]
    restarts = []
    m = sentinel.run_once(tmp_path, FakeMkt({}), lambda x: None, wall + 190, restart=lambda: restarts.append(1) or True)
    assert restarts == [1] and "(служба остановлена)" in m[0] and "перезапускаю" in m[-1]


def test_no_restart_loop_right_after_start(tmp_path, monkeypatch):
    """02.12: процесс только что поднят и грузит историю — сторож не перезапускает его по тишине (петля 13:26–13:58)."""
    monkeypatch.setattr(sentinel, "service_alive", lambda name="tradebot-crypto": True)
    monkeypatch.setattr(sentinel, "service_uptime", lambda name="tradebot-crypto": 400.0)
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path))
    e.prices = {"SOL": 100.0}
    sentinel.write_snapshot(e)
    wall = json.loads((tmp_path / "guard.json").read_text())["wall"]
    restarts = []
    sentinel.run_once(tmp_path, FakeMkt({}), lambda x: None, wall + 700, restart=lambda: restarts.append(1) or True)
    assert restarts == []
