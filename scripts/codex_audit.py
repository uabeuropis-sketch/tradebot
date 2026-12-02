#!/usr/bin/env python
"""Аудит сделок по своду законов (ядро — tradebot/crypto/codex_audit.py; сервер считает его раз в час сам).

  python scripts/codex_audit.py --trades state/crypto/trades.csv state/crypto/arena/trades.csv \
      --market reports/market/1h --hours 24 --out reports/codex_audit.md
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto.codex_audit import main  # noqa: E402

if __name__ == "__main__":
    main()
