"""Р-17 (03.12): худшие 5% сценариев портфеля хуже −2,5% счёта — новые входы основного вдвое, с гистерезисом до −2%."""
from types import SimpleNamespace

from tradebot.crypto import drills


def _eng(tmp, monkeypatch):
    monkeypatch.setenv("MAIN_STRATEGY", "v2")
    e = drills._engine(tmp, step=0.0)
    e.brain._btc_side = lambda coin: (0, "")
    return e


def _risk(e, worst):
    e.riskoffice = SimpleNamespace(scen={"основной": {"portfolio": {"n": 10, "worst": worst}}})


def test_guard_hysteresis(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    assert e.brain.scen_guard() is None                 # риск-офиса ещё нет — не мешаем
    _risk(e, -0.01)
    assert e.brain.scen_guard() is None
    _risk(e, -0.0297)
    assert "Р-17" in e.brain.scen_guard()
    _risk(e, -0.022)                                    # между −2% и −2,5% — держим половину
    assert e.brain.scen_guard()
    _risk(e, -0.019)
    assert e.brain.scen_guard() is None
    _risk(e, -0.022)                                    # снизу вверх через −2,2% не включается
    assert e.brain.scen_guard() is None
    monkeypatch.setenv("SCEN_GUARD", "off")
    _risk(e, -0.05)
    assert e.brain.scen_guard() is None


def test_check_open_halves_main_entry(tmp_path, monkeypatch):
    e = _eng(tmp_path, monkeypatch)
    _risk(e, -0.03)
    c = next(x for x in e.prices if x != "BTC")
    q0 = 50 / e.prices[c]
    q, verdict, why = e.brain._check_open("grid", c, q0, e.prices[c], False, maker=True)
    assert verdict == "урезано" and "Р-17" in why and abs(q - q0 * 0.5) < 1e-9


def test_brain_decision_keeps_earlier_cut(tmp_path, monkeypatch):
    """03.12: «решение мозга» дописывает прежнюю причину урезания, а не затирает её (иначе Р-17 не виден в журнале)."""
    from tradebot.crypto import decide as dc
    e = _eng(tmp_path, monkeypatch)
    monkeypatch.setattr(dc, "decide", lambda ctx: {"mult": 0.5, "choice": dc.HALF, "text": "выбрал «войти половиной»: довод"})
    monkeypatch.setattr(dc, "quality", lambda text: [])
    monkeypatch.setattr(e.brain, "_cut_allowed", lambda src, mult: True)
    c = next(x for x in e.prices if x != "BTC")
    q, verdict, why, _ = e.brain._decide("grid", c, 1.0, e.prices[c], 0.5, "урезано", "риск-офис (Р-17): тест",
                                        None, None, None, True)
    assert verdict == "урезано" and abs(q - 0.25) < 1e-9
    assert why.startswith("решение мозга") and "ранее: риск-офис (Р-17)" in why
