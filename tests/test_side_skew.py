"""05.12 сторож «одна ставка»: книга основного в одну сторону — новый вход в ту же сторону режется, противоположный — нет."""
from tradebot.crypto import brain as B


class _Acc:
    def __init__(self):
        self.sleeves = {"grid": 1, "trend": 1}

    def equity(self, p):
        return 10_000.0


class _E:
    def __init__(self):
        self.account = _Acc()
        self.prices = {}


def test_one_side_book_cuts_same_side_only(monkeypatch):
    from tradebot.crypto import pilot
    risk = {("grid", -1): 60.0, ("trend", -1): 30.0, ("grid", 1): 0.0, ("trend", 1): 10.0}
    monkeypatch.setattr(pilot, "open_risk", lambda e, b, side=0: risk.get((b, side), 0.0))
    e = _E()
    assert "перекос книги" in B.side_skew_why(e, "grid", -1.0)        # шорты 90% риска — новый шорт режется
    assert B.side_skew_why(e, "grid", 1.0) == ""                       # лонг выравнивает книгу — без урезания
    assert B.side_skew_why(e, "relval", -1.0) == ""                    # нейтральная корзина не режется
    assert B.side_skew_why(e, "hedge", -1.0) == ""
    monkeypatch.setenv("SIDE_SKEW_MAX", "0")
    assert B.side_skew_why(e, "grid", -1.0) == ""


def test_balanced_book_is_not_cut(monkeypatch):
    from tradebot.crypto import pilot
    risk = {("grid", -1): 50.0, ("trend", 1): 50.0}
    monkeypatch.setattr(pilot, "open_risk", lambda e, b, side=0: risk.get((b, side), 0.0))
    assert B.side_skew_why(_E(), "grid", -1.0) == ""


def test_settings_keep_diversification_on():
    from pathlib import Path
    s = Path(__file__).resolve().parents[1].joinpath("config/settings.env").read_text(encoding="utf-8")
    import re
    val = {k: float(v) for k, v in re.findall(r"^(CORE_NEUTRAL_SHARE_\w+)=([\d.]+)", s, re.M)}
    # диверсификация включена: нейтраль ≥10% в росте и падении (05.12 H6 — 20%); ноль или удаление строки — красный
    assert "SIDE_SKEW_MAX=0.6" in s and val.get("CORE_NEUTRAL_SHARE_DOWN", 0) >= 0.10 \
        and val.get("CORE_NEUTRAL_SHARE_UP", 0) >= 0.10


def test_strong_market_allows_more_skew(monkeypatch):
    from tradebot.crypto import factor, pilot
    risk = {("grid", -1): 70.0, ("trend", 1): 30.0}
    monkeypatch.setattr(pilot, "open_risk", lambda e, b, side=0: risk.get((b, side), 0.0))
    monkeypatch.setattr(factor, "strong", lambda e: 0)
    assert "перекос книги" in B.side_skew_why(_E(), "grid", -1.0)      # 70% шортов в обычном рынке — ×0,5
    monkeypatch.setattr(factor, "strong", lambda e: -1)
    assert B.side_skew_why(_E(), "grid", -1.0) == ""                    # обвал BTC — шорты до 80% без урезания
