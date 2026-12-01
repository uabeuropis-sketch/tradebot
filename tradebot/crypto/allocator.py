"""Многостратегийная платформа (01.12.2026, вопрос Станислава «правильно ли, что у нас одна стратегия?»).

Как у мульти-менеджеров (Millennium, Citadel, Balyasny): не одна «правильная» стратегия, а конвейер. Много
стратегий живут параллельно, каждая поднимается по лестнице только по живым цифрам, капитал между ними
распределяет отдельный распределитель, а сломавшуюся выключают без обсуждений.

Лестница (STAGES):
  0 тень        — виртуальные сделки, денег нет (virtual.py, тени разворота, двойники);
  1 арена       — свои $10 000 бумаги, рядом контрольная копия;
  2 малая доля  — 5–10% основного счёта;
  3 полная      — доля по распределителю.
Пороги повышения и понижения — PROMOTE / DEMOTE ниже, только по живым сделкам и с весом свежести (validate.py).

Распределитель (allocate): раз в неделю и при смене режима рынка. Вес стратегии ∝ (сжатый Шарп) / волатильность,
от MIN_W до MAX_W; поправка на режим: если в текущем режиме у стратегии ≥10 сделок и средний итог > 0 — ×1.25,
< 0 — ×0.5. Сломавшиеся (просадка за DEMOTE["dd"] или устойчивый минус) — 0.

Гибриды (hybrids): пары выживших, чьи дневные результаты слабо связаны (корреляция < 0.3), — кандидаты в
«симбиоз»: вместе ровнее, чем порознь. Гибрид сначала идёт на арену, как любая стратегия.

Модуль только считает и пишет отчёт. Основной счёт не меняет (до итога v2 8.12 и «да» Станислава).
"""
from __future__ import annotations

import csv
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .validate import HALF_LIFE_D

STAGES = {0: "тень", 1: "арена", 2: "малая доля основного", 3: "полная доля"}
PROMOTE = {
    2: {"trades": 30, "days": 14, "t": 1.0, "pf": 1.2, "worst": -0.015, "dd": -0.08},
    3: {"trades": 60, "days": 28, "t": 2.0, "pf": 1.3, "worst": -0.015, "dd": -0.12},
}
DEMOTE = {"dd": -0.10, "t": -1.5, "min_trades": 10}
MIN_W, MAX_W = 0.05, 0.35
SMALL_SHARE = 0.10
CAPITAL = 10_000.0


def _day(ts: str) -> str:
    return str(ts)[:10]


def daily_pnl(journal: Path) -> tuple[dict, dict]:
    """journal.csv арены/основного → ({бот: {день: чистый $}}, {бот: [итог закрытий $]}).
    Итог дня = реализованный P&L минус комиссии (фандинг и открытые позиции не учитываются — консервативно)."""
    days: dict = defaultdict(lambda: defaultdict(float))
    closes: dict = defaultdict(list)
    with Path(journal).open(newline="") as f:
        for r in csv.DictReader(f):
            try:
                pnl, fee = float(r["realized_pnl"]), float(r["fee"])
            except (KeyError, ValueError):
                continue
            days[r["bot"]][_day(r["time_utc"])] += pnl - fee
            if pnl:
                closes[r["bot"]].append(pnl - fee)
    return {b: dict(v) for b, v in days.items()}, dict(closes)


def _fill_days(d: dict, last: str) -> list[tuple[str, float]]:
    if not d:
        return []
    t0 = datetime.fromisoformat(min(d)).replace(tzinfo=timezone.utc)
    t1 = datetime.fromisoformat(last).replace(tzinfo=timezone.utc)
    out, t = [], t0
    while t <= t1:
        k = t.strftime("%Y-%m-%d")
        out.append((k, d.get(k, 0.0)))
        t = datetime.fromtimestamp(t.timestamp() + 86400, timezone.utc)
    return out


def stats(day_map: dict, closes: list, last: str, capital: float = CAPITAL, open_usd: float = 0.0,
          open_worst: float = 0.0) -> dict:
    """Живые показатели стратегии: дни, сделки, вес свежести (полураспад validate.HALF_LIFE_D), t по Кишу, PF, просадка.
    open_usd — незакрытый итог открытых позиций (минус фандинг), open_worst — худшая открытая позиция, $.
    Без них усреднение (лесенка) выглядит идеально: плюсы закрыты, минусы ещё открыты (проверка 01.12: PF «99»)."""
    day_map = dict(day_map)
    if open_usd:
        day_map[last] = day_map.get(last, 0.0) + open_usd
    if open_worst < 0:
        closes = list(closes) + [open_worst]
    seq = _fill_days(day_map, last)
    xs = [v / capital for _, v in seq]
    n = len(xs)
    if not n:
        return {"days": 0, "trades": len(closes)}
    ws = [0.5 ** ((n - 1 - i) / HALF_LIFE_D) for i in range(n)]
    sw = sum(ws)
    m = sum(w * x for w, x in zip(ws, xs)) / sw
    n_eff = sw * sw / sum(w * w for w in ws)
    var = sum(w * (x - m) ** 2 for w, x in zip(ws, xs)) / sw * (n_eff / max(n_eff - 1, 1e-9)) if n > 1 else 0.0
    sd = math.sqrt(var)
    t = m / (sd / math.sqrt(n_eff)) if sd > 0 and n > 1 else 0.0
    eq, peak, dd = 1.0, 1.0, 0.0
    for x in xs:
        eq *= 1 + x
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1)
    wins = sum(c for c in closes if c > 0)
    loss = -sum(c for c in closes if c < 0)
    return {"days": n, "trades": len(closes), "ret": eq - 1, "mean_d": m, "sd_d": sd, "t": t, "dd": dd,
            "pf": (wins / loss) if loss > 0 else (float("inf") if wins > 0 else 0.0),
            "worst": (min(closes) / capital) if closes else 0.0,
            "sharpe": (m / sd * math.sqrt(365)) if sd > 0 else 0.0, "n_eff": n_eff, "series": xs}


def broken(s: dict) -> str:
    if s.get("dd", 0) <= DEMOTE["dd"]:
        return f"просадка {s['dd']:.0%} за порогом {DEMOTE['dd']:.0%}"
    if s.get("trades", 0) >= DEMOTE["min_trades"] and s.get("t", 0) <= DEMOTE["t"]:
        return f"устойчивый минус (t {s['t']:.1f})"
    return ""


def stage(s: dict, cur: int = 1) -> tuple[int, list[str]]:
    """Ступень, которую стратегия заслужила по живым цифрам, и чего не хватает до следующей."""
    if broken(s):
        return 0, [broken(s)]
    got, missing = cur, []
    for st in (2, 3):
        p = PROMOTE[st]
        need = []
        if s.get("trades", 0) < p["trades"]:
            need.append(f"сделок {s.get('trades', 0)}/{p['trades']}")
        if s.get("days", 0) < p["days"]:
            need.append(f"дней {s.get('days', 0)}/{p['days']}")
        if s.get("t", 0) < p["t"]:
            need.append(f"уверенность t {s.get('t', 0):.1f}/{p['t']}")
        if s.get("pf", 0) < p["pf"]:
            need.append(f"прибыль/убыток {s.get('pf', 0):.2f}/{p['pf']}")
        if s.get("worst", 0) < p["worst"]:
            need.append(f"худшая сделка {s['worst']:.1%} хуже {p['worst']:.1%}")
        if s.get("dd", 0) < p["dd"]:
            need.append(f"просадка {s['dd']:.0%} глубже {p['dd']:.0%}")
        if need:
            missing = need
            break
        got = max(got, st)
    return got, missing


def allocate(cands: dict, regime_perf: dict | None = None, regime: str = "") -> dict:
    """cands: {стратегия: stats}. Вес ∝ сжатый Шарп / волатильность, MIN_W..MAX_W, поправка на режим, сумма 1."""
    raw = {}
    for name, s in cands.items():
        if broken(s) or s.get("sharpe", 0) <= 0 or s.get("sd_d", 0) <= 0:
            continue
        shrink = s["n_eff"] / (s["n_eff"] + 30)
        sc = s["sharpe"] * shrink / s["sd_d"]
        rp = (regime_perf or {}).get(name, {}).get(regime)
        if rp and rp.get("n", 0) >= 10:
            sc *= 1.25 if rp["mean"] > 0 else 0.5
        raw[name] = sc
    if not raw:
        return {}
    tot = sum(raw.values())
    w = {k: v / tot for k, v in raw.items()}
    for _ in range(10):                               # зажим и перенормировка
        w = {k: min(MAX_W, max(MIN_W, v)) for k, v in w.items()}
        tot = sum(w.values())
        w = {k: v / tot for k, v in w.items()}
    return w


def corr(a: list, b: list) -> float | None:
    n = min(len(a), len(b))
    if n < 5:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def hybrids(st: dict, max_corr: float = 0.3, top: int = 5) -> list[dict]:
    """Пары выживших с положительным средним и слабой связью дневных итогов: вместе ровнее."""
    alive = [k for k, s in st.items() if not broken(s) and s.get("mean_d", 0) > 0 and s.get("days", 0) >= 5]
    out = []
    for i, a in enumerate(alive):
        for b in alive[i + 1:]:
            c = corr(st[a]["series"], st[b]["series"])
            if c is None or c >= max_corr:
                continue
            n = min(len(st[a]["series"]), len(st[b]["series"]))
            comb = [(x + y) / 2 for x, y in zip(st[a]["series"][-n:], st[b]["series"][-n:])]
            m = sum(comb) / n
            sd = math.sqrt(sum((x - m) ** 2 for x in comb) / max(n - 1, 1))
            out.append({"pair": (a, b), "corr": round(c, 2), "sharpe": (m / sd * math.sqrt(365)) if sd > 0 else 0.0,
                        "alone": (st[a]["sharpe"], st[b]["sharpe"])})
    return sorted(out, key=lambda x: -x["sharpe"])[:top]


def open_pnl(state: dict, prices: dict) -> dict:
    """Из state.json движка: {бот: (незакрытый итог $ минус фандинг, худшая открытая позиция $)}."""
    out = {}
    for b, v in (state.get("account") or {}).items():
        tot, worst = -float(v.get("funding", 0.0)), 0.0
        for c, p in (v.get("positions") or {}).items():
            px = prices.get(c) or prices.get(c.split("_")[0])
            if px and p.get("qty"):
                u = p["qty"] * (px - p["avg"])
                tot += u
                worst = min(worst, u)
        out[b] = (tot, worst)
    return out


def report(journal: Path, last: str | None = None, capital: float = CAPITAL, opened: dict | None = None) -> str:
    dm, cl = daily_pnl(journal)
    last = last or max(d for v in dm.values() for d in v)
    opened = opened or {}
    st = {b: stats(dm[b], cl.get(b, []), last, capital, *opened.get(b, (0.0, 0.0))) for b in dm}
    rows = []
    for b, s in st.items():
        sg, miss = stage(s)
        rows.append((sg, s.get("ret", 0), b, s, miss))
    rows.sort(key=lambda r: (-r[0], -r[1]))
    lines = [f"# Лестница стратегий на {last} (живые сделки, вес свежести {HALF_LIFE_D:g} дн.)", "",
             "| стратегия | ступень | дней | сделок | итог | t | приб./уб. | худшая | просадка | чего не хватает |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for sg, _r, b, s, miss in rows:
        lines.append(f"| {b} | {STAGES[sg] if sg else 'выключить' if broken(s) else STAGES[1]} | {s.get('days', 0)} | "
                     f"{s.get('trades', 0)} | {s.get('ret', 0):+.1%} | {s.get('t', 0):.1f} | "
                     f"{min(s.get('pf', 0), 99):.2f} | {s.get('worst', 0):.1%} | {s.get('dd', 0):.0%} | "
                     f"{'; '.join(miss) if miss else '—'} |")
    up = {b: s for sg, _r, b, s, _m in rows if sg >= 2}
    w = allocate(up)
    lines += ["", "## Распределитель (только поднявшиеся до «малой доли»)",
              ("нет ни одной стратегии с достаточными живыми цифрами — основной счёт ведёт текущая v2"
               if not w else ", ".join(f"{k} {v:.0%}" for k, v in sorted(w.items(), key=lambda x: -x[1])))]
    shadow = allocate({b: s for b, s in st.items() if s.get("days", 0) >= 3})
    if shadow:
        lines += ["", "Пробный расчёт без порогов (только чтобы видеть, куда тянет; не для торговли): "
                  + ", ".join(f"{k} {v:.0%}" for k, v in sorted(shadow.items(), key=lambda x: -x[1])[:10])]
    hy = hybrids(st)
    lines += ["", "## Кандидаты в гибриды (слабая связь дневных итогов)"]
    lines += ([f"- {a} + {b}: связь {h['corr']:+.2f}, Шарп вместе {h['sharpe']:.1f} (порознь {h['alone'][0]:.1f} и "
               f"{h['alone'][1]:.1f})" for h in hy for a, b in [h["pair"]]] or ["- пока нет: мало дней или нет выживших в плюсе"])
    return "\n".join(lines)
