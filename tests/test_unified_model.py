"""Единая модель торговли (04.12, docs/TRADING_MODEL_RU.md): у каждого фактора один владелец, урезания не
перемножаются, наклоны долей — один распределитель с общим коридором."""
from tradebot.crypto import pessimist, regime_book


def test_tilts_share_one_corridor():
    base = {"grid": 0.4, "trend": 0.4, "cta": 0.2, "sch_x": 0.1}
    # booktilt ×1,5, отборщик ×1,25, право мозга ×2 подряд дали бы тренду ×3,75 — общий коридор ×0,5…×1,5
    out = {"grid": 0.1, "trend": 0.85, "cta": 0.05, "sch_x": 0.1}
    w = regime_book.clamp_tilt(base, out)
    core = {b: v for b, v in w.items() if not b.startswith("sch_")}
    assert abs(sum(core.values()) - 1.0) < 1e-9
    for b in core:
        assert base[b] * regime_book.TILT_MIN - 1e-9 <= w[b] <= min(base[b] * regime_book.TILT_MAX, 0.5) + 1e-9
    assert w["sch_x"] == 0.1


def test_tilt_inside_corridor_untouched_and_book_base_kept():
    base = {"grid": 0.6, "ladder": 0.4}
    assert regime_book.clamp_tilt(base, dict(base)) == base       # доля книги (даже 60%) пределом не режется
    out = {"grid": 0.55, "ladder": 0.45}
    assert regime_book.clamp_tilt(base, out) == out


def test_mandate_zero_stays_zero():
    base = {"grid": 0.5, "trend": 0.5}
    out = {"grid": 1.0, "trend": 0.0}                             # мандат (книга/отбор) дал 0 — предел не воскрешает
    assert regime_book.clamp_tilt(base, out)["trend"] == 0.0


def test_pessimist_has_no_owned_objections():
    import inspect
    src = inspect.getsource(pessimist.objections)
    for owned in ('"против рынка', '"событие', '"серия'):
        assert owned not in src, f"довод {owned} принадлежит другому владельцу"


def test_shock_lot_and_crane_take_the_stricter_not_product(tmp_path, monkeypatch):
    """Лот сетки в шоке ×0,5 и стоп-кран ×0,5 — два края одного списка: итог ×0,5, а не ×0,25."""
    import pytest
    from test_crane import main_engine
    monkeypatch.setenv("PESSIMIST", "off")
    e = main_engine(tmp_path)
    monkeypatch.setattr(regime_book, "shock_lot", lambda e_, b: 0.5 if b == "grid" else 1.0)
    monkeypatch.setattr(e.crane, "mult", lambda b: 0.5 if b == "grid" else 1.0)
    px = e.prices["SOL"]
    q, verdict, why = e.brain._check_open("grid", "SOL", 40 / px, px, False)
    assert verdict == "урезано" and q == pytest.approx(20 / px, rel=0.02)
    q2 = e.brain.review("grid", "SOL", 40 / px, px, True, "тест")
    assert q2 == pytest.approx(20 / px, rel=0.02)


def test_hedge_sleeve_outside_tilt_corridor():
    base = {"grid": 0.45, "trend": 0.45, "hedge": 0.05}
    out = {"grid": 0.1, "trend": 0.8, "hedge": 0.2}
    assert regime_book.clamp_tilt(base, out)["hedge"] == 0.2


def test_crane_half_never_drops_below_min_ticket(tmp_path, monkeypatch):
    """05.12 вызов №672: кран ×0,5 на маленькой заявке сетки ($8 → $4 < $5) давал «нет места» — пауза вместо ×0,5.
    Теперь заявка урезается до минимального тикета; без крана как было; CRANE_MIN_TICKET=off — прежний отказ."""
    import pytest
    from test_crane import main_engine
    from tradebot.crypto.brain import MIN_ORDER_USD
    monkeypatch.setenv("PESSIMIST", "off")
    e = main_engine(tmp_path)
    monkeypatch.setattr(e.crane, "mult", lambda b: 0.5 if b == "grid" else 1.0)
    px = e.prices["SOL"]
    q, verdict, why = e.brain._check_open("grid", "SOL", 8 / px, px, False)
    assert verdict == "урезано" and q == pytest.approx(MIN_ORDER_USD / px, rel=0.02), why
    monkeypatch.setenv("CRANE_MIN_TICKET", "off")
    q, verdict, why = e.brain._check_open("grid", "SOL", 8 / px, px, False)
    assert verdict == "отклонено" and "кран" in why
