"""База поведения монет (просьба Станислава 29.11.2026: «какими можно торговать, какие как себя ведут»).

По каждой монете арены, раз в сутки на совете и по команде /coins:
- как монета двигается: средний часовой ход (ATR в % цены), ход за сутки, самый резкий час за 2 недели,
  связь с BTC (корреляция часовых изменений), пропуски часовых свечей (признак слабой ликвидности);
- как на ней торгуют боты: сделок на бумаге и в тренажёре на истории, ожидание в R, доля плюсовых, лучший и худший бот;
- вывод: «торгуется хорошо», «торгуется плохо», «неясно» или «мало данных». История весит вдвое меньше бумаги.
Это данные для решений, а не правило: выключать монету можно только через арену и совет.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from .desks import _f, math_of

MIN_N = 30          # столько сделок (история за половину) нужно для вывода по монете
MIN_BOT = 10        # столько сделок бота на монете, чтобы назвать его лучшим/худшим
WINDOW_H = 14 * 24  # окно поведения: две недели часовых свечей


def _rets(bars) -> list[float]:
    return [b.close / a.close - 1 for a, b in zip(bars, bars[1:]) if a.close > 0]


def _corr(x: list[float], y: list[float]) -> float | None:
    n = min(len(x), len(y))
    if n < 24:
        return None
    x, y = x[-n:], y[-n:]
    mx, my = sum(x) / n, sum(y) / n
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    if not sx or not sy:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def behaviour(bars, btc=None) -> dict:
    """Как монета двигается по часовым свечам за последние две недели."""
    bars = list(bars)[-WINDOW_H:]
    if len(bars) < 24:
        return {"hours": len(bars)}
    rng = [(b.high - b.low) / b.close for b in bars if b.close > 0]
    rets = _rets(bars)
    day = [bars[i].close / bars[i - 24].close - 1 for i in range(24, len(bars), 24) if bars[i - 24].close > 0]
    gaps = sum(max(0, (b.t - a.t) // 3600 - 1) for a, b in zip(bars, bars[1:]))
    out = {"hours": len(bars), "atr_pct": round(sum(rng) / len(rng), 4),
           "day_move": round(sum(abs(d) for d in day) / len(day), 4) if day else None,
           "max_hour": round(max((abs(r) for r in rets), default=0.0), 4), "gaps": int(gaps)}
    if btc:
        bt = {b.t: b for b in list(btc)[-WINDOW_H - 1:]}
        pairs = [(a, b, bt.get(a.t), bt.get(b.t)) for a, b in zip(bars, bars[1:])]
        xs = [b.close / a.close - 1 for a, b, c, d in pairs if c and d and a.close > 0 and c.close > 0]
        ys = [d.close / c.close - 1 for a, b, c, d in pairs if c and d and a.close > 0 and c.close > 0]
        c = _corr(xs, ys)
        out["btc_corr"] = round(c, 2) if c is not None else None
    return out


def profile(reviews: list[dict], history: list[dict] = (), hist: dict | None = None) -> list[dict]:
    """Строка на монету: поведение + торговля ботов + вывод."""
    hist = hist or {}
    coins: dict[str, dict] = {}
    for src, rows in (("бумага", reviews), ("история", history)):
        for r in rows:
            c = (r.get("coin") or "").upper()
            if not c:
                continue
            e = coins.setdefault(c, {"бумага": [], "история": [], "bots": {}})
            x = _f(r.get("r"))
            e[src].append(x)
            e["bots"].setdefault(r.get("base") or r.get("bot") or "?", []).append(x)
    for c in hist:
        coins.setdefault(c.upper(), {"бумага": [], "история": [], "bots": {}})
    out = []
    btc = hist.get("BTC")
    for c, e in coins.items():
        p, h = math_of(e["бумага"]), math_of(e["история"])
        n_eff = p["n"] + 0.5 * h["n"]
        exp = ((p["exp_r"] * p["n"] + 0.5 * h["exp_r"] * h["n"]) / n_eff) if n_eff else 0.0
        both = e["бумага"] + e["история"]
        win = sum(1 for x in both if x > 0) / len(both) if both else None
        src_p = p if p["n"] >= MIN_N else h
        if n_eff < MIN_N:
            verdict = "мало данных"
        elif exp > 0 and src_p["p_pos"] >= 0.8:
            verdict = "торгуется хорошо"
        elif exp < 0 and src_p["p_pos"] <= 0.2:
            verdict = "торгуется плохо"
        else:
            verdict = "неясно"
        bots = [(b, sum(v) / len(v), len(v)) for b, v in e["bots"].items() if len(v) >= MIN_BOT]
        bots.sort(key=lambda t: -t[1])
        beh = behaviour(hist.get(c, []), btc if c != "BTC" else None)
        if beh.get("gaps", 0) >= 6:
            verdict += "; пропуски свечей — слабая ликвидность"
        out.append({"coin": c, "verdict": verdict, "n_paper": p["n"], "n_hist": h["n"], "exp_r": round(exp, 3),
                    "win": round(win, 3) if win is not None else None,
                    "best": f"{bots[0][0]} {bots[0][1]:+.2f}R/{bots[0][2]}" if bots else "",
                    "worst": f"{bots[-1][0]} {bots[-1][1]:+.2f}R/{bots[-1][2]}" if len(bots) > 1 else "",
                    **beh})
    out.sort(key=lambda r: (r["verdict"].startswith("мало"), -r["exp_r"]))
    return out


def write(arena_dir: Path, hist: dict | None = None) -> list[dict]:
    from .desks import load_history, load_reviews
    rows = profile(load_reviews(Path(arena_dir) / "tradedb"), load_history(arena_dir), hist)
    try:
        (Path(arena_dir) / "tradedb" / "coins.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"coins write failed: {e}", flush=True)
    return rows


def text(rows: list[dict], limit: int = 40) -> str:
    if not rows:
        return "🪙 База монет пока пустая: ждём сделки арены и ночной тренажёр."
    lines = [f"🪙 Монеты арены: {len(rows)}. Ожидание в R (история ×0.5), доля плюсовых, ход за час, связь с BTC"]
    for r in rows[:limit]:
        beh = (f"час {r['atr_pct']:.2%}" if r.get("atr_pct") else "свечей мало") + (
            f", BTC {r['btc_corr']:+.2f}" if r.get("btc_corr") is not None else "")
        trade = f"{r['n_paper']}+{r['n_hist']} сд., {r['exp_r']:+.2f}R" + (f", плюс {r['win']:.0%}" if r["win"] is not None else "")
        best = f"; лучший {r['best']}" if r["best"] else ""
        lines.append(f"• {r['coin']}: {r['verdict']} — {trade}; {beh}{best}")
    good = sum(1 for r in rows if r["verdict"].startswith("торгуется хорошо"))
    bad = sum(1 for r in rows if r["verdict"].startswith("торгуется плохо"))
    lines.append(f"Итого: хорошо {good}, плохо {bad}, остальные копят данные ({MIN_N}+ сделок на вывод).")
    return "\n".join(lines)
