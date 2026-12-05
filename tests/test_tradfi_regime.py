"""04.12 сторож класса «режим крипты утекает в TradFi»: золото, нефть, валюта и индексы берут сторону по СВОЕМУ
рынку, а не по отделу режима крипты (desk), повороту рынка (mkt_override), рейтингу силы против альтов, плану мозга
и мандатам книги режимов. Любой новый бот, который читает desk/mkt_override в on_hour/on_bar, защищён движком."""
from types import SimpleNamespace

from tradebot.crypto import regime_book, strategies, tradfi
from tradebot.crypto.market import Bar

T0 = 1_700_000_000


def _trend(n, up=True, base=100.0):
    k = 0.0004 if up else -0.0004
    return [Bar(T0 + i * 3600, *(lambda p: (p, p * 1.001, p * 0.999, p))(base * (1 + k) ** i)) for i in range(n)]


def _eng(tmp_path):
    from test_crypto import cfg
    from tradebot.crypto.engine import Engine
    return Engine(cfg(tmp_path), persist=False)


class Spy:
    """Бот-шпион: записывает, какой режим он видит по каждой монете в момент вызова."""
    name = "spy"

    def __init__(self):
        self.desk, self.mkt_override, self.seen, self.coins, self.st = -1, -1, {}, ["BTC", "XAU"], {}

    def on_hour(self, coin, hist, ctx):
        self.seen[coin] = (self.desk, self.mkt_override)

    on_bar = on_hour


def test_own_regime_by_own_price():
    tradfi._OWN.clear()
    assert tradfi.own_regime("XAU", _trend(700, up=True)) == 1
    assert tradfi.own_regime("XAG", _trend(700, up=False)) == -1
    assert tradfi.own_regime("CL", _trend(50)) == 0               # мало истории — боковик, не чужая сторона
    assert tradfi.own_key("XAU", _trend(700)) == "up"


def test_engine_gives_tradfi_its_own_regime_and_restores(tmp_path):
    e = _eng(tmp_path)
    e.hist["XAU"], e.hist["BTC"] = _trend(700, up=True), _trend(700, up=False)
    spy = Spy()
    for m in ("on_hour", "on_bar"):
        spy.seen.clear()
        e._safe(spy, m, "XAU", e.hist["XAU"] if m == "on_hour" else e.hist["XAU"][-1])
        e._safe(spy, m, "BTC", e.hist["BTC"] if m == "on_hour" else e.hist["BTC"][-1])
        assert spy.seen["XAU"] == (1, 0)          # золото растёт — его режим «рост», поворот крипты не виден
        assert spy.seen["BTC"] == (-1, -1)        # крипта видит отдел режима как раньше
        assert (spy.desk, spy.mkt_override) == (-1, -1)   # после вызова всё возвращено


def test_restored_even_if_bot_crashes(tmp_path):
    e = _eng(tmp_path)
    e.hist["XAU"] = _trend(700)

    class Boom(Spy):
        def on_hour(self, coin, hist, ctx):
            raise RuntimeError("x")
    b = Boom()
    e._safe(b, "on_hour", "XAU", e.hist["XAU"])
    assert (b.desk, b.mkt_override) == (-1, -1)


def test_ladder_on_rising_gold_is_not_short_when_crypto_falls(tmp_path):
    e = _eng(tmp_path)
    h = _trend(1500, up=True)
    e.hist["XAU"] = h
    lb = strategies.LadderBot(["XAU", "SOL", "ETH"])
    lb.mkt_override = -1                          # крипта «повернула вниз»
    e._safe(lb, "on_hour", "XAU", h)
    assert lb.st["XAU"]["dir"] == 1 and lb.mkt_override == -1


def test_neutral_rank_only_within_own_market():
    rs = {"XAU": -0.01, "XAG": 0.02, "SOL": 0.30, "ETH": 0.25, "EURUSD": 0.0}
    assert set(strategies._same_market(rs, list(rs), "XAU")) == {"XAU", "XAG"}
    assert set(strategies._same_market(rs, list(rs), "SOL")) == {"SOL", "ETH"}


def test_regime_book_per_coin(monkeypatch):
    desk = SimpleNamespace(t=1, state=-1, shock_until=0)
    e = SimpleNamespace(desk=desk, now=2, hist={"XAU": _trend(700, up=True)})
    assert regime_book.regime(e) == "down"
    assert regime_book.regime_for(e, "BTC") == "down"
    assert regime_book.regime_for(e, "XAU") == "up"           # у золота свой рынок
    assert regime_book.regime_for(e, None) == "down"


def test_main_account_shock_extras_keep_crypto_gate():
    """На основном TradFi — запасные сетки в шоке крипты: допуск по режиму крипты (как было), сторона — своя."""
    desk = SimpleNamespace(t=1, state=-1, shock_until=0)
    e = SimpleNamespace(desk=desk, now=2, hist={"XAU": _trend(700)}, arena_names=None, v2=True)
    assert regime_book.regime_for(e, "XAU") == "down"


def test_arena_tradfi_entry_refused_when_base_market_closed(monkeypatch):
    import datetime as dt
    from zoneinfo import ZoneInfo
    sat = dt.datetime(2026, 12, 5, 12, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
    desk = SimpleNamespace(t=1, state=1, shock_until=0)
    e = SimpleNamespace(desk=desk, now=sat, hist={"XAU": _trend(700)}, arena_names={}, bots=[])
    monkeypatch.setenv("REGIME_BOOK", "on")
    why = regime_book.refuse(e, "grid", "XAU", 1.0)
    assert "закрыт" in why
    assert regime_book.refuse(e, "grid", "XAU", 0.0) == ""          # без заявки (проверка бота) — не режем


def test_arena_fx_grid_step_from_atr(tmp_path):
    """05.12: сетка 2% на валюте простаивала — шаг от часового ATR валюты, только на арене и только валюта."""
    e = _eng(tmp_path)
    h = [Bar(T0 + i * 3600, 1.08, 1.0806, 1.0794, 1.08) for i in range(100)]      # ATR ≈ 0,11%
    e.hist["EURUSD"], e.hist["XAU"] = h, h
    g = strategies.GridBot(["EURUSD", "XAU"], step=0.02)
    e._own_market(g, "EURUSD")
    assert not (g.__dict__.get("coin_step") or {})          # основной счёт — шаг бота
    e.arena_names = {}
    e._own_market(g, "EURUSD")
    e._own_market(g, "XAU")                                    # металл — не по умолчанию
    st = g.coin_step
    assert "XAU" not in st and 0.0015 <= st["EURUSD"] < 0.005 and g.step_of("EURUSD") == st["EURUSD"]
    assert g.step_of("XAU") == 0.02


def _main_e(ts, state=-1, shock=0):
    cta = SimpleNamespace(name="cta", family="trend")
    grid = SimpleNamespace(name="grid", family="grid")
    desk = SimpleNamespace(t=1, state=state, shock_until=shock)
    return SimpleNamespace(desk=desk, now=ts, hist={"USDJPY": _trend(700, up=True), "XAU": _trend(700)},
                           arena_names=None, v2=True, bots=[cta, grid], events=[])


def test_main_core_tradfi_follows_own_market_hours_and_plan(monkeypatch):
    """05.12 класс «правила TradFi только для арены»: PR 542 поставил TradFi в CTA ядра основного, а проверки своего
    рынка были за `not _is_main` — в субботу 15:13 UTC CTA открыл USDJPY при закрытом межбанке, а шорты EURUSD/GBPUSD
    резал план мозга крипты («шок: только по ходу BTC»). На основном TradFi стратегий (не запасных сеток шока)
    судится по своему рынку: часы базовой биржи, свой режим, без плана крипты."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    monkeypatch.setenv("REGIME_BOOK", "on")
    sat = dt.datetime(2026, 12, 5, 10, 13, tzinfo=ZoneInfo("America/New_York")).timestamp()
    assert "закрыт" in regime_book.refuse(_main_e(sat), "cta", "USDJPY", 1.0)
    tue = dt.datetime(2026, 12, 8, 10, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
    e = _main_e(tue)
    monkeypatch.setattr(regime_book, "plan_of", lambda e_: {"bots": {"cta": {"on": True, "sides": [-1], "coins": []}}})
    why = regime_book.refuse(e, "cta", "USDJPY", 1.0)
    assert "план мозга" not in why and "закрыт" not in why, why
    # запасная сетка шока на основном — по-прежнему по режиму крипты (как было)
    assert regime_book._tf_own_market(e, "grid") is False and regime_book._tf_own_market(e, "cta") is True
