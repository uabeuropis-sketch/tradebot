"""Цена ошибки (1.12.2026, принцип Станислава: «ошибки будут, но цена каждой должна быть каплей в море»).

Каждая убыточная закрытая сделка — «ошибка». Для вечернего разбора считаем:
  * цену: убыток в долларах и в процентах счёта на момент сделки;
  * повтор: была ли за прошлые REPEAT_DAYS дней ошибка того же вида (тот же бот и та же причина выхода, без цифр);
  * пороги: сделка > TRADE_LIMIT счёта, бот за день > BOT_DAY_LIMIT, перекос портфеля под разворот (риск-офис).
Модуль только читает журнал (journal.csv), баланс (state.json) и риск-офис (risk.csv). Ничего не торгует.
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

TRADE_LIMIT = 0.01        # одна сделка — не дороже 1% счёта (жёсткое правило 3: ≤1%, максимум 2%)
BOT_DAY_LIMIT = 0.02      # один бот за день — не дороже 2% счёта
REVERSAL_LIMIT = 0.05     # резкий разворот BTC на 10% — не дороже 5% счёта
REPEAT_DAYS = 7


def kind(bot: str, reason: str) -> str:
    """Вид ошибки: бот + причина выхода без цифр («лесенка: СТОП 6% …» и «… 5% …» — один вид)."""
    r = re.sub(r"[-+]?\d[\d.,]*\s*%?", "#", reason or "").strip()
    return f"{bot}: {r[:60]}"


def _equity_at(log: list, t: datetime, default: float) -> float:
    ts = t.timestamp()
    best = None
    for x in log:
        if x[0] <= ts:
            best = x[1]
        else:
            break
    return float(best or default)


def losses(state_dir: Path, until_iso: str | None = None) -> list[dict]:
    """Все убыточные закрытия журнала по времени, с ценой (% счёта) и признаком повтора."""
    state_dir = Path(state_dir)
    p = state_dir / "journal.csv"
    if not p.exists():
        return []
    try:
        st = json.loads((state_dir / "state.json").read_text())
    except (OSError, ValueError):
        st = {}
    log = sorted(tuple(x) for x in st.get("equity_log", []))
    default = float(log[-1][1]) if log else 10_000.0
    out, seen = [], defaultdict(list)
    with p.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        try:
            pnl = float(r["realized_pnl"]) - float(r.get("fee") or 0)
            t = datetime.fromisoformat(r["time_utc"])
        except (KeyError, ValueError):
            continue
        if until_iso and r["time_utc"] > until_iso:
            break
        if not float(r["realized_pnl"]) or pnl >= 0:     # аудит 01.12: минус с учётом комиссии выхода — тоже ошибка
            continue
        k = kind(r["bot"], r.get("reason", ""))
        prev = [x for x in seen[k] if x >= t - timedelta(days=REPEAT_DAYS)]
        eq = _equity_at(log, t, default)
        out.append({"time": r["time_utc"], "bot": r["bot"], "coin": r["coin"], "usd": pnl,
                    "pct": pnl / eq if eq > 0 else 0.0, "kind": k, "repeats": len(prev), "reason": r.get("reason", "")})
        seen[k].append(t)
    return out


def last_reversal(state_dir: Path) -> float | None:
    """Худший стресс риск-офиса (BTC ±10% за час) по основному портфелю, доля счёта."""
    p = Path(state_dir) / "risk.csv"
    if not p.exists():
        return None
    try:
        with p.open(newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r.get("book") in ("основной", "main", "crypto")] or []
        if not rows:
            return None
        r = rows[-1]
        return min(float(r["stress_down_pct"]), float(r["stress_up_pct"]))
    except (OSError, ValueError, KeyError):
        return None


def block(state_dir: Path, since_iso: str) -> str:
    """Блок «цена ошибок» для вечернего разбора."""
    allx = losses(state_dir)
    day = [x for x in allx if x["time"] >= since_iso]
    lines = ["💧 Цена ошибок за сутки"]
    if not day:
        lines.append("  убыточных сделок нет")
    for x in sorted(day, key=lambda x: x["pct"]):
        flag = "  ❗ дороже 1% счёта" if x["pct"] < -TRADE_LIMIT else ""
        rep = f"ПОВТОР ({x['repeats'] + 1}-й раз за {REPEAT_DAYS} дн.)" if x["repeats"] else "впервые"
        lines.append(f"  {x['time'][5:16]} {x['bot']} {x['coin']}: {x['usd']:+.0f}$ ({x['pct']:+.2%} счёта) · "
                     f"{rep} · {x['reason'][:50]}{flag}")
    if day:
        worst = min(day, key=lambda x: x["pct"])
        total = sum(x["pct"] for x in day)
        reps = sum(1 for x in day if x["repeats"])
        lines.append(f"  итого {total:+.2%} счёта, самая дорогая {worst['pct']:+.2%} ({worst['bot']} {worst['coin']}), "
                     f"повторов {reps} из {len(day)}")
    by = defaultdict(float)
    for x in day:
        by[x["bot"]] += x["pct"]
    over = [f"{b} {v:+.2%}" for b, v in by.items() if v < -BOT_DAY_LIMIT]
    if over:
        lines.append(f"  ❗ бот за сутки дороже {BOT_DAY_LIMIT:.0%} счёта: " + ", ".join(over))
    try:
        sc = json.loads((Path(state_dir) / "scenarios.json").read_text()).get("основной") or {}
        sp = sc.get("portfolio") or {}
        if sp.get("n"):
            lines.append(f"  🎲 сценарии на сутки: худшие 5% путей {sp['worst']:+.2%} счёта, потерять больше 2% — "
                         f"{sp['p_loss2']:.0%} путей" + ("; ❗ все позиции — одна ставка на BTC" if sp.get("one_bet") else ""))
    except (OSError, ValueError, KeyError):
        pass
    rv = last_reversal(state_dir)
    if rv is not None:
        mark = "  ❗ больше 5%" if rv < -REVERSAL_LIMIT else ""
        lines.append(f"  разворот BTC на 10% сейчас стоил бы {rv:+.1%} счёта{mark}")
    return "\n".join(lines)


def fresh_big(state_dir: Path, since_iso: str, limit: float = TRADE_LIMIT) -> list[dict]:
    """Ошибки дороже limit счёта после since_iso — для дозора (позвать Центр)."""
    return [x for x in losses(state_dir) if x["time"] > since_iso and x["pct"] < -limit]
