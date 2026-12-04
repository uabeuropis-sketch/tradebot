"""Ежедневный совет модели (Mercury 2.0, 01.12.2026, правило Станислава).

Станислав, 01.12: «каждый день после закрытия торгов — совет всей модели: полный аудит, что все системы работают и не
сбоят, анализ сделок, резюме и оценки всем отделам, экзамен связей, план на следующий день, как во всех крупных
компаниях. Каждая компетенция отдаёт отчёт в конце дня. Мозг всё анализирует, принимает решение, обучается и строит
план на завтра. А ты проверяешь, что мозг решил правильно».

Как у других: Goldman / Morgan Stanley — ежедневный риск-комитет и «end-of-day P&L sign-off» (каждая книга
подписывает свой результат, контроль сверяет с независимым пересчётом); Bridgewater — ежедневные «dots»: оценка
каждого участника по фактам; Toyota / Amazon — ежедневная планёрка и «двойная проверка» отчёта по первичным данным;
Citadel — план на день и разбор вчерашнего плана; армейский AAR (after action review): что планировали → что вышло →
почему → что меняем.

Порядок совета (каждый день в 00:30 UTC, о прошедших UTC-сутках; протокол <state_dir>/council_day/ГГГГ-ММ-ДД.md):
  1. Отчёты: каждый отдел — по каждой своей обязанности (staff.ROSTER → heads.build): сделано / не сделано, показатели.
  2. Проверка отчётов по первичным данным (не верим отчёту на слово): чекап согласованности, сверка счёта, договорённости,
     учебные тревоги, книга прибыли против изменения счёта; «отчёт зелёный, а проверка красная» — расхождение отдела.
  3. Оценки отделам 1–5 по фактам (как «dots» Bridgewater), строка в council_day/grades.csv.
  4. Вчерашний план мозга: каждый пункт проверяется по своей мерке → доля выполненных = оценка мозга (так Центр видит,
     правильно ли мозг учится и решает).
  5. Решение и план мозга на завтра: на каждую беду — владелец, действие и мерка проверки завтра (plan.json).
  6. Центру: сообщение «🏛 Совет модели» уходит в очередь тревог (ответ за час): Центр сверяет решение мозга с
     моделью, правит то, что не нравится, и отвечает `!ack Т-N`. Молчит — автопилот (continuity.py).
"""
from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

MINUTE_UTC = 720         # 12:00 UTC = 7:00 NY (03.12: утреннее заседание с комитетом по капиталу перед торговым днём)
SUB = "council_day"


def _json(p: Path):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def _day(now: float, back: int = 1) -> str:
    return (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=back)).strftime("%Y-%m-%d")


def due(now: float, state_dir: Path) -> bool:
    d = datetime.fromtimestamp(now, timezone.utc)
    if d.hour * 60 + d.minute < MINUTE_UTC:
        return False
    return not (Path(state_dir) / SUB / f"{_day(now)}.md").exists()


# ---------- 2. проверка отчётов по первичным данным ----------
def verify(sd: Path, eng=None, rep: list[dict] | None = None) -> list[dict]:
    """[{name, ok, detail, dept}] — независимые проверки. dept — кому принадлежит провал."""
    from . import heads
    out = []
    ck = _json(sd / "checkup.json") or {}
    for c in ck.get("checks", []):
        if not c.get("ok") and not c.get("soft"):
            dept = next((d for w, d in heads.OWNER_OF_CHECK.items() if w in c["name"]), "Дежурная часть")
            out.append({"name": f"чекап: {c['name']}", "ok": False, "detail": c.get("detail", ""), "dept": dept})
    rc = _json(sd / "recon.json")
    if rc is not None:
        out.append({"name": "сверка счёта с журналом", "ok": bool(rc.get("ok")), "detail": rc.get("detail", ""),
                    "dept": "Дежурная часть"})
    pr = _json(sd / "promises.json") or {}
    for r in pr.get("rows", []):
        if r.get("status") == "red":
            out.append({"name": f"договорённость {r.get('id')}", "ok": False, "detail": (r.get("evidence") or "")[:160],
                        "dept": r.get("owner") or "Центр"})
    dr = _json(sd / "drills.json") or {}
    for d in dr.get("drills", []):
        if d.get("status") == "fail":
            out.append({"name": f"учебная тревога: {d.get('signal')}", "ok": False, "detail": d.get("detail", ""),
                        "dept": (d.get("owner") or "Дежурная часть").split(" ")[0]})
    if eng is not None:                         # книга прибыли против изменения счёта за сутки (P&L sign-off)
        try:
            day = _day(float(eng.now or time.time()))
            t0 = datetime.fromisoformat(day + "T00:00:00+00:00").timestamp()
            log = [(t, e) for t, e in getattr(eng, "equity_log", []) if t0 <= t <= t0 + 86400 + 1800]
            book = 0.0
            with (sd / "pnl_book.csv").open(newline="") as f:
                book = sum(float(r["pnl"]) for r in csv.DictReader(f) if r.get("day") == day)
            if len(log) >= 2 and book:
                d_eq = log[-1][1] - log[0][1]
                tol = max(5.0, 0.01 * abs(log[0][1]))
                out.append({"name": "книга прибыли сходится со счётом", "ok": abs(d_eq - book) <= tol,
                            "detail": f"книга {book:+,.0f}$, счёт {d_eq:+,.0f}$", "dept": "Разборы сделок"})
        except (OSError, ValueError, KeyError):
            pass
    # отчёт «всё хорошо», а проверка нашла беду у этого отдела — расхождение отчёта
    for r in rep or []:
        bad = [v for v in out if not v["ok"] and v["dept"] == r["dept"]]
        if r["status"] == "✅" and bad:
            out.append({"name": f"отчёт отдела «{r['dept']}» не сходится с проверкой", "ok": False,
                        "detail": "; ".join(v["name"] for v in bad[:3]), "dept": r["dept"]})
    return out


# ---------- 3. оценки ----------
def grade(r: dict, checks: list[dict]) -> tuple[int, str]:
    g, why = 5, []
    if r["status"] == "🔴":
        g, why = g - 2, why + ["красный статус"]
    elif r["status"] == "⚠️":
        g, why = g - 1, why + ["ниже нормы"]
    if r["duties_total"] and r["duties_done"] < r["duties_total"]:
        g, why = g - 1, why + [f"обязанностей {r['duties_done']}/{r['duties_total']}"]
    bad = [c for c in checks if not c["ok"] and c["dept"] == r["dept"]]
    if bad:
        g, why = g - min(2, len(bad)), why + [f"провалов проверки {len(bad)}"]
    return max(1, g), ", ".join(why) or "всё по плану"


# ---------- 4. вчерашний план ----------
def check_item(it: dict, rep: dict, checks: list[dict], sd: Path) -> bool:
    k = it.get("check")
    if k == "dept_green":
        return rep.get(it["dept"], {}).get("status") == "✅"
    if k == "check_ok":
        return not any(not c["ok"] and c["name"] == it["name"] for c in checks)
    if k == "util_ok":
        from . import utilization
        return utilization.line(sd if it.get("book") != "арена" else sd / "arena", it.get("book", "")).startswith("✅")
    return False


# ---------- 5. план на завтра ----------
def plan(rep: list[dict], checks: list[dict], sd: Path) -> list[dict]:
    from . import utilization
    items = []
    for r in rep:
        if r["status"] != "✅":
            items.append({"owner": r["dept"], "action": "; ".join(r["ask"][:2]) or "вернуть отдел в норму",
                          "check": "dept_green", "dept": r["dept"]})
    for c in checks:
        if not c["ok"]:
            items.append({"owner": c["dept"], "action": f"починить: {c['name']} ({c['detail'][:100]})",
                          "check": "check_ok", "name": c["name"]})
    for book, d in (("основной", sd), ("арена", sd / "arena")):
        if utilization.line(d, book).startswith("⚠️"):
            items.append({"owner": "Мозг", "action": f"капитал простаивает ({book}): разобрать отказы и снять "
                                                     f"противоречие правил", "check": "util_ok", "book": book})
    seen, out = set(), []
    for it in items:                            # одно действие — один пункт
        key = (it["owner"], it["action"])
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out[:20]


def run(state_dir: Path, eng=None, now: float | None = None) -> tuple[Path, str]:
    from . import heads
    now = now or time.time()
    sd = Path(state_dir)
    f = sd / SUB
    f.mkdir(parents=True, exist_ok=True)
    day = _day(now)
    rep = heads.build(sd, eng, now)
    checks = verify(sd, eng, rep)
    by = {r["dept"]: r for r in rep}
    from . import briefing                       # инициатива сверх правил: отдел без предложений за сутки — −1
    ini = briefing.initiatives(sd, day)
    grades = []
    for r in rep:
        g, why = grade(r, checks)
        if r["dept"] in ini and ini[r["dept"]] == 0:
            g, why = max(1, g - 1), (why + ", " if why != "всё по плану" else "") + "нет инициативы за сутки"
        grades.append((r["dept"], g, why))
    prev = _json(f / "plan.json") or {}
    done = [(it, check_item(it, by, checks, sd)) for it in prev.get("items", [])]
    brain = (sum(ok for _, ok in done) / len(done)) if done else None
    items = plan(rep, checks, sd)
    (f / "plan.json").write_text(json.dumps({"day": day, "made_utc": datetime.fromtimestamp(now, timezone.utc)
                                             .isoformat(timespec="seconds"), "items": items}, ensure_ascii=False))
    gp = f / "grades.csv"
    with gp.open("a", newline="") as fh:
        w = csv.writer(fh)
        if fh.tell() == 0:
            w.writerow(["day", "dept", "grade", "why"])
        for d, g, why in grades:
            w.writerow([day, d, g, why])
        w.writerow([day, "Мозг (план вчера)", "" if brain is None else round(1 + 4 * brain),
                    "первый совет" if brain is None else f"выполнено {sum(ok for _, ok in done)} из {len(done)}"])
    bad = [c for c in checks if not c["ok"]]
    md = [f"# Совет модели — итоги {day}", "",
          "Порядок: отчёты отделов → проверка по первичным данным → оценки → вчерашний план → решение и план мозга → "
          "сверка Центра.", "", "## 1. Отчёты отделов (каждая обязанность)", ""]
    for r in rep:
        md.append(f"- {r['status']} **{r['dept']}** — обязанностей {r['duties_done']}/{r['duties_total']}"
                  + (f"; {'; '.join(r['facts'][:3])}" if r["facts"] else ""))
    md += ["", "## 2. Проверка по первичным данным", ""]
    md += [f"- {'✅' if c['ok'] else '🔴'} {c['name']}: {c['detail']} ({c['dept']})" for c in checks] or ["- проверок нет"]
    md += ["", "## 3. Оценки отделам (1–5)", "", "Инициатива за сутки: "
           + ", ".join(f"{d} {n}" for d, n in ini.items()), "", "| Отдел | Оценка | Почему |", "|---|---|---|"]
    md += [f"| {d} | {g} | {why} |" for d, g, why in grades]
    md += ["", "## 4. Вчерашний план мозга", ""]
    md += ([f"- {'✅' if ok else '❌'} {it['owner']}: {it['action']}" for it, ok in done]
           or ["- первый совет: плана вчера не было"])
    if brain is not None:
        md.append(f"\nОценка мозга: выполнено {brain:.0%} плана.")
    md += ["", "## 5. Решение и план мозга на завтра", ""]
    md += [f"{i}. {it['owner']}: {it['action']} (проверка завтра: {it['check']})" for i, it in enumerate(items, 1)] \
        or ["- всё в норме: план — держать курс"]
    md += ["", "## 6. Сверка Центра", "", "(Центр сверяет решение мозга с моделью и отвечает `!ack Т-N …`; что поправил — ниже)", ""]
    p = f / f"{day}.md"
    p.write_text("\n".join(md), encoding="utf-8")
    low = sorted(grades, key=lambda x: x[1])[:3]
    txt = [f"🏛 Совет модели за {day}: отделов {len(rep)}, проверок {len(checks)} (провалов {len(bad)}), "
           f"пунктов плана на завтра {len(items)}"
           + (f", мозг выполнил вчерашний план на {brain:.0%}" if brain is not None else "")]
    if low:
        txt.append("Ниже всех: " + ", ".join(f"{d} {g}/5 ({why})" for d, g, why in low))
    txt += [f"• {it['owner']}: {it['action']}" for it in items[:6]]
    txt.append(f"Протокол: {SUB}/{day}.md. Центр сверяет решение мозга и отвечает за час.")
    return p, "\n".join(txt)
