"""Цель мозга — 10% в месяц (Станислав 01.12.2026: «я должен видеть, что модель идёт в динамику к 10% в месяц»).

Шкала в /deputy: текущий темп основного счёта в пересчёте на месяц, разрыв до цели, кто тянет вниз (боты основного),
что может закрыть разрыв (лучшие копии арены по темпу) и сколько съели издержки (комиссии и фандинг).
Темп = (капитал сейчас / капитал на старте)^(30 / дней) − 1. Меньше 3 дней — темп шумный, пишем об этом честно.
"""
from __future__ import annotations

TARGET = 0.10


def pace(eq0: float, eq1: float, days: float) -> float | None:
    if eq0 <= 0 or eq1 <= 0 or days <= 0:
        return None
    return (eq1 / eq0) ** (30.0 / max(days, 1.0)) - 1


def _days(eng) -> float:
    log = getattr(eng, "equity_log", None) or []
    t0 = log[0][0] if log else (eng.now or 0)
    return max(((eng.now or 0) - t0) / 86400, 0.0)


def sleeves(eng) -> list[dict]:
    out = []
    d = _days(eng)
    for b, sl in eng.account.sleeves.items():
        if sl.capital <= 0:
            continue
        eq = sl.equity(eng.prices)
        out.append({"bot": b, "pnl": eq - sl.capital, "costs": sl.fees + sl.funding,
                    "pace": pace(sl.capital, eq, d), "wins": getattr(sl, "wins", 0), "losses": getattr(sl, "losses", 0)})
    return out


def report(main, arena=None) -> dict:
    d = _days(main)
    eq = main.account.equity(main.prices) if main.prices else main.cfg.paper_capital
    log = getattr(main, "equity_log", None) or []
    eq0 = log[0][1] if log else main.cfg.paper_capital
    p = pace(eq0, eq, d)
    ms = sleeves(main)
    rep = {"days": round(d, 1), "equity": eq, "pace": p, "gap": None if p is None else TARGET - p,
           "drag": sorted([x for x in ms if x["pnl"] < 0], key=lambda x: x["pnl"])[:3],
           "costs": sum(x["costs"] for x in ms), "pnl": sum(x["pnl"] for x in ms), "best": []}
    if arena is not None:
        names = getattr(arena, "arena_names", None) or getattr(arena, "names", {}) or {}
        a = [x for x in sleeves(arena) if x["pace"] is not None and x["wins"] + x["losses"] >= 10]
        rep["best"] = [dict(x, name=names.get(x["bot"], x["bot"])) for x in sorted(a, key=lambda x: -x["pace"])[:5]]
    return rep


def text(main, arena=None) -> str:
    r = report(main, arena)
    if r["pace"] is None:
        return "🎯 Цель 10%/мес: данных о капитале ещё нет."
    bar_n = max(0, min(10, round(r["pace"] / TARGET * 10))) if r["pace"] > 0 else 0
    lines = [f"🎯 Цель 10%/мес: основной счёт идёт темпом {r['pace']:+.1%}/мес за {r['days']:.1f} дн. "
             f"[{'█' * bar_n}{'░' * (10 - bar_n)}], разрыв {r['gap']:+.1%}"
             + (" — меньше 3 дней, темп шумный" if r["days"] < 3 else "") + "."]
    if r["drag"]:
        lines.append("   тянут вниз: " + ", ".join(f"{x['bot']} {x['pnl']:+,.0f}$" for x in r["drag"]))
    if r["pnl"] or r["costs"]:
        lines.append(f"   издержки (комиссии и фандинг) {r['costs']:,.0f}$ при итоге {r['pnl']:+,.0f}$ — "
                     "мозг режет их: лимитные заявки, фильтр «прибыль покрывает комиссию», меньше мелких сделок")
    if r["best"]:
        lines.append("   что может закрыть разрыв (лучшие на арене, 10+ сделок): "
                     + "; ".join(f"{x['name']} {x['pace']:+.0%}/мес" for x in r["best"])
                     + " — кандидаты в основной через отдел развития и «да» Станислава")
    return "\n".join(lines)
