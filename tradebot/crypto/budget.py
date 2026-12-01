"""Бюджет волатильности капсулы и лимит ликвидности (01.12.2026, регламент Mercury по образцу фондов, Д-56).

1. Бюджет волатильности (AQR, Balyasny, Man AHL). Команда получает не долю денег, а долю риска: сколько её книга
   может колебаться за день. Иначе капсула на буйных монетах (σ дня 6–8%) при той же доле денег берёт втрое больше
   риска, чем капсула на BTC (σ 2–3%). Риск книги капсулы = Σ |позиция $| × σ дня монеты (без учёта взаимозачёта —
   консервативно). Новая заявка урезается так, чтобы риск книги не превысил VOL_BUDGET × счёт капсулы.
   Арена — on (кроме контролей v2 и теней v1). Основной до итога v2 8.12 — watch: считает и пишет, не урезает
   (бюджет меняет размеры боевой стратегии — решение недельного комитета).
2. Лимит ликвидности. Позиция по монете не больше LIQ_SHARE суточного объёма (Hyperliquid dayNtlVlm), чтобы выход не
   двигал цену. На основном — сумма по всем ботам, на арене — по каждой капсуле. Работает везде (защита).
Снимок раз в час: <state_dir>/budget.json (для /promises и комитета).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

VOL_BUDGET = float(os.getenv("VOL_BUDGET", "0.06"))    # 6% счёта капсулы — допустимое дневное колебание книги
LIQ_SHARE = float(os.getenv("LIQ_SHARE", "0.01"))      # позиция ≤ 1% суточного объёма монеты
MODES = ("on", "watch", "off")
EXEMPT_ROLES = ("контроль v2", "тень v1")


def mode(book: str) -> str:
    key, default = ("VOL_BUDGET_ARENA", "on") if book == "арена" else ("VOL_BUDGET_MAIN", "watch")
    m = os.getenv(key, default).strip().lower()
    return m if m in MODES else default


def _book(e) -> str:
    return "арена" if hasattr(e, "arena_names") else "основной"


def vol24(coin: str) -> float | None:
    from . import crowd
    d = crowd._snap.get(coin) or {}
    v = float(d.get("vol_24h") or 0)
    return v if v > 0 else None


def book_risk(e, bot: str) -> tuple[float, float]:
    """(риск книги капсулы в $ за день, счёт капсулы $)."""
    from . import scenarios
    sl = e.account.sleeves[bot]
    p = e.prices
    r = 0.0
    for c, pos in sl.positions.items():
        if pos.qty and p.get(c):
            r += abs(pos.qty) * p[c] * (scenarios.vol_d(e, c) or 0.05)
    return r, max(sl.equity(p), 0.0)


def exempt(e, bot: str) -> bool:
    if _book(e) != "арена":
        return False
    from . import roster
    b = next((x for x in e.bots if x.name == bot), None)
    try:
        return b is not None and roster.role(e, b, "арена") in EXEMPT_ROLES
    except Exception:  # noqa: BLE001
        return False


def caps(e, bot: str, coin: str, sign: int, price: float) -> dict:
    """Пределы для Brain._check_open: {название: запас $}. Пустой словарь — ограничений нет."""
    out = {}
    if getattr(e, "persist", False):
        from . import crowd
        crowd.refresh(e.now or None)
    sl = e.account.sleeves[bot]
    have = sl.pos(coin).qty * price * sign            # уже в эту сторону
    # ликвидность
    v = vol24(coin)
    if v and os.getenv("LIQ_LIMIT", "on").lower() not in ("off", "no", "0"):
        if _book(e) == "арена":
            held = max(have, 0.0)
        else:
            held = max(sum(s.pos(coin).qty for s in e.account.sleeves.values()) * price * sign, 0.0)
        out[f"ликвидность: позиция ≤ {LIQ_SHARE:.0%} суточного объёма {coin}"] = LIQ_SHARE * v - held
    # бюджет волатильности
    if mode(_book(e)) == "on" and not exempt(e, bot):
        from . import scenarios
        s = scenarios.vol_d(e, coin)
        if s:
            used, eq = book_risk(e, bot)
            out["бюджет волатильности капсулы"] = (VOL_BUDGET * eq - used) / s
    return out


def snapshot(e, folder: Path | None) -> dict:
    rows = {}
    for b in e.account.sleeves:
        used, eq = book_risk(e, b)
        rows[b] = {"risk_usd": round(used, 2), "equity": round(eq, 2),
                   "used_of_budget": round(used / (VOL_BUDGET * eq), 3) if eq > 0 else None}
    over = sorted(b for b, r in rows.items() if (r["used_of_budget"] or 0) > 1.0)
    d = {"t": e.now, "book": _book(e), "mode": mode(_book(e)), "budget": VOL_BUDGET, "liq_share": LIQ_SHARE,
         "bots": rows, "over": over}
    if folder is not None:
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / "budget.json").write_text(json.dumps(d, ensure_ascii=False))
    return d


def text(e) -> str:
    d = snapshot(e, None)
    top = sorted(d["bots"].items(), key=lambda kv: -(kv[1]["used_of_budget"] or 0))[:6]
    lines = [f"📐 Бюджет волатильности ({d['book']}, режим «{d['mode']}»): книга капсулы ≤ {VOL_BUDGET:.0%} счёта "
             f"колебания в день; позиция ≤ {LIQ_SHARE:.0%} суточного объёма монеты"]
    lines += [f"  {b}: использовано {r['used_of_budget']:.0%} бюджета" for b, r in top if r["used_of_budget"]]
    return "\n".join(lines)
