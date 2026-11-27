"""Trade journal (CSV). TODO: mirror to Google Sheets."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

JOURNAL = Path(__file__).resolve().parent.parent / "state" / "journal.csv"
FIELDS = ["time_utc", "mode", "strategy", "symbol", "side", "qty", "est_price", "notional",
          "order_id", "reason"]


def log_trade(mode: str, strategy: str, symbol: str, side: str, qty: float, est_price: float,
              order_id: str = "", reason: str = "") -> None:
    JOURNAL.parent.mkdir(exist_ok=True)
    new = not JOURNAL.exists()
    with JOURNAL.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({
            "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": mode, "strategy": strategy, "symbol": symbol, "side": side,
            "qty": f"{qty:.6f}", "est_price": f"{est_price:.4f}", "notional": f"{qty * est_price:.2f}",
            "order_id": order_id, "reason": reason,
        })


def recent(n: int = 10) -> list[dict]:
    if not JOURNAL.exists():
        return []
    with JOURNAL.open() as f:
        return list(csv.DictReader(f))[-n:]
