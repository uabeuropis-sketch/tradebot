"""Отчёт показывает комиссии и фандинг раздельно: фандинг шортов (+) не должен прятать комиссии."""
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine


def test_fees_and_funding_shown_separately(tmp_path):
    e = Engine(CryptoConfig(coins=["SOL"], trend_coins=["SOL"], state_dir=tmp_path), persist=False)
    e.prices["SOL"] = 100.0
    s = e.account.sleeves["trend"]
    s.fees, s.funding = 2.99, -1.86            # фандинг < 0: шорт его получил
    line = next(x for x in e.report().splitlines() if x.startswith(e.names["trend"]))
    assert "−2.99" in line and "+1.86" in line
