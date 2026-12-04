"""03.12 Г-2/Г-3: широкий режим (больше голосов), точность «прогноз → факт», размер от уверенности режима."""
from types import SimpleNamespace as NS

from tradebot.crypto import regime_book, regime_desk
from tradebot.crypto.regime_desk import RegimeDesk


def bars(closes, t0=0):
    return [NS(t=t0 + i * 3600, open=c, high=c * 1.002, low=c * 0.998, close=c) for i, c in enumerate(closes)]


def test_vol_vote_follows_big_day():
    calm = [100 + (i % 2) * 0.1 for i in range(260)]
    assert regime_desk.vol_vote(bars(calm)) == 0
    wild = calm[:-24] + [100 - i * 0.8 + (i % 2) * 0.6 for i in range(24)]
    assert regime_desk.vol_vote(bars(wild)) == -1


def test_deriv_votes_and_missing():
    v, oi = regime_desk.deriv_votes(None, 1000, 0.01, None)
    assert all(x is None for x in v.values()) and oi == 0
    ext = {"t": 1000, "dvol": {"BTC": {"dvol": 60, "dvol_24h_ago": 50}},
           "hl": {"BTC": {"funding_1h": 0.0001, "oi_usd": 110}, "ETH": {"funding_1h": 0.0001, "oi_usd": 0}}}
    v, oi = regime_desk.deriv_votes(ext, 1000, -0.02, 100)
    assert v["DVOL опционов"] == -1 and v["фандинг толпы"] == -1 and v["открытый интерес"] == -1
    assert v["потоки ETF"] is None and v["ликвидации"] is None and oi == 110
    v, _ = regime_desk.deriv_votes(ext, 1000 + 4 * 3600, -0.02, 100)   # снимок старше 3 ч — без данных
    assert v["фандинг толпы"] is None


def test_desk_tracks_base_and_ext_and_accuracy(monkeypatch):
    monkeypatch.delenv("DESK_VOTES", raising=False)
    up = [100 * 1.001 ** i for i in range(900)]
    h = bars(up)
    d = RegimeDesk(confirm=2)
    for k in range(760, 900):
        d.update({"BTC": h[:k]}, ["BTC"])
    assert d.state == 1 and d.alt_state == 1                      # рост: оба режима согласны
    ok, n = d.accuracy("base")
    assert n > 48 and ok == n                                      # BTC через сутки выше — всё верно
    assert d.conf_mult() == 1.0 and "широкий" in d.conf_text()
    assert "Широкий режим" in d.text()
    d2 = RegimeDesk()
    d2.load(d.to_dict())
    assert d2.accuracy("ext") == d.accuracy("ext") and isinstance(d2.track[0], tuple)


def test_conf_mult_cuts_when_wrong(monkeypatch):
    d = RegimeDesk()
    # режим «рост» 7 суток, а BTC каждый день ниже — точность 0
    d.track = [(i * 3600, 1, 1, 100 * 0.999 ** i) for i in range(200)]
    assert d.accuracy()[1] >= 48 and d.conf_mult() == 0.5


def test_conf_shift_keeps_cap_and_sum():
    w = {"grid": 0.13, "trend": 0.45, "breakout": 0.27, "cta": 0.15}
    o = regime_book.conf_shift(w, 0.5)
    assert abs(sum(o.values()) - 1) < 1e-9
    assert o["grid"] <= 0.5 + 1e-9 and max(o.values()) <= 0.5 + 1e-9
    assert o["trend"] < w["trend"] and o["breakout"] < w["breakout"]
    assert regime_book.conf_shift(w, 1.0) == w
    assert regime_book.conf_shift({"trend": 1.0}, 0.5) == {"trend": 1.0}   # некому отдать — без изменений


def test_confidence_modes(monkeypatch):
    d = RegimeDesk()
    d.track = [(i * 3600, 1, 1, 100 * 0.999 ** i) for i in range(200)]
    e = NS(arena_names=None, desk=d, v2=True)
    monkeypatch.setattr(regime_book, "desk_of", lambda _e: d)
    w = {"grid": 0.4, "trend": 0.45, "breakout": 0.15}
    monkeypatch.setenv("REGIME_CONF", "shadow")
    assert regime_book.confidence(w, e) == w and e.conf_would == 0.5
    monkeypatch.setenv("REGIME_CONF", "on")
    assert regime_book.confidence(w, e)["trend"] < 0.45
    monkeypatch.setenv("REGIME_CONF", "off")
    assert regime_book.confidence(w, e) == w
    monkeypatch.setenv("REGIME_CONF", "on")
    assert regime_book.confidence(w, NS(arena_names=set(), desk=d)) == w   # арена — свои доли


def test_shock_ends_by_calm_not_timer():
    """04.12 «паузы недопустимы»: шок кончается, когда рынок успокоился, а не ровно через 24 ч."""
    calm = [100 + (i % 2) * 0.1 for i in range(700)]
    crash = [100 * (1 - 0.01 * (i + 1)) for i in range(10)]          # −10% за 10 ч → шок
    after = [crash[-1] + (i % 2) * 0.05 for i in range(30)]          # тишина
    d = RegimeDesk()
    h = bars(calm + crash)
    d.update({"BTC": h}, ["BTC"])
    assert d.shock_until > d.t                                        # шок включился
    end = None
    for k in range(1, len(after) + 1):
        d.update({"BTC": bars(calm + crash + after[:k])}, ["BTC"])
        if d.shock_until <= d.t:
            end = k
            break
    assert end is not None and end < 24                               # снялся по тишине раньше суток
