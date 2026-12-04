"""04.12 Т-822: выход по смене режима — сразу после пересчёта отдела режима, а не в следующем часе монеты."""
from tradebot.crypto import drills
from tradebot.crypto.strategies import BreakoutBot, GridBot, LadderBot, TrendBot


def _eng(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    monkeypatch.setenv("GRID_DESK_CLOSE", "on")
    e = drills._engine(tmp_path)
    e.v2 = True
    e.desk.state = -1
    return e


def _long(e, b, c):
    p = e.account.sleeves[b.name].pos(c)
    p.qty, p.avg = 100.0 / e.prices[c], e.prices[c]       # позиция «до смены режима» (капитал рукава не важен)
    return p


def test_sweep_closes_against_regime_for_every_rule_family(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    fams = [b for b in e.bots if isinstance(b, (BreakoutBot, GridBot, LadderBot)) and b.desk is not None
            and not getattr(b, "side", 0)]
    assert fams, "в ядре v2 нет ботов с правилом «против режима — закрыть»"
    held = {}
    for b in fams:
        c = next(x for x in b.coins if x in e.prices)
        held[b.name] = (c, _long(e, b, c))
    e._desk_sweep()
    for name, (c, p) in held.items():
        assert p.qty == 0, f"{name}: лонг против режима «падение» остался до следующего часа монеты"


def test_sweep_keeps_with_regime_trend_and_switch(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    g = next(b for b in e.bots if isinstance(b, GridBot) and b.desk is not None)
    c = next(x for x in g.coins if x in e.prices)
    sp = e.account.sleeves[g.name].pos(c)
    sp.qty, sp.avg = -100.0 / e.prices[c], e.prices[c]    # шорт по режиму
    tr = next((b for b in e.bots if isinstance(b, TrendBot)), None)
    tp = _long(e, tr, next(x for x in tr.coins if x in e.prices)) if tr else None
    e._desk_sweep()
    assert e.account.sleeves[g.name].pos(c).qty < 0                 # по режиму — не трогаем
    if tp is not None:
        assert tp.qty > 0                                          # у тренда свой выход (EMA 4ч), не этот
    monkeypatch.setenv("DESK_SWEEP", "off")
    p = _long(e, g, next(x for x in g.coins if x in e.prices and x != c))
    e._desk_sweep()
    assert p.qty > 0
    e.desk.state = 0                                                # боковик — направления нет, не закрываем
    monkeypatch.setenv("DESK_SWEEP", "on")
    e._desk_sweep()
    assert p.qty > 0
