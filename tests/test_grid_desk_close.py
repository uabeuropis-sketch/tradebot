"""03.12: лоты сетки против режима рынка закрываются (как у пробоя), чтобы не держать тренд «встречными»."""
from tradebot.crypto import drills


def _setup(tmp_path, desk):
    e = drills._engine(tmp_path, persist=True)
    g = next(b for b in e.bots if b.name == "grid")
    g.desk = desk
    coin = next(c for c in g.coins if c in e.prices and e.hist.get(c))
    px = e.prices[coin]
    e.account.fill("grid", coin, 10 / px, px, True, "тест: лот сетки")
    return e, g, coin


def test_long_lots_closed_when_market_falls(tmp_path, monkeypatch):
    monkeypatch.setenv("GRID_DESK_CLOSE", "on")   # включается настройкой после «да» Станислава
    e, g, coin = _setup(tmp_path, -1)
    assert e.account.sleeves["grid"].pos(coin).qty > 0
    g.on_hour(coin, e.hist[coin], e._ctx("grid", coin))
    assert e.account.sleeves["grid"].pos(coin).qty == 0
    assert g.st[coin]["want"] == -1 and g.st[coin].get("lots", []) == []


def test_lots_kept_in_range_and_by_flag(tmp_path, monkeypatch):
    e, g, coin = _setup(tmp_path, 0)
    g.on_hour(coin, e.hist[coin], e._ctx("grid", coin))
    assert e.account.sleeves["grid"].pos(coin).qty > 0             # боковик — сетка держит лоты
    g.desk = -1
    monkeypatch.setenv("GRID_DESK_CLOSE", "off")
    g.on_hour(coin, e.hist[coin], e._ctx("grid", coin))
    assert e.account.sleeves["grid"].pos(coin).qty > 0


def test_restart_restores_regime_to_bots(tmp_path, monkeypatch):
    """03.12: после перезапуска сервера боты до часа слушали «боковик» — лонги сетки против падения не закрывались."""
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = drills._engine(tmp_path, persist=True)
    if not e.v2:
        return
    e.desk.t, e.desk.state = e.now - 3600, -1
    e.save()
    from tradebot.crypto.engine import Engine
    e2 = Engine(e.cfg, persist=True)
    assert e2.load()
    assert e2.desk.state == -1
    assert all(b.desk == -1 for b in e2.bots if b.desk is not None)
    assert any(b.name == "grid" for b in e2.bots if b.desk is not None)
