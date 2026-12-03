"""Ночной пакет базы трейдера: живой раздел кошельков Hyperliquid (tradebot/kb/wallets.py). Вызывается из
scripts/lab.py; можно запустить руками: python scripts/kb_wallets.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto.config import CryptoConfig  # noqa: E402
from tradebot.kb import wallets  # noqa: E402

if __name__ == "__main__":
    print(wallets.nightly(CryptoConfig().state_dir))
