"""04.12 Т-652: копеечное расхождение реализованного — округление журнала, не инцидент."""
from tradebot.crypto import recon


def test_cents_of_rounding_are_not_a_mismatch():
    assert recon.TOL_USD >= 0.2
    assert abs(0.11) <= recon.TOL_USD          # 5 ботов арены расходились на $0.05–0.11
