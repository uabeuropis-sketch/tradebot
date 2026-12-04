"""Табель роста отделов (01.12.2026, главный принцип Станислава: «каждый отдел учится, мозг учится больше всех»).

Раз в сутки (вечерний разбор обучения) у каждого отдела снимается метрика качества — не «сколько сделал»,
а «насколько хорошо»: доля верных прогнозов, доля верных отказов, не пробиты ли сценарии, не повторяются ли
ошибки, сколько гипотез подтвердилось, сколько режимов рынка покрыто картой, как боты сдают экзамен на кризисах.
Снимок пишется в growth.csv (в отчёты и brain.db), рядом — тренд за 7 дней: растёт / стоит / падает.

Если метрика падает или стоит 7 дней при свежих проверках — отдел «топчется на месте»: строка в Telegram и
вызов Центра (oversight: пункт «call»), он держится до следующего табеля. Центр разбирает и правит правила отдела
(код через PR) — это и есть «разбор и корректировка». Норма для каждой метрики записана заранее (TARGET).
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

HEAD = ["day", "dept", "metric", "value", "n"]
WINDOW = 7
EPS = 0.01
# отдел, метрика → (норма, «больше — лучше»)
TARGET = {
    ("Мозг", "одобренные входы в плюс"): (0.5, True),
    ("Мозг", "верные отказы (виртуальные сделки)"): (0.5, True),
    ("Мозг", "урезания: польза в $"): (0.5, True),   # 04.12 новая мерка — новый ряд, старый 28–38% не продолжается
    ("Мозг", "спор: связь большинства с итогом"): (0.55, True),
    ("Мозг", "быстрый цикл: подтверждено правил"): (None, True),
    ("Центр обучения", "прогноз похожих сделок верен"): (0.55, True),
    ("Центр обучения", "подтверждено гипотез"): (None, True),
    ("Центр обучения", "режимов в карте солдата"): (6, True),
    ("Риск-офис", "сценарии не пробиты"): (0.9, True),
    ("Риск-офис", "книга ситуаций верна"): (0.55, True),
    ("Отделы-аналитики", "средняя точность прогнозов"): (0.55, True),
    ("Разборы сделок", "ошибки без повторов"): (0.9, True),
    ("Отдел развития", "честных кандидатов за ночь"): (1, True),
    ("Экзамен", "средний итог ботов на кризисах"): (0.0, True),
    ("Штат", "обязанности выполнены"): (1.0, True),
    ("Отдел исполнения", "комиссия, доля оборота"): (0.00035, False),
}


# Устав роста (полностью — docs/DEPARTMENTS_RU.md): к чему стремится отдел и что делает Центр, если отдел стоит.
CHARTER = {
    "Мозг": ("каждое решение с номером и обоснованием; доля одобренных входов в плюс и верных отказов растёт",
             "разобрать 10 последних решений, где мозг ошибся: какой отчёт он не учёл, — правило в brain._check_open "
             "или в справке, проверка копией на арене"),
    "Центр обучения": ("прогноз по похожим сделкам верен чаще, чем ошибается; гипотезы подтверждаются; карта "
                       "«режим → боты» заполняется",
                       "пересмотреть корзины похожести (сторона × режим × вход): дробить или укрупнять; "
                       "добавить признак, гипотезу — на арену"),
    "Риск-офис": ("сценарии пробиваются не чаще 10% сделок; книга ситуаций верна чаще, чем ошибается",
                  "пробои: шире хвосты или короче история похожести; книга: пересобрать ситуации, проверить пороги"),
    "Отделы-аналитики": ("точность прогнозов каждого отдела выше 55% и растёт",
                         "отдел хуже монетки — переписать его правило прогноза (как «вход» и «издержки» 01.12)"),
    "Разборы сделок": ("ошибки не повторяются", "повтор — гипотеза на арену с запретом этой ошибки"),
    "Отдел развития": ("каждую ночь хотя бы один честный кандидат", "расширить сетку вариантов: входы, режимы, монеты"),
    "Штат": ("каждый отдел каждый день выполняет свои обязанности (перекличка staff.py)",
             "отдел простаивает — проверить его расписание и ошибки в журнале службы, починить запуск"),
    "Отдел исполнения": ("комиссия не больше 0,035% оборота (в основном лимитные заявки)",
                         "больше рыночных заявок, чем нужно, — проверить, кто входит по рынку и зачем"),
    "Экзамен": ("боты переживают кризисы и средний итог растёт неделя к неделе",
                "худшего бота — к разбору: тормоз, стоп, размер; изменения — тенью на арене"),
}


def _csv(p: Path) -> list[dict]:
    try:
        with Path(p).open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _json(p: Path):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def snapshot(state_dir: Path) -> list[tuple[str, str, float, int]]:
    """[(отдел, метрика, значение, проверок)] по основному портфелю и арене вместе."""
    sd, ar = Path(state_dir), Path(state_dir) / "arena"
    out = []

    def add(dept, metric, fn):
        try:
            v = fn()
            if v is not None:
                out.append((dept, metric, round(float(v[0]), 4), int(v[1])))
        except Exception as e:  # noqa: BLE001 — одна метрика не ломает табель
            print(f"growth {metric}: {type(e).__name__}: {e}", flush=True)

    def trust(src):
        hit = miss = 0
        for d in (sd, ar):
            t = _json(d / "brain_trust.json") or {}
            hit += (t.get(src) or {}).get("hit", 0)
            miss += (t.get(src) or {}).get("miss", 0)
        return ((hit + 1) / (hit + miss + 2), hit + miss) if hit + miss else None

    def money(src, fallback):
        """04.12 честная мерка, основной и арена вместе. Урезания: доля пользы в $ (сберегли / (сберегли + недобрали)).
        Голоса: (1 + корреляция голоса с итогом сделки) / 2 — 50% значит «пользы нет». Пока мерки нет — старая доля."""
        from .advisor import reg_stats
        pos = neg = n = 0.0
        merged = None
        for d in (sd, ar):
            a = (_json(d / "brain_trust.json") or {}).get(src) or {}
            pos, neg, n = pos + a.get("pos", 0.0), neg + a.get("neg", 0.0), n + a.get("n", 0.0)
            if "svp" in a:
                merged = a if merged is None else {k: merged[k] + a[k] for k in merged}
        if merged is not None:
            r = reg_stats(merged)
            return ((1 + r[1]) / 2, round(r[2])) if r else None
        return (pos / (pos + neg), round(n)) if pos + neg > 0 else trust(fallback)

    def virt():
        rows = [r for d in (sd, ar) for r in _csv(d / "virtual.csv") if r.get("status") == "закрыта"]
        return (sum(1 for r in rows if r.get("right") == "да") / len(rows), len(rows)) if rows else None

    def desks_acc():
        from . import desks
        hit = n = 0
        for d in (sd, ar):
            for a in desks.Pipeline(d / "tradedb").accuracy_table().values():
                hit += a["hit"]
                n += a["n"]
        return (hit / n, n) if n else None

    def repeats():
        from . import postmortem
        st = postmortem.stats(_csv(sd / "tradedb" / "lessons.csv") + _csv(ar / "tradedb" / "lessons.csv"))
        return (1 - sum(1 for e in st if e["repeat"]) / len(st), len(st)) if st else None

    def hyp():
        from . import braindb
        con = braindb.connect(sd)
        try:
            ok = con.execute("SELECT COUNT(*) FROM hypotheses WHERE status='подтверждена'").fetchone()[0]
            n = con.execute("SELECT COUNT(*) FROM hypotheses").fetchone()[0]
        finally:
            con.close()
        return (ok, n) if n else None

    def soldier():
        from . import desks
        pb = desks.playbook(desks.knowledge(desks.load_reviews(ar / "tradedb"), desks.load_history(ar)))
        return (sum(1 for d in pb.values() if d["включать"]), len(pb)) if pb else None

    def lab():
        d = _json(ar / "lab" / "candidates.json")
        return (len(d.get("candidates", [])), d.get("tried", 0)) if d else None

    def exam():
        h = _json(ar / "exam" / "history.json") or []
        if not h:
            return None
        bots = h[-1].get("bots") or {}
        return (sum(b["ret"] for b in bots.values()) / len(bots), len(bots)) if bots else None

    add("Мозг", "одобренные входы в плюс", lambda: trust("решения мозга"))
    add("Мозг", "верные отказы (виртуальные сделки)", virt)
    add("Мозг", "урезания: польза в $", lambda: money("урезания $", "урезания мозга"))
    add("Мозг", "спор: связь большинства с итогом", lambda: money("вклад: большинство", "спор: большинство"))

    def fast():
        d = _json(ar / "fast_rules.json")
        if not d:
            return None
        return len(d.get("kept") or {}), len(d.get("kept") or {}) + len(d.get("rolled") or {})
    add("Мозг", "быстрый цикл: подтверждено правил", fast)
    add("Центр обучения", "прогноз похожих сделок верен", lambda: trust("обучение"))
    add("Центр обучения", "подтверждено гипотез", hyp)
    add("Центр обучения", "режимов в карте солдата", soldier)
    add("Риск-офис", "сценарии не пробиты", lambda: trust("сценарии"))
    add("Риск-офис", "книга ситуаций верна", lambda: trust("книга ситуаций"))
    def turns():
        d = _json(sd / "turn_shadows.json") or {}
        st = d.get("stats") or {}
        return (st["forecast_hit"], st["forecast_n"]) if st.get("forecast_n") else None

    add("Риск-офис", "прогноз теней разворота верен", turns)
    add("Отделы-аналитики", "средняя точность прогнозов", desks_acc)
    add("Разборы сделок", "ошибки без повторов", repeats)
    add("Отдел развития", "честных кандидатов за ночь", lab)
    add("Экзамен", "средний итог ботов на кризисах", exam)

    def staff_():
        from . import staff
        return staff.share_done(staff.roll_call(sd))

    def execution():
        from . import staff
        ex = staff.execution(sd)
        turn = sum(v["turnover"] for v in ex.values())
        fees = sum(v["fees"] for v in ex.values())
        return (fees / turn, sum(v["fills"] for v in ex.values())) if turn else None

    add("Штат", "обязанности выполнены", staff_)
    add("Отдел исполнения", "комиссия, доля оборота", execution)
    return out


def record(state_dir: Path, now: float) -> list[dict]:
    """Снять табель за сегодня (один раз в сутки, повтор перезаписывает день) и вернуть оценки с трендом."""
    p = Path(state_dir) / "growth.csv"
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    rows = [r for r in _csv(p) if r.get("day") != day]
    for dept, metric, v, n in snapshot(state_dir):
        rows.append({"day": day, "dept": dept, "metric": metric, "value": v, "n": n})
    try:
        with p.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=HEAD)
            w.writeheader()
            w.writerows(rows[-5000:])
    except OSError as e:
        print(f"growth.csv write failed: {e}", flush=True)
    return assess(rows, day)


def assess(rows: list[dict], day: str) -> list[dict]:
    """Тренд каждой метрики: сегодня против дня WINDOW назад (или самого раннего), и норма."""
    by: dict[tuple, list[dict]] = {}
    for r in rows:
        by.setdefault((r["dept"], r["metric"]), []).append(r)
    out = []
    for k, rs in by.items():
        rs.sort(key=lambda r: r["day"])
        if rs[-1]["day"] != day:
            continue
        now = float(rs[-1]["value"])
        old = [r for r in rs if r["day"] < day][-WINDOW:]
        base = float(old[0]["value"]) if old else None
        target, up = TARGET.get(k, (None, True))
        d = (now - base) * (1 if up else -1) if base is not None else None
        trend = ("новая" if d is None else "растёт" if d > EPS else "падает" if d < -EPS else "стоит")
        fresh = old and int(rs[-1]["n"]) > int(old[0]["n"])        # были новые проверки
        stall = trend == "стоит" and len(old) >= WINDOW and fresh and (target is None or now < target)
        out.append({"dept": k[0], "metric": k[1], "value": now, "n": int(rs[-1]["n"]), "trend": trend,
                    "target": target, "below": target is not None and (now < target if up else now > target),
                    "alarm": trend == "падает" or stall})
    out.sort(key=lambda e: (not e["alarm"], e["dept"]))
    return out


def _fmt(v: float, metric: str) -> str:
    if "комисси" in metric:
        return f"{v:.3%}"
    return f"{v:.0%}" if 0 <= v <= 1 and ("доля" in metric or "верн" in metric or "плюс" in metric
                                         or "пробит" in metric or "точность" in metric or "повтор" in metric
                                         or "выполн" in metric or "право" in metric) else f"{v:g}"


def text(ass: list[dict]) -> str:
    if not ass:
        return "📈 Табель роста отделов: данных пока нет."
    icon = {"растёт": "📈", "стоит": "➖", "падает": "📉", "новая": "🆕"}
    lines = ["📈 Табель роста отделов (тренд за 7 дней, норма в скобках)"]
    for e in ass:
        tg = f" (норма {_fmt(e['target'], e['metric'])})" if e["target"] is not None else ""
        lines.append(f"{icon[e['trend']]} {e['dept']}: {e['metric']} {_fmt(e['value'], e['metric'])}, "
                     f"проверок {e['n']}{tg}" + (" ⚠️ зову Центр" if e["alarm"] else ""))
    return "\n".join(lines)


def refresh(state_dir: Path, now: float) -> list[tuple]:
    """Табель и перекличка заново (каждый час, с чекапом). 04.12, вызов №605: табель снимали раз в сутки
    ночной пачкой обучения; после сброса 07:45 NY снимок «Штат 90%» (суточные обязанности ещё не прошли) висел
    вызовом Центру весь день — запись дня перезаписывается, вызов уходит, как только отдел отработал."""
    from . import staff
    return calls(record(state_dir, now)) + staff.calls(staff.roll_call(state_dir))


def calls(ass: list[dict]) -> list[tuple]:
    """Пункты «вызвать Центр» для надзора (oversight.tick extra): отдел падает или стоит. Держатся до следующего
    табеля; надзор сам не звонит повторно по той же беде (номер вызова тот же)."""
    return [("call", "модель", f"табель роста: {e['dept']} — {e['metric']} {e['trend']} "
                               f"({_fmt(e['value'], e['metric'])}, проверок {e['n']}). Цель отдела: "
                               f"{CHARTER.get(e['dept'], ('', ''))[0]}. Что делать: {CHARTER.get(e['dept'], ('', 'разобрать'))[1]}")
            for e in ass if e["alarm"]]
