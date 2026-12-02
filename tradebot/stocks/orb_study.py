"""Р-10 (02.12.2026): проверка на истории «пробой утра с подтверждением» для SPY и QQQ. Только отчёт.

Боевой бот ORBBot (engine.py) входит на первой минуте, когда цена вышла за диапазон 9:30–9:45. За 30.11–01.12
на SPY это дало 5 убытков из 6 — ложные пробои. Здесь те же правила (диапазон 15 мин, рамки ширины 0,15–2%,
стоп за противоположной границей, безубыток и подтягивание на 1R, выход в 15:55, входы до 11:30) прогоняются
на минутных свечах в трёх вариантах:
  base       — как сейчас: вход на первом закрытии минуты за границей;
  confirm15  — после первого выхода ждём 15 минут; входим, только если цена всё ещё за той же границей;
  close15    — входим только на закрытии 15-минутной свечи (10:00, 10:15, …) за границей.
Результат в R (1R = расстояние до стопа) и в % счёта при риске 1% на сделку, с издержками.
Ночной прогон: scripts/lab.py → state/crypto/arena/lab/orb_study.md (уходит в отчёты, папка lab/).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
OPEN, OR_MIN, LAST_ENTRY, FLAT = 9 * 60 + 30, 15, 11 * 60 + 30, 15 * 60 + 55
MIN_W, MAX_W, BE_R, TRAIL_R = 0.0015, 0.02, 1.0, 1.0
COST = 0.0002          # издержки на сделку туда-обратно, доля цены (проскальзывание; комиссии у Alpaca нет)
VARIANTS = ("base", "confirm15", "close15")


def _days(bars):
    """Минутные свечи (ts, o, h, l, c) → {день NY: [(минута от полуночи, o, h, l, c)]}, только основная сессия."""
    out: dict[str, list] = {}
    for ts, o, h, lo, c in bars:
        d = datetime.fromtimestamp(ts, NY)
        m = d.hour * 60 + d.minute
        if OPEN <= m < 16 * 60:
            out.setdefault(d.strftime("%Y-%m-%d"), []).append((m, o, h, lo, c))
    return out


def _entry(day, hi, lo, variant):
    """Минута входа, цена, сторона — или None."""
    first = None
    for i, (m, _o, _h, _l, c) in enumerate(day):
        if m < OPEN + OR_MIN or m > LAST_ENTRY:
            continue
        d = 1 if c > hi else -1 if c < lo else 0
        if variant == "base":
            if d:
                return i, c, d
        elif variant == "confirm15":
            if d and first is None:
                first = (m, d)
            if first and m >= first[0] + 15:
                if (c > hi and first[1] > 0) or (c < lo and first[1] < 0):
                    return i, c, first[1]
                return None                         # подтверждения нет — в этот день не входим
        elif variant == "close15":
            if (m + 1 - OPEN) % 15 == 0 and d:      # закрытие 15-минутной свечи (минута 9:59, 10:14, …)
                return i, c, d
    return None


def simulate_day(day, variant):
    """Одна сделка на бумагу в день. Возвращает R сделки (с издержками) или None."""
    rng = [b for b in day if b[0] < OPEN + OR_MIN]
    if len(rng) < OR_MIN * 0.6:
        return None
    hi, lo = max(b[2] for b in rng), min(b[3] for b in rng)
    e = _entry(day, hi, lo, variant)
    if not e:
        return None
    i, entry, d = e
    if not (MIN_W <= (hi - lo) / entry <= MAX_W):
        return None
    stop = lo if d > 0 else hi
    r = abs(entry - stop)
    if r <= 0:
        return None
    best, exitp = entry, None
    for m, _o, h, low, c in day[i + 1:]:
        adverse = low if d > 0 else h
        if (adverse - stop) * d <= 0:
            exitp = stop
            break
        if m >= FLAT:
            exitp = c
            break
        fav = h if d > 0 else low
        if (fav - best) * d > 0:
            best = fav
        gain = (best - entry) * d
        if gain >= BE_R * r and (entry - stop) * d > 0:
            stop = entry
        if gain >= TRAIL_R * r:
            t = best - d * TRAIL_R * r
            if (t - stop) * d > 0:
                stop = t
    if exitp is None:
        exitp = day[-1][4]
    return ((exitp - entry) * d - COST * entry) / r


def study(bars_by_symbol: dict[str, list], risk: float = 0.01) -> dict:
    res = {}
    for sym, bars in bars_by_symbol.items():
        days = _days(bars)
        res[sym] = {}
        for v in VARIANTS:
            rs = [x for x in (simulate_day(days[k], v) for k in sorted(days)) if x is not None]
            eq = peak = dd = 0.0
            for x in rs:
                eq += x
                peak = max(peak, eq)
                dd = min(dd, eq - peak)
            wins = sum(1 for x in rs if x > 0)
            months = max(len(days) / 21, 1e-9)
            res[sym][v] = {"days": len(days), "trades": len(rs), "win": round(wins / len(rs), 3) if rs else 0.0,
                           "sum_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
                           "max_dd_r": round(dd, 2), "pct_month": round(sum(rs) * risk * 100 / months, 2)}
    return res


def markdown(res: dict, day: str, source: str) -> str:
    lines = [f"# Р-10: пробой утра с подтверждением ({day})", "",
             f"Данные: {source}. Риск 1% счёта на сделку, издержки {COST:.2%} на сделку. 1R — расстояние до стопа.", "",
             "| бумага | вариант | дней | сделок | в плюс | сумма R | средн. R | просадка R | % в месяц |",
             "|---|---|---|---|---|---|---|---|---|"]
    for sym, vs in res.items():
        for v, s in vs.items():
            lines.append(f"| {sym} | {v} | {s['days']} | {s['trades']} | {s['win']:.0%} | {s['sum_r']:+.2f} | "
                         f"{s['avg_r']:+.3f} | {s['max_dd_r']:.2f} | {s['pct_month']:+.2f} |")
    lines += ["", "base — как сейчас; confirm15 — ждать 15 мин после пробоя; close15 — только закрытие 15-мин свечи.",
              "Отчёт для решения Р-10. Бота само по себе не меняет."]
    return "\n".join(lines) + "\n"


def nightly(arena_dir, days: int = 365, symbols=("SPY", "QQQ")) -> str:
    """Скачать минутные свечи с Alpaca (кэш по месяцам), прогнать варианты, записать lab/orb_study.{md,json}."""
    from ..config import Settings
    from .api import AlpacaPaperAPI

    api = AlpacaPaperAPI(Settings())
    cache = Path(arena_dir) / "lab" / "orb_bars"
    cache.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    bars: dict[str, list] = {s: [] for s in symbols}
    start = (now - timedelta(days=days)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while start < now:
        end = (start + timedelta(days=32)).replace(day=1)
        key = start.strftime("%Y-%m")
        f = cache / f"{key}.json"
        complete = end < now - timedelta(days=1)
        if complete and f.exists():
            got = json.loads(f.read_text())
        else:
            got = api.minute_bars(list(symbols), start.timestamp(), min(end, now).timestamp())
            if complete:
                f.write_text(json.dumps(got))
        for s in symbols:
            bars[s] += [tuple(b) for b in got.get(s, [])]
        start = end
    res = study(bars)
    day = now.strftime("%Y-%m-%d")
    d = Path(arena_dir) / "lab"
    (d / "orb_study.json").write_text(json.dumps({"day": day, "res": res}, ensure_ascii=False, indent=1))
    md = markdown(res, day, f"Alpaca IEX, минутные свечи, {days} дней")
    (d / "orb_study.md").write_text(md)
    return md
