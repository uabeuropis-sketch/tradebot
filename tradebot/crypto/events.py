"""Календарь событий (Станислав 02.12 23:29: «календарь анализировать, но из-за него не становиться на паузу —
работать с оглядкой на него»).

config/events.csv — дни новостей по расписанию: занятость (NFP), инфляция (CPI), ФРС, цены производителей (PPI).
В окне события (EVENT_BEFORE_MIN до и EVENT_AFTER_MIN после) мозг основного НЕ отказывает и НЕ ставит паузу:
новые входы и доборы идут размером EVENT_SIZE (0.5) у событий «high» и EVENT_SIZE_MED (0.75) у «medium».
Открытые позиции, стопы, выходы и загрузка депозита не трогаются. Даты сверяются с bls.gov / federalreserve.gov;
пустой календарь в последний месяц — строка в чекапе («календарь событий кончается»).
"""
from __future__ import annotations

import csv
import os
from datetime import datetime, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "config" / "events.csv"
_cache: dict = {}


def load(path: Path | None = None) -> list[dict]:
    p = Path(path or PATH)
    try:
        mt = p.stat().st_mtime
    except OSError:
        return []
    if _cache.get("k") == (str(p), mt):
        return _cache["v"]
    out = []
    try:
        with p.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    t = datetime.fromisoformat(r["time_utc"]).replace(tzinfo=timezone.utc).timestamp()
                except (KeyError, ValueError):
                    continue
                out.append({"t": t, "name": r.get("name") or "событие", "impact": (r.get("impact") or "high").strip()})
    except OSError:
        return []
    out.sort(key=lambda x: x["t"])
    _cache.update(k=(str(p), mt), v=out)
    return out


def window(now: float, path: Path | None = None) -> dict | None:
    """Событие, в окне которого сейчас находимся, или None. Ближайшее из попавших; «high» важнее «medium»."""
    if os.getenv("EVENTS", "on").lower() in ("off", "0", "false", "no"):
        return None
    before = float(os.getenv("EVENT_BEFORE_MIN", "60")) * 60
    after = float(os.getenv("EVENT_AFTER_MIN", "60")) * 60
    hit = [e for e in load(path) if e["t"] - before <= now <= e["t"] + after]
    if not hit:
        return None
    hit.sort(key=lambda e: (e["impact"] != "high", abs(e["t"] - now)))
    e = dict(hit[0])
    e["mult"] = float(os.getenv("EVENT_SIZE", "0.5") if e["impact"] == "high" else os.getenv("EVENT_SIZE_MED", "0.75"))
    e["min"] = round((e["t"] - now) / 60)
    return e


def upcoming(now: float, hours: float = 48, path: Path | None = None) -> list[str]:
    """Строки для плана мозга и отчётов: события в ближайшие часы (время UTC)."""
    out = []
    for e in load(path):
        if now <= e["t"] <= now + hours * 3600:
            out.append(f"{datetime.fromtimestamp(e['t'], timezone.utc):%d.%m %H:%M} UTC — {e['name']} ({e['impact']})")
    return out


def runs_out(now: float, days: float = 30, path: Path | None = None) -> bool:
    """Календарь кончается: после now + days нет ни одного события — пора дописать даты."""
    ev = load(path)
    return not ev or ev[-1]["t"] < now + days * 86400
