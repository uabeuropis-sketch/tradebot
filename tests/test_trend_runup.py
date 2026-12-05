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
    acc = SimpleNamespace(equity=lambda p: 10000.0)
    eng = SimpleNamespace(hist={"BTC": btc}, account=acc, prices={}, bots=[tr, gr], persist=False,
                          brain=SimpleNamespace(day={"одобрено": 5}), now=0)
    eng.mind_st = {"k": 1.0, "thoughts": 0, "eq": [10000.0] * 23}
    ev = mind.think(eng)
    assert tr.mind_k > 1 and gr.mind_k == 1.0
    assert "взяла" in ev and "законы" in ev
    monkeypatch.setattr(factor, "strong", lambda eng: 0)
    mind.think(eng)
    assert tr.mind_k == 1.0                                          # тренд ослаб — обычный размер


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
