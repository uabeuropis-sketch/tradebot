"""05.12 режим обучения на демо (LEARNING_MODE, «да» Станислава 08:29 UTC): расширяет законы демо и НИКОГДА не
включается на живых деньгах; стопы, аварийный стоп, ликвидация ≥3× и −20% им не трогаются."""
import pytest

from tradebot.crypto import learning, riskdial


@pytest.mark.parametrize("k,v", [("ALPACA_PAPER", "false"), ("CRYPTO_MODE", "live"), ("LIVE_TRADING_CONFIRMED", "yes")])
def test_learning_mode_never_on_live(monkeypatch, k, v):
    monkeypatch.setenv("LEARNING_MODE", "on")
    monkeypatch.setenv(k, v)
    assert not learning.on()
    assert learning.day_law(0.03) == 0.03 and learning.trade_k() == 1.0
    assert learning.capsule_share(0.5, True) == 0.5


def test_learning_mode_demo_limits(monkeypatch):
    for k in ("ALPACA_PAPER", "CRYPTO_MODE", "LIVE_TRADING_CONFIRMED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LEARNING_MODE", "on")
    assert learning.on()
    assert learning.day_law(0.03) == 0.10 and learning.trade_k() == 1.5
    assert learning.capsule_share(0.5, True) == 0.9 and learning.capsule_share(0.5, False) == 0.5
    assert learning.capsule_share(0.5, True, spread=False) == 0.6     # не разложено или без хеджа — 60% («да» 08:29)
    monkeypatch.setenv("LEARN_DAY_LAW", "0.5")                     # потолок кода: день не хуже −10%
    assert learning.day_law(0.03) == 0.10
    assert learning.day_size_k(-0.04) == 1.0 and learning.day_size_k(-0.05) == 0.5 and learning.day_size_k(-0.08) == 0.25
    monkeypatch.setenv("LEARN_TRADE_K", "9")
    assert learning.trade_k() == 2.0
    monkeypatch.setenv("LEARNING_MODE", "off")
    assert learning.day_law(0.03) == 0.03


def test_untouched_laws_are_not_read_through_learning():
    """Стоп у каждой позиции, ликвидация ≥3× дальше стопа и −20% от пика не читают режим обучения."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "tradebot" / "crypto"
    for f in ("pilot.py",):
        src = (root / f).read_text(encoding="utf-8")
        g = src[src.index("def _golden"):src.index("def _golden") + 3000]
        assert "learning" not in g
    assert riskdial.DAY_LAW == 0.03 and riskdial.BOOK_SHARE_MAX == 0.5   # базовые числа в коде не меняются


def test_protected_positions_do_not_count_in_strategy_share(monkeypatch):
    from types import SimpleNamespace
    from tradebot.crypto import pilot
    pos = {"BTC": SimpleNamespace(qty=-1.0, avg=48000.0), "ETH": SimpleNamespace(qty=-10.0, avg=1500.0)}
    eng = SimpleNamespace(prices={"BTC": 42000.0, "ETH": 1400.0},
                          account=SimpleNamespace(sleeves={"trend": SimpleNamespace(positions=pos)}))
    monkeypatch.setattr(riskdial, "_bot_obj", lambda e, b: SimpleNamespace(name=b))
    # шорт BTC: стоп 46 000 ниже входа 48 000 — прибыль защищена; ETH: стоп 1 550 выше входа — риск открыт
    monkeypatch.setattr(pilot, "protective_stop", lambda e, b, c, q, a: ({"BTC": 46000.0, "ETH": 1550.0}[c], ""))
    assert abs(riskdial.protected_share(eng, {"trend"}) - 42000 / (42000 + 14000)) < 1e-9
    # сторож аудитора: позиция без стопа считается всегда
    monkeypatch.setattr(pilot, "protective_stop", lambda e, b, c, q, a: (None, ""))
    assert riskdial.protected_share(eng, {"trend"}) == 0.0


def test_ninety_percent_only_when_idea_spread_and_hedged(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("BETA_HEDGE", "on")
    one = {"BTC": SimpleNamespace(qty=-1.0, avg=1.0)}
    five = {c: SimpleNamespace(qty=-1.0, avg=1.0) for c in ("BTC", "ETH", "SOL", "XRP", "DOGE")}
    px = {c: 100.0 for c in five}
    px["XRP"] = 100.0
    hedge = {"hedge": SimpleNamespace(positions={"XRP": SimpleNamespace(qty=1.0, avg=1.0)})}
    for pos, extra, want in ((one, hedge, False), (five, {}, False), (five, hedge, True)):
        eng = SimpleNamespace(prices=px, account=SimpleNamespace(sleeves={"trend": SimpleNamespace(positions=pos),
                                                                          **extra}))
        assert riskdial.spread_ok(eng, {"trend"}) is want             # флаг без хеджа в деньгах — 60%
    monkeypatch.setenv("BETA_HEDGE", "off")
    assert riskdial.spread_ok(eng, {"trend"}) is False


def test_worst_day_stress_sees_crash_correlation():
    """Слабое место 4: худшие сутки истории на текущей книге — связи монет как в обвал, а не как в обычный день."""
    from types import SimpleNamespace
    from tradebot.crypto import riskdial
    from tradebot.crypto.market import Bar

    def bars(cl):
        return [Bar(t=i * 3600, open=c, high=c, low=c, close=c) for i, c in enumerate(cl)]
    flat = [100.0] * 200
    crash = flat + [100 * (1 - 0.01 * i) for i in range(1, 25)] + [76.0] * 50   # −24% за сутки у обеих монет
    eng = SimpleNamespace(hist={"A": bars(crash), "B": bars(crash)})
    longs = {"A": [0, 0, 1000.0], "B": [0, 0, 1000.0]}
    assert abs(riskdial.worst_day(eng, longs) - 480.0) < 1e-6
    pair = {"A": [0, 0, 1000.0], "B": [0, 0, -1000.0]}
    assert riskdial.worst_day(eng, pair) < 1e-6                     # нейтральная пара в обвал не теряет


def test_wallet_var_share_doubles_only_in_learning(monkeypatch):
    monkeypatch.setenv("SCHOOL_VAR_SHARE", "0.15")
    monkeypatch.setenv("LEARNING_MODE", "off")
    assert riskdial.school_var_share() == 0.15
    monkeypatch.setenv("LEARNING_MODE", "on")
    monkeypatch.delenv("ALPACA_PAPER", raising=False)
    monkeypatch.delenv("CRYPTO_MODE", raising=False)
    monkeypatch.delenv("LIVE_TRADING_CONFIRMED", raising=False)
    assert riskdial.school_var_share() == 0.3
    monkeypatch.setenv("CRYPTO_MODE", "live")
    assert riskdial.school_var_share() == 0.15


def test_capsule_room_increment_counted_from_original_risk(monkeypatch):
    """Аудитор 05.12: защищённая доля уменьшает занятое, но прирост заявки — after − now исходного, не завышенный."""
    monkeypatch.setenv("LEARNING_MODE", "on")
    for k in ("ALPACA_PAPER", "CRYPTO_MODE", "LIVE_TRADING_CONFIRMED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(riskdial, "capsule_var_on", lambda e: True)
    monkeypatch.setattr(riskdial, "capsule_of", lambda e, b: "trend")
    monkeypatch.setattr(riskdial, "capsule_bots", lambda e, c: {"trend"})
    monkeypatch.setattr(riskdial, "capsule_hedge", lambda e, b: [])
    monkeypatch.setattr(riskdial, "pair_extras", lambda e, b, x: [x])
    monkeypatch.setattr(riskdial, "var_risk", lambda e, x=None, b=None: (150.0, "") if x else (100.0, ""))
    monkeypatch.setattr(riskdial, "strong_signal", lambda e, b, s: False)
    monkeypatch.setattr(riskdial, "capsule_var_share", lambda: 0.5)
    monkeypatch.setattr(riskdial, "protected_share", lambda e, b: 0.5)
    monkeypatch.setattr(riskdial, "core_cap_usd", lambda e: 200.0)
    got, why = riskdial.capsule_var_room(None, "trend", "BTC", -1, 10.0, 500.0)
    assert got == 10.0 and why == ""                  # занято 50 из 100, прирост 50 — входит целиком


def test_day_limit_ten_percent_only_demo_with_ladder(monkeypatch):
    """«Да» 10:00 UTC: дневной лимит −10% в обучении, лесенка −5% ×0,5 / −7,5% ×0,25; живые деньги — базовые 3%."""
    from tradebot.crypto import learning
    for k in ("ALPACA_PAPER", "CRYPTO_MODE", "LIVE_TRADING_CONFIRMED", "LEARN_DAY_LAW"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LEARNING_MODE", "on")
    assert learning.day_law(riskdial.DAY_LAW) == 0.10 and abs(riskdial.day_borrow() + 0.05) < 1e-12
    assert riskdial.day_curve(-0.04) == 1.0 and riskdial.day_curve(-0.05) == 0.5
    monkeypatch.setenv("LIVE_TRADING_CONFIRMED", "yes")
    assert learning.day_law(riskdial.DAY_LAW) == 0.03 and learning.day_size_k(-0.09) == 1.0
    assert abs(riskdial.day_borrow() + 0.015) < 1e-12


def test_book_risk_doubles_in_learning_mode_not_above_max(monkeypatch):
    """05.12 сервер 07:00 NY: бюджет дня $1 045, а книги ботов 2% держали $392. В обучении не-базовые ×2 («да» 08:29 UTC):
    книга бота 2% → 4% (не выше BOOK_RISK_MAX), книга кошелька 2% → 4% (не выше 5%). Живые деньги — без изменений."""
    from tradebot.crypto import pilot, toolkit
    monkeypatch.delenv("GOLDEN_BOOK_RISK", raising=False)
    monkeypatch.setenv("LEARNING_MODE", "off")
    assert pilot.book_risk(None, "trend") == 0.02 and abs(toolkit.book_risk() - 0.02) < 1e-12
    monkeypatch.setenv("LEARNING_MODE", "on")
    assert pilot.book_risk(None, "trend") == 0.04 and abs(toolkit.book_risk() - 0.04) < 1e-12
    monkeypatch.setenv("GOLDEN_BOOK_RISK_GRID", "0.03")
    assert pilot.book_risk(None, "grid") == pilot.BOOK_RISK_MAX
    monkeypatch.setenv("LIVE_TRADING_CONFIRMED", "yes")
    assert pilot.book_risk(None, "trend") == 0.02 and abs(toolkit.book_risk() - 0.02) < 1e-12
