"""Лестница стратегий и распределитель капитала по живым сделкам (01.12.2026, tradebot/crypto/allocator.py).

    python scripts/allocator_report.py --journal <arena/journal.csv> [--state <arena/state.json>] [--prices <market/1h>]
Только отчёт: ничего не торгует и основной счёт не меняет.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def last_prices(folder: Path) -> dict:
    out = {}
    for f in Path(folder).glob("*.csv"):
        last = None
        with f.open() as fh:
            for r in csv.reader(fh):
                if r and r[0].isdigit():
                    last = r
        if last:
            out[f.stem] = float(last[4])
    return out


def main():
    from tradebot.crypto import allocator
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", required=True)
    ap.add_argument("--state", default="")
    ap.add_argument("--prices", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    opened = {}
    if a.state and a.prices:
        opened = allocator.open_pnl(json.loads(Path(a.state).read_text()), last_prices(Path(a.prices)))
    md = allocator.report(Path(a.journal), opened=opened)
    print(md)
    if a.out:
        Path(a.out).write_text(md + "\n")


if __name__ == "__main__":
    main()
