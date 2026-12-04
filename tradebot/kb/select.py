"""Отборщик стратегий мозга (04.12, Станислав: «мозг слепой и тупой — дай ему всё видение и всю базу; что подходит
под рынок, пусть решает сам и быстро; гипотеза или стратегия — решит результат на живом рынке, а не бюрократия»).

Цикл раз в час (из kb.note_main) и по запросу:
  1. рынок → полки: распознаватель kb.detect (74 полки по цифрам и календарю + метки по новостям, kb/sense.py);
  2. полки → стратегии: все стратегии, которые советуют действующие полки (вес полки = её балл);
  3. размер по НАШЕМУ живому доказательству, а не по ярлыку истории (история больше не запрет):
       классика лучших (у стратегии есть игроки базы или она в BEST)  ×0,5;
       прочая стратегия базы                                           ×0,25 (учебная ставка);
       работает у нас вживую в этом режиме (kb_live, ≥20 сделок, плюс, PF ≥1,1)  ×1,0;
       то же и ≥30 сделок в плюсе                                      ×1,25;
       не работает у нас вживую в этом режиме                          — вне книги (живое — главный судья);
       запрещённые (мартингейл и т. п., статус banned)                 — никогда;
  4. книга: до SELECT_N (6) стратегий, не больше 2 из одной категории, доля одной ≤ 50% (закон #282);
  5. исполнение: у стратегии есть бот на арене → он идёт в учебный кошелёк рукавом sch_* (не больше SELECT_ADD
     новых; добавленный рукав остаётся, отборщик только включает и выключает ему входы), доля = вес в книге × размер.

Законы риска не трогаются: стопы, Р-7 −3%/день, Р-9 ≤1% на сделку, предохранитель кошелька, стоп-кран, «против рынка».
Где действует: учебный кошелёк (постоянное «да») — KB_SELECT=on; ядро основного — KB_SELECT_MAIN=on только по «да»
Станислава. Состояние и обоснование — kb_select.json (в отчётах, в пульсе мозга).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

FILE = "kb_select.json"
CAT_MAX = 2
SHARE_MAX = 0.5
BACKGROUND_OK = {"no_shelf"}            # «не знаю» — берём нейтральные стратегии полки
_MEM: dict = {}


def _on(k: str, d: str) -> bool:
    return os.getenv(k, d).strip().lower() in ("on", "yes", "1")


def enabled() -> bool:
    return _on("KB_SELECT", "on")


def main_enabled() -> bool:
    return enabled() and _on("KB_SELECT_MAIN", "off")


def _n() -> int:
    try:
        return max(1, int(os.getenv("SELECT_N", "6")))
    except ValueError:
        return 6


def size_of(sid: str, key: str, live: dict) -> tuple[float, str, str]:
    """(размер, уровень, почему). 0 — вне книги."""
    from . import STRAT, STRAT_PLAYERS
    from .priority import BEST
    s = STRAT.get(sid) or {}
    if s.get("status") == "banned":
        return 0.0, "запрещено", "запрещённая стратегия (законы риска)"
    by = (((live or {}).get("strategies") or {}).get(sid) or {}).get("by", {})
    c = by.get(key) or {}
    v = c.get("verdict", "мало сделок")
    if v == "мало сделок" and (by.get("all") or {}).get("verdict") == "не работает":
        c, v = by["all"], "не работает"           # в этом режиме мало, но в целом у нас вживую минус
    if v == "не работает":
        return 0.0, "опровергнуто вживую", f"у нас вживую {c.get('pnl', 0):+.0f}$ за {c.get('n', 0)} сделок — вне книги"
    if v == "работает":
        wins = int(c.get("wins", 0) or 0)
        if wins >= 30:
            return 1.25, "доказано вживую ×1,25", f"у нас вживую {c['pnl']:+.0f}$, {c['n']} сделок, {wins} в плюс"
        return 1.0, "доказано вживую", f"у нас вживую {c['pnl']:+.0f}$ за {c['n']} сделок (PF {c.get('pf')})"
    if sid in BEST or STRAT_PLAYERS.get(sid):
        who = ", ".join(STRAT_PLAYERS.get(sid, [])[:2]) or "лучшие фонды"
        return 0.5, "классика лучших", f"торгуют {who}; у нас вживую пока {c.get('n', 0)} сделок — ×0,5"
    return 0.25, "учебная ставка", f"стратегия базы ({s.get('who', '')[:40]}); у нас вживую {c.get('n', 0)} сделок — ×0,25"


def arena_bot(sid: str, live: dict) -> str:
    """Бот арены, который исполняет стратегию: лучший по живому итогу, иначе сам id, если такой бот есть."""
    try:
        from ..crypto.arena import ARENA_BOTS
    except Exception:  # noqa: BLE001
        ARENA_BOTS = {}
    cands = []
    d = (((live or {}).get("strategies") or {}).get(sid) or {})
    for k in ("up", "down", "range"):
        cands += [b for b, _ in (d.get("by", {}).get(k, {}).get("best") or [])]
    cands += [x.split(":", 1)[1] for x in d.get("bots", []) if x.startswith("арена:")]
    cands.append(sid)
    import re
    base = [b.split("·")[0] for b in cands]
    for b in base:                         # сначала сам бот, потом копии (orig_*, *_a5, *_brain…)
        if b in ARENA_BOTS and not b.startswith(("orig_", "v1_")) and not re.search(r"_a\d+$", b):
            return b
    for b in base:
        if b in ARENA_BOTS:
            return b
    return ""


BTC_STRONG, BTC_WEAK = 0.05, 0.02
# 04.12 Станислав: «у битка сильный рынок — идём за ним (бета до 50%), слабый — не ориентируемся (15–25%)».
# Множитель счёта стратегии по категории: сильный BTC — направленные семьи вперёд; слабый — нейтральные книги и
# сделки отдельных монет, а то, что ездит на BTC (пробой, шорт падения), — назад. Потолок беты держит factor.py.
BTC_TILT = {"strong": {"trend": 1.25, "breakout": 1.25, "momentum": 1.25},
            "weak": {"neutral": 1.25, "mean_rev": 1.25, "grid": 1.15, "breakout": 0.75, "bear": 0.75}}
def _beta_cap(state: str) -> float:
    """Потолок беты для отчёта — от единственного владельца чисел riskdial.beta_caps (04.12)."""
    from tradebot.crypto import riskdial
    return riskdial.beta_caps()[state]


def btc_state(e) -> dict:
    """Сила рынка BTC по часовым свечам: ход за 72 ч, EMA24 против EMA72 и цена по ту же сторону.
    strong — |ход| ≥ 5% и всё в одну сторону; weak — |ход| < 2% или средние спорят; иначе neutral.
    beta_cap — потолок чистой беты к BTC (числа — riskdial.beta_caps)."""
    h = list((getattr(e, "hist", None) or {}).get("BTC") or [])
    if len(h) < 80:
        return {"state": "neutral", "dir": 0, "r72": None, "beta_cap": _beta_cap("neutral")}
    cl = [b.close for b in h[-200:]]

    def ema(xs, n):
        k, v = 2 / (n + 1), xs[0]
        for x in xs[1:]:
            v = x * k + v * (1 - k)
        return v
    r72 = cl[-1] / cl[-73] - 1
    e24, e72 = ema(cl, 24), ema(cl, 72)
    d = 1 if r72 > 0 else -1
    aligned = (e24 - e72) * d > 0 and (cl[-1] - e24) * d > 0
    st = "strong" if abs(r72) >= BTC_STRONG and aligned else "weak" if abs(r72) < BTC_WEAK or not aligned else "neutral"
    return {"state": st, "dir": d if st == "strong" else 0, "r72": round(r72, 4), "beta_cap": _beta_cap(st)}


def book(hits: list[dict], key: str, live: dict | None = None, have: set | None = None,
         btc: str | None = None) -> dict:
    """Книга по полкам: {"picks": [...], "skipped": [...], "shelves": [...]}. Чистая функция (тест без движка).
    have — стратегии, которые можно исполнить (бот арены или рукав кошелька); None — все."""
    from . import SHELF, STRAT
    from . import DETECT_KEY, BACKGROUND
    live = live or {}
    sc: dict[str, float] = {}
    via: dict[str, list[str]] = {}
    shelves = []
    for h in hits or []:
        sh = SHELF.get(h["id"])
        if not sh:
            continue
        if DETECT_KEY.get(h["id"], h["id"]) in BACKGROUND and h["id"] not in BACKGROUND_OK:
            continue
        shelves.append(h["id"])
        for sid in sh["strategies"]:
            if sid in STRAT:
                sc[sid] = sc.get(sid, 0.0) + float(h.get("score", 0.5))
                via.setdefault(sid, []).append(sh["name"])
    rows, skipped = [], []
    for sid, base in sc.items():
        k, lvl, why = size_of(sid, key, live)
        if k <= 0:
            skipped.append({"sid": sid, "why": why})
            continue
        if have is not None and sid not in have:
            skipped.append({"sid": sid, "why": "нет бота-исполнителя — задача арене"})
            continue
        bt = BTC_TILT.get(btc or "", {}).get(STRAT[sid]["cat"], 1.0)
        rows.append({"sid": sid, "name": STRAT[sid]["name"], "cat": STRAT[sid]["cat"], "score": round(base * k * bt, 3),
                     "size": k, "level": lvl, "why": why, "shelves": via[sid][:3]})
    rows.sort(key=lambda r: -r["score"])
    picks, cats = [], {}
    for r in rows:
        if len(picks) >= _n():
            skipped.append({"sid": r["sid"], "why": f"книга полна ({_n()})"})
            continue
        if cats.get(r["cat"], 0) >= CAT_MAX:
            skipped.append({"sid": r["sid"], "why": f"уже {CAT_MAX} из категории «{r['cat']}» — разнообразие"})
            continue
        cats[r["cat"]] = cats.get(r["cat"], 0) + 1
        picks.append(r)
    tot = sum(r["score"] for r in picks) or 1.0
    for r in picks:
        r["w"] = r["score"] / tot
    for _ in range(5):                    # потолок 50% на стратегию, лишнее — остальным
        over = [r for r in picks if r["w"] > SHARE_MAX]
        if not over or len(picks) < 2:
            break
        extra = sum(r["w"] - SHARE_MAX for r in over)
        for r in over:
            r["w"] = SHARE_MAX
        rest = [r for r in picks if r["w"] < SHARE_MAX]
        rs = sum(r["w"] for r in rest) or 1.0
        for r in rest:
            r["w"] += extra * r["w"] / rs
    for r in picks:
        r["w"] = round(r["w"], 3)
    return {"key": key, "shelves": shelves, "picks": picks, "skipped": skipped[:20]}


def _load(sd) -> dict:
    if not sd:
        return {}
    try:
        return json.loads((Path(sd) / FILE).read_text())
    except (OSError, ValueError):
        return {}


def _blocked(e) -> dict:
    """{бот: причина}: заявки бота за 30 мин почти все отклонены законами (brain.blocked). Только основной счёт."""
    br = getattr(e, "brain", None)
    if br is None or getattr(e, "arena_names", None) is not None or not hasattr(br, "blocked"):
        return {}
    try:
        return dict(br.blocked())
    except Exception:  # noqa: BLE001
        return {}


def heal_due(e, last: dict | None) -> bool:
    """04.12 (Станислав: «держит деньги — мозг поправляет в ту же секунду, отчёт потом»): пересобрать книгу сейчас,
    если загрузка ниже нормы и набор заблокированных ботов изменился с прошлой сборки."""
    try:
        from ..crypto import utilization
        if utilization.load(e) >= utilization.util_min():
            return False
    except Exception:  # noqa: BLE001
        return False
    return set(_blocked(e)) != set((last or {}).get("blocked") or {})


def hour(e, hits: list[dict]) -> dict:
    """Раз в час: книга по полкам → e._kb_select и kb_select.json; новые боты арены → рукава кошелька (added)."""
    from ..crypto import toolkit
    from . import SHELF, STRAT
    from . import live as kblive
    sd = getattr(getattr(e, "cfg", None), "state_dir", None)
    lv = kblive.load(sd) if sd else {}
    key = toolkit.regime(e) or "range"
    exe: dict[str, str] = {}
    for sid in {s for h in hits or [] for s in (SHELF.get(h["id"]) or {}).get("strategies", [])}:
        b = arena_bot(sid, lv)
        if b:
            exe[sid] = b
    for n in toolkit.all_specs():         # рукава кошелька тоже исполнители
        sid = kblive.strategy_of(n)
        if sid:
            exe.setdefault(sid, "")
    blocked = _blocked(e)                 # 04.12 мозг не пускает бота (закон) — слот отдаём следующей стратегии
    out_b = {sid for sid, b in exe.items() if (b and (b in blocked or toolkit.PREFIX + b in blocked))
             or toolkit.PREFIX + sid in blocked or sid in {kblive.strategy_of(x) for x in blocked}}
    bs = btc_state(e)
    d = book(hits, key, lv, have=set(exe) - out_b, btc=bs["state"])
    d["btc"] = bs
    for sid in out_b:
        for x in d["skipped"]:
            if x["sid"] == sid and x["why"].startswith("нет бота"):
                b = exe.get(sid) or sid
                why = next((v for k, v in blocked.items() if k in (b, toolkit.PREFIX + b, toolkit.PREFIX + sid)
                            or kblive.strategy_of(k) == sid), "")
                x["why"] = f"мозг не пускает ({why}) — слот другим"
    d["blocked"] = blocked
    try:                                  # этап 2 обучения: прогнозы по этой ситуации сбываются плохо — непроверенное ×0,5
        tr = float(((json.loads((Path(sd) / "kb_decide.json").read_text()) if sd else {}).get("trust") or {})
                   .get(key, 0.5))
    except (OSError, ValueError, TypeError):
        tr = 0.5
    d["trust"] = round(tr, 3)
    if tr < 0.45:
        for r in d["picks"]:
            if r["size"] < 1:
                r["size"] = round(r["size"] * 0.5, 3)
                r["why"] += f"; доверие к ситуации {tr:.2f} < 0,45 — ×0,5"
    prev = _load(sd) if sd and getattr(e, "persist", True) else dict(_MEM)
    added = dict(prev.get("added") or {})
    cap = int(os.getenv("SELECT_ADD", "6") or 6)
    for r in d["picks"]:
        b = exe.get(r["sid"]) or ""
        r["bot"] = b
        if not b or (b in toolkit.BY_ID and b not in added) or STRAT.get(r["sid"], {}).get("status") == "core":
            continue                      # стратегии ядра ведёт книга ядра (main_tilt), в кошелёк не дублируем
        if b not in added and len(added) < cap:
            added[b] = {"t": int(getattr(e, "now", 0) or time.time()), "sid": r["sid"], "name": r["name"],
                        "why": "; ".join(r["shelves"])}
    d.update(t=int(getattr(e, "now", 0) or time.time()), added=added,
             sizes={toolkit.PREFIX + (r["bot"] or r["sid"]): r["size"] for r in d["picks"]})
    _MEM.clear()
    _MEM.update(d)
    e._kb_select = d
    if sd and getattr(e, "persist", True):
        try:
            p = Path(sd) / FILE
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
            tmp.replace(p)
        except OSError:
            pass
    return d


def added_specs(sd) -> dict:
    """Рукава кошелька, которые добавил отборщик (для toolkit.all_specs через pipeline.promoted_specs)."""
    if not enabled():
        return {}
    d = _load(sd) if sd else dict(_MEM)
    out = {}
    from tradebot.crypto.codex import is_neutral
    from . import live as kblive
    lv = (kblive.load(sd) if sd else {}).get("strategies") or {}
    for k, v in (d.get("added") or {}).items():
        # 04.12 сверка с правилами (два владельца стороны): отборщик брал стратегию по ситуации («Капитуляция» →
        # выкуп пролива, «Сильный нисходящий тренд» → страховщик), а кошелёк по умолчанию давал ей «только шорт» —
        # и отменял ровно ту сделку, ради которой её взяли (sch_flush: 24 отказа лонга за 7 ч при живом итоге
        # выкупа пролива в падении +$564, PF 1,82). Как у фондов: распределитель решает, КТО торгует; сторону
        # решает стратегия. Против рынка — только в режимах, где стратегия доказана вживую (правило №3).
        by = ((lv.get(v.get("sid", k)) or {}).get("by") or {})
        proven = sorted(r for r in ("up", "down", "range", "shock") if (by.get(r) or {}).get("verdict") == "работает")
        # 04.12 аудитор: пары/relval/сила против слабости, взятые отборщиком, — нейтральные книги. Без флага toolkit.sides
        # давал им «только шорт» в падении: лонг-нога пары отклонялась, пара становилась ещё одним шортом рынка.
        out[k] = {"id": k, "neutral": is_neutral(k), "name": "отборщик: " + v.get("name", k), "status": "school",
                  "regimes": {"up", "down", "range", "shock"}, "fam": "", "selected": True,
                  "own_side": set(proven), "against": bool(proven),
                  "entry": "как у бота на арене", "exit": "как у бота на арене",
                  "stop": "свой стоп бота + золотой стоп рукава",
                  "off": "отборщик не выбрал стратегию в этот час (полки рынка не советуют её)",
                  "risk": "0,5% кошелька на сделку × размер по доказательству",
                  "note": f"взял отборщик по полкам: {v.get('why', '')}",
                  "bot": ("arena", "ARENA_BOTS:" + k, {})}
    return out


def weight(e, name: str) -> float | None:
    """Множитель доли рукава кошелька по книге отборщика: вес в книге × число в книге × размер. None — не в книге."""
    d = getattr(e, "_kb_select", None)
    if not d or not enabled():
        return None
    k = len(d.get("picks") or []) or 1
    for r in d.get("picks") or []:
        if name in ("sch_" + (r.get("bot") or ""), "sch_" + r["sid"]):
            return r["w"] * k * r["size"]
    return None


def text(d: dict | None) -> str:
    if not d:
        return "отборщик: книги нет"
    from . import SHELF
    sh = ", ".join(SHELF[s]["name"] for s in d.get("shelves", [])[:5] if s in SHELF) or "полки не узнаны"
    pk = "; ".join(f"{r['name']} {r['w']:.0%} ×{r['size']:g} ({r['level']})" for r in d.get("picks", [])) or "никого"
    return f"Рынок: {sh}. Книга: {pk}."


def main_tilt(e, w: dict) -> dict:
    """Ядро основного (KB_SELECT_MAIN=on только по «да»): бот, чья стратегия в книге, ×(1 + вес), не в книге ×0,75;
    рамки 5–50% и нормировка (закон #282). Сумма долей ядра не растёт."""
    d = getattr(e, "_kb_select", None)
    if not main_enabled() or not d or not w:
        return w
    from . import live as kblive
    picked = {r["sid"]: r for r in d.get("picks") or []}
    w2 = {}
    for b, v in w.items():
        r = picked.get(kblive.strategy_of(b))
        w2[b] = v * ((1 + r["w"]) * min(1.0, r["size"] * 2) if r else 0.75)
    tot0, tot = sum(w.values()), sum(w2.values()) or 1.0
    w2 = {b: v / tot * tot0 for b, v in w2.items()}
    lo, hi = 0.05 * tot0, 0.5 * tot0
    for _ in range(5):
        over = {b for b, v in w2.items() if v > hi}
        if not over:
            break
        extra = sum(w2[b] - hi for b in over)
        for b in over:
            w2[b] = hi
        free = [b for b in w2 if b not in over and w2[b] > 0]
        fs = sum(w2[b] for b in free) or 1.0
        for b in free:
            w2[b] += extra * w2[b] / fs
    w3 = {b: (max(lo, v) if w.get(b, 0) > 0 else v) for b, v in w2.items()}
    k = tot0 / (sum(w3.values()) or 1.0)          # пол 5% не должен раздувать сумму долей ядра
    return {b: v * k for b, v in w3.items()}
