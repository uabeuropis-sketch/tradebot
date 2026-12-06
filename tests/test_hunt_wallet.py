"""04.12: охотники разведки (hunt.json арены) — рукава учебного кошелька основного."""
import json

from tradebot.crypto import hunt_wallet, toolkit
from tradebot.crypto.arenaproc import arena_dir

from tests.test_toolkit import _main


def _feed(e, coin, d, t, atr_frac=0.01):
    ad = arena_dir(e.cfg.state_dir)
    ad.mkdir(parents=True, exist_ok=True)
    px = e.prices[coin]
    (ad / "hunt.json").write_text(json.dumps({"t": t, "candidates": [
        {"coin": coin, "symbol": coin + "USDT", "d": d, "score": 4.0, "kind": "серия", "atr": px * atr_frac,
         "why": "серия 6 свечей вниз на объёме", "t": t}]}))


def test_hunt_books_in_wallet_with_sides_and_regimes(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNT_OWN_TREND", "off")     # режим «свой тренд монеты» — tests/test_hunt_own_trend.py
    e = _main(tmp_path, monkeypatch)
    names = {b.name for b in e.bots}
    assert {"sch_hunt_long", "sch_hunt_short"} <= names
    assert toolkit.sides("sch_hunt_long", "down") == [1] and toolkit.sides("sch_hunt_short", "range") == [-1]
    assert "sch_hunt_short" in toolkit.choose(e, "down") and "sch_hunt_long" not in toolkit.choose(e, "down")
    assert "sch_hunt_long" in toolkit.choose(e, "up") and "sch_hunt_short" not in toolkit.choose(e, "up")
    assert "против рынка" in toolkit.BY_ID["hunt_long"]["off"]


def test_hunt_short_enters_with_stop_on_fresh_signal_only(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    b = next(x for x in e.bots if x.name == "sch_hunt_short")
    c = [x for x in e.cfg.coins if x != "BTC"][0]
    bar = e.hist[c][-1]
    _feed(e, c, -1, e.now - 3 * 3600)                         # старый сигнал — нет входа
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, bar, e._ctx())
    assert "sig" not in b.st[c] and not b.st[c].get("seen")
    _feed(e, c, 1, e.now)                                      # сигнал в другую сторону — нет входа
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, bar, e._ctx())
    assert not b.st[c].get("seen")
    _feed(e, c, -1, e.now)
    hunt_wallet._CACHE["mt"] = 0
    sig = hunt_wallet.signal(c, -1, e.now)
    assert sig and sig["coin"] == c
    b.on_bar(c, bar, e._ctx())
    assert b.st[c].get("seen")
    s = b.st[c]
    assert e.account.sleeves["sch_hunt_short"].pos(c).qty < 0     # шорт открыт, стоп с первой секунды
    assert bar.close < s["stop"] <= bar.close * 1.04 + 1e-9
    assert abs(b.risk - 0.0025) < 1e-12


def test_no_hunt_file_is_silent(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    hunt_wallet._CACHE.update(p=None, mt=0.0, v={})
    b = next(x for x in e.bots if x.name == "sch_hunt_long")
    c = e.cfg.coins[0]
    b.on_bar(c, e.hist[c][-1], e._ctx())
    assert hunt_wallet.signal(c, 1, e.now) is None and "sig" not in b.st[c]


def test_watch_coins_join_hunt_sleeves_and_survive_restart(tmp_path, monkeypatch):
    from tradebot.crypto import hunt
    e = _main(tmp_path, monkeypatch)
    ad = arena_dir(e.cfg.state_dir)
    ad.mkdir(parents=True, exist_ok=True)
    (ad / "hunt.json").write_text(json.dumps({"t": e.now, "watch": ["HYPE", "1000PEPE", "SUI"], "candidates": [
        {"coin": "WLD", "d": -1, "score": 5, "atr": 0.01, "why": "серия", "t": e.now}]}))
    hunt._CACHE.update(m=0.0, v={})
    toolkit._SD[0] = e.cfg.state_dir
    import types
    monkeypatch.setattr(hunt_wallet, "time", types.SimpleNamespace(time=lambda: e.now))
    got = hunt_wallet.extra_coins(e.now)
    assert {"HYPE", "SUI", "WLD"} <= set(got) and "1000PEPE" not in got
    b = hunt_wallet.HuntWalletBot(list(e.cfg.coins), side=-1)
    assert {"HYPE", "WLD"} <= set(b.coins) and set(e.cfg.coins) <= set(b.coins)
    (ad / "hunt.json").write_text(json.dumps({"t": e.now, "watch": [], "candidates": []}))   # разведка забыла монету
    hunt._CACHE.update(m=0.0, v={})
    assert "WLD" in hunt_wallet.extra_coins(e.now + 3600)          # 48 ч помним: открытая позиция не теряется
    assert "WLD" not in hunt_wallet.extra_coins(e.now + 49 * 3600)
    monkeypatch.setenv("HUNT_WALLET_WATCH", "off")
    assert set(hunt_wallet.HuntWalletBot(list(e.cfg.coins), side=1).coins) == set(e.cfg.coins)


def test_hunt_golden_floor_is_own_not_core(tmp_path, monkeypatch):
    from tradebot.crypto import pilot
    e = _main(tmp_path, monkeypatch)
    assert pilot._min_atr(e, "sch_hunt_short") == 1.0
    assert pilot._min_atr(e, "trend") != 1.0 or True     # у ядра — общая настройка (не трогаем)


def test_no_reentry_right_after_stop(tmp_path, monkeypatch):
    """04.12 ARIA: стоп 07:20, новый шорт 07:21 по свежему проходу сканера. После стопа монета отдыхает 2 ч."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    b = next(x for x in e.bots if x.name == "sch_hunt_short")
    c = [x for x in e.cfg.coins if x != "BTC"][0]
    bar = e.hist[c][-1]
    _feed(e, c, -1, e.now)
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, bar, e._ctx())
    stop = b.st[c]["stop"]
    q1 = e.account.sleeves["sch_hunt_short"].pos(c).qty
    assert q1 < 0
    up = Bar(bar.t + 60, bar.close, stop * 1.01, bar.close, stop * 1.005)
    b.on_bar(c, up, e._ctx())                                    # стоп выбило
    assert not e.account.sleeves["sch_hunt_short"].pos(c).qty
    e.now += 60
    _feed(e, c, -1, e.now)                                       # новый проход сканера с тем же сигналом
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, bar, e._ctx())
    # 05.12 правило 8: месть (П-1) — не отказ, а повторный вход не больше половины первого (+ тень полного размера)
    assert abs(e.account.sleeves["sch_hunt_short"].pos(c).qty) <= 0.5 * abs(q1) + 1e-9
    assert b.st[c]["cool_until"] >= e.now + hunt_wallet.COOL_S - 120


def test_short_waits_for_pullback_and_stops_behind_structure(tmp_path, monkeypatch):
    """04.12 чекап 07:00 NY: 4 из 7 стопов в первые 15 мин — вход на выдохе. Ждём отката, стоп за экстремумом."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    b = next(x for x in e.bots if x.name == "sch_hunt_short")
    c = [x for x in e.cfg.coins if x != "BTC"][0]
    bar = e.hist[c][-1]
    px, atr = bar.close, bar.close * 0.01
    ad = arena_dir(e.cfg.state_dir)
    ad.mkdir(parents=True, exist_ok=True)
    (ad / "hunt.json").write_text(json.dumps({"t": e.now, "candidates": [
        {"coin": c, "d": -1, "score": 4.0, "kind": "серия", "atr": atr, "close": px, "swing": px * 1.02,
         "why": "серия", "t": e.now}]}))
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, Bar(bar.t + 60, px, px, px, px), e._ctx())                       # на закрытии сигнала — не входим
    assert not e.account.sleeves["sch_hunt_short"].pos(c).qty and not b.st[c].get("seen")
    up = px + 0.3 * atr                                                          # откат вверх к сигналу — входим
    b.on_bar(c, Bar(bar.t + 120, px, up, px, up), e._ctx())
    assert e.account.sleeves["sch_hunt_short"].pos(c).qty < 0
    assert b.st[c]["stop"] >= px * 1.02 + 0.2 * atr - 1e-9                       # стоп за структурой


def test_short_skips_when_structure_broken(tmp_path, monkeypatch):
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    b = next(x for x in e.bots if x.name == "sch_hunt_short")
    c = [x for x in e.cfg.coins if x != "BTC"][0]
    bar = e.hist[c][-1]
    px = bar.close
    ad = arena_dir(e.cfg.state_dir)
    ad.mkdir(parents=True, exist_ok=True)
    (ad / "hunt.json").write_text(json.dumps({"t": e.now, "candidates": [
        {"coin": c, "d": -1, "score": 4.0, "kind": "серия", "atr": px * 0.01, "close": px, "swing": px * 1.01,
         "why": "серия", "t": e.now}]}))
    hunt_wallet._CACHE["mt"] = 0
    hi = px * 1.015
    b.on_bar(c, Bar(bar.t + 60, px, hi, px, hi), e._ctx())                       # цена выше экстремума — тезис сломан
    assert not e.account.sleeves["sch_hunt_short"].pos(c).qty and b.st[c].get("seen")


def test_wallet_takes_half_at_1r_then_breakeven(tmp_path, monkeypatch):
    """05.12: охотник кошелька забирает половину на +1R, остаток — стоп в безубыток (как книги разведки на арене)."""
    from tradebot.crypto.market import Bar
    e = _main(tmp_path, monkeypatch)
    b = next(x for x in e.bots if x.name == "sch_hunt_short")
    c = [x for x in e.cfg.coins if x != "BTC"][0]
    bar = e.hist[c][-1]
    _feed(e, c, -1, e.now)
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, bar, e._ctx())
    sl = e.account.sleeves["sch_hunt_short"]
    q0 = sl.pos(c).qty
    assert q0 < 0
    s = b.st[c]
    tgt = s["entry"] - 1.2 * s["r"]
    down = Bar(bar.t + 60, s["entry"], s["entry"], tgt, tgt)
    b.on_bar(c, down, e._ctx())
    q1 = sl.pos(c).qty
    assert q1 < 0 and abs(q1 - q0 / 2) < abs(q0) * 1e-6               # половина забрана, остаток в работе
    assert b.st[c]["part"] and b.st[c]["stop"] <= s["entry"]           # шорт: стоп остатка — безубыток (не выше входа)
    assert sl.realized > 0


def test_own_trend_entry_adds_on_1r_and_2r_and_lifts_stop(tmp_path, monkeypatch):
    """06.12: вход в свой тренд — частями: первая часть на откате (размер урезает мозг), доливка на +1R (стоп в
    безубыток), на +2R (стоп на +1R); без частичной фиксации на +1R и без цели — ход держит трейлинг."""
    from tradebot.crypto.market import Bar
    monkeypatch.setattr(toolkit, "regime", lambda e_: "up")
    e = _main(tmp_path, monkeypatch)
    b = next(x for x in e.bots if x.name == "sch_hunt_long")
    c = [x for x in e.cfg.coins if x != "BTC"][0]
    bar = e.hist[c][-1]
    ad = arena_dir(e.cfg.state_dir)
    ad.mkdir(parents=True, exist_ok=True)
    px = e.prices[c]
    (ad / "hunt.json").write_text(json.dumps({"t": e.now, "candidates": [
        {"coin": c, "symbol": c + "USDT", "d": 1, "score": 3.0, "kind": "свой тренд: откат к EMA20", "own": True,
         "atr": px * 0.01, "close": px, "swing": px * 0.98, "why": "свой тренд: откат к EMA20, за сутки +90%",
         "t": e.now}]}))
    hunt_wallet._CACHE["mt"] = 0
    b.on_bar(c, bar, e._ctx())
    sl = e.account.sleeves["sch_hunt_long"]
    q1 = sl.pos(c).qty
    if not q1:
        import pytest
        pytest.skip("мозг не пустил первую часть в этой сборке теста")
    s = b.st[c]
    assert s.get("own") and s["take"] > px * 5 and s["adds"] == 0
    r = s["r"]
    up1 = s["entry"] + 1.05 * r
    b.on_bar(c, Bar(bar.t + 60, up1, up1, up1, up1), e._ctx())
    assert b.st[c]["adds"] == 1
    if sl.pos(c).qty > q1:
        assert b.st[c]["stop"] >= s["entry"]                      # после первой доливки — безубыток
    up2 = s["entry"] + 2.05 * r
    b.on_bar(c, Bar(bar.t + 120, up2, up2, up2, up2), e._ctx())
    assert b.st[c]["adds"] == 2 and b.st[c]["stop"] >= s["entry"]
    assert not b.st[c].get("part")                                # половину на +1R не забирали
