"""Ежедневный отчёт о строительстве модели «универсального солдата» (просьба Станислава 29.11.2026).

Отдельно от торгового отчёта, раз в сутки после совета и центра обучения: что сделано за день на каждом этапе
и в каждом отделе, что выпущено (коммиты в main за сутки), оценка каждого отдела Центром принятия решений
(✅ доволен / ⚠️ есть вопросы / ❌ недоволен — с причиной и что меняем) и продвижение к цели: насколько заполнена
карта «режим рынка → боты». Каждый раздел считается отдельно: сбой одного не ломает отчёт.
Комментарий Центра: если на вечернем разборе Claude дописал раздел за сегодня в docs/CENTER_DAILY_RU.md
(«## ГГГГ-ММ-ДД»), он вставляется в конец отчёта. Снимок точности отделов за вчера — <state_dir>/progress.json,
чтобы видеть, кто стал лучше, а кто хуже.
"""
from __future__ import annotations

import csv
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIN_DAY_TRADES = 20      # меньше закрытых сделок арены за сутки — данных для обучения мало
OK, MID, BAD = "✅", "⚠️", "❌"


def _csv(p: Path) -> list[dict]:
    try:
        with p.open(newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _today(rows: list[dict], key: str, day: str) -> list[dict]:
    return [r for r in rows if (r.get(key) or "").startswith(day)]


def releases(since_h: int = 24) -> list[str]:
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "log", f"--since={since_h} hours ago", "--no-merges",
                            "--pretty=%s"], capture_output=True, text=True, timeout=20)
        return [x.strip() for x in r.stdout.splitlines() if x.strip()][:8]
    except (OSError, subprocess.SubprocessError):
        return []


def center_note(day: str, path: Path | None = None) -> str:
    p = path or ROOT / "docs" / "CENTER_DAILY_RU.md"
    try:
        text = p.read_text()
    except OSError:
        return ""
    head = f"## {day}"
    if head not in text:
        return ""
    return text.split(head, 1)[1].split("\n## ", 1)[0].strip()[:1500]


def sections(state_dir: Path, day: str) -> list[tuple[str, str, str, str]]:
    """[(отдел, оценка, что сделано, что меняем)]."""
    sd, ar = Path(state_dir), Path(state_dir) / "arena"
    out = []

    def sec(name, fn):
        try:
            out.append((name, *fn()))
        except Exception as e:  # noqa: BLE001 — один раздел не ломает отчёт
            out.append((name, MID, f"раздел не посчитался ({type(e).__name__})", "починить отчёт"))

    def trades():
        main = _today(_csv(sd / "tradedb" / "index.csv"), "close_utc", day)
        arena = _today(_csv(ar / "tradedb" / "index.csv"), "close_utc", day)
        virt = _csv(sd / "virtual.csv") + _csv(ar / "virtual.csv")
        v_new = len(_today(virt, "time_utc", day))
        hist = len(_csv(ar / "lab" / "history_trades.csv"))
        did = (f"закрыто сделок: основной {len(main)}, арена {len(arena)}; новых виртуальных по отказам мозга "
               f"{v_new}; сделок тренажёра на истории {hist}")
        if len(arena) >= MIN_DAY_TRADES:
            return OK, did, "держим темп"
        return MID, did, f"на арене меньше {MIN_DAY_TRADES} сделок за сутки — добавляем копии ботов и монеты"

    def lessons():
        rows = _today(_csv(sd / "tradedb" / "lessons.csv") + _csv(ar / "tradedb" / "lessons.csv"), "close_utc", day)
        from . import postmortem
        rep = [e for e in postmortem.stats(_csv(sd / "tradedb" / "lessons.csv") + _csv(ar / "tradedb" / "lessons.csv"))
               if e["repeat"]]
        did = f"разобрано сделок с уроком: {len(rows)}; повторяющихся ошибок: {len(rep)}"
        if rep:
            return MID, did, "повторы ушли гипотезами на арену: " + "; ".join(
                f"{e['bot']} — {e['tag'].replace('_', ' ')}" for e in rep[:3])
        return OK, did, "ошибки не повторяются — продолжаем"

    def desk_acc():
        from . import desks
        now = {}
        for lbl, d in (("осн", sd), ("арена", ar)):
            now[lbl] = desks.Pipeline(d / "tradedb").accuracy_table()
        snap_p = sd / "progress.json"
        try:
            old = json.loads(snap_p.read_text()).get("acc", {})
        except (OSError, ValueError):
            old = {}
        try:
            snap_p.write_text(json.dumps({"day": day, "acc": now}, ensure_ascii=False))
        except OSError:
            pass
        a = now["арена"]
        parts, weak = [], []
        for name, v in a.items():
            prev = (old.get("арена") or {}).get(name, {}).get("p")
            delta = f" ({(v['p'] - prev) * 100:+.0f} п.п.)" if prev is not None and v["n"] else ""
            parts.append(f"{name} {v['p']:.0%}/{v['n']}{delta}")
            if v["weak"]:
                weak.append(name)
        did = "точность прогнозов на арене (угадано/проверок): " + ", ".join(parts)
        checked = sum(v["n"] for v in a.values())
        if weak:
            return BAD, did, f"угадывают хуже монетки: {', '.join(weak)} — экзамен не сдан, Центр пересматривает их правила"
        if checked < 50:
            return MID, did, "проверок пока мало — копим, выводы о точности позже"
        return OK, did, "отделы угадывают лучше монетки — следим, чтобы точность росла (табель роста)"

    def brain():
        rows = _today(_csv(sd / "decisions.csv") + _csv(ar / "decisions.csv"), "time_utc", day)
        c = {k: sum(1 for r in rows if r.get("verdict") == k) for k in ("одобрено", "урезано", "отклонено")}
        from . import virtual
        st = virtual.stats(virtual.load(sd) + virtual.load(ar))
        bad = [e for e in st if e["verdict"].startswith("отказ режет")]
        did = (f"заявок: одобрено {c['одобрено']}, урезано {c['урезано']}, отклонено {c['отклонено']}; "
               + (f"проверено отказов задним числом: {sum(e['n'] for e in st)}" if st else "проверок отказов пока нет"))
        if bad:
            return MID, did, "отказы режут прибыль: " + ", ".join(f"«{e['reason']}»" for e in bad[:3]) + " — проверим лимит на арене"
        return OK, did, "отказы мозга пока себя оправдывают" if st else "ждём первые сутки виртуальных сделок"

    def risk():
        al = _today(_csv(sd / "risk_alerts.csv"), "time_utc", day)
        from . import riskoffice
        tr = riskoffice.track_record(sd)
        did = f"тревог за сутки: {len(al)}" + ("; " + "; ".join(
            f"{b}: после {d['n']} тревог счёт {d['after_alert']:+.2%} против {d['normal']:+.2%}" for b, d in tr.items())
            if tr else "; проверенных тревог пока нет")
        return (MID if al else OK), did, ("копим доказательства: права урезать входы — только по ним"
                                          if al else "портфель в пределах стресс-лимита")

    def lab_():
        try:
            d = json.loads((ar / "lab" / "candidates.json").read_text())
        except (OSError, ValueError):
            return MID, "ночной прогон ещё не проходил", "ждём 5:00 Минск"
        did = f"ночь {d.get('day')}: испробовано вариантов {d.get('tried', 0)}, честных кандидатов {len(d.get('candidates', []))}"
        if d.get("candidates"):
            return OK, did, "кандидаты ушли совету — копии на арене"
        return MID, did, "все варианты выхода провалили проверку — расширим сетку вариантов (входы, режимы)"

    def school_():
        from . import braindb
        con = braindb.connect(sd)
        try:
            new = con.execute("SELECT COUNT(*) FROM hypotheses WHERE born LIKE ?", (day + "%",)).fetchone()[0]
            ch = dict(con.execute("SELECT status, COUNT(*) FROM hypotheses WHERE updated LIKE ? GROUP BY status",
                                  (day + "%",)).fetchall())
            total = con.execute("SELECT COUNT(*) FROM hypotheses").fetchone()[0]
        finally:
            con.close()
        did = (f"гипотез всего {total}, новых за сутки {new}; подтверждено {ch.get('подтверждена', 0)}, "
               f"отклонено {ch.get('отклонена', 0)}")
        return (OK if new or ch else MID), did, ("проверяем на арене" if new else "новых гипотез нет — ищем шире")

    def soldier():
        from . import desks
        kb = desks.knowledge(desks.load_reviews(ar / "tradedb"), desks.load_history(ar))
        pb = desks.playbook(kb)
        total = 9
        paper = sum(1 for e in kb if e["dim"] == "режим" and e["status"] in ("работает", "вредит"))
        cov = sum(1 for d in pb.values() if d["включать"])
        did = (f"режимов рынка, где уже известно, каких ботов включать: {cov} из {total}; "
               f"выводов по бумаге (20+ сделок в ячейке): {paper}")
        mark = OK if cov >= 6 else MID if cov >= 2 else BAD
        return mark, did, ("заполняем пустые режимы: копии и новые боты под них" if cov < total else "карта полная — проверяем её на бумаге")

    for name, fn in (("Сделки и данные", trades), ("Разборы сделок", lessons), ("Отделы-аналитики", desk_acc),
                     ("Мозг-контролёр", brain), ("Риск-офис", risk), ("Отдел развития", lab_),
                     ("Центр обучения", school_), ("Карта универсального солдата", soldier)):
        sec(name, fn)
    return out


def card(state_dir: Path, now: float | None = None) -> bytes | None:
    """Тот же отчёт карточкой-картинкой (cards.progress_render). None — картинки выключены или нет matplotlib."""
    from . import cards
    if not (cards.CARDS and cards.available()):
        return None
    t = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc)
    return cards.progress_render(f"{t:%d.%m.%Y}", sections(state_dir, t.strftime("%Y-%m-%d")), releases())


def daily(state_dir: Path, now: float | None = None) -> str:
    t = datetime.fromtimestamp(now or datetime.now(timezone.utc).timestamp(), timezone.utc)
    day = t.strftime("%Y-%m-%d")
    secs = sections(state_dir, day)
    lines = [f"📐 Строим универсального солдата · {t:%d.%m.%Y}", ""]
    rel = releases()
    lines.append("🚀 Выпущено за сутки:" if rel else "🚀 Выпусков за сутки нет.")
    lines += [f"  • {x}" for x in rel]
    lines.append("")
    for name, mark, did, change in secs:
        lines.append(f"{mark} {name}\n   сделано: {did}\n   дальше: {change}")
    good = [n for n, m, *_ in secs if m == OK]
    bad = [n for n, m, *_ in secs if m != OK]
    lines += ["", "🏛 Оценка Центра принятия решений:",
              f"  доволен: {', '.join(good) or '—'}", f"  недоволен / работаю: {', '.join(bad) or '—'}"]
    note, when = center_note(day), "сегодня"
    if not note:
        note, when = center_note((t - timedelta(days=1)).strftime("%Y-%m-%d")), "вчерашний вечерний разбор"
    if note:
        lines += ["", f"💬 Комментарий Центра ({when}):", note]
    return "\n".join(lines)
