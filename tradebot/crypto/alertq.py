"""Очередь тревог Центра (01.12.2026): ни одно тревожное уведомление бота не остаётся без хозяина.

Станислав, 01.12, второй раз за день: «почему я это вижу, а ты не увидел раньше меня?» — он заметил в Telegram
паузу мозга после 9 убытков подряд при пороге 5. Наши же уведомления никто не читал и не сверял с договорённостями.

Теперь:
1. Каждое тревожное уведомление (серия убытков, пауза, дневной стоп, отдача прибыли, расхождение, застревание,
   красная тревога) при отправке в Telegram получает номер Т-N и отдел-владельца; строка ложится в очередь
   alert_queue.json. В самом сообщении видно «📥 Т-N → отдел, Центр ответит в течение часа».
2. Правила-аномалии: уведомление противоречит договорённости (пауза позже порога, дневной убыток глубже −3%) —
   вызов Центра сразу, через надзор (oversight.extra).
3. Ежечасный обход Центра закрывает КАЖДУЮ строку действием или объяснением: файл outbox/…-act.md со строками
   `!ack Т-12 что делаем` (или `!ack Т-12..Т-20 …`, `!ack все …`). Бот отвечает в Telegram «✅ Т-12 принято: …».
4. Строка без ответа дольше часа — жёсткий провал чекапа и вызов Центра; учебная тревога проверяет всю цепочку.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

FILE = "alert_queue.json"
ANSWER_H = 1.0
KEEP = 400

# (шаблон, что случилось, отдел-владелец). Первое совпадение решает.
KINDS = [
    (r"убыт\w* подряд", "серия убытков", "Мозг"),
    (r"^🛡 Риск-офис", "риск портфеля", "Риск-офис"),
    (r"дневн\w* стоп|за (?:день|сутки) [−-]\d", "дневной убыток", "Риск-офис"),
    (r"отда\w* прибыл|упустил\w* безубыт", "отдача прибыли", "Мозг / тренд"),
    (r"расхожд|противореч|ложн\w* урок", "расхождение с расчётом", "Разборы сделок"),
    (r"застрял|против рынка", "позиции против рынка", "Дозор"),
    (r"на паузе|пауза|⏸|тормоз", "пауза", "Мозг"),
    (r"нет свежих цен|сбой|упал|ошибк", "сбой", "Дежурная часть"),
    (r"🚨|🔴|❗|тревог", "тревога", "Дежурная часть"),
]
SKIP = (r"^(?:🏟 Арена · )?№", r"^✅", r"^📜 Договорённости", r"^🧯 Учебные тревоги", r"^📥 Очередь тревог")


def _streak_limit() -> int:
    return int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5"))


def anomaly(text: str) -> str:
    """Уведомление противоречит договорённости? Пустая строка — нет."""
    lim = _streak_limit()
    for m in re.finditer(r"(\d+) убыт\w* подряд", text):
        n = int(m.group(1))
        if n > lim and re.search(r"пауз|⏸", text) and "открытые до паузы" not in text:
            return (f"пауза после {n} убытков подряд, а договорились на {lim}-м: входы должны перекрываться "
                    f"сразу на {lim}-м убытке")
    m = re.search(r"за (?:день|сутки) ([−-]\d+(?:[.,]\d+)?)\s?%", text)
    if m and float(m.group(1).replace("−", "-").replace(",", ".")) <= -3.5:
        return f"убыток за день {m.group(1)}% глубже дневного стопа −3%: стоп должен был сработать раньше"
    return ""


def classify(text: str) -> tuple[str, str] | None:
    t = text.strip()
    if not t or any(re.search(p, t) for p in SKIP):
        return None
    for pat, kind, owner in KINDS:
        if re.search(pat, t, re.I):
            return kind, owner
    return None


def _key(c: tuple, text: str) -> str:
    """Одна и та же тревога (вид, отдел, первая строка без чисел) — одна строка очереди."""
    first = re.sub(r"[\d.,%+−$-]+", "#", text.strip().splitlines()[0])[:120]
    return f"{c[0]}|{c[1]}|{first}"


def _book(text: str) -> str:
    return "арена" if re.search(r"арен|🏟", text, re.I) else "основной"


def load(state_dir: Path) -> dict:
    try:
        d = json.loads((Path(state_dir) / FILE).read_text())
        if isinstance(d, dict) and "rows" in d:
            return d
    except (OSError, ValueError):
        pass
    return {"next": 1, "rows": []}


def save(state_dir: Path, q: dict) -> None:
    q["rows"] = q["rows"][-KEEP:]
    try:
        (Path(state_dir) / FILE).write_text(json.dumps(q, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"alert queue write failed: {e}", flush=True)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def capture(state_dir: Path | None, text: str, now: float | None = None) -> str:
    """Перед отправкой в Telegram: тревожные абзацы получают номер и владельца. Возвращает текст с пометками."""
    if state_dir is None:
        return text
    now = now or time.time()
    parts = text.split("\n\n")
    q = None
    out = []
    for p in parts:
        c = classify(p)
        if not c:
            out.append(p)
            continue
        q = q or load(state_dir)
        key = _key(c, p)
        same = next((r for r in q["rows"] if r["status"] == "open" and r.get("key") == key), None)
        if same is not None:                      # та же тревога повторилась — одна строка, счётчик повторов
            same["repeats"] = same.get("repeats", 1) + 1
            same["text"] = p[:600]
            out.append(p + f"\n📥 {same['id']} (повтор {same['repeats']}) → {same['owner']}; Центр ответит в течение часа")
            continue
        tid = f"Т-{q['next']}"
        q["next"] += 1
        an = anomaly(p)
        q["rows"].append({"id": tid, "time_utc": _iso(now), "kind": c[0], "owner": c[1], "book": _book(p),
                          "text": p[:600], "anomaly": an, "status": "open", "called": False, "key": key,
                          "answer": "", "answer_utc": ""})
        tag = f"📥 {tid} → {c[1]}; Центр ответит в течение часа"
        if an:
            tag += f"\n⚠️ Противоречит договорённости: {an}. Центр вызван сразу."
        out.append(p + "\n" + tag)
    if q is not None:
        save(state_dir, q)
    return "\n\n".join(out)


def extra(state_dir: Path, now: float | None = None) -> list[tuple]:
    """Для надзора (oversight.tick extra): аномалии — вызов сразу (один раз), строки без ответа > 1 ч — вызов."""
    now = now or time.time()
    q = load(state_dir)
    out, changed = [], False
    for r in q["rows"]:
        if r["status"] == "open" and r["anomaly"] and not r["called"]:
            out.append(("call", r["book"], f"{r['id']} противоречит договорённости: {r['anomaly']}"))
            r["called"] = changed = True
    late = overdue(q, now)
    if late:
        out.append(("call", "основной", f"очередь тревог: {len(late)} без ответа Центра дольше часа — "
                                       + ", ".join(r["id"] for r in late[:10])))
    if changed:
        save(state_dir, q)
    return out


def overdue(q: dict, now: float, hours: float = ANSWER_H) -> list[dict]:
    return [r for r in q["rows"] if r["status"] == "open" and now - _ts(r["time_utc"]) > hours * 3600]


ACK_RE = re.compile(r"^!ack\s+(все|all|[ТT]-\d+(?:\s*\.\.\s*[ТT]-\d+)?)\s+(.+)$", re.I)


def _num(s: str) -> int:
    return int(re.sub(r"\D", "", s))


def apply_acks(state_dir: Path, text: str, now: float | None = None, by: str = "Центр") -> list[str]:
    """Строки `!ack Т-12 что делаем` из быстрого решения Центра закрывают строки очереди."""
    now = now or time.time()
    q = None
    out = []
    for line in text.splitlines():
        m = ACK_RE.match(line.strip())
        if not m:
            continue
        q = q or load(state_dir)
        what, ans = m.group(1), m.group(2).strip()[:300]
        if what.lower() in ("все", "all"):
            ids = None
        elif ".." in what:
            a, b = (_num(x) for x in what.split(".."))
            ids = {f"Т-{i}" for i in range(a, b + 1)}
        else:
            ids = {f"Т-{_num(what)}"}
        hit = [r for r in q["rows"] if r["status"] == "open" and (ids is None or r["id"] in ids)]
        for r in hit:
            r.update(status="closed", answer=ans, answer_utc=_iso(now), by=by)
        if hit:
            names = ", ".join(r["id"] for r in hit[:12]) + (f" и ещё {len(hit) - 12}" if len(hit) > 12 else "")
            out.append(f"✅ {names} принято: {ans}")
        else:
            out.append(f"ℹ️ {what}: открытых тревог с таким номером нет")
    if q is not None:
        save(state_dir, q)
    return out


def text(state_dir: Path, now: float | None = None, limit: int = 15) -> str:
    now = now or time.time()
    q = load(state_dir)
    op = [r for r in q["rows"] if r["status"] == "open"]
    late = overdue(q, now)
    lines = [f"📥 Очередь тревог Центра: открыто {len(op)}, без ответа дольше часа {len(late)}"]
    for r in op[-limit:]:
        age = (now - _ts(r["time_utc"])) / 60
        lines.append(f"• {r['id']} ({r['owner']}, {age:.0f} мин){' ⚠️ ' + r['anomaly'] if r['anomaly'] else ''}: "
                     + r["text"].splitlines()[0][:160])
    done = [r for r in q["rows"] if r["status"] == "closed"][-5:]
    if done:
        lines.append("Последние ответы Центра:")
        lines += [f"✅ {r['id']}: {r['answer'][:160]}" for r in done]
    return "\n".join(lines)


def check_result(state_dir: Path, now: float) -> dict:
    """Для ежечасного чекапа: каждая тревога закрыта Центром в течение часа, аномалий без ответа нет."""
    q = load(state_dir)
    late = overdue(q, now)
    an = [r for r in q["rows"] if r["status"] == "open" and r["anomaly"]]
    ok = not late and not an
    return {"name": "каждая тревога закрыта Центром за час", "ok": ok, "n": len(q["rows"]),
            "detail": ("очередь тревог пуста или отвечена вовремя" if ok else
                       "; ".join([f"{r['id']} без ответа {((now - _ts(r['time_utc'])) / 3600):.1f} ч" for r in late[:5]]
                                 + [f"{r['id']}: {r['anomaly']}" for r in an[:3]]))}
