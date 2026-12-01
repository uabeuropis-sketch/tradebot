"""Доля капитала в работе (Mercury 2.0, 01.12.2026): одна метрика, которой фонды ловят молчаливые противоречия.

01.12 сетка основного хотела шорт, мозг резал перекос, отдел режима говорил «боковик» — 312 отказов за сутки, и ни
один отдел не поднял тревогу. В Citadel и Millennium это видно одной цифрой «capital utilization»: какая доля
выделенного капитала реально работает. Если меньше нормы — кто-то кого-то блокирует, разбор обязателен.
Раз в час по каждому счёту: брутто-позиция / капитал (с учётом разрешённого плеча) и доля одобренных мозгом заявок
по каждому боту за сутки. Пишется в <state_dir>/utilization.json; строка — в утренней сводке и недельном комитете.
Норма: капитал в работе ≥ 25% и мозг одобряет боту ≥ 30% заявок; ниже — «⚠️ простаивает».
"""
from __future__ import annotations

import json
from pathlib import Path

LOW_GROSS, LOW_APPROVE = 0.25, 0.30


def snapshot(eng, folder: Path | None) -> dict:
    p = eng.prices or {}
    eq = eng.account.equity(p) or 1.0
    gross = eng.account.notional(p) / (eq * max(1.0, float(getattr(eng, "mult", 1.0) or 1.0)))
    h = int((eng.now or 0) // 3600)
    bots = {}
    for b, w in (getattr(eng.brain, "starve", None) or {}).items():
        n = rej = 0
        for k, (a, r, _c) in w.items():
            if k > h - 24:
                n, rej = n + a, rej + r
        if n:
            bots[b] = {"orders": n, "approved": round(1 - rej / n, 3)}
    out = {"t": eng.now, "gross": round(gross, 4), "bots": bots}
    if folder is not None:
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / "utilization.json").write_text(json.dumps(out, ensure_ascii=False))
    return out


def line(folder: Path, book: str) -> str:
    try:
        u = json.loads((Path(folder) / "utilization.json").read_text())
    except (OSError, ValueError):
        return f"⚙️ Капитал в работе ({book}): данных ещё нет"
    low = [f"{b} {v['approved']:.0%} из {v['orders']}" for b, v in u.get("bots", {}).items()
           if v["orders"] >= 10 and v["approved"] < LOW_APPROVE]
    mark = "⚠️" if u["gross"] < LOW_GROSS or low else "✅"
    s = f"{mark} Капитал в работе ({book}): {u['gross']:.0%} от разрешённого"
    if low:
        s += "; мозг почти всё отклоняет: " + ", ".join(low[:5]) + " — части модели спорят, разбор Центру"
    return s
