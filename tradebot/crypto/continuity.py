"""Работа без Центра: автопилот, когда Claude молчит (Mercury 2.0, 01.12.2026, просьба Станислава).

Станислав, 01.12: «если у тебя лимит или сервер упал — мозг к этому моменту должен быть обучен… всё должно работать,
как будто ты сам там находишься». Как это решают у других (подробно — docs/CONTINUITY_RU.md):
  1. Renaissance / Two Sigma — система торгует сама, люди только надзирают: правила записаны заранее;
  2. Jane Street / HFT — «выключатель мертвеца»: пропал надзор → система сама снижает риск;
  3. Citadel, Millennium — план непрерывности (BCP): у каждого вида тревоги заранее написан первый ответ (runbook);
  4. Google SRE / PagerDuty — цепочка дежурных: первый не ответил за N минут → второй, потом руководитель;
  5. Freqtrade, Hummingbot, 3Commas — стоп стоит у биржи, бот может упасть, а защита остаётся;
  6. Bridgewater — решения записаны алгоритмами принципов, а не головой одного человека.
Выбор под нашу концепцию («никогда не ждём», бумага, Центр — Claude): 1 + 3 + 4 + мягкий 2.
  * торговля НЕ останавливается: мозг, отделы, быстрый цикл обучения арены, стоп-кран, золотой стоп и сторож
    работают без Claude всегда (они уже на сервере);
  * тревога С2 без ответа Центра дольше AUTOPILOT_H часов → её закрывает автопилот по книге первых ответов (RUNBOOK):
    что система уже сделала сама и что сверить. Центр по возвращении разбирает их (строка остаётся «не разобрана»
    в книге инцидентов, пока Центр не ответит сам);
  * инцидент С1 без ответа дольше AUTOPILOT_H часов → людям в группу «Центр молчит» (вторая ступень дежурства)
    и новые входы этого счёта вдвое, пока Центр не ответит или инцидент не закрыт. Выходы не трогаем никогда.
Состояние: <main state_dir>/autopilot.json. Мозг урезает размер в Brain._check_open («автопилот: Центр молчит»).
Выключатель: AUTOPILOT=off (только тревоги, как раньше).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import alertq

AUTOPILOT_H = float(os.getenv("AUTOPILOT_H", "2"))
FILE = "autopilot.json"
MULT = 0.5

# Книга первых ответов: что система уже сделала сама по этому виду тревоги и что Центру сверить по возвращении.
RUNBOOK = {
    "Мозг": "мозг уже перекрыл входы бота по праву охлаждения (oversight), выходы и стопы работают; Центру сверить, "
            "не пора ли снять правило или урезать бота",
    "Риск-офис": "стоп-кран, дневной стоп и золотой стоп действуют без Центра; размер урезан по их правилам; "
                 "Центру сверить причину просадки",
    "Мозг / тренд": "ведение позиции (pilot) подтягивает стоп; Центру сверить правило отдачи прибыли",
    "Разборы сделок": "расхождение записано ревизией (audit), сделка помечена; Центру пересчитать вручную",
    "Дозор": "дозор отметил позиции против рынка, у каждой стоит стоп бота или золотой; Центру сверить выход",
    "Дежурная часть": "сторож дублирует стопы раз в минуту, сервер перезапускает зависший процесс; Центру проверить /health",
}


def _on() -> bool:
    return os.getenv("AUTOPILOT", "on").strip().lower() not in ("off", "no", "0")


def load(state_dir: Path) -> dict:
    try:
        return json.loads((Path(state_dir) / FILE).read_text())
    except (OSError, ValueError):
        return {}


def save(state_dir: Path, st: dict) -> None:
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    (Path(state_dir) / FILE).write_text(json.dumps(st, ensure_ascii=False))


def center_last(q: dict) -> float:
    """Когда Центр в последний раз отвечал на тревогу (по очереди тревог)."""
    ts = [alertq._ts(r["answer_utc"]) for r in q.get("rows", [])
          if r.get("answer_utc") and r.get("by", "Центр") == "Центр"]
    return max(ts, default=0.0)


def step(state_dir: Path, now: float | None = None) -> tuple[list[tuple], list[str]]:
    """Раз в 5 минут (вместе с надзором). Возвращает (вызовы для надзора, сообщения в группу)."""
    now = now or time.time()
    if not _on():
        return [], []
    q = alertq.load(state_dir)
    lim = AUTOPILOT_H * 3600
    silent = now - center_last(q) > lim
    late = [r for r in alertq.overdue(q, now, AUTOPILOT_H)]
    st = load(state_dir)
    calls, msgs = [], []
    if silent and late:
        closed = []
        for r in late:
            if r.get("sev") == "С1":
                continue
            r.update(status="closed", by="автопилот", answer_utc=alertq._iso(now),
                     answer="автопилот: " + RUNBOOK.get(r["owner"], "первый ответ по регламенту; Центру сверить"))
            closed.append(r["id"])
        if closed:
            alertq.save(state_dir, q)
            msgs.append(f"🤖 Автопилот: Центр не отвечает {AUTOPILOT_H:.0f}+ ч. Закрыл по книге первых ответов: "
                        f"{', '.join(closed[:12])}. Торговля идёт по правилам, Центр разберёт по возвращении.")
    sev1 = [r for r in q.get("rows", []) if r["status"] == "open" and r.get("sev") == "С1"
            and now - alertq._ts(r["time_utc"]) > lim]
    books = sorted({r.get("book") or "основной" for r in sev1}) if silent else []
    if books and not st.get("books"):
        st = {"since": now, "books": books, "ids": [r["id"] for r in sev1]}
        save(state_dir, st)
        txt = (f"👤 Центр молчит {AUTOPILOT_H:.0f}+ ч, а инцидент С1 открыт: {', '.join(st['ids'][:6])}. "
               f"Новые входы ({', '.join(books)}) вдвое, пока Центр не ответит. Выходы и стопы работают. "
               f"Станислав, Сергей — посмотрите /alerts.")
        msgs.append(txt)
        calls.append(("call", books[0], txt))
    elif st.get("books") and not books:
        save(state_dir, {})
        msgs.append("✅ Автопилот: Центр снова на связи (или инцидент закрыт) — размер входов снова полный.")
    return calls, msgs


def mult(eng) -> float:
    """Для мозга: множитель размера входа от автопилота (1.0 — без урезания)."""
    if not _on() or not getattr(eng, "persist", False):
        return 1.0
    arena = hasattr(eng, "arena_names")
    folder = Path(eng.cfg.state_dir).parent if arena else Path(eng.cfg.state_dir)
    st = load(folder)
    return MULT if ("арена" if arena else "основной") in (st.get("books") or []) else 1.0


def text(state_dir: Path, now: float | None = None) -> str:
    now = now or time.time()
    q = alertq.load(state_dir)
    last = center_last(q)
    ago = f"{(now - last) / 3600:.1f} ч назад" if last else "ещё не отвечал"
    st = load(state_dir)
    auto = sum(1 for r in q.get("rows", []) if r.get("by") == "автопилот")
    mode = (f"включён: входы вдвое ({', '.join(st['books'])})" if st.get("books") else "наготове")
    return (f"🤖 Автопилот (работа без Центра): {mode}. Центр последний раз ответил {ago}. "
            f"Закрыто автопилотом за всё время: {auto}.")
