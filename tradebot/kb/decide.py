"""Механизм решения мозга по базе трейдера (03.12, Станислав: «как решают крупные игроки — тысячи стратегий, но мозг
решает и применяет»). Раз в час, по пяти шагам, как разбор у фондов:

1. Ситуация и уверенность: действующие полки распознавателя, их проверка на истории (kb/proven.py) и доверие —
   как часто прогноз по этой ситуации сбывался вживую (сверка прогноз → факт через 24 ч).
2. Какие стратегии подходят: учебные стратегии каталога под режим, у каждой — статус проверки на истории
   («проверено» / «работает в ситуации» / «гипотеза» / «не подтверждено») и живой итог за 30 дней по этой ситуации.
3. Веса: не «одна на всё», а доли по проверке × советам полок × живому итогу. Непроверенное получает только
   учебный минимум. Уверенность режет общую долю кошелька (не больше ×1, только вниз).
4. Почему не другие и что опровергнет решение: причина у каждой выключенной стратегии и условие выхода из решения.
5. Журнал обоснований `kb_decisions.csv` + сверка прогноза с фактом через 24 ч → доверие к ситуации (`kb_decide.json`).

Исполнение и риск остаются в коде (стопы, предохранитель кошелька, риск-офис, стоп-кран). Решение влияет на доли
учебного кошелька только при KB_FIT=on; до конца проверки базы (Станислав 03.12 07:25) оно только пишется в журнал —
доверие копится заранее.
"""
from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path

JOURNAL, STATE = "kb_decisions.csv", "kb_decide.json"
H = 24                                   # горизонт прогноза, часов
ALPHA = 0.05                             # скорость обучения доверия (≈ последние 20 сверок)
RN = {"up": "рост", "down": "падение", "range": "боковик", "shock": "шок"}
SIT = {"up": "рост", "down": "падение", "range": "боковик", "shock": "падение"}

# Учебная стратегия каталога → её точная модель в проверке на истории (kb/proof.py). Нет пары — гипотеза.
PROOF_OF = {"rally_short": "bot_rally_short50", "capit_bounce": "bot_capit_bounce", "retest_short": "bot_retest_short",
            "trend_down": "trend_down"}
# Проверена только упрощённая родственница (без фильтров бота) — сама стратегия остаётся гипотезой, но мозг видит итог
SIMILAR = {"rally_short": "rally_short", "retest_short": "range_break_retest"}

# Множитель доли по статусу проверки на истории
P_PROVEN, P_SIT, P_SIT_OTHER, P_WEAK, P_FEW, P_HYP, P_FAILED = 1.0, 0.8, 0.15, 0.4, 0.3, 0.3, 0.15


def proof(strategy: str) -> dict:
    """Статус стратегии по проверке на истории: {verdict, sits, line}. Нет проверки — гипотеза."""
    try:
        from .proven import STRATEGIES as PS
    except ImportError:                  # таблица ещё не сгенерирована
        PS = {}
    from .priority import BEST            # 03.12 уровень 3: стратегии лучших с техосмотром в своей ситуации
    if strategy in BEST:
        b = BEST[strategy]
        return {"verdict": "гипотеза лучших", "sits": [], "regimes": set(b["regimes"]), "line": b["line"]}
    from .ours import HISTORY            # 04.12 техосмотр наших гибридов по режимам (отдел гибридов)
    if strategy in HISTORY:
        v, line = HISTORY[strategy]
        return {"verdict": v, "sits": [], "line": line}
    r = PS.get(PROOF_OF[strategy]) if strategy in PROOF_OF else None if strategy in SIMILAR else PS.get(strategy)
    if r:
        return r
    sim = PS.get(SIMILAR.get(strategy, ""))
    if sim:
        return {"verdict": "гипотеза", "sits": [], "line": f"сама не проверялась; упрощённая версия без фильтров "
                f"бота «{sim['name']}»: {sim['verdict']} ({sim['line']})"}
    return {"verdict": "гипотеза", "sits": [], "line": "на истории не проверялась"}


def shelf_proof(sid: str) -> str:
    try:
        from .proven import SHELVES as PH
    except ImportError:
        PH = {}
    return (PH.get(sid) or {}).get("verdict", "не проверена")


def p_factor(pr: dict, key: str, shelves: list[str] | None = None) -> tuple[float, str]:
    v = pr["verdict"]
    inside = [sh for sh in (shelves or []) if sh in (pr.get("in_shelf") or {})]
    if inside and v != "проверено":
        return P_SIT, "проверено внутри действующей полки: " + "; ".join(pr["in_shelf"][sh] for sh in inside)
    if v == "проверено":
        return P_PROVEN, "проверено на истории"
    if v == "гипотеза лучших":
        if key in pr.get("regimes", ()):
            return P_SIT, "как у лучших фондов, техосмотр истории в этой ситуации: " + pr["line"]
        return P_SIT_OTHER, "как у лучших, но проверена для другой ситуации — учебный минимум"
    if v.startswith("работает в ситуации"):
        if SIT.get(key) in pr.get("sits", []):
            return P_SIT, f"проверено в ситуации «{SIT[key]}»"
        return P_SIT_OTHER, f"работает только в «{', '.join(pr.get('sits', []))}», сейчас другое — учебный минимум"
    if v == "слабо":
        return P_WEAK, "на истории слабо"
    if v == "мало сделок":
        return P_FEW, "на истории мало сделок"
    if v == "гипотеза":
        return P_HYP, "гипотеза, на истории не проверялась — учебный размер"
    return P_FAILED, "на истории не подтвердилась — учебный минимум"


# ------------------------------------------------------------------ состояние: доверие и прогнозы в ожидании
def _load(sd) -> dict:
    try:
        return json.loads((Path(sd) / STATE).read_text())
    except (OSError, ValueError, TypeError):
        return {"trust": {}, "pending": [], "n": {}}


def _save(sd, st: dict) -> None:
    (Path(sd) / STATE).write_text(json.dumps(st, ensure_ascii=False, indent=1))


def _btc(e) -> list:
    return (getattr(e, "hist", {}) or {}).get("BTC") or []


def _ema(xs, n):
    k, v = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        v = x * k + v * (1 - k)
    return v


def forecast(key: str) -> str:
    return {"down": "BTC через 24 ч ниже", "up": "BTC через 24 ч выше", "shock": "BTC через 24 ч ниже",
            "range": "BTC через 24 ч в пределах ±3%"}.get(key, "")


def hit(key: str, ret: float) -> bool | None:
    if key in ("down", "shock"):
        return ret < 0
    if key == "up":
        return ret > 0
    if key == "range":
        return abs(ret) < 0.03
    return None


def refute(key: str, e) -> tuple[str, bool]:
    """Условие, которое опровергает решение, и сработало ли оно сейчас."""
    h = _btc(e)
    cl = [b.close for b in h[-300:]]
    if len(cl) < 80:
        return "", False
    ema72, r24 = _ema(cl, 72), cl[-1] / cl[-25] - 1
    above2 = cl[-1] > ema72 and cl[-2] > _ema(cl[:-1], 72)
    below2 = cl[-1] < ema72 and cl[-2] < _ema(cl[:-1], 72)
    if key in ("down", "shock"):
        return ("BTC два часа выше EMA 72 ч или +3% за сутки — падение опровергнуто, новые шорты кошелька стоп",
                above2 or r24 > 0.03)
    if key == "up":
        return ("BTC два часа ниже EMA 72 ч или −3% за сутки — рост опровергнут, новые лонги кошелька стоп",
                below2 or r24 < -0.03)
    if key == "range":
        hi, lo = max(cl[-72:-1]), min(cl[-72:-1])
        return ("BTC вышел за диапазон 72 ч — боковик опровергнут", cl[-1] > hi or cl[-1] < lo)
    return "", False


def reconcile(st: dict, e) -> list[str]:
    """Прогнозы старше 24 ч сверяются с фактом по свечам BTC; доверие к режиму двигается к 1 (сбылся) или 0."""
    h = _btc(e)
    if not h:
        return []
    by_t = {int(b.t) // 3600 * 3600: b.close for b in h[-400:]}
    keep, out = [], []
    for p in st.get("pending", []):
        t1 = p["t"] + H * 3600
        if t1 not in by_t:
            if t1 > (h[-1].t if h else 0) or p["t"] > h[-1].t - 300 * 3600:
                keep.append(p)               # горизонт ещё не наступил (или свеча будет) — ждём
            continue
        ret = by_t[t1] / p["px"] - 1
        ok = hit(p["key"], ret)
        if ok is None:
            continue
        tr = st.setdefault("trust", {}).get(p["key"], 0.5)
        st["trust"][p["key"]] = round(tr + ALPHA * ((1.0 if ok else 0.0) - tr), 4)
        st.setdefault("n", {})[p["key"]] = st.get("n", {}).get(p["key"], 0) + 1
        out.append(f"{RN.get(p['key'], p['key'])}: {'сбылся' if ok else 'не сбылся'} ({ret:+.1%})")
    st["pending"] = keep[-60:]
    return out


# ------------------------------------------------------------------ само решение
def decide(e, key: str, hits: list[dict], table: dict | None = None, trust: float = 0.5) -> dict:
    """Решение на час: ситуация, уверенность, кандидаты с весами, отказы с причинами, условие опровержения."""
    from . import SHELF
    from ..crypto import toolkit
    from .learn import MIN_N, TIME_SHELVES
    mk = [h for h in hits if h["id"] not in TIME_SHELVES and h["id"] != "no_shelf"]
    top = mk[0] if mk else None
    sh_ok = [h for h in mk if shelf_proof(h["id"]) == "подтверждается"]
    base = (top["score"] if top else 0.3)
    conf = round(min(1.0, max(0.1, base * (1.0 if (top and top in sh_ok) else 0.8) * (0.5 + trust))), 2)
    ref, refuted = refute(key, e)
    if refuted:
        conf = round(conf * 0.5, 2)
    cands, off = {}, {}
    from . import live as _live
    ld = _live.load(getattr(getattr(e, "cfg", None), "state_dir", None))
    for s in toolkit.all_specs().values():
        if s["status"] != "school":
            continue
        n = toolkit.PREFIX + s["id"]
        if key not in s["regimes"]:
            off[n] = f"не для режима «{RN.get(key, key)}»"
            continue
        pr = proof(s["id"])
        pf, pwhy = p_factor(pr, key, [h["id"] for h in mk])
        adv = [h for h in mk if s["id"] in (SHELF.get(h["id"]) or {}).get("strategies", [])]
        sf = min(2.0, 1 + sum(0.5 * h["score"] * (1.0 if h in sh_ok else 0.5) for h in adv))
        lf, live = 1.0, ""
        for h in mk:
            c = ((table or {}).get(h["id"]) or {}).get(n)
            if c and c["n"] >= MIN_N:
                lf *= 1.25 if c["pnl"] > 0 else 0.5 if c["pnl"] < 0 else 1.0
                live += f"; вживую в «{h['id']}» {c['pnl']:+.0f}$ за {c['n']} сделок"
        lv, lvwhy = _live.factor(ld, _live.strategy_of(s["id"]) or s["id"], key)   # 03.12 А-7: живое по режиму
        if lvwhy:
            lf *= lv
            live += "; " + lvwhy
        w = pf * sf * lf
        why = pwhy + (f"; советуют полки {', '.join(h['id'] for h in adv)}" if adv else "") + live
        cands[n] = {"w": round(w, 3), "why": why, "proof": pr["verdict"], "line": pr.get("line", "")}
    tot = sum(c["w"] for c in cands.values()) or 1.0
    for c in cands.values():
        c["share"] = round(c["w"] / tot, 3)
    return {"key": key, "regime": RN.get(key, key), "shelves": [h["id"] for h in mk[:4]], "conf": conf,
            "trust": round(trust, 2), "scale": round(0.5 + 0.5 * conf, 2), "cands": cands, "off": off,
            "forecast": forecast(key), "refute": ref, "refuted": refuted, "live": ld.get("cover", {})}


def text(d: dict) -> str:
    if not d:
        return "🧭 Решение по базе: ещё не принималось (раз в час, после первого часа работы)."
    on = os.getenv("KB_FIT", "off").lower() not in ("off", "no", "0")
    lines = [f"🧭 Решение по базе ({'влияет на доли кошелька' if on else 'только журнал, KB_FIT=off'}):",
             f"  Ситуация: {d['regime']}; полки {', '.join(d['shelves']) or '—'}; уверенность {d['conf']:.0%} "
             f"(доверие к прогнозу режима {d['trust']:.0%})"]
    for n, c in sorted(d["cands"].items(), key=lambda x: -x[1]["share"]):
        try:
            from .priority import tag
            lv = tag(n) + " "
        except Exception:  # noqa: BLE001
            lv = ""
        lines.append(f"  ✓ {lv}{n} — {c['share']:.0%}: {c['why']}")
    for n, why in d["off"].items():
        lines.append(f"  ✗ {n}: {why}")
    lines.append(f"  Прогноз: {d['forecast']}. Опровергнет: {d['refute'] or '—'}"
                 + (" — СРАБОТАЛО, доля кошелька вдвое" if d.get("refuted") else ""))
    return "\n".join(lines)


def hour(e, hits: list[dict]) -> dict:
    """Раз в час из kb.note_main: сверка старых прогнозов, решение, строка в журнал. Ошибки торговлю не трогают."""
    from ..crypto import toolkit
    from . import learn
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    persist = bool(sd) and getattr(e, "persist", True)
    st = _load(sd) if persist else {"trust": {}, "pending": []}
    checked = reconcile(st, e)
    key = toolkit.regime(e) or "range"
    table = getattr(e, "_kb_table", None) or (learn.load(sd) if sd else {})
    d = decide(e, key, hits, table, st.get("trust", {}).get(key, 0.5))
    d["checked"] = checked
    h = _btc(e)
    t = int(getattr(e, "now", 0) or time.time()) // 3600 * 3600
    if h and persist:
        st["live"] = d.get("live", {})            # А-7: доля стратегий базы с живым вердиктом (доказательство в плане)
        if not any(p["t"] == t for p in st["pending"]):
            st["pending"].append({"t": t, "key": key, "px": h[-1].close})
        _save(sd, st)
        p = Path(sd) / JOURNAL
        new = not p.exists()
        with p.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["t", "regime", "shelves", "conf", "trust", "weights", "off", "forecast", "refute",
                            "refuted", "checked"])
            w.writerow([t, key, " ".join(d["shelves"]), d["conf"], d["trust"],
                        " ".join(f"{n}={c['share']}" for n, c in d["cands"].items()),
                        " | ".join(f"{n}: {y}" for n, y in d["off"].items()), d["forecast"], d["refute"],
                        int(d["refuted"]), " | ".join(checked)])
    return d


def fit(e, name: str) -> tuple[float, str]:
    """Для toolkit.weights: множитель доли рукава по решению часа (доля внутри кошелька × уверенность)."""
    d = getattr(e, "_kb_decision", None)
    if not d:
        return 1.0, ""
    c = d["cands"].get(name)
    if not c:
        return 1.0, ""
    k = len(d["cands"]) or 1
    return round(c["share"] * k * d["scale"], 3), c["why"]
