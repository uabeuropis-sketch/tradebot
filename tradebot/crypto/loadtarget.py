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
    return out


def k_of(eng, bot: str) -> float:
    for b in getattr(eng, "bots", None) or ():
        if b.name == bot:
            return float(getattr(b, "load_k", 1.0) or 1.0)
    return 1.0
