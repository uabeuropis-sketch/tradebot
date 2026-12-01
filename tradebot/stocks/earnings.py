"""Календарь отчётностей компаний (специфика акций: в день отчёта бумага может открыться гэпом ±10%,
и стоп этот гэп не ловит). Мозг не пускает позиционный вход за 2 торговых дня до отчёта.

Источники (по порядку): config/earnings.csv (symbol,date — можно дополнять руками), затем Alpha Vantage
EARNINGS_CALENDAR раз в сутки, если на сервере есть ключ ALPHAVANTAGE_API_KEY. Нет данных — None
(«дата неизвестна»: мозг пишет это возражением в план, но вход не запрещает).
"""
from __future__ import annotations

import csv
import io
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path

CSV = Path(__file__).resolve().parents[2] / "config" / "earnings.csv"
_cache: dict = {"t": 0.0, "dates": {}}


def _parse(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in csv.DictReader(io.StringIO(text)):
        sym = (r.get("symbol") or "").strip().upper()
        d = (r.get("reportDate") or r.get("date") or "").strip()
        if sym and len(d) == 10:
            out.setdefault(sym, []).append(d)
    return out


def _load(now: float) -> dict[str, list[str]]:
    if now - _cache["t"] < 86400 and _cache["t"]:
        return _cache["dates"]
    dates: dict[str, list[str]] = {}
    try:
        dates = _parse(CSV.read_text())
    except OSError:
        pass
    key = os.getenv("ALPHAVANTAGE_API_KEY", "")
    if key:
        try:
            import requests
            r = requests.get("https://www.alphavantage.co/query",
                             params={"function": "EARNINGS_CALENDAR", "horizon": "3month", "apikey": key}, timeout=30)
            for k, v in _parse(r.text).items():
                dates.setdefault(k, []).extend(v)
        except Exception as e:  # noqa: BLE001 — нет календаря = «неизвестно», торговля идёт
            print(f"earnings fetch failed: {type(e).__name__}", flush=True)
    _cache.update(t=now, dates=dates)
    return dates


def _bdays(a: date, b: date) -> int:
    n, d = 0, a
    while d < b:
        d = date.fromordinal(d.toordinal() + 1)
        n += d.weekday() < 5
    return n


def days_to(sym: str, now: float | None = None) -> int | None:
    now = now or time.time()
    today = datetime.fromtimestamp(now, timezone.utc).date()
    ds = sorted(d for d in _load(now).get(sym.upper(), []) if d >= today.isoformat())
    return _bdays(today, date.fromisoformat(ds[0])) if ds else None
