"""04.12 карточка Станислава «2%, мерить риском» (П-036): загрузка — доля риск-бюджета в работе, как у фондов."""
import json

from tradebot.crypto import drills, pilot, utilization


def test_empty_account_uses_no_risk(tmp_path, monkeypatch):
    monkeypatch.setenv("UTIL_MEASURE", "risk")
    e = drills._engine(tmp_path, persist=False)
    used, budget = utilization.risk_budget(e)
    assert used == 0 and budget > 0
    assert utilization.load(e) == 0.0


def test_load_is_open_risk_over_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("UTIL_MEASURE", "risk")
    e = drills._engine(tmp_path, persist=False)
    monkeypatch.setattr(pilot, "open_risk", lambda eng, b, side=0: 10.0)
    used, budget = utilization.risk_budget(e)
    assert used == 10.0 * len(e.account.sleeves)
    assert abs(utilization.load(e) - max(used / budget, 0.0)) < 1e-12
    utilization.snapshot(e, tmp_path)
    u = json.loads((tmp_path / "utilization.json").read_text())
    assert u["measure"] == "risk" and abs(u["use"] - used / budget) < 1e-4
    assert "риск-бюджета" in utilization.line(tmp_path, "основной")


def test_gross_measure_still_available(tmp_path, monkeypatch):
    monkeypatch.setenv("UTIL_MEASURE", "gross")
    e = drills._engine(tmp_path, persist=False)
    utilization.snapshot(e, tmp_path)
    u = json.loads((tmp_path / "utilization.json").read_text())
    assert u["measure"] == "gross" and u["use"] == u["gross1"]
    assert utilization.use_of({"gross1": 0.3}) == 0.3          # старый снимок без «use»


def test_breakeven_stop_does_not_zero_risk(tmp_path, monkeypatch):
    """Стоп в безубытке: риск до стопа 0, но позиция в рынке — мерка берёт объём × мин. расстояние стопа."""
    monkeypatch.setenv("UTIL_MEASURE", "risk")
    e = drills._engine(tmp_path, persist=False)
    b = next(iter(e.account.sleeves))
    coin = next(c for c in e.prices)
    px = e.prices[coin]
    sl = e.account.sleeves[b]
    sl.positions[coin] = type(sl.pos(coin))(qty=10.0, avg=px)
    monkeypatch.setattr(pilot, "open_risk", lambda eng, bb, side=0: 0.0)
    monkeypatch.setattr(pilot, "gold_floor", lambda eng, c, bot=None: 0.02 * px)
    used, _ = utilization.risk_budget(e)
    assert abs(used - 10.0 * 0.02 * px) < 1e-9


def test_low_since_kept_across_measure_change(tmp_path, monkeypatch):
    """Простой не пропадает из отчётов при смене мерки: пустой счёт низкий по обеим."""
    e = drills._engine(tmp_path, persist=False)
    (tmp_path / "utilization.json").write_text(json.dumps({"low_since": 1.0, "gross1": 0.0}))
    monkeypatch.setenv("UTIL_MEASURE", "risk")
    utilization.snapshot(e, tmp_path)
    u = json.loads((tmp_path / "utilization.json").read_text())
    assert u["low_since"] == 1.0


def test_combine_never_pushes_to_leverage_and_survives_zero_budget():
    assert utilization._combine(10, 0, 0.3) == 0.3              # бюджет не посчитался — доллары, не 0%
    assert utilization._combine(10, 100, 0.95) == 0.1           # 05.12 карточка: норма — риск-бюджет, доллары справочно
    assert utilization._combine(90, 100, 0.2) == 0.9            # широкие стопы: 90% риск-бюджета


def test_exposure_four_numbers(tmp_path, monkeypatch):
    """04.12 рамки A: экспозиция, чистая, залог (объём / плечо) и риск до стопов — в снимке и в строке отчёта."""
    e = drills._engine(tmp_path, persist=False)
    names = list(e.account.sleeves)
    coins = list(e.prices)
    eq = e.account.equity(e.prices)
    a, b = e.account.sleeves[names[0]], e.account.sleeves[names[1]]
    a.positions[coins[0]] = type(a.pos(coins[0]))(qty=eq * 0.6 / e.prices[coins[0]], avg=e.prices[coins[0]])
    b.positions[coins[1]] = type(b.pos(coins[1]))(qty=-eq * 0.2 / e.prices[coins[1]], avg=e.prices[coins[1]])
    monkeypatch.setattr(pilot, "open_risk", lambda eng, bb, side=0: 0.0)
    eq = e.account.equity(e.prices)
    x = utilization.exposure(e, risk_usd=0.01 * eq)
    assert abs(x["gross_pct"] - 0.8) < 0.01 and abs(x["net_pct"] - 0.4) < 0.01
    assert abs(x["margin_pct"] - 0.8 / max(1.0, e.mult)) < 0.01 and abs(x["risk_pct"] - 0.01) < 1e-4
    utilization.snapshot(e, tmp_path)
    assert "залог" in utilization.line(tmp_path, "основной")
