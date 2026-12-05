"""Сторож (05.12, Станислав: «тренд торговал копейками»): CTA/пирамида ядра считают риск сделки от капитала СЧЁТА
(risk × trade_k ÷ стоп), а не от рукава; учебный кошелёк и флаг off — как было."""
from types import SimpleNamespace

from tradebot.crypto import arena  # noqa: F401  (порядок импорта как в движке)
from tradebot.crypto.bear import CtaTrendBot


def _ctx():
    sl = SimpleNamespace(equity=lambda p: 1_000.0)
    acc = SimpleNamespace(sleeves={"cta": sl}, equity=lambda p: 10_000.0)
    return SimpleNamespace(account=acc, prices={}, mult=4.0)


def _bot():
    b = CtaTrendBot(["ETH"] * 20, side=0, risk=0.01)
    b.name, b.family = "cta", "trend"
    return b


def test_core_cta_risk_from_account(monkeypatch):
    for k in ("ALPACA_PAPER", "CRYPTO_MODE", "LIVE_TRADING_CONFIRMED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LEARNING_MODE", "on")
    usd = _bot().size_usd(_ctx(), 100.0, 95.0)        # стоп 5%: 1,5% × $10 000 ÷ 5% = $3 000
    assert abs(usd - 3000.0) < 1e-6


def test_flag_off_keeps_sleeve_sizing(monkeypatch):
    monkeypatch.setenv("TREND_RISK_ACCOUNT", "off")
    monkeypatch.setenv("LEARNING_MODE", "off")
    usd = _bot().size_usd(_ctx(), 100.0, 95.0)
    assert usd <= 1_000.0 * 0.01 / 0.05 + 1e-6        # от рукава, как было
