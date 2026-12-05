"""05.12 фирменная модель Mercury, разбор упущенной прибыли 04–05.12 (BTC −14% за сутки, книга взяла 30% хода).
Сторожа класса «тренд не разгоняется и выходит рано»: стоп пробоя идёт за ценой (люстра) и освобождает риск,
трендовые рукава ведутся по дневной шкале, протокол «сильный тренд → разгон» виден мозгу."""
from tradebot.crypto import factor, pilot, protocols
from tradebot.crypto.market import Bar
from tradebot.crypto.strategies import BreakoutBot


def test_breakout_chandelier_trails_short_and_frees_risk(monkeypatch):
    monkeypatch.setenv("BRK_CHAND_ATR", "3")
    b = BreakoutBot(["SOL"])
    s = b.st["SOL"]
    s.update({"hh2": 70.87, "ll": 50.0, "atr": 1.0})
    assert b.guard_stop("SOL", -1) == 70.87                     # до хода — стоп канала
    for px in (66, 62, 58, 57):                                   # обвал: дно уходит вниз
        b._chand_bar("SOL", -1, Bar(0, px + 0.5, px + 1, px, px + 0.2))
    st = b.guard_stop("SOL", -1)
    assert abs(st - 60.0) < 1e-9                                  # дно 57 + 3 ATR, а не 70,87 канала
    b._chand_bar("SOL", -1, Bar(0, 59, 59.5, 58.5, 59))           # отскок — стоп назад не отпускается
    assert b.guard_stop("SOL", -1) == st


def test_breakout_chandelier_off_keeps_channel(monkeypatch):
    monkeypatch.delenv("BRK_CHAND_ATR", raising=False)
    b = BreakoutBot(["SOL"])
    b.st["SOL"].update({"hh2": 70.87, "ll": 50.0, "atr": 1.0})
    b._chand_bar("SOL", -1, Bar(0, 57, 57.5, 56, 57))
    assert b.guard_stop("SOL", -1) == 70.87


def test_trend_family_managed_on_daily_scale(monkeypatch):
    monkeypatch.setenv("TREND_MGMT_K", "5")
    for base in ("trend", "breakout", "pyramid", "sch_cta15", "cta", "hunt_long"):
        assert pilot.trend_k(base) == 5.0, base
    for base in ("grid", "ladder", "dca", "relval", "sch_pairs"):
        assert pilot.trend_k(base) == 1.0, base
    monkeypatch.setenv("TREND_MGMT_K", "1")
    assert pilot.trend_k("trend") == 1.0


def test_strong_trend_protocol_visible_to_brain(tmp_path, monkeypatch):
    from tests.test_toolkit import _main
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setattr(factor, "strong", lambda eng: -1)
    b = protocols.brief(e)
    assert "сильный тренд" in b and "люстра" in b


# ---- класс «служба судит трендовый рукав по пику незакрытой прибыли» (стоп-кран sch_cta15 04.12 22:18 UTC) ----
class _Sl:
    def __init__(self, capital, realized, unreal):
        self.capital, self.realized, self.fees, self.funding, self.u = capital, realized, 0.0, 0.0, unreal

    def equity(self, prices):
        return self.capital + self.realized + self.u


def test_ddbasis_trend_peak_is_closed_capital(monkeypatch):
    from tradebot.crypto import ddbasis
    monkeypatch.delenv("DD_CLOSED_PEAK", raising=False)
    up = _Sl(2000, 50, 300)                                       # +$300 открытой прибыли в тренде
    assert ddbasis.peak_value("sch_cta15", up, {}) == 2050        # пик — закрытый капитал
    assert ddbasis.peak_value("grid", up, {}) == 2350             # сетка — как было, по переоценке
    down = _Sl(2000, 50, -120)                                    # открытый убыток считается полностью
    assert ddbasis.peak_value("trend", down, {}) == 1930
    monkeypatch.setenv("DD_CLOSED_PEAK", "off")
    assert ddbasis.peak_value("sch_cta15", up, {}) == 2350


def test_crane_does_not_close_trend_on_open_profit_pullback(tmp_path, monkeypatch):
    """Трендовый рукав: +$300 открытой прибыли, откат до +$100 (−8% от пика переоценки) — кран молчит; закрытый
    капитал не потерян. Тот же откат у сетки — кран срабатывает как раньше."""
    from types import SimpleNamespace
    from tradebot.crypto import crane
    monkeypatch.setenv("CRANE_MAIN", "on")
    monkeypatch.delenv("DD_CLOSED_PEAK", raising=False)

    class _Bot:
        def __init__(self, name):
            self.name, self.family, self.closed = name, "", False

        def close_all(self, ctx, why):
            self.closed = True

    for name, expect_closed in (("sch_cta15", False), ("grid", True)):
        sl = _Sl(2500, 0, 300)
        sl.positions = {"BTC": SimpleNamespace(qty=1.0)}
        bot = _Bot(name)
        eng = SimpleNamespace(bots=[bot], account=SimpleNamespace(sleeves={name: sl}), prices={}, now=1.0,
                              bot_paused={}, cfg=SimpleNamespace(state_dir=str(tmp_path)), persist=False,
                              _ctx=lambda: None)
        c = crane.Crane(eng)
        monkeypatch.setattr(c, "exempt", lambda e, b: False)
        monkeypatch.setattr(c, "_den", lambda e, b, pk: pk)
        c.tick(eng)
        sl.u = 30                                                 # откат: −10% от пика переоценки 2800
        c.tick(eng)
        assert bot.closed is expect_closed, name


def test_drawdown_measures_use_common_basis():
    """Класс «пик с незакрытой прибылью»: все мерки просадки рукавов берут пик через ddbasis."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "tradebot" / "crypto"
    for f, needle in (("crane.py", "ddbasis.peak_value"), ("arena.py", "ddbasis.peak_value"), ("hunt.py", "_peak_val"),
                      ("toolkit.py", "ddbasis.peak_value"), ("riskdial.py", "peak_closed")):
        assert needle in (root / f).read_text(encoding="utf-8"), f


# ---- мозг думает о рынке (mind.py) ----
def _bars(closes):
    return [Bar(i * 3600, c, c * 1.002, c * 0.998, c) for i, c in enumerate(closes)]


def test_mind_strength_sees_crash_on_any_coin():
    from tradebot.crypto import mind
    flat = [100.0 + (i % 5) * 0.1 for i in range(300)]
    crash = flat + [100.0 * (1 - 0.003 * i) for i in range(1, 73)]
    d, s = mind.strength(_bars(crash))
    assert d == -1 and s < -1.5
    up = flat + [100.0 * (1 + 0.003 * i) for i in range(1, 73)]
    assert mind.strength(_bars(up))[0] == 1
    assert mind.strength(_bars(flat[:50]))[0] == 0                      # мало истории — без вывода


def test_mind_boosts_trend_sleeves_when_capture_low(monkeypatch):
    from types import SimpleNamespace
    from tradebot.crypto import mind
    monkeypatch.delenv("MIND", raising=False)
    monkeypatch.setattr(factor, "strong", lambda eng: -1)
    flat = [50000.0] * 300
    btc = _bars(flat + [50000 * (1 - 0.006 * i) for i in range(1, 25)])   # −14% за сутки
    tr, gr = SimpleNamespace(name="trend", family="trend"), SimpleNamespace(name="grid", family="")
    rs, cb = SimpleNamespace(name="sch_rally_short", family=""), SimpleNamespace(name="sch_capit_bounce", family="")
    acc = SimpleNamespace(equity=lambda p: 10000.0)
    eng = SimpleNamespace(hist={"BTC": btc}, account=acc, prices={}, bots=[tr, gr, rs, cb], persist=False,
                          brain=SimpleNamespace(day={"одобрено": 5}), now=0)
    eng.mind_st = {"k": 1.0, "thoughts": 0, "eq": [10000.0] * 23}
    ev = mind.think(eng)
    assert tr.mind_k > 1 and gr.mind_k == 0.5                        # капитал перетекает к тренду, сетка ×0,5
    assert rs.mind_k == tr.mind_k and cb.mind_k == 1.0               # шторм: шорт-рукава разгоняются, отскок — нет
    assert "взяла" in ev and "законы" in ev and eng.mind_st["event_t"] == 0
    assert "сетки ×0.5" in mind.text(eng)
    monkeypatch.setattr(factor, "strong", lambda eng: 0)
    mind.think(eng)
    assert tr.mind_k == 1.0 and gr.mind_k == 1.0 and rs.mind_k == 1.0  # тренд ослаб — все ×1


def test_risk_reserve_kept_for_strong_signals(monkeypatch):
    from types import SimpleNamespace
    from tradebot.crypto import riskdial
    monkeypatch.setenv("RISK_RESERVE", "0.3")
    monkeypatch.setattr(riskdial, "_is_main", lambda eng: True)
    monkeypatch.setattr(riskdial, "_bot_obj", lambda eng, b: SimpleNamespace(name=b, family="trend" if b == "trend" else ""))
    monkeypatch.setattr(factor, "strong", lambda eng: -1)
    assert riskdial.reserve_cut(None, "trend", -1)[0] == 0.0          # тренд по ходу сильного спада — весь бюджет
    assert riskdial.reserve_cut(None, "trend", 1)[0] == 0.3           # против хода — без резерва
    assert riskdial.reserve_cut(None, "grid", -1)[0] == 0.3
    monkeypatch.setenv("RISK_RESERVE", "0")
    assert riskdial.reserve_cut(None, "grid", -1)[0] == 0.0


def test_mind_shadow_stops_ladder_when_runup_loses(monkeypatch):
    """Решение > ×1 идёт с тенью: разгон проигрывает ×1 шесть часов подряд — лестница стоит ×1."""
    from types import SimpleNamespace
    from tradebot.crypto import mind
    monkeypatch.setattr(factor, "strong", lambda eng: 1)
    tr = SimpleNamespace(name="trend", family="trend")
    eng = SimpleNamespace(hist={}, account=SimpleNamespace(equity=lambda p: 10000.0), prices={}, bots=[tr],
                          persist=False, brain=SimpleNamespace(day={}), now=0)
    pnl = [0.0]
    monkeypatch.setattr(mind, "_trend_pnl", lambda eng: pnl[0])
    eng.mind_st = {"k": 1.0, "thoughts": 0, "eq": []}
    mind.think(eng)
    assert tr.mind_k > 1
    for _ in range(7):
        pnl[0] -= 50
        mind.think(eng)
    sh = eng.mind_st["sh"]
    assert sh["bad"] >= 6 and sh["with"] < sh["at1"]
    assert tr.mind_k == 1.0 and "тень" in eng.mind_st["why"]


def test_rights_boost_up_to_x2_only_in_learning_mode(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from tradebot.crypto import rights
    monkeypatch.setenv("BRAIN_RIGHTS", "on")
    bot = SimpleNamespace(name="trend")
    eng = SimpleNamespace(bots=[bot], account=SimpleNamespace(sleeves={}), prices={})
    for mode, want in (("off", 1.5), ("on", 2.0)):
        monkeypatch.setenv("LEARNING_MODE", mode)
        r = rights.Rights(tmp_path / mode, persist=False)
        txt = r.grant(eng, {"kind": "boost", "bot": "trend", "val": 3, "why": "сильный тренд, книга берёт мало"}, 0.0)
        assert txt.startswith("✅") and r.items[-1]["val"] == want


def test_core_pyramid_is_created_when_share_set(monkeypatch):
    """Класс «рукав в книге режимов, но не в весах счёта»: каждая доля ядра из regime_book — бот на счёте."""
    from tradebot.crypto import regime_book
    monkeypatch.setenv("CORE_PYRAMID_SHARE_DOWN", "0.2")
    from tradebot.crypto.engine import Engine
    w = Engine._target_weights(type("E", (), {"v2": True, "V2_WEIGHTS": Engine.V2_WEIGHTS})())
    assert w.get("pyramid") == 0.2 and abs(sum(w.values()) - 1) < 1e-9
    assert regime_book.main_weights("down").get("pyramid") == 0.2


def test_pyramid_rising_adds_only_on_protected_profit(monkeypatch):
    from tradebot.crypto.arena import PyramidBot
    monkeypatch.setenv("PYR_ADD_MODE", "up")
    assert PyramidBot.add_k(1, 1, 95.0, 100.0) == (1.0, 95.0, "")            # 1-я доливка — как обычно
    k, stop, how = PyramidBot.add_k(2, 1, 98.0, 101.0)
    assert k == 1.5 and stop == 101.0 and "безубытка" in how                 # 2-я: ×1,5 и стоп на безубыток
    k, stop, _ = PyramidBot.add_k(3, -1, 105.0, 99.0)
    assert k == 2.0 and stop == 99.0                                         # шорт: стоп не выше средней
    monkeypatch.setenv("PYR_ADD_MODE", "down")
    assert PyramidBot.add_k(3, 1, 95.0, 100.0)[0] == 0.25
def test_breakout_chandelier_hourly_atr_and_breakeven_floor(monkeypatch):
    """05.12 сервер: SOL шорт 62,24 → 55,07, стоп 69,24. Люстра считалась в дневных ATR (часовой × √24 ≈ 7) — 55 + 21 > канала,
    стоп не двигался. Теперь люстра в часовых ATR, а после хода ≥ BRK_BE_ATR часовых ATR стоп не хуже безубытка."""
    monkeypatch.setenv("BRK_CHAND_ATR", "3")
    monkeypatch.delenv("BRK_CHAND_SCALE", raising=False)
    b = BreakoutBot(["SOL"])
    s = b.st["SOL"]
    s.update({"hh2": 69.24, "ll": 50.0, "hh": 70, "atr": 0.8})     # часовой ATR SOL
    b._avg = {"SOL": 62.24}
    for px in (60, 58, 56, 55.07):
        b._chand_bar("SOL", -1, Bar(0, px + 0.3, px + 0.5, px, px + 0.1))
    st = b.guard_stop("SOL", -1)
    assert st < 62.24 and abs(st - (55.07 + 2.4)) < 1e-9             # 3 часовых ATR от дна, ниже входа
    # пол безубытка: широкая люстра (k большой) — стоп всё равно не хуже входа после хода ≥2 ATR
    monkeypatch.setenv("BRK_CHAND_ATR", "20")
    b2 = BreakoutBot(["SOL"])
    b2.st["SOL"].update({"hh2": 69.24, "ll": 50.0, "hh": 70, "atr": 0.8})
    b2._avg = {"SOL": 62.24}
    b2._chand_bar("SOL", -1, Bar(0, 56, 56.5, 55.07, 55.5))
    assert abs(b2.guard_stop("SOL", -1) - 62.24 * 0.998) < 1e-9




def test_pyramid_and_neutral_get_share_in_shock(monkeypatch):
    """05.12 07:40 NY сервер после 2b: в режиме «шок» доля relval и пирамиды была 0 (ключей _SHOCK не было) — нейтраль 0,
    разгона нет ровно в обвале. Сторож: при CORE_PYRAMID_SHARE и CORE_NEUTRAL_SHARE_SHOCK обе доли в шоке > 0."""
    from tradebot.crypto import regime_book
    monkeypatch.setenv("CORE_PYRAMID_SHARE", "0.10")
    monkeypatch.setenv("CORE_NEUTRAL_SHARE_SHOCK", "0.10")
    monkeypatch.setenv("CORE_CTA_SHARE", "0.20")
    w = regime_book.main_weights("shock")
    assert w.get("pyramid", 0) > 0 and w.get("relval", 0) > 0, w
    assert abs(sum(w.values()) - 1.0) < 1e-6 or sum(w.values()) <= 1.0 + 1e-6
