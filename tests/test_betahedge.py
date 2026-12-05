"""04.12 бета-хедж книги (Станислав «да»): книга −27% беты к BTC упиралась в VaR −3% дня на 30% валовой. Хедж держит
чистую бету в коридоре, VaR книги падает, законы не меняются. Сторожа: хедж только против беты книги, уменьшает
VaR счёта, у хеджа есть стоп, без беты вне коридора — хеджа нет."""
import pytest
from tradebot.crypto import betahedge, riskdial
from tradebot.crypto.charter import capsule_of
from tradebot.crypto.strategies import Bar
from tests.test_toolkit import _main


def _eng(tmp_path, monkeypatch):
    monkeypatch.setenv("BETA_HEDGE", "on")
    monkeypatch.setenv("RISK_CORE_MODE", "var")
    e = _main(tmp_path, monkeypatch)
    hb = next(b for b in e.bots if b.name == "hedge")
    e.account.sleeves["hedge"].capital = max(e.account.sleeves["hedge"].capital, 500.0)
    return e, hb


def _short_book(e, usd=2500.0):
    px = e.prices
    gate, e.account.gate = e.account.gate, None
    for b, c in (("breakout", e.cfg.coins[0]), ("sch_cta_trend", e.cfg.coins[3]), ("grid", e.cfg.coins[4])):
        e.account.fill(b, c, -usd / 3 / px[c], px[c], True, "тест")
    e.account.gate = gate


def _tick(e, hb, minutes=16):
    p = e.prices["BTC"]
    t = int(e.now) + minutes * 60
    hb.on_bar("BTC", Bar(t, p, p, p, p), e._ctx("hedge", "BTC"))
    e.now = t


def test_hedge_sleeve_exists_only_when_on(tmp_path, monkeypatch):
    e = _main(tmp_path, monkeypatch)
    assert "hedge" not in e.account.sleeves                  # по умолчанию выключен: книга как была
    e2, hb = _eng(tmp_path / "x", monkeypatch)
    assert capsule_of("hedge") == "insurance"  # вне предела 50% на капсулу


def test_hedge_goes_against_book_beta_and_lowers_var(tmp_path, monkeypatch):
    e, hb = _eng(tmp_path, monkeypatch)
    _short_book(e)
    b0, eq = betahedge.book_beta(e)
    assert b0 < -betahedge.band() * eq
    v0, _ = riskdial.var_risk(e)
    _tick(e, hb)
    q = e.account.sleeves["hedge"].pos("BTC").qty
    assert q > 0, "хедж шортовой книги — лонг BTC"
    b1, _ = betahedge.book_beta(e, skip="")
    assert abs(b1) < abs(b0) and b1 <= 0                      # бета ближе к нулю, знак не перевернулся
    v1, _ = riskdial.var_risk(e)
    assert v1 < v0, (v0, v1)                                  # VaR счёта ниже — место другим капсулам
    st = hb.st["BTC"].get("stop")
    assert st and st < e.prices["BTC"]                        # золотое правило: у хеджа стоп


def test_hedge_removed_when_book_back_in_band(tmp_path, monkeypatch):
    e, hb = _eng(tmp_path, monkeypatch)
    _short_book(e)
    _tick(e, hb)
    assert e.account.sleeves["hedge"].pos("BTC").qty > 0
    gate, e.account.gate = e.account.gate, None
    for b in ("breakout", "sch_cta_trend", "grid"):
        for c, p in list(e.account.sleeves[b].positions.items()):
            if p.qty:
                e.account.close(b, c, e.prices[c], "тест")
    e.account.gate = gate
    _tick(e, hb)
    assert not e.account.sleeves["hedge"].pos("BTC").qty     # книга без беты — хеджа нет, он ничего не добавляет


def test_hedge_never_adds_beta(tmp_path, monkeypatch):
    e, hb = _eng(tmp_path, monkeypatch)
    h, _ = betahedge.target(e)
    assert h == 0.0                                           # пустая книга — хеджа нет
    _short_book(e)
    h, _ = betahedge.target(e)
    b, _ = betahedge.book_beta(e)
    assert h * b < 0 and abs(h) <= abs(b)


def test_after_stop_rearm_is_condition_not_timer():
    """Единая модель (правило №7): после стопа хедж ждёт не 4 ч, а возврата беты книги в коридор."""
    from tradebot.crypto import betahedge, pauses
    b = betahedge.BetaHedgeBot()
    b.rearm = False
    d = b.to_dict()
    b2 = betahedge.BetaHedgeBot()
    b2.load(d)
    assert b2.rearm is False and pauses.after_stop_s() <= 60


def test_hedge_off_by_default_and_in_settings(monkeypatch):
    """05.12 ИИ-критик PR 496: хедж входил мимо мозга, риск сделки в шоке >1% счёта, лонг BTC против шорта рукавов.
    До починки (размер от риска ≤1%, вход через мозг, без встречной позиции) он выключен: по умолчанию и в settings.env."""
    from pathlib import Path
    from tradebot.crypto import betahedge
    monkeypatch.delenv("BETA_HEDGE", raising=False)
    assert not betahedge.on() and betahedge.share() == 0.0
    env = (Path(__file__).resolve().parents[1] / "config" / "settings.env").read_text(encoding="utf-8")
    assert "\nBETA_HEDGE=on\n" in env and "\nRISK_PAIR_JOINT=on\n" in env   # 05.12 починено — включено в settings


def test_hedge_size_from_risk_and_no_opposite_position(tmp_path, monkeypatch):
    """Критик 05.12: (1) риск хеджа до своего стопа ≤ BETA_HEDGE_RISK счёта (в шоке широкий стоп — хедж меньше, закон
    сделки ≤1% не задевается); (2) хедж не встаёт встречно к позиции рукава на той же монете — берёт ETH."""
    e, hb = _eng(tmp_path, monkeypatch)
    px = e.prices
    gate, e.account.gate = e.account.gate, None
    for b, c in (("breakout", e.cfg.coins[0]), ("grid", e.cfg.coins[4]), ("trend", e.cfg.coins[1])):
        e.account.fill(b, c, -2000 / px[c], px[c], True, "тест")
    e.account.fill("sch_cta_trend", "BTC", -200 / px["BTC"], px["BTC"], True, "тест")   # шорт BTC у рукава
    e.account.gate = gate
    _tick(e, hb)
    sl = e.account.sleeves["hedge"]
    assert not sl.pos("BTC").qty                                   # встречно к шорту BTC не встаёт
    q = sl.pos("ETH").qty
    assert q > 0
    stop = hb.st["ETH"]["stop"]
    risk = q * (sl.pos("ETH").avg - stop)
    eq = e.account.equity(px)
    assert risk <= betahedge._f("BETA_HEDGE_RISK", 0.005, 0, 0.01) * eq * 1.01, (risk, eq)


def test_strategy_entry_against_hedge_takes_coin_not_conflict(tmp_path, monkeypatch):
    """05.12 единая модель, «один владелец»: хедж держит лонг BTC, стратегия ядра входит в шорт BTC — мозг не режет
    её «конфликтом», а хедж уступает монету (закрывается), встречных позиций на счёте нет."""
    e, hb = _eng(tmp_path, monkeypatch)
    px = e.prices["BTC"]
    gate, e.account.gate = e.account.gate, None
    e.account.fill("hedge", "BTC", 300 / px, px, True, "тест")
    e.account.gate = gate
    from tradebot.crypto import regime_book
    monkeypatch.setattr(regime_book, "refuse", lambda *a, **k: "")      # книга режимов и план — не предмет теста
    approved, verdict, why = e.brain._check_open("grid", "BTC", -200 / px, px, False, True)
    assert not e.account.sleeves["hedge"].pos("BTC").qty, (verdict, why)
    assert "конфликт" not in why


def test_bounce_test_caps_corridor_even_in_strong_trend(monkeypatch):
    """05.12 протокол «одна ставка»: BTC +10% против книги — не больше 2% счёта, коридор ×2 в сильном тренде урезан."""
    from types import SimpleNamespace
    from tradebot.crypto import betahedge, factor
    monkeypatch.setenv("BETA_HEDGE", "on")
    monkeypatch.setenv("BETA_HEDGE_BAND", "0.15")
    monkeypatch.setattr(betahedge, "book_beta", lambda eng: (-3_000.0, 10_000.0))       # бета −30% счёта
    monkeypatch.setattr(factor, "_btc", lambda eng: ("strong", -1))                    # сильное падение в сторону книги
    monkeypatch.setattr(factor, "strong", lambda eng: 0)                                # тренд не подтверждён mind/factor
    h, why = betahedge.target(SimpleNamespace())
    assert h == pytest.approx(1_000.0) and "±20%" in why                               # коридор 30% → 20% (2% / 10%)
    # 05.12 «сильный тренд → разгон»: подтверждённый сильный тренд в сторону книги — тест отскока = дневной закон 3%
    monkeypatch.setattr(factor, "strong", lambda eng: -1)
    monkeypatch.setattr(betahedge, "book_beta", lambda eng: (-4_000.0, 10_000.0))
    h, why = betahedge.target(SimpleNamespace())
    assert h == pytest.approx(1_000.0) and "±30%" in why


def test_hedge_finds_free_high_beta_coin_on_reversal_up():
    """Разворот вверх, а BTC/ETH/SOL/BNB заняты шортами рукавов — хедж (лонг) встаёт на запасную монету, не встречно."""
    from types import SimpleNamespace
    from tradebot.crypto import betahedge
    short = SimpleNamespace(qty=-1.0)
    sl = SimpleNamespace(positions={c: short for c in ("BTC", "ETH", "SOL", "BNB")})
    eng = SimpleNamespace(prices={c: 1.0 for c in ("BTC", "ETH", "SOL", "BNB", "DOGE", "NEAR")},
                          account=SimpleNamespace(sleeves={"trend": sl}))
    assert betahedge.hedge_coin(eng, +1) == "DOGE"
    assert betahedge.hedge_coin(eng, -1) == "BTC"
