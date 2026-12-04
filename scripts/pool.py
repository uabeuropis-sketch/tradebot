"""Здоровье пула ботов по trades.csv (charter.health): python scripts/pool.py <trades.csv> [--since 2026-12-02]."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto import charter  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("trades")
ap.add_argument("--since", default="")
ap.add_argument("--min", type=int, default=20)
a = ap.parse_args()
print(charter.text(charter.health_file(Path(a.trades), a.since, a.min), limit=200))
