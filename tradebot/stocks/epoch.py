"""Отсечка счёта акций (04.12.2026, выбор Станислава на карточке 10:25 UTC «отсечка без сброса»).

Сброс бумажного счёта Alpaca в кабинете меняет ключи API, поэтому счёт акций не обнуляем. Как у фондов: ставим
отсечку результата — снимок баланса брокера и каждого бота в момент STOCKS_EPOCH_UTC (совпадает со сбросом крипты
07:45 NY), дальше результат новой версии = баланс сейчас − снимок. Разово: файл epoch.json рядом с состоянием.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

ENV = "STOCKS_EPOCH_UTC"
FILE = "epoch.json"


def start_ts(value: str | None = None) -> float | None:
    v = (os.getenv(ENV, "") if value is None else value).strip()
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def read(state_dir) -> dict | None:
    try:
        return json.loads((Path(state_dir) / FILE).read_text())
    except (OSError, ValueError):
        return None


def snap(state_dir, now: float, broker_equity: float | None, bots: dict[str, float],
         value: str | None = None) -> dict | None:
    """Снимок, если время отсечки пришло и снимка этой отсечки ещё нет. Возвращает записанный снимок или None."""
    ts = start_ts(value)
    if ts is None or now < ts:
        return None
    old = read(state_dir)
    if old and old.get("epoch_ts") == ts:
        return None
    d = {"epoch_ts": ts, "t_snap": int(now or time.time()), "broker_equity": broker_equity,
         "bots": {k: round(v, 2) for k, v in bots.items()}, "total": round(sum(bots.values()), 2)}
    p = Path(state_dir) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    tmp.replace(p)
    return d


def line(state_dir, broker_equity: float | None) -> str:
    """«С отсечки 07:45 NY: +$X (+Y%)» для отчётов; пусто, если снимка нет."""
    d = read(state_dir)
    base = (d or {}).get("broker_equity")
    if not base or broker_equity is None:
        return ""
    diff = broker_equity - base
    return f"С отсечки новой версии: {diff:+,.0f}$ ({diff / base:+.2%}), было ${base:,.0f}"
