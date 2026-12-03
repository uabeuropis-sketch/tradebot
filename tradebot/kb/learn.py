"""Этап 2 (03.12): мозг учится применять базу трейдера. Цикл как у фондов: выбрал по полке → сверил с итогом → поправил.

1. Каждый час основной счёт запоминает действующие полки (kb.note_main → kb_hours.csv в папке состояния).
2. Ночью (scripts/lab.py, отдельный процесс, не торговый цикл) outcomes() сводит закрытые сделки журнала с полками,
   действовавшими в час входа: полка × бот → сделок, плюсовых, итог $. Пишется kb_outcomes.json (уходит в отчёты).
3. Учебный кошелёк (toolkit.weights) делит свою долю с поправкой fit(): стратегия, которую советуют действующие полки,
   получает больше; стратегия с минусом в этой ситуации по живым сделкам — меньше. Делёж внутри доли кошелька, общий
   риск не растёт: стопы, предохранитель кошелька −10%, стоп-кран и риск-офис работают как раньше.
"""
from __future__ import annotations

import calendar
import csv
import json
import time
from pathlib import Path

HOURS, OUTCOMES = "kb_hours.csv", "kb_outcomes.json"
MIN_N = 8            # меньше сделок — итог ситуации ещё шум, поправку по опыту не даём
DAYS = 30
TIME_SHELVES = {"weekend_thin", "night_thin", "asia_session", "us_open", "holiday", "options_expiry"}


def log_hour(state_dir: Path, t: int, hits: list[dict]) -> None:
    p = Path(state_dir) / HOURS
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["t", "shelves"])
        w.writerow([t // 3600 * 3600, " ".join(h["id"] for h in hits)])


def _hours(state_dir: Path, since: int) -> dict[int, list[str]]:
    out = {}
    try:
        with (Path(state_dir) / HOURS).open(newline="") as f:
            for r in csv.DictReader(f):
                t = int(float(r["t"]))
                if t >= since:
                    out[t] = r["shelves"].split()
    except (OSError, KeyError, ValueError, csv.Error):
        pass
    return out


def outcomes(state_dir: Path, now: float | None = None, days: int = DAYS) -> dict:
    """Закрытые сделки за days дней × полки в час входа → {полка: {бот: {n, wins, pnl}}}."""
    now = now or time.time()
    since = int(now - days * 86400)
    hours = _hours(state_dir, since - 86400)
    pos: dict[tuple, float] = {}
    opened: dict[tuple, int] = {}
    table: dict = {}
    try:
        f = (Path(state_dir) / "journal.csv").open(newline="")
    except OSError:
        return {}
    with f:
        for r in csv.DictReader(f):
            try:
                ts = calendar.timegm(time.strptime(r["time_utc"][:19], "%Y-%m-%dT%H:%M:%S"))
                q = float(r["qty"]) * (1 if r["side"] == "buy" else -1)
                pnl = float(r.get("realized_pnl") or 0)
            except (KeyError, ValueError):
                continue
            k = (r["bot"], r["coin"])
            before = pos.get(k, 0.0)
            if abs(before) < 1e-12:
                opened[k] = ts
            pos[k] = before + q
            if pnl and ts >= since:
                h0 = opened.get(k, ts) // 3600 * 3600
                for sh in hours.get(h0, []):
                    if sh in TIME_SHELVES:
                        continue
                    c = table.setdefault(sh, {}).setdefault(r["bot"], {"n": 0, "wins": 0, "pnl": 0.0})
                    c["n"] += 1
                    c["wins"] += pnl > 0
                    c["pnl"] = round(c["pnl"] + pnl, 2)
    return table


def nightly(state_dir: Path) -> str:
    t = outcomes(state_dir)
    (Path(state_dir) / OUTCOMES).write_text(json.dumps({"t": int(time.time()), "days": DAYS, "table": t},
                                                       ensure_ascii=False, indent=1))
    n = sum(c["n"] for b in t.values() for c in b.values())
    return f"📖 Полки × итоги: {len(t)} ситуаций, {n} сделок за {DAYS} дней (kb_outcomes.json)."


_CACHE: dict = {}


def load(state_dir: Path | None) -> dict:
    """Таблица итогов из kb_outcomes.json; файл перечитывается, только если он изменился."""
    if not state_dir:
        return {}
    p = Path(state_dir) / OUTCOMES
    try:
        m = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE.get("key") != (str(p), m):
        try:
            _CACHE.update(key=(str(p), m), table=json.loads(p.read_text()).get("table", {}))
        except (OSError, ValueError):
            _CACHE.update(key=(str(p), m), table={})
    return _CACHE["table"]


def fit(strategy: str, bot: str, hits: list[dict], table: dict | None = None) -> tuple[float, str]:
    """Поправка доли стратегии по базе: ×(1 + 0,5 за каждую действующую полку, которая её советует, не больше ×2);
    по опыту этой ситуации (≥ MIN_N сделок): итог в плюсе ×1,25, в минусе ×0,5. Возвращает (множитель, причина)."""
    from . import SHELF
    f, why = 1.0, []
    adv = [h["id"] for h in hits if h["id"] not in TIME_SHELVES and h.get("score", 0) >= 0.5
           and strategy in (SHELF.get(h["id"]) or {}).get("strategies", [])]
    if adv:
        f *= min(2.0, 1 + 0.5 * len(adv))
        why.append("советуют полки " + ", ".join(adv))
    for h in hits:
        c = ((table or {}).get(h["id"]) or {}).get(bot)
        if c and c["n"] >= MIN_N:
            if c["pnl"] > 0:
                f *= 1.25
                why.append(f"в «{h['id']}» по опыту {c['pnl']:+.0f}$ за {c['n']} сделок")
            elif c["pnl"] < 0:
                f *= 0.5
                why.append(f"в «{h['id']}» по опыту {c['pnl']:+.0f}$ за {c['n']} сделок — доля урезана")
    return round(f, 3), "; ".join(why)


def text(table: dict, n: int = 12) -> str:
    rows = [(sh, b, c) for sh, bs in table.items() for b, c in bs.items()]
    if not rows:
        return "📖 Полки × итоги: живых сделок по полкам ещё нет (таблица собирается ночью)."
    rows.sort(key=lambda x: -abs(x[2]["pnl"]))
    return "📖 Полки × итоги за 30 дней (что работает в какой ситуации):\n" + "\n".join(
        f"  {sh} · {b}: {c['n']} сделок, плюсовых {c['wins']}, итог {c['pnl']:+.0f}$" for sh, b, c in rows[:n])
