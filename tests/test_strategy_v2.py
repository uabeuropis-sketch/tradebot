"""Стратегия v2 (01.12.2026): отдел режима рынка, состав ботов, дневной стоп, переход со старой стратегии."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
from tradebot.crypto.regime_desk import RegimeDesk
from tradebot.crypto.strategies import BreakoutBot, GridBot, TrendBot

T0 = 1_700_006_400 - 1_700_006_400 % 86400


def _bars(n, start=100.0, step=0.0, t0=T0):
    out, px = [], start
    for i in range(n):
        o = px
        px *= 1 + step
        out.append(Bar(t0 + i * 3600, o, max(o, px) * 1.001, min(o, px) * 0.999, px))
    return out


def _hist(coins, n, step):
    return {c: _bars(n, step=step) for c in coins}


def test_desk_up_down_and_confirm():
    coins = ["BTC", "ETH", "SOL"]
    d = RegimeDesk(confirm=3)
    h = _hist(coins, 1500, 0.001)                      # всё растёт
    for k in range(1300, 1500):
        assert d.update({c: v[:k] for c, v in h.items()}, coins) in (True, False)
    assert d.state == 1 and d.score >= 2
    # резкий разворот вниз: режим меняется не сразу, а после подтверждения
    down = {c: v + _bars(400, start=v[-1].close, step=-0.004, t0=v[-1].t + 3600) for c, v in h.items()}
    states = []
    for k in range(1500, 1900):
        d.update({c: v[:k] for c, v in down.items()}, coins)
        states.append(d.state)
    assert states[0] == 1 and states[-1] == -1
    assert "падение" in d.text()


def test_desk_needs_history():
    d = RegimeDesk()
    assert d.update({"BTC": _bars(100)}, ["BTC"]) is False and d.state == 0


def test_desk_roundtrip():
    d = RegimeDesk()
    d.state, d.changes = -1, [(1, -1, -3, 0.2)]
    e = RegimeDesk()
    e.load(d.to_dict())
    assert e.state == -1 and e.changes == [(1, -1, -3, 0.2)]


def _v2(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    return Engine(CryptoConfig(state_dir=tmp_path), persist=False)


def test_v2_composition(tmp_path, monkeypatch):
    e = _v2(tmp_path, monkeypatch)
    assert e.v2 and not e.adapt
    names = [b.name for b in e.bots]
    assert names == ["grid", "trend", "breakout", "ladder"]      # 02.12 лесенка для боковика (книга режимов)
    assert abs(e.target_w["grid"] - 0.5) < 1e-9 and e.target_w["ladder"] == 0
    assert all(b.desk == 0 for b in e.bots if b.name != "ladder")   # лесенка режим не слушает: её включает книга режимов
    assert set(e.cfg.grid_coins) <= set(e.all_coins) and "BTC" in e.all_coins
    assert e.account.sleeves["ladder"].capital == 0


def test_v1_default_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("MAIN_STRATEGY", raising=False)
    e = Engine(CryptoConfig(state_dir=tmp_path), persist=False)
    assert not e.v2 and [b.name for b in e.bots] == ["ladder", "grid", "breakout", "trend"]


def test_grid_side_from_desk():
    g = GridBot(["SOL"])
    g.desk = -1
    g.on_hour("SOL", _bars(1400, step=0.001), None)
    assert g.st["SOL"]["want"] == -1                   # режим рынка главнее собственного роста монеты
    g.desk = 0
    g.on_hour("SOL", _bars(1400, step=0.001), None)
    assert g.st["SOL"]["want"] == 1                    # боковик: по своей монете


class _Acc:
    def __init__(self, qty=0.0):
        from tradebot.crypto.paper import Sleeve
        self.sleeves = {"breakout": Sleeve(1000), "trend": Sleeve(1000)}
        self.sleeves["breakout"].pos("SOL").qty = qty
        self.closed = []
        self.fills = []
        self.last_filled = 0

    def close(self, bot, coin, px, reason, maker=False):
        self.closed.append((bot, coin, reason))
        self.sleeves[bot].pos(coin).qty = 0

    def fill(self, bot, coin, qty, px, maker, reason, edge=None):
        self.fills.append((bot, coin, qty))
        self.last_filled = qty
        return px


def _ctx(acc, can=True):
    from tradebot.crypto.strategies import Ctx
    return Ctx(acc, {"SOL": 100.0}, 1.0, can, T0)


def test_breakout_closes_against_desk_and_no_entries_in_range():
    b = BreakoutBot(["SOL"])
    acc = _Acc(qty=-1.0)
    b.desk = 1
    b.on_hour("SOL", _bars(200), _ctx(acc))
    assert acc.closed and "против режима" in acc.closed[0][2]
    b.desk = 0
    acc = _Acc()
    b.on_hour("SOL", _bars(200), _ctx(acc))
    assert b.st["SOL"]["reg"] is None
    b.on_bar("SOL", Bar(T0, 100, 1000, 1, 100), _ctx(acc))       # пробой вверх и вниз — входа нет
    assert not acc.fills


def test_trend_no_entry_against_desk():
    t = TrendBot(["SOL"])
    t.desk = -1
    acc = _Acc()
    hist = _bars(1000, step=0.002, t0=T0)              # растущий рынок → сигнал тренда лонг
    while (hist[-1].t + 3600) % 14400:
        hist = hist[:-1]
    t.on_hour("SOL", hist, _ctx(acc))
    assert t.st["SOL"].get("sig") == 1 and not acc.fills and "lim" not in t.st["SOL"]
    t2 = TrendBot(["SOL"])
    t2.desk = 1
    t2.on_hour("SOL", hist, _ctx(acc))
    assert acc.fills or "lim" in t2.st["SOL"]


def _seed(e, step=0.0, n=1500):
    for c in e.all_coins:
        e.seed_history(c, _bars(n, step=step))
    e.now = T0 + n * 3600


def test_day_stop_closes_directional_and_resets(tmp_path, monkeypatch):
    monkeypatch.setenv("REGIME_BOOK", "off")       # проверяем другой механизм; книга режимов — test_regime_book
    e = _v2(tmp_path, monkeypatch)
    _seed(e)
    e.end_of_slice(1.0)                                # старт суток, запуск отдела режима
    assert e.dstop_eq
    tr = e.account.sleeves["trend"]
    e.account.fill("trend", "BTC", 1.0, e.prices["BTC"], False, "тест")
    e.account.fill("grid", "ETH", 0.5, e.prices["ETH"], False, "тест")
    assert e.account.sleeves["grid"].pos("ETH").qty > 0
    tr.realized -= 0.04 * e.dstop_eq                   # убыток 4% счёта за сутки
    e.now += 3600
    e.end_of_slice(1.0)
    assert e.paused.startswith("дневной стоп") and tr.pos("BTC").qty == 0
    assert not any(p.qty for p in e.account.sleeves["grid"].positions.values())   # сетка тоже под стопом (01.12)
    e.now += 86400
    e.end_of_slice(1.0)
    assert e.paused == ""


def test_day_stop_works_under_manual_pause(tmp_path, monkeypatch):
    """Аудит 01.12: при /pause дневной стоп не закрывал позиции. Теперь закрывает, ручную паузу не снимает."""
    monkeypatch.setenv("REGIME_BOOK", "off")
    e = _v2(tmp_path, monkeypatch)
    _seed(e)
    e.end_of_slice(1.0)
    tr = e.account.sleeves["trend"]
    e.account.fill("trend", "BTC", 1.0, e.prices["BTC"], False, "тест")
    e.pause("пауза из Telegram")
    tr.realized -= 0.04 * e.dstop_eq
    e.now += 3600
    e.end_of_slice(1.0)
    assert tr.pos("BTC").qty == 0 and e.paused == "пауза из Telegram"
    n = sum("Дневной стоп" in x for x in e.events)
    e.now += 3600
    e.end_of_slice(1.0)
    assert sum("Дневной стоп" in x for x in e.events) == n      # один раз за сутки, без повторов


def test_migration_closes_v1_positions(tmp_path, monkeypatch):
    e = _v2(tmp_path, monkeypatch)
    _seed(e)
    e.from_v1 = True                                   # загружено состояние стратегии v1
    e.account.sleeves["ladder"].pos("SOL").qty = -2.0
    e.account.sleeves["ladder"].pos("SOL").avg = e.prices["SOL"]
    e.account.sleeves["grid"].pos("ETH").qty = 1.0
    e.account.sleeves["grid"].pos("ETH").avg = e.prices["ETH"]
    e._v2_hour()
    assert e.v2_migrated and not any(p.qty for s in e.account.sleeves.values() for p in s.positions.values())
    assert abs(e.account.sleeves["ladder"].equity(e.prices)) < 1e-6
    assert any("Стратегия v2 включена" in x for x in e.events)
    assert e.desk.t is not None


def test_state_roundtrip_v2(tmp_path, monkeypatch):
    e = _v2(tmp_path, monkeypatch)
    _seed(e)
    e._v2_hour()
    e.desk.state = -1
    e.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (e.cfg.state_dir / "state.json").write_text(__import__("json").dumps(e.to_dict()))
    e2 = _v2(tmp_path, monkeypatch)
    assert e2.load() and e2.desk.state == -1 and e2.v2_migrated


def test_fast_guard_halves_against_and_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv("REGIME_BOOK", "off")       # проверяем другой механизм; книга режимов — test_regime_book
    monkeypatch.setenv("FAST_GUARD_H", "2")
    monkeypatch.setenv("FAST_GUARD_CUT", "on")
    monkeypatch.setenv("MARKET_SIDE_GUARD", "off")     # тест ступени: шорты против рынка заводим вручную
    monkeypatch.setenv("CODEX_HARD", "off")         # свод законов тоже: позицию против рынка заводим вручную
    monkeypatch.setenv("ADD_AGAINST_GUARD", "off")
    e = _v2(tmp_path, monkeypatch)
    for c in e.all_coins:                              # долго падали, последние 60 часов все растут
        e.seed_history(c, _bars(1400, step=-0.001) + _bars(60, start=_bars(1400, step=-0.001)[-1].close, step=0.01,
                                                          t0=T0 + 1400 * 3600))
    e.now = T0 + 1460 * 3600
    e.from_v1 = True                                   # сценарий перехода v1 → v2
    e._v2_migrate()
    e.desk.t, e.desk.state = 1, -1                     # режим портфеля ещё «падение»
    e.desk.update = lambda *a, **k: False
    g = next(b for b in e.bots if b.name == "grid")
    px = e.prices["ETH"]
    for i in range(4):                                 # 4 лота шорта сетки
        e.account.fill("grid", "ETH", -1.0, px * (1 + 0.005 * i), True, "тест")
        g.st["ETH"].setdefault("lots", []).append([px * (1 + 0.005 * i), 1.0])
    e.account.fill("trend", "BTC", -2.0, e.prices["BTC"], False, "тест")
    e._v2_hour()
    assert e.mkt == 0                                  # 1 час — ещё ждём
    e._v2_hour()
    assert e.mkt == 1
    assert abs(e.account.sleeves["grid"].pos("ETH").qty + 2.0) < 1e-9 and len(g.st["ETH"]["lots"]) == 2
    assert abs(e.account.sleeves["trend"].pos("BTC").qty + 1.0) < 1e-9
    e._v2_hour()                                       # второй раз не режем
    assert abs(e.account.sleeves["trend"].pos("BTC").qty + 1.0) < 1e-9
    e.account.fill("trend", "SOL", -1.0, e.prices["SOL"], False, "шорт против рынка")
    assert e.account.sleeves["trend"].pos("SOL").qty == 0


def test_turn_shadows_episode_and_settle(tmp_path, monkeypatch):
    from tradebot.crypto.turnshadow import TurnShadows, _branch
    assert _branch(-1.0, [100, 101, 102], 0, "закрыть", 2) < 0
    assert _branch(-1.0, [100, 101, 102], 0, "перевернуть", 2) > _branch(-1.0, [100, 101, 102], 0, "держать", 2)
    monkeypatch.setenv("MARKET_SIDE_GUARD", "off")     # тест теней: шорт против рынка заводим вручную
    monkeypatch.setenv("CODEX_HARD", "off")         # свод законов тоже: позицию против рынка заводим вручную
    e = _v2(tmp_path, monkeypatch)
    down = _bars(1400, step=-0.001)
    for c in e.all_coins:                              # падали, потом все резко растут
        e.seed_history(c, down + _bars(30, start=down[-1].close, step=0.01, t0=T0 + 1400 * 3600))
    e.now = T0 + 1430 * 3600
    e.from_v1 = True                                   # сценарий перехода v1 → v2
    e._v2_migrate()
    e.account.fill("trend", "BTC", -1.0, e.prices["BTC"], False, "шорт")
    ts = TurnShadows(tmp_path)
    msg = ts.tick(e)
    assert msg and "Тень разворота №1" in msg and ts.d["episodes"][0]["dir"] == 1
    assert ts.tick(e) is None or "№2" not in ts.tick(e)          # пауза 12 ч между эпизодами
    for k in range(80):                                # рост продолжается 80 часов
        for c in e.all_coins:
            h = e.hist[c]
            px = h[-1].close * 1.005
            h.append(Bar(h[-1].t + 3600, h[-1].close, px, h[-1].close, px))
        e.now += 3600
        ts.tick(e)
    ep = ts.d["episodes"][0]
    assert ep["status"] == "закрыт" and ep["best0"] == "перевернуть"
    assert ep["res"]["24"]["перевернуть|0"] > ep["res"]["24"]["держать|0"]
    assert (tmp_path / "turn_shadows.csv").exists() and "Тени разворота" in ts.text()


def test_sideways_lends_breakout_share_to_grid(tmp_path, monkeypatch):
    """01.12 решение Станислава: в боковике пробой не входит — его доля торгует в сетке, при тренде возвращается."""
    e = _v2(tmp_path, monkeypatch)
    _seed(e)
    e._v2_hour()
    p = e.prices
    g0 = e.account.sleeves["grid"].equity(p)
    bo0 = e.account.sleeves["breakout"].equity(p)
    e.desk.state = 0
    e._v2_lend()
    assert e.lent == bo0 > 0 and abs(e.account.sleeves["breakout"].equity(p)) < 1e-6
    assert abs(e.account.sleeves["grid"].equity(p) - (g0 + bo0)) < 1e-6
    assert e.to_dict()["lent"] == e.lent
    e.desk.state = 1
    e._v2_lend()
    assert e.lent == 0 and abs(e.account.sleeves["breakout"].equity(p) - bo0) < 1e-6
    assert "вернулась" in e.events[-1]


def test_empty_desk_computes_mid_hour_after_restart(tmp_path, monkeypatch):
    """04.12 запуск после сброса: отдел режима пуст — считает сразу, а не на границе часа (тренд и пробой молчали)."""
    e = _v2(tmp_path, monkeypatch)
    _seed(e, step=-0.002)
    e.now += 20 * 60                                   # служба поднялась в :20
    e._last_hour = int(e.now // 3600)                  # час уже «отмечен»
    monkeypatch.setattr(e, "hour_tick", lambda: False)
    e.end_of_slice(1.0)
    assert e.desk.t is not None and e.desk.state == -1
    assert all(b.desk == -1 for b in e.bots if b.desk is not None)


def test_no_clean_start_after_reset(tmp_path, monkeypatch):
    """04.12 06:56 UTC: после обнуления счёт сразу v2; отдел режима впервые посчитался в середине часа и «чистый
    старт v2» закрыл 20 позиций, открытых уже по v2. Чистый старт — только для состояния v1."""
    e = _v2(tmp_path, monkeypatch)
    _seed(e)
    e.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (e.cfg.state_dir / "state.json").write_text(__import__("json").dumps(e.to_dict()))   # v2, v2_migrated=False
    e2 = _v2(tmp_path, monkeypatch)
    assert e2.load() and not e2.from_v1
    _seed(e2)
    e2.account.sleeves["grid"].pos("ETH").qty = 1.0
    e2.account.sleeves["grid"].pos("ETH").avg = e2.prices["ETH"]
    e2._v2_hour()
    assert e2.v2_migrated and e2.account.sleeves["grid"].pos("ETH").qty == 1.0
    e3 = _v2(tmp_path, monkeypatch)                    # свежий движок без состояния (первый запуск после обнуления)
    _seed(e3)
    e3.account.sleeves["grid"].pos("ETH").qty = 1.0
    e3.account.sleeves["grid"].pos("ETH").avg = e3.prices["ETH"]
    e3._v2_hour()
    assert e3.account.sleeves["grid"].pos("ETH").qty == 1.0
