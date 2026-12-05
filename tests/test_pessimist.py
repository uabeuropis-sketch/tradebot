"""Пессимист (04.12): встречная проверка каждого входа, лог вето и оценка «сберёг или стоил»."""
from types import SimpleNamespace as NS

from tradebot.crypto import pessimist as P
from tradebot.crypto.market import Bar


def _eng(tmp_path, bars, now, loss=0):
    return NS(now=now, hist={"SOL": bars}, loss_run={"trend": loss}, persist=True, cfg=NS(state_dir=tmp_path))


class _Brain:
    def __init__(self, side=0, h=24):
        self.side, self.h = side, h

    def _breadth(self):
        return self.side, "BTC и 70% монет вниз"

    @property
    def _breadth_cache(self):
        return (self.h, self.side, "BTC и 70% монет против")


def _rise(n=24, t0=0):
    return [Bar(t0 + i * 3600, 100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(n)]


def test_clean_entry_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("PESSIMIST", "on")
    e = _eng(tmp_path, _rise(), 24 * 3600)
    q, why = P.check(e, _Brain(), "trend", "SOL", -1.0, 110.0, None)   # шорт в середине хода, без доводов
    assert q == -1.0 and why == ""


def test_late_cuts_and_owned_factors_not_doubled(tmp_path, monkeypatch):
    """Единая модель: «против рынка», «событие», «серия» — у своих владельцев (мозг, календарь, надзор), пессимист их
    второй раз не режет; свой довод «поздно» — ×0,75."""
    monkeypatch.setenv("PESSIMIST", "on")
    e = _eng(tmp_path, _rise(), 24 * 3600, loss=4)
    q, why = P.check(e, _Brain(side=-1), "trend", "SOL", 1.0, 124.0, None)   # лонг у вершины, рынок вниз, серия 4
    assert q == 0.75 and "поздно" in why and "против рынка" not in why and "серия" not in why
    assert (tmp_path / P.LOG).exists()


def test_three_objections_skip_and_avg_in_loss(tmp_path, monkeypatch):
    monkeypatch.setenv("PESSIMIST", "on")
    e = _eng(tmp_path, _rise(), 24 * 3600, loss=3)
    pos = NS(qty=1.0, avg=130.0)
    q, why = P.check(e, _Brain(), "trend", "SOL", 1.0, 124.0, pos)    # поздно + доливка в минус (вес 2)
    assert q == 0 and "пропуск входа" in why and "доливка в минус" in why
    q2, _ = P.check(e, _Brain(), "grid_sol", "SOL", 1.0, 110.0, pos)  # сетке доливка в минус разрешена
    assert q2 != 0


def test_shadow_logs_only(tmp_path, monkeypatch):
    monkeypatch.setenv("PESSIMIST", "shadow")
    e = _eng(tmp_path, _rise(), 24 * 3600)
    q, why = P.check(e, _Brain(side=-1), "trend", "SOL", 1.0, 124.0, None)
    assert q == 1.0 and why == "" and (tmp_path / P.LOG).exists()


def test_score_saved_and_cost(tmp_path, monkeypatch):
    monkeypatch.setenv("PESSIMIST", "on")
    bars = _rise(48)
    e = _eng(tmp_path, bars[:24], 24 * 3600)
    P.check(e, _Brain(), "trend", "SOL", -1.0, 100.0, None)            # шорт у дна суточного хода — поздно; цена потом росла
    e.now, e.hist = 40 * 3600, {"SOL": bars}
    s = P.score(e)
    assert s["n"] == 1 and s["saved_usd"] > 0 and s["net_usd"] > 0
    assert "Пессимист:" in P.text(s) and (tmp_path / P.SUM).exists()


def test_off(monkeypatch):
    monkeypatch.setenv("PESSIMIST", "off")
    assert P.check(NS(), _Brain(), "x", "SOL", 1.0, 1.0, None) == (1.0, "")


def test_father_mutes_costly_objection(tmp_path, monkeypatch):
    monkeypatch.setenv("PESSIMIST", "on")
    e = _eng(tmp_path, _rise(), 24 * 3600)
    e._pess_score = {"by": {"поздно": {"n": 25, "net_usd": -40.0}}}
    q, why = P.check(e, _Brain(), "trend", "SOL", 1.0, 124.0, None)
    assert q == 1.0 and why == ""


def test_auto_is_shadow_until_proven(tmp_path, monkeypatch):
    monkeypatch.setenv("PESSIMIST", "auto")
    e = _eng(tmp_path, _rise(), 24 * 3600)
    assert P.check(e, _Brain(side=-1), "trend", "SOL", 1.0, 124.0, None) == (1.0, "")   # тень: пишет, не режет
    e._pess_score = {"n": 25, "net_usd": 30.0, "by": {}}
    q, why = P.check(e, _Brain(side=-1), "trend", "SOL", 1.0, 124.0, None)
    assert q == 0.75 and "пессимист" in why


def test_one_bet_objection(tmp_path, monkeypatch):
    """04.12: открытый риск счёта ≥60% в сторону входа — довод «одна ставка»."""
    monkeypatch.setenv("PESSIMIST", "on")
    from tradebot.crypto.paper import Position
    pos = {f"C{i}": Position(qty=-1.0, avg=100.0) for i in range(5)}
    sl = NS(positions=pos)
    e = _eng(tmp_path, _rise(), 24 * 3600)
    e.account = NS(sleeves={"trend": sl}, prices={})
    assert P.one_bet(e, -1) == 1.0 and P.one_bet(e, 1) == 0.0
    obj = P.objections(e, _Brain(), "trend", "SOL", -1, 110.0, None)
    assert any(w.startswith("одна ставка") for w, _ in obj)
