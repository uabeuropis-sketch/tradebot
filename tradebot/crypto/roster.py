"""Опись ботов (01.12.2026): кто на каких правилах — живой статус по движкам, /roster в Telegram.

Станислав, 01.12: «что-то на старой, что-то на новой, что-то конфликтует… все боты — по новой модели, старые
версии оставь тенями». Опись строится из работающих движков (а не из документов), поэтому показывает правду:
  роль        — боевой v2 (основной счёт) / контроль v2 / кандидат v2 (вариант правила) / кандидат совета /
                эксперимент (новая стратегия или адаптив) / тень v1 (старая версия, только для сравнения);
  каркас      — слушает ли отдел режима рынка, мозг со справкой, пауза после серии убытков, дневной стоп,
                защита прибыли, разбор каждой сделки;
  влияние     — тень v1 пишет сделки с меткой «·v1» и в справку мозгу основного не попадает.
Проверки (check): на основном только боевые v2; у копий v2 на арене режим из общего отдела; у каждой копии роль.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

ROLE_ICON = {"боевой v2": "⚔️", "выключен в v2": "💤", "контроль v2": "🎯", "кандидат v2": "🔬",
             "кандидат совета": "🗳", "эксперимент": "🧪", "тень v1": "👻"}
OWNER = {"grid": "Сетка", "trend": "Тренд", "breakout": "Пробой", "ladder": "Лесенка", "dca": "Лесенка",
         "fastbo": "Отдел развития", "flush": "Отдел развития", "coin": "Отдел развития", "pyramid": "Отдел развития",
         "pairs": "Отдел развития", "hedge": "Риск-офис"}


def _base(eng, name: str) -> str:
    return (getattr(eng, "bot_base", {}) or {}).get(name, name)


def role(eng, b, book: str) -> str:
    from .arena import ADAPT_GROUPS, V1_BASES
    n = b.name
    if book == "основной":
        if not getattr(eng, "v2", False):
            return "боевой v1"
        return "боевой v2" if n in ("grid", "trend", "breakout", "ladder") else "выключен в v2"
    base = _base(eng, n)
    adapt = {x for v in ADAPT_GROUPS.values() for x in v}
    if n.startswith("v1_") or base in V1_BASES:
        return "тень v1"
    if n.startswith("orig_"):
        return "контроль v2"
    if n.startswith("c_"):
        return "кандидат совета"
    if n in adapt:
        return "эксперимент"
    if base in ("grid", "trend", "breakout"):
        return "кандидат v2" if getattr(b, "desk", None) is not None else "эксперимент"
    return "эксперимент"


def frame(eng, b, book: str) -> dict:
    """Какие звенья новой модели работают для этого бота (по живому объекту, не по документу)."""
    main = book == "основной"
    cool = (not main) or os.getenv("OVERSIGHT_COOLDOWN_MAIN", "on").lower() not in ("off", "no", "0")
    prot = [k for k in ("trail_atr", "guard_be", "trail_r", "be_atr") if (getattr(b, k, 0) or 0)]
    from . import regime_book
    # 02.12: лесенку/DCA (возврат к среднему) включает и выключает книга режимов мозга — это тоже «слушает режим»
    return {"desk": getattr(b, "desk", None) is not None
                    or (regime_book.on() and regime_book.family(b) == "meanrev"),
            "brain": True,                                   # каждый вход проходит Brain.review
            "advice": bool(getattr(b, "learn_gate", False) or getattr(b, "risk_gate", False)),
            "cooldown": cool,
            "day_stop": bool(main and getattr(eng, "v2", False)),
            "protect": prot,
            "review": True}                                  # каждая закрытая сделка — tradedb + разбор


def build(eng, arena=None, stocks: list[dict] | None = None, now: float | None = None) -> dict:
    from . import pauses as _pz
    now = now or time.time()
    rows = []
    for e, book in ((eng, "основной"), (arena, "арена")):
        if e is None:
            continue
        names = getattr(e, "names", {}) or {}
        for b in e.bots:
            r = role(e, b, book)
            base = _base(e, b.name)
            rows.append({"book": book, "bot": b.name, "name": names.get(b.name, b.name), "base": base, "role": r,
                         "owner": OWNER.get(base.split("·")[0], "Отдел развития"),
                         "paused": b.name in getattr(e, "bot_paused", {}) and _pz.blocks(e, b.name),
                         "influence": "нет (метка ·v1, в справку основному не идёт)" if r == "тень v1" else
                                      ("торгует счётом" if book == "основной" else "база знаний и совет"),
                         **frame(e, b, book)})
    for s in stocks or []:
        rows.append({"book": "акции", **s})
    by = {}
    for r in rows:
        by.setdefault(f"{r['book']}|{r['role']}", 0)
        by[f"{r['book']}|{r['role']}"] += 1
    return {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), "rows": rows,
            "count": by, "problems": problems(rows)}


def problems(rows: list[dict]) -> list[str]:
    out = []
    for r in rows:
        if r["book"] == "основной" and r["role"] == "боевой v1":
            out.append(f"основной «{r['name']}» работает по v1 (MAIN_STRATEGY не v2)")
        if r["book"] == "основной" and r["role"] == "боевой v2" and not r.get("desk"):
            out.append(f"основной «{r['name']}» не слушает отдел режима рынка")
        if r["book"] == "арена" and r["role"] in ("контроль v2", "кандидат v2") and not r.get("desk"):
            out.append(f"арена «{r['name']}» помечен как v2, но режим рынка не слушает")
        if r["book"] == "арена" and r["role"] == "тень v1" and r.get("desk"):
            out.append(f"арена «{r['name']}» — тень v1, а слушает отдел режима (это уже не v1)")
    return out


def save(state_dir: Path, rep: dict) -> None:
    try:
        (Path(state_dir) / "roster.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"roster write failed: {e}", flush=True)


def label(role_name: str) -> str:
    return f"{ROLE_ICON.get(role_name, '•')} {role_name}"


def text(rep: dict, limit: int = 12) -> str:
    rows = rep["rows"]
    lines = ["📋 Опись ботов: кто на каких правилах"]
    for book in ("основной", "арена", "акции"):
        rs = [r for r in rows if r["book"] == book]
        if not rs:
            continue
        roles = {}
        for r in rs:
            roles.setdefault(r["role"], []).append(r)
        lines.append(f"\n{book.capitalize()}: {len(rs)}")
        for rl, items in roles.items():
            shown = ", ".join(x["name"] for x in items[:limit]) + (f" и ещё {len(items) - limit}" if len(items) > limit else "")
            lines.append(f"{label(rl)} ({len(items)}): {shown}")
        if book == "основной":
            for r in rs:
                if r["role"] == "боевой v2":
                    f = [("режим рынка", r.get("desk")), ("мозг со справкой", r.get("advice")),
                         ("пауза после серии", r.get("cooldown")), ("дневной стоп −3%", r.get("day_stop")),
                         ("защита прибыли", bool(r.get("protect"))), ("разбор сделки", r.get("review"))]
                    lines.append(f"  {r['name']}: " + ", ".join(f"{'✅' if v else '—'} {k}" for k, v in f))
    lines.append("\nВерсия 1 живёт только ночным двойником основного (twins.py) — одна строка «v2 против v1» до 8.12.")
    if rep["problems"]:
        lines.append("⚠️ Расхождения: " + "; ".join(rep["problems"][:6]))
    else:
        lines.append("✅ Расхождений с новой моделью нет.")
    return "\n".join(lines)


def check(rep: dict) -> dict:
    p = rep.get("problems", [])
    return {"name": "все боты на правилах новой модели, старые — только тенями", "ok": not p,
            "n": len(rep.get("rows", [])), "detail": "расхождений нет" if not p else "; ".join(p[:5])}
