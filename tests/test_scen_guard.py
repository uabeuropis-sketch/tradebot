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
def test_t3_skip_env(tmp_path, monkeypatch):
    """Р-18 (03.12): CODEX_T3_SKIP снимает закон Т-3 только у названных семей (двойник T3), по умолчанию закон на месте."""
    from tradebot.crypto import codex, decide as dc
    from tradebot.crypto import twins
    assert twins.VARIANTS["T3"][1]["env"]["CODEX_T3_SKIP"] == "trend,breakout"
    e = _eng(tmp_path, monkeypatch)
    seen = []
    monkeypatch.setattr(dc, "decide", lambda ctx: seen.append(ctx["cap_half"]) or {"mult": 1.0, "choice": dc.FULL, "text": "x"})
    monkeypatch.setattr(dc, "quality", lambda text: [])
    monkeypatch.setattr(codex, "run_atr", lambda bars: 9.0)
    c = next(x for x in e.prices if x != "BTC")
    e.brain._decide("trend", c, 1.0, e.prices[c], 1.0, "одобрено", "", None, None, None, True)
    monkeypatch.setenv("CODEX_T3_SKIP", "trend,breakout")
    e.brain._decide("trend", c, 1.0, e.prices[c], 1.0, "одобрено", "", None, None, None, True)
    e.brain._decide("grid", c, 1.0, e.prices[c], 1.0, "одобрено", "", None, None, None, True)
    assert seen[0].startswith("Т-3") and seen[1] == "" and seen[2].startswith("Т-3")


def test_soft_cut_does_not_skip_laws(tmp_path, monkeypatch):
    """04.12: Р-17 раньше возвращал «вдвое» досрочно — заявка шла мимо дневного стопа и других законов."""
    e = _eng(tmp_path, monkeypatch)
    _risk(e, -0.03)
    c = next(x for x in e.prices if x != "BTC")
    eq = e.account.equity(e.prices)
    e.day_start_equity = eq / 0.5                       # за день −50% — дневной лимит мозга точно исчерпан
    q, verdict, why = e.brain._check_open("grid", c, 50 / e.prices[c], e.prices[c], False, maker=True)
    assert q == 0 and verdict == "отклонено" and "дневной лимит" in why


def test_cuts_do_not_multiply(tmp_path, monkeypatch):
    """04.12: Р-17 ×0,5 и решение мозга ×0,5 не дают ×0,25 — работает одно самое сильное, не ниже ×0,5."""
    e = _eng(tmp_path, monkeypatch)
    _risk(e, -0.03)
    c = next(x for x in e.prices if x != "BTC")
    q0 = 50 / e.prices[c]
    e.brain._check_open("grid", c, q0, e.prices[c], False, maker=True)
    assert abs(e.brain._hard_q - q0) < 1e-9
    q, why = e.brain._cut_floor(q0 * 0.25, "урезано", "решение мозга; ранее: Р-17")
    assert abs(q - q0 * 0.5) < 1e-9 and "не перемножаются" in why
    assert e.brain._cut_floor(0.0, "отклонено", "закон")[0] == 0.0
    monkeypatch.setenv("CUT_FLOOR", "0")
    assert abs(e.brain._cut_floor(q0 * 0.25, "урезано", "x")[0] - q0 * 0.25) < 1e-12


def test_ladder_twin_weight(monkeypatch):
    """Р-21 (03.12): двойник L10 даёт лесенке ≈10% в падении."""
    from tradebot.crypto import regime_book, twins
    env = twins.VARIANTS["L10"][1]["env"]
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CORE_CTA_SHARE", "0")
    w = regime_book.main_weights("down")
    assert 0.08 < w["ladder"] < 0.12
