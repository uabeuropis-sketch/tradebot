from .s1_etf_trend import ETFTrend
from .s2_pullback import Pullback
from .s3_sector_rotation import SectorRotation
from .s4_crypto_trend import CryptoTrend
from .s5_capitulation import Capitulation


def all_strategies():
    return [ETFTrend(), Pullback(), SectorRotation(), CryptoTrend(), Capitulation()]


__all__ = ["ETFTrend", "Pullback", "SectorRotation", "CryptoTrend", "Capitulation",
           "all_strategies"]
