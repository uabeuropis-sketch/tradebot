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
import os
from collections import Counter
from pathlib import Path

LOW_GROSS, LOW_APPROVE = 0.25, 0.30


def util_min() -> float:
    """02.12 правило Станислава «весь депозит работает» (решение 01.12): брутто-позиция основного ниже этой доли
    капитала (без плеча) дольше UTIL_LOW_H часов — жёсткая тревога чекапа и вызов Центра (checkup.check_utilization)."""
    return float(os.getenv("UTIL_MIN", "0.5"))


def measure() -> str:
    """04.12 карточка Станислава «2%, мерить риском» (П-036): загрузку меряем как фонды — долей риск-бюджета в работе
    (риск всех позиций до стопов / разрешённый риск), а не долларами в позициях. При стопах ~10% от цены «90% долларами»
    было бы ~9% счёта под стопами — втрое больше дневного стопа. UTIL_MEASURE=gross — по-старому, доллары без плеча."""
    # 05.12 00:48 UTC карточка Станислава: загрузку меряем риск-бюджетом (risk_use) — одна норма везде; деньги,
    # экспозиция и залог — справочно рядом; рамки плеча — лимиты, а не цель. gross — только откат.
    v = os.getenv("UTIL_MEASURE", "risk").lower()
    return v if v in ("risk", "gross") else "risk"


def _pos_floor(eng, sl) -> float:
    """Нижняя граница риска позиций рукава: объём × минимальное расстояние стопа (1,5 часового диапазона монеты).
    Стоп в безубытке не обнуляет риск: позиция в рынке и качается вместе с ним (ИИ-критик PR #310)."""
    from . import pilot
    r = 0.0
    for c, p in sl.positions.items():
        q = abs(getattr(p, "qty", 0) or 0)
        if q > 1e-12:
            r += q * pilot.gold_floor(eng, c)
    return r


def risk_budget(eng) -> tuple[float, float]:
    """(риск всех позиций основного до стопов $, разрешённый риск $). Разрешённый: у каждого бота ядра
    GOLDEN_BOOK_RISK его капитала (pilot.book_risk), у учебного кошелька — SCHOOL_BOOK_RISK кошелька.
    Риск рукава — не меньше «объём × минимальное расстояние стопа» (безубыток ≠ нулевой риск)."""
    from . import pilot, toolkit
    p = eng.prices or {}
    used = budget = 0.0
    wallet = None
    for b, sl in eng.account.sleeves.items():
        try:
            used += max(pilot.open_risk(eng, b), _pos_floor(eng, sl))
            if toolkit.is_school(b):
                if wallet is None:
                    wallet = toolkit.base(b, eng.account, p) or 0.0
                continue
            budget += pilot.book_risk(eng, b) * max(sl.equity(p), 0.0)
        except Exception as ex:  # noqa: BLE001 — мерка не должна ломать цикл
            print(f"utilization risk error {b}: {type(ex).__name__}: {ex}", flush=True)
    try:
        budget += toolkit.book_risk() * (wallet or 0.0)
    except Exception as ex:  # noqa: BLE001
        print(f"utilization school budget error: {type(ex).__name__}: {ex}", flush=True)
    return used, budget


def _combine(used: float, budget: float, gross1: float) -> float:
    """Мерка «риск» (карточка Станислава 05.12): доля риск-бюджета в работе — и только она; доллары в позициях —
    справочно (было: большая из двух — норма «засчитывала» доллары без риска). Бюджет не посчитался — доллары
    (сбой расчёта не должен читаться как 0% и снимать паузы каждую минуту; ИИ-критик PR #310)."""
    if budget <= 0:
        return gross1
    return used / budget


def load(eng) -> float:
    """Загрузка по выбранной мерке: доля риск-бюджета в работе (не меньше доли долларов) или доллары / капитал."""
    p = eng.prices or {}
    gross1 = eng.account.notional(p) / (eng.account.equity(p) or 1.0)
    if measure() == "risk":
        used, budget = risk_budget(eng)
        return _combine(used, budget, gross1)
    return gross1


def label() -> str:
    return "риск-бюджета" if measure() == "risk" else "капитала"


def use_of(u: dict) -> float:
    """Загрузка из снимка utilization.json — одна норма для всех читателей (чекап, обещания Д-68/Д-79, пульс Т4,
    балл готовности): мерка «risk» — risk_use, «gross» — доллары. Старые снимки — что есть."""
    if (u.get("measure") or measure()) == "risk" and u.get("risk_use") is not None:
        return float(u.get("risk_use") or 0)
    return float(u.get("use", u.get("gross1", u.get("gross", 0))) or 0)


def exposure(eng, risk_usd: float | None = None) -> dict:
    """04.12 (Станислав: «1 к 1 на все деньги — глупо»; рамки карточки A: валовая до 500%, чистая ≤100%, залог ≤50%):
    четыре цифры загрузки в долях счёта — экспозиция (валовая), чистая (лонг − шорт), залог (объём / плечо позиции)
    и риск до стопов. Плечо позиции — riskdial.pos_leverage, если ветка лимитов его дала, иначе плечо счёта."""
    p = eng.prices or {}
    eq = eng.account.equity(p) or 1.0
    lev_acc = max(1.0, float(getattr(eng, "mult", 1.0) or 1.0))
    try:
        from . import riskdial
        pos_lev = getattr(riskdial, "pos_leverage", None)
    except Exception:  # noqa: BLE001
        pos_lev = None
    gross = net = margin = 0.0
    for name, sl in eng.account.sleeves.items():
        for c, ps in sl.positions.items():
            if not ps.qty or c not in p:
                continue
            n = ps.qty * p[c]
            gross += abs(n)
            net += n
            lev = lev_acc
            if pos_lev:
                try:
                    lev = max(1.0, min(float(pos_lev(eng, name, c)), lev_acc))
                except Exception:  # noqa: BLE001
                    lev = lev_acc
            margin += abs(n) / lev
    if risk_usd is None:
        risk_usd = risk_budget(eng)[0]
    return {"gross_pct": round(gross / eq, 4), "net_pct": round(net / eq, 4),
            "margin_pct": round(margin / eq, 4), "risk_pct": round(risk_usd / eq, 4)}


def _low_since(eng, folder, prev: dict) -> float:
    """С какого момента загрузка ниже нормы. 04.12 (Д-68/Д-79 «59% уже 40 ч»): отсчёт не раньше сброса счёта —
    простой старого счёта до обнуления новому не засчитываем (как сделки: epoch.cut)."""
    since = float(prev.get("low_since") or eng.now or 0)
    try:
        from . import epoch
        sd = getattr(getattr(eng, "cfg", None), "state_dir", None) or folder
        c = epoch.cut(sd) if sd else 0.0
        if c and since < c <= (eng.now or c):
            since = c
    except Exception:  # noqa: BLE001 — отсчёт простоя не должен ломать снимок
        pass
    return since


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
    gross1 = eng.account.notional(p) / eq
    why: Counter = Counter()
    for b, w in (getattr(eng.brain, "starve", None) or {}).items():
        for k, (_a, _r, c) in w.items():
            if k >= h - 2:
                why.update({f"{b}: {r}": n for r, n in c.items()})
    prev = {}
    if folder is not None:
        try:
            prev = json.loads((Path(folder) / "utilization.json").read_text())
        except (OSError, ValueError):
            prev = {}
    used, budget = risk_budget(eng)
    risk_use = used / budget if budget > 0 else 0.0
    use = _combine(used, budget, gross1) if measure() == "risk" else gross1
    low = use < util_min()
    out = {"t": eng.now, "gross": round(gross, 4), "gross1": round(gross1, 4), "measure": measure(),
           "use": round(use, 4), "risk_use": round(risk_use, 4), "risk_usd": round(used, 2),
           "risk_budget_usd": round(budget, 2), "bots": bots,
           "low_since": _low_since(eng, folder, prev) if low else None,
           "why": [f"{k} ×{v}" for k, v in why.most_common(5)],
           "paused": bool(getattr(eng, "paused", None)) or bool(getattr(eng, "brake_level", 0))}
    out["exposure"] = exposure(eng, used)
    try:                                   # 04.12 динамичные лимиты (riskdial.py): займы пула, уверенность, просадка
        from . import riskdial
        if getattr(eng, "arena_names", None) is None:
            out["dial"] = riskdial.snapshot(eng)
    except Exception:  # noqa: BLE001
        pass
    try:                                   # 04.12 зависимость от BTC — в часовой чекап (heartbeat.json → utilization)
        from . import factor
        x = factor.exposure(eng)
        out["beta"] = {k: x[k] for k in ("beta_usd", "beta_pct", "beta_share", "neutral_share", "gross_pct")}
        out["beta"]["cap"] = factor.cap_now(eng, x)
        out["beta"]["strong"] = factor.strong(eng)
    except Exception:  # noqa: BLE001
        pass
    lad = (getattr(eng, "load_state", None) or {}).get("ladder")
    if lad:                                # 05.12 лестница загрузки: ступень, почему, что ждём до следующей
        out["ladder"] = lad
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
    if "use" in u:
        mark = "⚠️" if u["use"] < util_min() or low else "✅"
        s = (f"{mark} В работе ({book}): {u['use']:.0%} " + ("риск-бюджета" if u.get("measure") == "risk" else "капитала")
             + f" (норма ≥ {util_min():.0%}); "
             + (f"долларами в позициях {u.get('gross1', 0):.0%} капитала" if u.get("measure") == "risk"
                else f"риск-бюджета в работе {u.get('risk_use', 0):.0%}"))
    else:
        mark = "⚠️" if u["gross"] < LOW_GROSS or low else "✅"
        s = f"{mark} Капитал в работе ({book}): {u['gross']:.0%} от разрешённого"
    ex = u.get("exposure")
    if ex:
        s += (f"; экспозиция {ex['gross_pct']:.0%}, чистая {ex['net_pct']:+.0%}, залог {ex['margin_pct']:.0%}, "
              f"риск до стопов {ex['risk_pct']:.1%} счёта")
    bt = u.get("beta")
    if bt:
        from .factor import ONE_BET_SHARE
        from .riskdial import beta_caps
        bc = beta_caps()
        BETA_CAP_EQ = bc["weak"]
        cap = bt.get("cap", BETA_CAP_EQ)
        hot = abs(bt["beta_pct"]) > cap or (bt["gross_pct"] >= 0.03 and bt["beta_share"] >= ONE_BET_SHARE)
        mode = ("сильный тренд BTC — торгуем его как тренд" if bt.get("strong") else
                f"режим BTC, в сильном тренде до ±{bc['strong']:.0%}" if cap > BETA_CAP_EQ + 1e-9 else
                f"слабый рынок BTC, в режиме ±{bc['neutral']:.0%}, в сильном тренде ±{bc['strong']:.0%}")
        s += (f"; {'⚠️ ' if hot else ''}бета к BTC {bt['beta_pct']:+.0%} счёта (потолок ±{cap:.0%}: {mode}), "
              f"{bt['beta_share']:.0%} денег в сделках — ставка на BTC (норма < {ONE_BET_SHARE:.0%}), "
              f"нейтральных {bt['neutral_share']:.0%}")
    if low:
        s += "; мозг почти всё отклоняет: " + ", ".join(low[:5]) + " — части модели спорят, разбор Центру"
    return s
