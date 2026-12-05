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
import functools
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

FILE = "alert_queue.json"
ANSWER_H = 1.0
KEEP = 400

# (шаблон, что случилось, отдел-владелец). Первое совпадение решает.
KINDS = [
    (r"^🕵 Разведка", "сомнение разведки", "Центр обучения"),
    (r"^🏛 Совет модели", "совет модели: сверка решения мозга", "Центр"),
    (r"убыт\w* подряд", "серия убытков", "Мозг"),
    (r"^(?:🏟 )?🛡 Риск-офис", "риск портфеля", "Риск-офис"),   # 02.12 В-16: арена с «🏟 » уходила в группу
    (r"дневн\w* стоп|за (?:день|сутки) [−-]\d", "дневной убыток", "Риск-офис"),
    (r"отда\w* прибыл|упустил\w* безубыт", "отдача прибыли", "Мозг / тренд"),
    (r"расхожд|противореч|ложн\w* урок", "расхождение с расчётом", "Разборы сделок"),
    (r"застрял|против рынка", "позиции против рынка", "Дозор"),
    (r"на паузе|пауза|⏸|тормоз", "пауза", "Мозг"),
    (r"нет свежих цен|сбой|упал|ошибк", "сбой", "Дежурная часть"),
    (r"🚨|🔴|❗|тревог", "тревога", "Дежурная часть"),
]
SKIP = (r"^(?:🏟 Арена · )?№", r"^✅", r"^📜 Договорённости", r"^🧯 Учебные тревоги", r"^📥 Очередь тревог",
        r"^(?:🏟 )?📋 План сделки",   # 03.12 (Т-435…441): план входа — журнал ведения, а не тревога «сбой»
        r"^📞 Вызов Центра №\d+")   # 03.12 Т-492 / 04.12: вызов надзора сам ведёт счёт (oversight.json, снимается сам,
                                     # когда причина ушла) — отдельная Т-N на него дублировала ту же проблему


# 02.12 Т-140: строка сценариев «🎲 худшие 5% путей за сутки -3.69%» — прогноз, а не убыток; ложный вызов Центра.
FORECAST = r"🎲|путей|сценари|если |прогноз|BTC [−+-]?\d+% за"


def _streak_limit() -> int:
    return int(os.getenv("OVERSIGHT_COOLDOWN_STREAK", "5"))


def anomaly(text: str) -> str:
    """Уведомление противоречит договорённости? Пустая строка — нет."""
    lim = _streak_limit()
    # 04.12 Т-639/649/651: судим только саму строку мозга о паузе (🧠⏸). Раньше «N убытков подряд» и «пауз» искались
    # по всему тексту: учение «6 убытков подряд — мозг поставил паузу», причины отказов («пауза после серии убытков ×6»)
    # и сводки чекапа давали ложное «противоречит договорённости» каждый час.
    lines = [ln for ln in text.splitlines() if "⏸" in ln]
    for m in (m for ln in lines for m in re.finditer(r"(\d+) убыт\w* подряд", ln)):
        line = m.string
        n = int(m.group(1))
        # 04.12 Т-621/623: «11 убытков подряд — мозг перекрыл входы сразу» — это отказ мозга новым входам, т.е. перекрытие
        # сработало; счётчик вырос из-за одновременного закрытия уже открытых лотов (дневной стоп 03.12 22:30 UTC
        # закрыл 11 лотов сетки в шорт за одну минуту, входов после 5-го убытка не было) — не противоречие.
        if n > lim and "открытые до паузы" not in line and "перекрыл входы" not in line:
            return (f"пауза после {n} убытков подряд, а договорились на {lim}-м: входы должны перекрываться "
                    f"сразу на {lim}-м убытке")
    for line in text.splitlines():
        if re.search(FORECAST, line):                    # прогноз риск-офиса («худшие 5% путей»), не факт убытка
            continue
        m = re.search(r"за (?:день|сутки) ([−-]\d+(?:[.,]\d+)?)\s?%", line)
        if m and re.search(r"(?:\b[A-Z]{2,10}|рын\w*|монет\w*|цен\w*)\s*$", line[:m.start()].rstrip()):
            continue                                     # 03.12: «BTC за сутки −6%» — ход рынка, а не убыток счёта
        if m and float(m.group(1).replace("−", "-").replace(",", ".")) <= -3.5:
            return f"убыток за день {m.group(1)}% глубже дневного стопа −3%: стоп должен был сработать раньше"
    return ""


# 01.12 регламент Mercury (как в фондах): у инцидента уровень. С1 — деньги под угрозой или защита не сработала:
# Центр вызывается сразу, письменный разбор (причина, исправление) за 24 ч. С2 — всё остальное: разбор на вечернем
# совещании, срок 36 ч. Разбор пишется ответом `!ack Т-N причина: … исправление: …`.
SEV1 = (r"стоп-кран.*закрыт|(?-i:ТОРМОЗ)|тормоз бота|дневн\w* стоп|без стопа|нет свежих цен|сбой|расхожд|не сход|"
        r"зависан|упал|золот\w* стоп")
DUE_H = {"С1": 24.0, "С2": 36.0}


def severity(text: str, anomaly_text: str = "") -> str:
    if text.lstrip().startswith(("🕵", "🏛", "📋")):     # вопрос разведки — не инцидент, даже если в вариантах есть «стоп»
        return "С2"                                      # 03.12 (Т-331/333/334): план сделки с «золотым стопом» — не С1
    if text.lstrip().startswith("🧠 Мозг подумал") and not anomaly_text:
        # 04.12 (Т-704…Т-726): размышление мозга о сделке — разбор, а не инцидент; слова «BTC упал», «стоп» в нём
        # делали С1, и Центру шёл вызов с письменным разбором на каждую убыточную сделку
        return "С2"
    return "С1" if anomaly_text or re.search(SEV1, text, re.I) else "С2"


def reviewed(r: dict) -> bool:
    """Разбор инцидента принят: для С1 в ответе есть причина и исправление, для С2 — любой ответ Центра."""
    if r.get("status") != "closed" or r.get("by") == "автопилот":   # закрытое автопилотом Центр ещё разбирает сам
        return False
    if r.get("sev", "С2") != "С1":
        return True
    # признак разбора по полному ответу (см. apply_acks) ИЛИ по видимому ответу (его мог дописать позже кто-то другой)
    return bool(r.get("review")) or _has_review(r.get("answer") or "")


def _has_review(answer: str) -> bool:
    a = answer.lower()
    return "причин" in a and "исправ" in a


def incidents_overdue(q: dict, now: float) -> list[dict]:
    return [r for r in q["rows"] if r.get("sev") and not reviewed(r)
            and now - _ts(r["time_utc"]) > DUE_H.get(r["sev"], 36.0) * 3600]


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


# 02.12: очередь пишут два потока — главный цикл (capture/extra: новые тревоги) и поток журнала (apply_acks: ответы
# Центра). Без замка «прочитал → изменил → записал» одного затирал другой: ответы Центра на Т-95…Т-122 пропали.
_LOCK = threading.RLock()


_DEPTH = [0]


def _locked(fn):
    """03.12: очередь пишут ещё и два процесса (боты и мозг-процесс, brainproc.py) — к замку потоков добавлен замок
    файла. Берётся один раз на внешнем вызове (вложенный вызов того же процесса не ждёт сам себя)."""
    @functools.wraps(fn)
    def wrap(*a, **kw):
        with _LOCK:
            sd = a[0] if a else kw.get("state_dir")
            if _DEPTH[0] or not sd:
                _DEPTH[0] += 1
                try:
                    return fn(*a, **kw)
                finally:
                    _DEPTH[0] -= 1
            from .brainproc import flock
            with flock(Path(sd) / "alert_queue.lock"):
                _DEPTH[0] += 1
                try:
                    return fn(*a, **kw)
                finally:
                    _DEPTH[0] -= 1
    return wrap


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
        tmp = Path(state_dir) / (FILE + ".tmp")          # 03.12: атомарно — читатель другого процесса не видит полфайла
        tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1))
        tmp.replace(Path(state_dir) / FILE)
    except OSError as e:
        print(f"alert queue write failed: {e}", flush=True)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


@_locked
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
        sev = severity(p, an)
        q["rows"].append({"id": tid, "time_utc": _iso(now), "kind": c[0], "owner": c[1], "book": _book(p),
                          "text": p[:600], "anomaly": an, "status": "open", "called": False, "key": key,
                          "answer": "", "answer_utc": "", "sev": sev})
        tag = (f"📥 {tid} → {c[1]} · {sev}; Центр ответит в течение часа"
               + ("; разбор «причина и исправление» за 24 ч" if sev == "С1" else ""))
        if an:
            tag += f"\n⚠️ Противоречит договорённости: {an}. Центр вызван сразу."
        out.append(p + "\n" + tag)
    if q is not None:
        save(state_dir, q)
    return "\n\n".join(out)


@_locked
def extra(state_dir: Path, now: float | None = None) -> list[tuple]:
    """Для надзора (oversight.tick extra): аномалии — вызов сразу (один раз), строки без ответа > 1 ч — вызов."""
    now = now or time.time()
    q = load(state_dir)
    out, changed = [], False
    for r in q["rows"]:
        if r["status"] == "open" and r["anomaly"] and not r["called"]:
            out.append(("call", r["book"], f"{r['id']} противоречит договорённости: {r['anomaly']}"))
            r["called"] = changed = True
        elif r["status"] == "open" and r.get("sev") == "С1" and not r["called"]:
            out.append(("call", r["book"], f"{r['id']} инцидент С1: {r['text'].splitlines()[0][:200]}"))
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


# 04.12 (Т-690, Т-694): «!ack Т-689 Т-690 Т-694 причина…» закрывал только Т-689, а Т-690 и Т-694 уходили в текст
# ответа и висели «без ответа >1 ч». Теперь номеров может быть несколько подряд (через пробел или запятую).
_ID = r"[ТT]-\d+(?:\s*(?:\.\.|…)\s*[ТT]?-?\d+)?"
ACK_RE = re.compile(r"^!ack\s+(все|all|" + _ID + r"(?:[\s,]+" + _ID + r")*)\s+(.+)$", re.I)


def _num(s: str) -> int:
    return int(re.sub(r"\D", "", s))


@_locked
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
        what, full = m.group(1), m.group(2).strip()
        # 04.12 (Д-37, Т-570): ответ обрезался до 300 знаков ДО проверки «причина/исправление» — длинный разбор С1,
        # где «исправление» шло после 300-го знака, считался неразобранным навсегда. Смысл ответа читаем по полному
        # тексту, обрезаем только для показа.
        ans, has_review = full[:300], _has_review(full)
        if what.lower() in ("все", "all"):
            ids = None
        else:
            ids = set()
            for part in re.findall(_ID, what):
                ends = re.split(r"\.\.|…", part)
                if len(ends) == 2:
                    a, b = (_num(x) for x in ends)
                    ids |= {f"Т-{i}" for i in range(a, b + 1)}
                else:
                    ids.add(f"Т-{_num(part)}")
        hit = [r for r in q["rows"] if r["status"] == "open" and (ids is None or r["id"] in ids)]
        # 02.12 (вызов №200): С1, закрытый ответом без «причина/исправление», раньше нельзя было дописать —
        # !ack брал только открытые строки, и инцидент висел красным в чекапе навсегда. Именной !ack дописывает разбор.
        if ids is not None:
            hit += [r for r in q["rows"] if r["id"] in ids and r["status"] == "closed" and not reviewed(r)]
        for r in hit:
            r.update(status="closed", answer=ans, answer_utc=_iso(now), by=by, review=has_review)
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
        lines.append(f"• {r['id']}{' ' + r['sev'] if r.get('sev') else ''} ({r['owner']}, {age:.0f} мин){' ⚠️ ' + r['anomaly'] if r['anomaly'] else ''}: "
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
    inc = incidents_overdue(q, now)
    ok = not late and not an and not inc
    return {"name": "каждая тревога закрыта Центром за час", "ok": ok, "n": len(q["rows"]),
            "detail": ("очередь тревог пуста или отвечена вовремя" if ok else
                       "; ".join([f"{r['id']} без ответа {((now - _ts(r['time_utc'])) / 3600):.1f} ч" for r in late[:5]]
                                 + [f"{r['id']}: {r['anomaly']}" for r in an[:3]]
                                 + [f"{r['id']} {r['sev']}: нет разбора за {DUE_H[r['sev']]:.0f} ч" for r in inc[:3]]))}
