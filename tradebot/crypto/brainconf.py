"""Уверенность мозга для слоя динамичных лимитов (riskdial, ветка лимитов 04.12).

Мозг отдаёт на каждый вход один множитель conf 0,5…2 по ЖИВОМУ доказательству стратегии в текущем режиме рынка
(kb/live.py, та же мерка, что у отборщика kb/select.size_of), число доводов «отца» (pessimist.objections, в том числе
«одна ставка») и флаг proven (≥30 сделок, вердикт «работает»). Итог и потолки считает riskdial.conviction:
×>1 запрещён при любом доводе отца и без proven, вместе с правом boost — не больше ×2.

Как у фондов (CTA/мультистрат): размер ставки растёт только у доказанной стратегии и только в её режиме;
опровергнутая вживую режется вдвое, новая — чуть ниже нормы.
"""
from __future__ import annotations

PROVEN_N = 30
# уровень отборщика → conf: опровергнуто вживую ×0,5, доказано ≥30 в плюс ×1,5, остальное норма ×1.
# Новые и учебные — ×1, а не ниже: размер ядра и так режет отборщик, а Станиславу нужна загрузка (04.12 «100%»).
CONF = {0.0: 0.5, 0.25: 1.0, 0.5: 1.0, 1.0: 1.0, 1.25: 1.5}


def _live(eng) -> dict:
    """kb_live раз в час на движок (файл маленький, но вход бывает часто)."""
    h = int(float(getattr(eng, "now", 0) or 0)) // 3600
    c = eng.__dict__.get("_bconf_live")
    if c and c[0] == h:
        return c[1]
    lv = {}
    try:
        from ..kb import live as kblive
        sd = getattr(getattr(eng, "cfg", None), "state_dir", None)
        lv = kblive.load(sd) if sd else {}
    except Exception:  # noqa: BLE001
        lv = {}
    eng.__dict__["_bconf_live"] = (h, lv)
    return lv


def conf(eng, bot: str, coin: str, sign: int) -> dict | None:
    from ..kb import live as kblive
    from ..kb import select
    from . import pessimist, toolkit
    sid = kblive.strategy_of(bot)
    out = {"conf": 1.0, "why": "стратегия вне базы — норма", "objections": 0, "proven": False}
    if sid:
        lv = _live(eng)
        key = toolkit.regime(eng) or "range"
        size, lvl, why = select.size_of(sid, key, lv)
        c = (((lv.get("strategies") or {}).get(sid) or {}).get("by") or {}).get(key) or {}
        out.update(conf=CONF.get(size, 1.0), why=f"{lvl}: {why}",
                   proven=kblive.verdict_of(c) == "работает" and int(c.get("n", 0) or 0) >= PROVEN_N)
    try:
        sl = eng.account.sleeves.get(bot)
        pos = sl.pos(coin) if sl else None
        px = (getattr(eng, "prices", None) or {}).get(coin) or 0.0
        obj = pessimist.objections(eng, getattr(eng, "brain", None), bot, coin, 1 if sign > 0 else -1, px, pos)
        out["objections"] = sum(w for _, w in obj)
        if obj:
            out["why"] += "; отец: " + "; ".join(w for w, _ in obj)
    except Exception:  # noqa: BLE001
        pass
    return out


def register() -> None:
    try:
        from . import riskdial
        riskdial.register_conf(conf)
    except Exception:  # noqa: BLE001
        pass
