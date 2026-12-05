"""05.12: лонг-охотник кошелька в падении и шоке — только монеты со своим сильным трендом вверх, ×0,5 с тенью.
CKB +90%, STRK, ALGO росли на падающем BTC, а рукав sch_hunt_long стоял с капиталом 0 «не для режима» — их не взял
никто. Сторож: рукав выбирается в падении, если есть такие монеты; монету без своего тренда не берёт; размер ×0,5."""
from tradebot.crypto import toolkit
from tradebot.crypto.market import Bar
from tradebot.crypto.paper import Sleeve

from tests.test_toolkit import _main


def _up(t_end, n=400, step=0.004, px=1.0):
    out = []
    for i in range(n):
        px *= 1 + step + (0.002 if i % 2 else -0.002)
        out.append(Bar(t_end - (n - 1 - i) * 3600, px, px * 1.001, px * 0.999, px))
    return out


def _flat(t_end, n=400):
    return [Bar(t_end - (n - 1 - i) * 3600, 1.0, 1.001, 0.999, 1.0 + (i % 2) * 0.001) for i in range(n)]


def _setup(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    monkeypatch.setattr(toolkit, "regime", lambda e_: "down")
    alts = [c for c in e.cfg.coins if c != "BTC"]
    strong, weak = alts[0], alts[1]
    e.hist[strong], e.hist[weak] = _up(e.now), _flat(e.now)
    e.prices[strong], e.prices[weak] = e.hist[strong][-1].close, e.hist[weak][-1].close
    e.__dict__.pop("_ts_memo", None)
    return e, strong, weak


def test_hunt_long_chosen_in_down_only_with_own_trend_coins(tmp_path, monkeypatch):
    e, strong, _ = _setup(tmp_path, monkeypatch)
    ch = toolkit.choose(e, "down")
    assert "sch_hunt_long" in ch and strong in ch["sch_hunt_long"]
    assert toolkit.refuse(e, "sch_hunt_long", 1.0) == ""            # режим не запрещает — монету решает мозг
    monkeypatch.setenv("HUNT_OWN_TREND", "off")
    assert "sch_hunt_long" not in toolkit.choose(e, "down")
    assert "не для режима" in toolkit.refuse(e, "sch_hunt_long", 1.0)


def test_brain_takes_own_trend_coin_half_and_skips_others(tmp_path, monkeypatch):
    e, strong, weak = _setup(tmp_path, monkeypatch)
    e.account.sleeves["sch_hunt_long"] = Sleeve(1000.0)
    px = e.prices[weak]
    q, verdict, why = e.brain._check_open("sch_hunt_long", weak, 10.0 / px, px, False, maker=True)
    assert q == 0 and "своим сильным трендом" in why
    px = e.prices[strong]
    ask = 20.0 / px
    q, verdict, why = e.brain._check_open("sch_hunt_long", strong, ask, px, False, maker=True)
    assert 0 < q <= ask * 0.5 + 1e-12, (q, verdict, why)
