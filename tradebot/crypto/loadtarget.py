"""Таргет загрузки портфеля (04.12, Станислав: «отклонил одно — запусти другое, капитал распределяется полностью»;
карточки 10:16 и 10:26 UTC: экспозиция ступенями 100 → 250 → 500%, дневной риск — VaR 99% ≤3%).

Как у CTA-фондов (Man AHL, Winton — таргет волатильности портфеля) и мультистратов (Millennium, Citadel — незанятая
ёмкость уходит тем, у кого есть идеи): раз в минуту считаем дефицит «ступень − факт» по деньгам в работе и раздаём
его рукавам ядра, которые реально торгуют (позиция или одобренный вход за LOAD_ACTIVE_H часов), множителем капитала
k ≥ 1: рукав с k = 2 считает размер заявки и свою книгу стопов от удвоенного капитала. Рамки не меняются — их держат
законы и проверки входа: сделка ≤1% (Р-9), VaR счёта ≤3% и чистая ≤100% (riskdial, PR 412), бета, 50% на стратегию.
Рукав в минусе на ≥30 сделках множителя не получает (honest-мерка нового счёта).

LOAD_TARGET — ступень (доля счёта, 0 — выкл), LOAD_K_MAX — потолок множителя (жёсткий верх 5), LOAD_ACTIVE_H — окно.
"""
from __future__ import annotations

import os

K_CEIL = 5.0
TRADE_RISK_MAX = 0.01                # Р-9: риск одной сделки до стопа ≤1% счёта при любом множителе


def _f(k: str, d: float) -> float:
    try:
        return float(os.getenv(k, "") or d)
    except ValueError:
        return d


def target() -> float:
    return max(0.0, _f("LOAD_TARGET", 0.0))


# ---------- 05.12 лестница загрузки 100 → 250 → 500% (вторая заливка; карточки 04.12 10:16/10:26 UTC, «ступень
# поднимает аудитор: 4–6 ч и ≥15 сделок без нарушений») ----------
# Ступень — потолок валовой экспозиции, к которому таргет тянет деньги в работе (рамка, а не цель: норма загрузки —
# риск-бюджет, карточка 05.12). Законы не меняются ни на одной ступени: сделка ≤ TRADE_RISK_MAX, дневной VaR ≤ потолка,
# чистая ≤100%, стоп у каждой позиции. Вверх — только по условиям (время, сделки, без нарушений, ступень реально
# занята); любое нарушение — сразу ступенью ниже, счётчики с нуля. Живые деньги — всегда первая ступень.
# LOAD_LADDER=on|off (off — постоянный LOAD_TARGET как раньше), LOAD_STAGES="1,2.5,5".

def ladder_on() -> bool:
    return os.getenv("LOAD_LADDER", "off").lower() in ("on", "1", "yes")


def stages() -> list[float]:
    try:
        v = [float(x) for x in os.getenv("LOAD_STAGES", "1,2.5,5").split(",") if x.strip()]
    except ValueError:
        v = []
    return sorted(min(max(x, 0.01), 5.0) for x in v) or [1.0]


try:                                   # учебный режим «Торговой модели» (learning.py, вторая заливка)
    from . import learning as _learning_mod
except ImportError:  # pragma: no cover — до слияния 2b
    _learning_mod = None


def _learning() -> bool:
    """Учебный режим демо — один флаг с «Торговой моделью» (learning.on(): LEARNING_MODE=on и не живые деньги).
    Лестнице он ускоряет условия подъёма; лимиты берутся из learning (trade_k, day_law), своих цифр здесь нет."""
    if _learning_mod is not None:
        return bool(_learning_mod.on())
    return False


def trade_risk_max() -> float:
    """Р-9: риск одной сделки до стопа, доля счёта. Учебный режим поднимает его только через learning.trade_k()
    («да» Станислава 05.12 08:29 UTC в ветке «Торговая модель»)."""
    k = float(_learning_mod.trade_k()) if _learning_mod is not None and _learning() else 1.0
    return TRADE_RISK_MAX * k


def day_law() -> float:
    base = 0.03
    return float(_learning_mod.day_law(base)) if _learning_mod is not None and _learning() else base


def _need() -> tuple[float, int]:
    if _learning():
        return _f("LADDER_MIN_H_LEARN", 2.0), int(_f("LADDER_MIN_TRADES_LEARN", 10))
    return _f("LADDER_MIN_H", 4.0), int(_f("LADDER_MIN_TRADES", 15))


def _trades(eng) -> int:
    return sum((getattr(sl, "wins", 0) or 0) + (getattr(sl, "losses", 0) or 0)
               for b, sl in eng.account.sleeves.items() if not b.startswith("sch_") and b != "hedge")


def violations(eng, st: dict) -> list[str]:
    """Нарушения на ступени: позиция без стопа, дневной риск книги выше потолка ядра (с допуском 10%), просадка от
    пика ступени ≥ LADDER_DD, день в минусе ≥ LADDER_DAY (доля дневного закона). Каждое — откат на ступень вниз."""
    out = []
    p = eng.prices or {}
    eq = eng.account.equity(p) or 0.0
    peak = max(float(st.get("peak") or 0.0), eq)
    st["peak"] = peak
    if peak > 0 and (peak - eq) / peak >= _f("LADDER_DD", 0.03):
        out.append(f"просадка от пика ступени {(peak - eq) / peak:.1%}")
    try:
        from . import center_pack
        bad = [f"{x['name']} {x['coin']}" for x in center_pack.positions(eng) if x.get("stop") is None]
        if bad:
            out.append("позиция без стопа: " + ", ".join(bad[:2]))
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import riskdial
        d = riskdial._day(eng)
        if d <= -_f("LADDER_DAY", 2 / 3) * day_law():           # 2/3 дневного закона — откат раньше закона
            out.append(f"день {d:+.1%}")
        if os.getenv("RISK_CORE_MODE", "stops").lower() == "var" and riskdial.core_cap_on(eng):
            r, _ = riskdial.var_risk(eng)
            cap = riskdial.core_cap_usd(eng)
            if cap > 0 and r > cap * 1.1:
                out.append(f"дневной риск ${r:.0f} выше потолка ${cap:.0f}")
    except Exception:  # noqa: BLE001
        pass
    return out


def _ladder_file(eng):
    from pathlib import Path
    d = getattr(getattr(eng, "cfg", None), "state_dir", None)
    return Path(d) / "load_ladder.json" if d else None


def ladder(eng) -> float:
    """Текущая ступень (доля счёта) с пересчётом условий раз в LADDER_EVERY_MIN минут; состояние — eng.ladder и
    load_ladder.json (переживает перезапуск)."""
    import json
    st = getattr(eng, "ladder", None)
    if st is None:
        st = {}
        f = _ladder_file(eng)
        try:
            if f is not None and f.exists():
                st = json.loads(f.read_text())
        except (OSError, ValueError):
            st = {}
        eng.ladder = st
    S = stages()
    now = float(getattr(eng, "now", 0) or 0)
    eq = eng.account.equity(eng.prices or {}) or 0.0
    try:
        from . import fastmode
        live = fastmode.live_money()
    except Exception:  # noqa: BLE001
        live = False
    i = min(int(st.get("i", 0)), len(S) - 1)
    if "since" not in st:
        st.update(i=0, since=now, n0=_trades(eng), peak=eq, why="старт лестницы")
    if live:
        i = 0
    elif now - float(st.get("checked", 0)) >= _f("LADDER_EVERY_MIN", 5.0) * 60:
        st["checked"] = now
        bad = violations(eng, st)
        if bad:
            if i > 0:
                i -= 1
                st["why"] = "откат: " + "; ".join(bad)
            st.update(since=now, n0=_trades(eng), peak=eq, bad="; ".join(bad))
        elif i < len(S) - 1:
            h, n = _need()
            gross = eng.account.notional(eng.prices or {}) / eq if eq > 0 else 0.0
            hours = (now - float(st["since"])) / 3600
            done = _trades(eng) - int(st.get("n0", 0))
            if hours >= h and done >= n and gross >= _f("LADDER_FILL", 0.8) * S[i]:
                i += 1
                st.update(since=now, n0=_trades(eng), peak=eq, bad="",
                          why=f"вверх: {hours:.1f} ч, {done} сделок без нарушений, валовая {gross:.0%}")
            st["wait"] = (f"до ступени {S[i + 1]:.0%}: {hours:.1f}/{h:g} ч, {done}/{n} сделок, "
                          f"валовая {gross:.0%} из нужных {_f('LADDER_FILL', 0.8) * S[i]:.0%}") if i < len(S) - 1 else ""
        if i != st.get("i"):
            st["i"] = i
        f = _ladder_file(eng)
        try:
            if f is not None:
                f.write_text(json.dumps(st, ensure_ascii=False))
        except OSError:
            pass
    st["i"] = i
    st["stage"] = S[i]
    return S[i]


def k_max() -> float:
    return min(max(1.0, _f("LOAD_K_MAX", 3.0)), K_CEIL)


def _active(eng, now: float) -> set:
    h = _f("LOAD_ACTIVE_H", 1.0) * 3600
    opens = getattr(getattr(eng, "brain", None), "opens", None) or {}
    out = set()
    for b, sl in eng.account.sleeves.items():
        if any(getattr(p, "qty", 0) for p in sl.positions.values()):
            out.add(b)
            continue
        dq = opens.get(b)
        if dq and dq[-1] > now - h:
            out.add(b)
    return out


def _losers(eng) -> set:
    """Рукава в минусе на ≥30 закрытых сделках нового счёта — без множителя (правило 30 сделок)."""
    out = set()
    for b, sl in eng.account.sleeves.items():
        n = (getattr(sl, "wins", 0) or 0) + (getattr(sl, "losses", 0) or 0)
        if n >= 30 and (getattr(sl, "realized", 0.0) - getattr(sl, "fees", 0.0)) < 0:
            out.add(b)
    return out


def tick(eng) -> dict:
    """Пересчитать множители k рукавов ядра основного. {бот: k}; пишет bot.load_k и eng.load_state."""
    bots = getattr(eng, "bots", None) or []
    T = target()
    if T > 0 and ladder_on() and getattr(eng, "arena_names", None) is None:
        T = ladder(eng)                   # 05.12 лестница 100 → 250 → 500% вместо постоянного LOAD_TARGET
    if T <= 0 or getattr(eng, "arena_names", None) is not None:
        for b in bots:
            if getattr(b, "load_k", 1.0) != 1.0:
                b.load_k = 1.0
        return {}
    p = eng.prices or {}
    eq = eng.account.equity(p) or 0.0
    if eq <= 0:
        return {}
    gross = eng.account.notional(p) / eq
    now = getattr(eng, "now", 0) or 0
    act = _active(eng, now) - _losers(eng)
    kmax = k_max()
    # дефицит: во сколько раз надо поднять деньги в работе; раздаём активным одинаковым множителем
    k = 1.0 if gross >= T else min(kmax, T / max(gross, T / kmax))
    out = {}
    sls = eng.account.sleeves
    for b in bots:
        kb = k if b.name in act else 1.0
        sl = sls.get(b.name)
        if kb > 1 and sl is not None and sl.equity(p) < sl.capital:
            # аудитор п. 2: дефицит — по честному итогу (закрытые + переоценка открытых): рукав в минусе берёт
            # половину добавки, в плюсе — всю
            kb = 1 + (kb - 1) / 2
        b.load_k = kb
        if kb != 1.0:
            out[b.name] = round(kb, 3)
    eng.load_state = {"t": now, "target": T, "gross": round(gross, 4), "k": round(k, 3), "bots": out}
    if ladder_on():
        lad = getattr(eng, "ladder", None) or {}
        eng.load_state["ladder"] = {k_: lad.get(k_) for k_ in ("stage", "why", "wait", "bad")}
    return out


def k_of(eng, bot: str) -> float:
    for b in getattr(eng, "bots", None) or ():
        if b.name == bot:
            return float(getattr(b, "load_k", 1.0) or 1.0)
    return 1.0
