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
    assert learning.day_law(0.03) == 0.05 and learning.trade_k() == 1.5
    assert learning.capsule_share(0.5, True) == 0.9 and learning.capsule_share(0.5, False) == 0.5
    monkeypatch.setenv("LEARN_DAY_LAW", "0.5")                     # потолок кода: день не хуже −6%
    assert learning.day_law(0.03) == 0.06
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
