"""Риск-офис: ширина стопов и доля издержек в риске (04.12, Станислав: «этим должен был заниматься отдел рисков…
он должен считать это всё и мозгу предоставлять»).

Как у фондов: стоп и срок держания выбирает управляющий стратегией, а независимый риск-отдел каждый день меряет,
как ведут себя стопы: не выбивает ли их обычным колебанием и не съедают ли издержки заметную часть
риска. До 04.12 наш риск-офис этого не мерил: 01–03.12 23 трендовые сделки основного закрылись в минус при верной
стороне рынка (стоп в 1–1,5 дневного размаха), а цифры этой никто не видел.

Две мерки:
  * ширина стопа каждой открытой позиции — в часовых диапазонах монеты и в долях её обычного суточного размаха;
    доля издержек в риске = издержки входа и выхода / расстояние до стопа;
  * стопы, выбитые шумом: доля сделок за 72 ч, закрытых по стопу в первые NOISE_H часов.
Отметки «вне нормы» (пороги — константы ниже): медиана стопа ближе DAY_MIN суточного размаха, издержки дороже
COST_MAX риска, шумом выбито больше NOISE_MAX стопов (при ≥ NOISE_N закрытых по стопу). Это не тревоги: Станислав
04.12 («дебюрократизация») — без лишних тревог и вызовов; цифры идут мозгу в справку перед входом (advisor), в отчёт
риск-офиса (/risk) и в stopcheck.json для отдела обучения. Модуль только читает: торговлю не меняет.
"""
from __future__ import annotations

import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

COST_RT = float(os.getenv("STOPCHECK_COST_RT", "0.0012"))   # вход + выход: комиссия и проскальзывание (TCA 27.11–04.12)
DAY_MIN = 1.0          # стоп ближе одного обычного суточного размаха монеты — первый откат выбивает
COST_MAX = 0.10        # издержки дороже 10% риска сделки
NOISE_H = 6.0          # закрыта по стопу в первые 6 часов — «выбило шумом»
NOISE_MAX = 0.40
NOISE_N = 5
STOP_WORDS = ("стоп", "stop", "golden", "золот")


def day_range(hist) -> float:
    """Обычный суточный размах монеты в долях цены: среднее (макс − мин) / закрытие по последним 7 полным суткам."""
    h = list(hist or [])
    out = []
    for i in range(len(h) - 24, -1, -24):
        chunk = h[i:i + 24]
        if len(chunk) < 24 or len(out) >= 7:
            break
        c = chunk[-1].close
        if c > 0:
            out.append((max(b.high for b in chunk) - min(b.low for b in chunk)) / c)
    return sum(out) / len(out) if out else 0.0


def positions(eng) -> list[dict]:
    """Каждая открытая позиция: расстояние до ближайшего защитного стопа в % цены, в часовых диапазонах,
    в суточных размахах и доля издержек в риске. Без истории монеты — только % и издержки."""
    from . import pilot
    out = []
    prices = getattr(eng, "prices", None) or {}
    for b in getattr(eng, "bots", None) or ():
        sl = eng.account.sleeves.get(b.name)
        if not sl:
            continue
        for c, p in sl.positions.items():
            q = getattr(p, "qty", 0) or 0
            if abs(q) <= 1e-12 or not p.avg:
                continue
            try:
                stop, src = pilot.protective_stop(eng, b, c, q, p.avg)
            except Exception:  # noqa: BLE001 — мерка не должна ломать риск-офис
                continue
            if stop is None:
                continue
            dist = abs(p.avg - stop) / p.avg
            if dist <= 0:
                continue                                  # стоп в безубытке: риска нет, мерить нечего
            px = prices.get(c) or p.avg
            try:
                a = pilot.atr_of(eng, c) / px if px else 0.0
            except Exception:  # noqa: BLE001
                a = 0.0
            dr = day_range((getattr(eng, "hist", None) or {}).get(c))
            out.append({"bot": b.name, "coin": c, "side": "лонг" if q > 0 else "шорт", "dist": round(dist, 4),
                        "in_atr_h": round(dist / a, 2) if a else None, "in_day": round(dist / dr, 2) if dr else None,
                        "cost_share": round(COST_RT / dist, 3), "src": src})
    return out


def _median(xs: list[float]) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def noise_hits(state_dir: Path, now: datetime | None = None, hours: int = 72) -> dict:
    """Сделки за `hours` часов из tradedb/index.csv: сколько закрыто по стопу и сколько из них — в первые NOISE_H ч."""
    p = Path(state_dir) / "tradedb" / "index.csv"
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    n = stops = early = 0
    try:
        rows = list(csv.DictReader(p.open(newline=""))) if p.exists() else []
    except OSError:
        rows = []
    for r in rows:
        try:
            t = datetime.fromisoformat(r["close_utc"].replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        if t < since:
            continue
        n += 1
        why = (r.get("reason_out") or "").lower()
        if any(w in why for w in STOP_WORDS):
            stops += 1
            try:
                if float(r.get("hold_h") or 99) < NOISE_H:
                    early += 1
            except ValueError:
                pass
    return {"n": n, "stops": stops, "early": early, "share": round(early / stops, 2) if stops else 0.0}


def report(eng, state_dir: Path | None = None) -> dict:
    pos = positions(eng)
    rep = {"n": len(pos), "positions": pos,
           "median_dist": _median([x["dist"] for x in pos]),
           "median_in_day": _median([x["in_day"] for x in pos]),
           "median_in_atr_h": _median([x["in_atr_h"] for x in pos]),
           "median_cost_share": _median([x["cost_share"] for x in pos])}
    if state_dir is not None:
        rep["noise"] = noise_hits(state_dir)
    return rep


def warnings(rep: dict, book: str = "основной") -> list[str]:
    out = []
    md, mc = rep.get("median_in_day"), rep.get("median_cost_share")
    if rep.get("n") and md is not None and md < DAY_MIN:
        out.append(f"{book}: стопы узкие — медиана {md:.2f} суточного размаха монеты (норма ≥ {DAY_MIN:g}), "
                   f"первый откат выбивает")
    if rep.get("n") and mc is not None and mc > COST_MAX:
        out.append(f"{book}: издержки съедают {mc:.0%} риска сделки (норма ≤ {COST_MAX:.0%}) — стоп слишком близко")
    nz = rep.get("noise") or {}
    if nz.get("stops", 0) >= NOISE_N and nz.get("share", 0) > NOISE_MAX:
        out.append(f"{book}: {nz['early']} из {nz['stops']} стопов за 72 ч выбиты в первые {NOISE_H:g} ч "
                   f"({nz['share']:.0%}, норма ≤ {NOISE_MAX:.0%}) — стопы ставятся в шум")
    return out


def brief(rep: dict) -> str:
    """Короткая справка мозгу и в отчёт риск-офиса."""
    if not rep.get("n") and not (rep.get("noise") or {}).get("n"):
        return ""
    parts = []
    if rep.get("n"):
        md, ma, mc = rep.get("median_in_day"), rep.get("median_in_atr_h"), rep.get("median_cost_share")
        parts.append(f"стопы {rep['n']} позиций: медиана {rep['median_dist']:.1%} от входа"
                     + (f" = {ma:.1f} часовых диапазона" if ma is not None else "")
                     + (f" = {md:.2f} суточного размаха" if md is not None else "")
                     + (f"; издержки {mc:.0%} риска" if mc is not None else ""))
    nz = rep.get("noise") or {}
    if nz.get("stops"):
        parts.append(f"за 72 ч по стопу {nz['stops']} из {nz['n']}, в первые {NOISE_H:g} ч — {nz['early']}")
    return "📏 Стопы и издержки: " + "; ".join(parts)
