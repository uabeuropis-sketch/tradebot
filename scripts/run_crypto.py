"""Крипто-боты на бумаге с живыми ценами Coinbase:  python scripts/run_crypto.py

Цикл: раз в минуту берём закрытые минутные свечи по всем монетам → боты → «мозг» → события в Telegram.
Состояние сохраняется в state/crypto/state.json, после перезапуска продолжаем с того же места.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tradebot.crypto.config import CryptoConfig  # noqa: E402
from tradebot.crypto.arena import ArenaEngine  # noqa: E402
from tradebot.crypto.engine import HIST_HOURS, Engine  # noqa: E402
from tradebot.crypto.lock import acquire, holder  # noqa: E402
from tradebot.crypto.market import PriceLate, closed_minutes_many, make_market  # noqa: E402
from tradebot.crypto.panel import CryptoPanel  # noqa: E402
from tradebot.crypto import center_pack, oversight, riskoffice, watchdog  # noqa: E402
from tradebot.crypto import speed  # noqa: E402
from tradebot.crypto.review import ai_review, digest  # noqa: E402
from tradebot.crypto import feed as gfeed  # noqa: E402  (лента группы; «feed» в main — список монет)
from datetime import datetime, timezone  # noqa: E402


LOOP_S = float(os.getenv("LOOP_S", "5"))            # 01.12: проход цикла цен; свечи берутся, только когда закрылась новая


def daily_review(eng, panel, arena=None) -> None:
    since = datetime.fromtimestamp(eng.now - 86400, timezone.utc).isoformat(timespec="seconds")
    text = digest(eng.cfg.state_dir, since)
    ai = ai_review(text)
    panel.digest("🔎 Ежедневный разбор журнала\n" + (ai if ai else text), "разбор журнала")
    if ai:                                        # цифры «цены ошибок» всегда целиком, не только пересказ ИИ
        try:
            from tradebot.crypto.errcost import block
            panel.digest(block(eng.cfg.state_dir, since), "цена ошибок")
        except Exception as e:  # noqa: BLE001
            print(f"errcost error: {type(e).__name__}: {e}", flush=True)
    try:                                          # реестр договорённостей: что обещали и есть ли доказательство на сервере
        from tradebot.crypto import promises
        panel.digest(promises.text(promises.run(eng.cfg.state_dir, eng, arena, eng.now)), "договорённости")
    except Exception as e:  # noqa: BLE001
        print(f"promises error: {type(e).__name__}: {e}", flush=True)
    try:                                          # табло основного по стратегиям (разбор фондов 03.12)
        from tradebot.crypto import scoreboard
        panel.digest(scoreboard.text(scoreboard.build(eng.cfg.state_dir, eng, now=eng.now)), "табло")
    except Exception as e:  # noqa: BLE001
        print(f"scoreboard error: {type(e).__name__}: {e}", flush=True)
    try:                                          # паспорта стратегий и правило снятия (разбор фондов 03.12)
        from tradebot.crypto import passport
        panel.digest(passport.text(passport.run(eng.cfg.state_dir, list(eng.account.sleeves), now=eng.now)), "паспорта")
    except Exception as e:  # noqa: BLE001
        print(f"passport error: {type(e).__name__}: {e}", flush=True)
    try:                                          # ревизия ВСЕХ сделок за сутки независимым пересчётом (аудит 01.12)
        from tradebot.crypto import audit
        panel.digest(audit.text(audit.run(eng.cfg.state_dir, eng.now)), "ревизия сделок")
    except Exception as e:  # noqa: BLE001
        print(f"audit error: {type(e).__name__}: {e}", flush=True)
    stocks = getattr(eng, "stocks", None)
    if stocks is not None:                       # акции видны в отчёте каждый день, даже без сделок (просьба 30.11)
        try:
            wd = datetime.fromtimestamp(eng.now, timezone.utc).weekday()
            note = " Биржа США закрыта (выходные)." if wd >= 5 else ""
            with stocks.lock:
                panel.digest("📈 Акции (бумага Alpaca)." + note + "\n" + stocks.table(), "акции")
        except Exception as e:  # noqa: BLE001
            print(f"stocks report error: {type(e).__name__}: {e}", flush=True)
    try:                                          # разбор причин каждой убыточной сделки за сутки (правило 01.12)
        from tradebot.crypto import inquest, tradedb
        for e, lab in ((eng, " (основной)"), (arena, " (арена)")):
            if e is not None:
                t = inquest.day_text(inquest.load(tradedb.folder(e.cfg.state_dir)), since, lab,
                                     limit=15 if e is eng else 8)
                if t:
                    panel.digest(t, "разбор причин" + lab)
    except Exception as e:  # noqa: BLE001
        print(f"inquest day error: {type(e).__name__}: {e}", flush=True)
    if learn_night():
        # 03.12 Станислав: «мощность — торговле, остальное автоматически». Ученик, совет, центр обучения, отделы
        # (ИИ и процессор) идут ночной пачкой после закрытия США (LEARN_HOUR_UTC, 1:00 UTC), а не в торговые часы.
        try:
            (Path(eng.cfg.state_dir) / LEARN_MARK).write_text(json.dumps({"t": time.time()}))
        except OSError:
            pass
        return
    try:
        learning(eng, panel, arena)
    except Exception as e:  # noqa: BLE001 — обучение не должно мешать торговле
        print(f"learning error: {type(e).__name__}: {e}", flush=True)


LEARN_MARK = "learning_due.json"


def learn_night() -> bool:
    return os.getenv("LEARN_NIGHT", "on").lower() not in ("off", "no", "0")


LEARN_DONE = "learning_done.json"
PACK_ONLY = (LEARN_DONE, "execution.json")      # файлы, которые пишет только ночная пачка (не часовые задачи)


def _pack_age(state_dir: Path, now: float) -> float | None:
    """Сколько секунд назад ночная пачка дошла до конца. Свежайший из файлов только пачки; нет ни одного —
    по табелю роста (старый счёт до 05.12)."""
    ts = []
    for name in PACK_ONLY:
        try:
            ts.append((state_dir / name).stat().st_mtime)
        except OSError:
            continue
    if not ts:
        try:
            ts.append((state_dir / "growth.csv").stat().st_mtime)
        except OSError:
            return None
    return now - max(ts)


def _learning_stale(state_dir: Path, now: float) -> bool:
    """П-037 (04.12): отметку съела упавшая пачка — growth.csv стоял 34 ч до следующего вечернего разбора.
    Табель роста старше LEARN_STALE_H (30 ч) — пачка запускается сама (повтор через час, если прошлую убили; до 4 раз за 12 ч), не в 05:45–06:20 UTC
    (00:45–01:20 NY: сброс счетов и установка версии)."""
    # 05.12 (вызов №670): табель роста growth.csv с 04.12 перезаписывает и часовой чекап (growth.refresh) — по нему
    # пачка всегда «свежая», и самолечение не срабатывало: ученик, brain.db и execution.json стояли 31 ч. Возраст
    # пачки — по файлам, которые пишет только она: отметка конца learning_done.json и execution.json.
    age = _pack_age(state_dir, now)
    if age is None or age < float(os.getenv("LEARN_STALE_H", "30")) * 3600:
        return False
    tm = time.gmtime(now)
    if 5 * 60 + 45 <= tm.tm_hour * 60 + tm.tm_min < 6 * 60 + 20:
        return False
    heal = state_dir / "learning_heal.json"
    try:                                         # 04.12: пачку убил потолок памяти мозг-процесса (OOM) — «раз в 12 ч»
        prev = json.loads(heal.read_text())      # запирал повтор до вечера. Не дошла до конца — повтор через час,
    except (OSError, ValueError, TypeError):     # до 4 попыток за 12 ч.
        prev = {}
    if not isinstance(prev, dict):
        prev = {}
    age = now - float(prev.get("t", 0) or 0)
    tries = int(prev.get("n", 0) or 0) if age < 12 * 3600 else 0
    if age < 12 * 3600 and (prev.get("done") or age < 3600 or tries >= 4):
        return False
    try:
        heal.write_text(json.dumps({"t": now, "n": tries + 1, "done": False}))
    except OSError:
        return False
    print("обучение: табель роста старше 30 ч — ночная пачка запускается сама (самолечение)", flush=True)
    return True


def learning_night_tick(eng, panel, arena=None, now: float | None = None) -> bool:
    """Ночная пачка обучения: вечерний разбор оставил отметку — в час LEARN_HOUR_UTC (или позже, до 6:00 UTC)
    ученик, совет, центр обучения и перекличка отделов отрабатывают один раз. True — пачка запущена."""
    now = now or time.time()
    mark = Path(eng.cfg.state_dir) / LEARN_MARK
    if not mark.exists():
        if not _learning_stale(Path(eng.cfg.state_dir), now):
            return False
        mark.write_text(json.dumps({"t": 0, "heal": True}))   # самолечение: табель роста стоит — пачка сразу
    h = time.gmtime(now).tm_hour
    start = int(os.getenv("LEARN_HOUR_UTC", "1"))
    try:                                         # П-037 (04.12): разбор прошёл днём (мозг-процесс был выключен) —
        age = now - float(json.loads(mark.read_text()).get("t", now))   # отметка ждала до следующей ночи, база мозга
    except (OSError, ValueError, TypeError, AttributeError):            # и табель роста стояли 30+ ч. Старше 6 ч — сразу.
        age = 0.0
    if not (start <= h < 6) and age < float(os.getenv("LEARN_MAX_WAIT_H", "6")) * 3600:
        return False
    try:
        mark.unlink()
    except OSError:
        return False
    try:
        learning(eng, panel, arena)
    except Exception as e:  # noqa: BLE001
        print(f"learning error: {type(e).__name__}: {e}", flush=True)
    heal = Path(eng.cfg.state_dir) / "learning_heal.json"
    try:                                         # пачка дошла до конца (процесс жив) — самолечение больше не нужно
        if heal.exists():
            rec = json.loads(heal.read_text())
            if isinstance(rec, dict) and not rec.get("done"):
                rec["done"] = True
                heal.write_text(json.dumps(rec))
    except (OSError, ValueError, TypeError):
        pass
    return True


def stop_now(eng, arena, stop_sig: dict) -> None:
    """Сохранить оба счёта и выйти. 02.12: проход цен + часовые задачи дольше 90 с → systemd убивал службу SIGKILL
    после записи закрытий в trades.csv, но до сохранения состояния; после перезапуска позиции закрывались второй раз."""
    for e in (eng, arena):
        if e is not None and e.persist:
            with e.lock:
                e.save()
    print(f"остановка по сигналу {stop_sig['sig']}: проход цен доведён, состояние сохранено", flush=True)
    os._exit(0)                                  # фоновые потоки (Telegram, отчёты) не держат остановку


def inquest_tick(eng, panel, arena=None) -> None:
    """Разбор причин сделок (01.12): повтор одной причины → проверка на истории → Telegram и вызов Центра;
    раз в час — сводка дня <tradedb>/inquest/ГГГГ-ММ-ДД.md для совещания 22:00 NY (уходит в отчёты)."""
    from tradebot.crypto import inquest, tradedb
    now = time.time()
    calls = [c for c in getattr(eng, "inquest_calls", []) if now - c[3] < 6 * 3600]
    for e, book in ((eng, "основной"), (arena, "арена")):
        if e is None or getattr(e, "inquest_book", None) is None:
            continue
        with e.lock:
            reps = e.inquest_book.take()
            hist = dict(e.hist)
        sd = e.cfg.state_dir
        dirs = [sd] + ([sd.parent] if book == "арена" else [])
        for rep in reps:
            chk = inquest.history_check(tradedb.folder(sd), rep["base"], rep["cause"], hist, now=now, dirs=dirs)
            txt = inquest.proposal_text(rep, chk, book)
            panel.alert(txt, whole=True)                   # повтор причины — мозгу и Центру, не в группу
            calls.append(("call", book, "разбор причин: " + txt, now))
            inquest.save_proposal(tradedb.folder(sd), rep, chk, txt, now)
        hour = int(now // 3600)
        if getattr(e, "inquest_hour", None) != hour:
            e.inquest_hour = hour
            n = inquest.backfill(sd, hist, None, book, now)   # сделки, закрытые до включения разбора или при сбое
            if n:
                print(f"inquest backfill {book}: {n}", flush=True)
            inquest.write_day(tradedb.folder(sd), now, " (арена)" if book == "арена" else " (основной)")
    eng.inquest_calls = calls
    if not getattr(eng, "audit_repaired", False):   # аудит «сюрпризов» 01.12, п.6: старые ложные «лучшие моменты»
        eng.audit_repaired = True                     # и уроки на них — пересчитать один раз после запуска версии
        threading.Thread(target=_audit_repair, args=(eng, now), daemon=True, name="audit-repair").start()
    audit_hourly(eng, now)


_AUDIT_T: threading.Thread | None = None


def audit_hourly(eng, now: float) -> bool:
    """04.12 аудитор (Б6, Д-18/Д-42 красные): ревизия сделок шла только в вечернем разборе и после ремонта —
    audit.json старел на 5+ ч, а починка записей (#456) не была видна до вечера. Теперь раз в час (AUDIT_EVERY_H),
    отдельным потоком (ревизия арены — минуты на 1 vCPU), не больше одного прогона одновременно."""
    global _AUDIT_T
    every = float(os.getenv("AUDIT_EVERY_H", "1")) * 3600
    if every <= 0 or now - getattr(eng, "audit_hour_t", 0.0) < every:
        return False
    if _AUDIT_T is not None and _AUDIT_T.is_alive():
        return False
    eng.audit_hour_t = now

    def run():
        try:
            from tradebot.crypto import audit
            audit.run(eng.cfg.state_dir, now)
        except Exception as e:  # noqa: BLE001
            print(f"audit hourly error: {type(e).__name__}: {e}", flush=True)

    _AUDIT_T = threading.Thread(target=run, daemon=True, name="audit-hourly")
    _AUDIT_T.start()
    return True


def _audit_repair(eng, now: float) -> None:
    """Отдельным потоком (02.12, замечание ветки надзора): ревизия 3000+ сделок арены на 1 vCPU — минуты; в главном
    цикле она держала торговлю и остановку службы (SIGTERM → SIGKILL без сохранения состояния)."""
    try:
        from tradebot.crypto import audit
        # 02.12: при перезапусках каждые 15 мин (OOM) ремонт шёл на каждом старте и сам добавлял пик памяти.
        # Повторный запуск ничего не меняет, поэтому — не чаще раза в REPAIR_EVERY_H часов (метка в папке состояния).
        mark = Path(eng.cfg.state_dir) / "audit_repair.json"
        try:
            last = float(json.loads(mark.read_text()).get("t", 0))
        except (OSError, ValueError, AttributeError):
            last = 0.0
        if now - last < float(os.getenv("REPAIR_EVERY_H", "6")) * 3600:
            return
        try:
            mark.write_text(json.dumps({"t": now}))
        except OSError:
            pass
        fx = audit.repair(eng.cfg.state_dir, now, lock=eng.lock)
        if any(any(v.values()) for v in fx.values()):
            print(f"audit repair: {fx}", flush=True)
            audit.run(eng.cfg.state_dir, now)         # ревизия видит исправленную базу сразу, а не к вечеру
    except Exception as e:  # noqa: BLE001
        print(f"audit repair error: {type(e).__name__}: {e}", flush=True)


def _learn_council(eng, panel, arena=None) -> tuple[list[str], str]:
    """Ученик на базе сделок и совет отделов (часть ночной пачки learning)."""
    from tradebot.crypto import council, learn
    texts = [learn.daily(eng.cfg.state_dir, " · основной портфель", eng.now)]
    ctext = ""
    if arena is not None:
        texts.append(learn.daily(arena.cfg.state_dir, " · арена", eng.now))
        if os.getenv("COUNCIL", "on").lower() not in ("off", "no", "0"):
            ctext, props = council.run(arena.cfg.state_dir, arena, eng.now)
            texts.append(ctext)
            st = council.load_state(arena.cfg.state_dir)
            frozen = council.main_frozen(eng.now)
            if frozen:                           # Р-5: основной портфель заморожен — предложения копим к концу срока
                for prop in props:
                    council.park_proposal(arena.cfg.state_dir, prop, eng.now)
                if props:
                    texts.append(f"🧊 Основной портфель заморожен до {frozen} (Р-5): предложений совета {len(props)}, "
                                 f"они отложены в список к концу срока, на голосование не выносятся.")
                props = []
            for prop in props:                   # основной портфель — только предложением с кнопками
                st["proposals"] += 1
                panel.post_vote(f"С-{st['proposals']}", "🏛 Совет предлагает для основного портфеля:\n" + prop)
            council.save_state(arena.cfg.state_dir, st)
    return texts, ctext


def learning(eng, panel, arena=None) -> None:
    """Самообучение (29–30.11.2026): ученик на базе сделок → совет отделов → решение председателя → центр обучения
    (единая база brain.db, реестр гипотез, математика входов, журнал обучения). learn.py, council.py, school.py.
    Раз в неделю (вс) — независимый критик второй моделью, если CRITIC=on."""
    from tradebot.crypto import council, learn, school
    dirs = [("основной портфель", eng.cfg.state_dir)] + ([("арена", arena.cfg.state_dir)] if arena is not None else [])
    texts, ctext = [], ""
    try:                                         # Д-12 (04.12): сбой ученика или совета больше не обрывает центр
        texts, ctext = _learn_council(eng, panel, arena)   # обучения (brain.db) и табель роста — каждая часть отдельно
    except Exception as e:  # noqa: BLE001
        print(f"learn/council error: {type(e).__name__}: {e}", flush=True)
    if texts:
        panel.digest("\n\n".join(texts), "обучение и совет")
    # 04.12 (П-037, балл «библиотека данных»): execution.json и growth.csv стояли 34 ч — ночная пачка доходила до
    # ученика (learn/stats.csv свежий), а дальше центр обучения пересобирал brain.db 150+ МБ в памяти и процесс не
    # доживал до табеля роста. Дешёвые и независимые шаги (цена исполнения, перекличка, табель) — первыми.
    try:                                         # табель роста отделов (01.12): каждый отдел учится — видно ли это
        from tradebot.crypto import growth, staff
        ex = staff.save_execution(eng.cfg.state_dir, eng.now)      # отдел исполнения: цена исполнения за 7 дней
        rc = staff.roll_call(eng.cfg.state_dir)                    # перекличка: кто отработал, кто простаивает
        ass = growth.record(eng.cfg.state_dir, eng.now)
        panel.digest(staff.roll_text(rc) + "\n\n" + staff.execution_text(ex) + "\n\n" + growth.text(ass), "отделы: перекличка и рост")
        eng.growth_calls = growth.calls(ass) + staff.calls(rc)
    except Exception as e:  # noqa: BLE001
        print(f"growth error: {type(e).__name__}: {e}", flush=True)
    stocks = getattr(eng, "stocks", None)
    try:
        panel.digest(school.run(eng.cfg.state_dir, arena, stocks_text=stocks.table() if stocks else "",
                                council_text=ctext, learn_texts=texts, now=eng.now), "центр обучения")
    except Exception as e:  # noqa: BLE001 — обучение не должно мешать торговле
        print(f"school error: {type(e).__name__}: {e}", flush=True)
    try:                                         # отчёт о строительстве модели: отделы, выпуски, оценка Центра
        from tradebot.crypto import progress
        try:
            png = progress.card(eng.cfg.state_dir, eng.now) if not gfeed.on() else None
            if png:
                panel.send_photo(png, "📐 Строим универсального солдата: отделы, выпуски и оценка Центра. Подробности ниже 👇")
        except Exception as e:  # noqa: BLE001 — картинка не важнее текста
            print(f"progress card error: {type(e).__name__}: {e}", flush=True)
        panel.digest(progress.daily(eng.cfg.state_dir, eng.now), "строительство модели")
    except Exception as e:  # noqa: BLE001
        print(f"progress error: {type(e).__name__}: {e}", flush=True)
    try:                                         # отметка «пачка дошла до конца» — по ней самолечение меряет возраст
        (Path(eng.cfg.state_dir) / LEARN_DONE).write_text(json.dumps({"t": time.time()}))
    except OSError:
        pass
    if datetime.fromtimestamp(eng.now, timezone.utc).weekday() == 6:
        crit = learn.critic(learn.weekly_pack(dirs))
        if crit:
            d = eng.cfg.state_dir / "learn" / "critic"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{datetime.fromtimestamp(eng.now, timezone.utc):%Y-%m-%d}.md").write_text(crit)
            panel.send("🧐 Недельный независимый критик (вторая модель)\n" + crit)


def lab_stale(state_dir, now: float, hours: float = 30) -> bool:
    """Кандидаты отдела развития старше нормы (30 ч) — прогон пропущен, догоняем."""
    p = Path(state_dir) / "arena" / "lab" / "candidates.json"
    try:
        return now - p.stat().st_mtime > hours * 3600
    except OSError:
        return True


def lab_run(panel) -> None:
    """Отдел развития: ночной прогон вариантов на истории отдельным процессом (nice 19), итог — в Telegram."""
    import subprocess
    script = Path(__file__).resolve().parent / "lab.py"
    try:
        r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=3 * 3600)
        out = (r.stdout or "").strip() or (f"🔬 Отдел развития: прогон не удался (код {r.returncode}"
                                           f"{', не хватило памяти' if r.returncode in (-9, 137) else ''}; "
                                           f"{(r.stderr or '').strip()[-300:]})")
    except Exception as e:  # noqa: BLE001
        out = f"🔬 Отдел развития: прогон не удался ({type(e).__name__})"
    print(out, flush=True)
    panel.send(out)


def exam_run(panel) -> None:
    """Воскресный экзамен ботов на исторических кризисах (exam.py) отдельным процессом (nice 19), итог — в группу."""
    import subprocess

    from tradebot.crypto import exam
    if exam.ran_today(CryptoConfig().state_dir / "arena"):
        return                                  # перезапуск бота в воскресенье не повторяет экзамен
    script = Path(__file__).resolve().parent / "exam.py"
    try:
        r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=3 * 3600)
        out = (r.stdout or "").strip() or f"🎓 Экзамен ботов: прогон не удался ({(r.stderr or '').strip()[-300:]})"
    except Exception as e:  # noqa: BLE001
        out = f"🎓 Экзамен ботов: прогон не удался ({type(e).__name__})"
    print(out, flush=True)
    panel.send(out)


def lesson_run(panel, state_dir) -> None:
    """Урок недели по одной реальной сделке (lesson.py): картинка сделки и текст в группу."""
    from tradebot.crypto import lesson
    if lesson.sent_today(state_dir):
        return
    try:
        text, png, c = lesson.build(state_dir, ai=lesson.claude)
        if png is not None:
            panel.send_photo(png, text.split("\n", 1)[0][:1000])
        panel.send(text)
        lesson.remember(state_dir, c)
    except Exception as e:  # noqa: BLE001
        print(f"lesson error: {type(e).__name__}: {e}", flush=True)


def diary_send(panel, text: str, png, files) -> None:
    """Дневник трейдера (02.12, просьба Сергея): кривая прибыли, запись дня и CSV сделок — в группу.
    С новым форматом группы (feed.py) запись дня — это «📒 Разбор дня» (evening.py)."""
    try:
        for cid in panel.team_chats():
            if png is not None:
                panel.send_photo_to(cid, png, "📔 Дневник трейдера: кривая прибыли закрытых сделок за 30 дней")
            panel.send_to(cid, text, retry=True)
            for f in files:
                panel.send_document(cid, *f)
    except Exception as e:  # noqa: BLE001
        print(f"diary error: {type(e).__name__}: {e}", flush=True)
    if gfeed.on():                               # архив дня и разбор — сразу в отчёты: Claude пишет план на завтра
        quick_export()


def diary_build(eng):
    """Собрать запись дневника в главном цикле (баланс читаем без гонки с торговлей), отправка — в потоке."""
    from datetime import datetime, timedelta, timezone
    from tradebot.crypto import diary
    if gfeed.on():                               # 02.12: один вечерний «Разбор дня» вместо десятка сообщений
        from tradebot.crypto import evening
        text, rows, st = evening.build(eng)
        gfeed.archive(eng.cfg.state_dir, text, "разбор дня")
    else:
        text, rows, st = diary.build(eng)
    month = diary.trades_since(eng.cfg.state_dir, datetime.now(timezone.utc) - timedelta(days=30))
    png = diary.curve_png(month, "Mercury · основной крипто-счёт · закрытые сделки за 30 дней",
                          getattr(eng.cfg, "paper_capital", 10000))
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    files = [(f"mercury-crypto-{day}.csv", diary.csv_bytes(rows), f"Сделки за сутки: {len(rows)}, с обоснованием входа")]
    if st:
        files.append((f"mercury-stocks-{day}.csv", diary.stock_csv_bytes(st), f"Акции за сутки: {len(st)}"))
    from tradebot.crypto.panel import DIARY_PAGE_CAPTION, diary_page
    page = diary_page(eng)
    if page:
        files.insert(0, (f"mercury-diary-{day}.html", page, DIARY_PAGE_CAPTION, None, "text/html"))
    return text, png, files


def quick_export() -> None:
    """После решения владельца кнопкой: сразу выгрузить отчёты, чтобы Claude увидел решение без ожидания часа."""
    import subprocess
    from pathlib import Path
    script = Path(__file__).resolve().parent / "export_reports.py"
    threading.Thread(target=subprocess.run, args=([sys.executable, str(script)],),
                     kwargs={"env": dict(os.environ, EXPORT_MARKET="off"), "capture_output": True, "timeout": 300},
                     daemon=True).start()


def inbox_push(qid: str, who: str, text: str, why: str) -> None:
    """Вопрос без ответа ИИ сразу уходит в Центр принятия решений: файл в ветку inbox будит поток Claude."""
    from datetime import datetime, timezone
    from pathlib import Path
    from tradebot.crypto.config import STATE_DIR
    from tradebot.crypto.export import push_inbox
    remote = os.getenv("REPORTS_REPO", "").strip()
    if not remote or os.getenv("INBOX", "on").lower() in ("off", "no", "0"):
        return
    key = Path(os.getenv("REPORTS_KEY", Path.home() / ".ssh" / "reports_key"))
    name = f"{datetime.now(timezone.utc):%Y-%m-%d-%H%M}-q{qid.split('-')[-1]}"   # латиница: имя файла без кавычек в git
    body = f"{qid} от {who}\nпочему ко мне: {why}\n\n{text}"

    def run():
        try:
            push_inbox(Path(STATE_DIR) / "inbox_repo", remote, key if key.exists() else None, name, body)
        except Exception as e:  # noqa: BLE001 — не мешаем торговле, вопрос всё равно в questions.csv
            print(f"inbox push failed: {type(e).__name__}: {str(e)[:200]}", flush=True)
    threading.Thread(target=run, daemon=True).start()


def notes_loop(panel, state_dir) -> None:
    """Журнал Claude → Telegram: раз в JOURNAL_EVERY_MIN минут новые сообщения из ветки journal (outbox/)."""
    from pathlib import Path
    from tradebot.crypto.notes import answer_ref, chart_ref, fetch_new, vote_ref
    remote = os.getenv("REPORTS_REPO", "").strip()
    if not remote:
        return
    key = Path(os.getenv("REPORTS_KEY", Path.home() / ".ssh" / "reports_key"))
    every = max(5, int(os.getenv("JOURNAL_EVERY_MIN", "5"))) * 60
    while True:
        try:
            for name, text in fetch_new(Path.home() / "journal_repo", remote, key if key.exists() else None,
                                        state_dir / "journal_seen.txt"):
                panel.remember_note(text)
                if "-act" in name:                           # быстрое решение Центра (oversight.py)
                    # 01.12 22:34: после перезапуска журнал читался раньше, чем создан надзор, и act-файл Центра уходил
                    # обычной заметкой в очередь тревог — !ack и !directive терялись (Т-66). Ждём надзор, не роняем файл.
                    for _ in range(60):
                        if getattr(panel.eng, "oversight", None):
                            break
                        time.sleep(5)
                    if not getattr(panel.eng, "oversight", None):
                        print(f"notes: надзор не готов, act-файл {name} — повтор в следующий раз", flush=True)
                        seen = state_dir / "journal_seen.txt"   # убрать из прочитанных, чтобы забрать снова
                        seen.write_text("\n".join(x for x in seen.read_text().split() if x != name) + "\n")
                        continue
                    from tradebot.crypto.oversight import apply_actions
                    ar_ = getattr(panel.eng, "arena", None)
                    res = []
                    if getattr(ar_, "external", False):          # арена отдельной службой: её команды — ей рамкой
                        from tradebot.crypto import arenaproc
                        a_text, text_main = arenaproc.split(text)
                        if arenaproc.forward(ar_.cfg.state_dir, a_text, "act"):
                            res.append("➡️ команды для арены переданы службе арены")
                        ar_ = None
                    else:
                        text_main = text
                    res += apply_actions(panel.eng.oversight, {"основной": panel.eng, "арена": ar_}, text_main, time.time())
                    from tradebot.crypto import alertq     # «!ack Т-12 что делаем» — ответ Центра на тревогу
                    res += alertq.apply_acks(state_dir, text, time.time())
                    body = "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("!"))
                    cmds = [ln for ln in text.splitlines() if ln.strip().startswith("!") and not ln.strip().startswith("!ack")]
                    if cmds:                                     # действие Центра — отчёт о работе механизма в группу
                        panel.send_to_team(body.rstrip() + "\n\n" + "\n".join(r for r in res if not r.startswith("✅ Т-")))
                    continue
                if name.endswith("-report.md"):                 # Д-62: личный отчёт Центра после обхода — в группу как есть
                    ok = panel.send_to_team(text.strip())
                    # 01.12 23:33 Станислав: «как твои проверки это пропускают?» — проверка смотрела, что файл отчёта
                    # написан, а не что он дошёл. Теперь доказательство — номер сообщения в группе (promises Д-62).
                    from tradebot.crypto import promises
                    promises.mark_report(state_dir, name, ok, getattr(panel, "last_message_id", None), time.time())
                    continue
                if vote_ref(name):
                    panel.post_vote(vote_ref(name), text)
                    continue
                # 02.12 Т-288/289/295: заметка Центра (ответ Сергею о результатах) шла через send() → очередь тревог,
                # и слова «стоп», «убыток» в объяснении стали инцидентами С1 и вызовами Центра самому себе.
                # Слова Центра — не тревога: в группу без очереди (как отчёт Д-62).
                if chart_ref(name):                              # пример/разбор сделки картинкой в общую группу
                    panel.send_to_team(text)
                    rest = panel.send_trade_chart(chart_ref(name), panel.group_id or panel.chat_id)
                    if rest:
                        panel.send_to_team(rest)
                    continue
                q = answer_ref(name)
                if not (q and panel.answer_question(q, text)):   # вопрос не найден — просто в общую ленту
                    panel.send_to_team(text)
        except Exception as e:  # noqa: BLE001 — журнал не должен мешать торговле
            print(f"notes error: {type(e).__name__}: {e}", flush=True)
        # 02.12: пока вопрос ждёт Claude (panel.hot_until) — журнал забираем каждые 20 с, иначе раз в JOURNAL_EVERY_MIN
        slept = 0
        while slept < every:
            time.sleep(20)
            slept += 20
            if time.time() < getattr(panel, "hot_until", 0):
                break


def insight_loop(ins) -> None:
    """Раз в час: признаки по всем монетам в features.csv (теханализ + деривативы). Сеть — вне замка движка."""
    while True:
        try:
            ins.tick(time.time())
            watchdog.beat("признаки рынка")
        except Exception as e:  # noqa: BLE001 — аналитика не должна мешать торговле
            watchdog.note_error("признаки")
            print(f"insight error: {type(e).__name__}: {e}", flush=True)
        time.sleep(60)


CHART_BURST = int(os.getenv("CHART_BURST", "4"))


_CHARTS_T: threading.Thread | None = None


def send_charts_bg(panel, engines) -> bool:
    """04.12 (Станислав: «задержки — починить процессами»): картинки и карточки рисуются и уходят в Телеграм
    в своём потоке, цикл цен их не ждёт (замер speed.json: этап «тревоги и графики» 5–30 с в начале часа).
    Предыдущая пачка ещё уходит — новые задания ждут в e.charts до следующего цикла. CHARTS_BG=off — по-старому."""
    global _CHARTS_T
    if os.getenv("CHARTS_BG", "on").lower() in ("off", "0", "no", "false"):
        send_charts(panel, engines)
        return False
    if _CHARTS_T is not None and _CHARTS_T.is_alive():
        return False

    def run():
        try:
            send_charts(panel, engines)
        except Exception as ex:  # noqa: BLE001 — картинки не мешают торговле
            print(f"charts thread error: {type(ex).__name__}: {ex}", flush=True)

    _CHARTS_T = threading.Thread(target=run, name="charts", daemon=True)
    _CHARTS_T.start()
    return True


def send_charts(panel, engines) -> None:
    """Картинки закрытых сделок (В-2) и отчёты-карточки. Не нарисовалось или Телеграм не принял — уходит текстом.
    Если закрылось сразу много (пауза бота, массовый выход), картинками идут CHART_BURST самых крупных по итогу,
    остальные — одним текстом: Телеграм пускает в группу ~20 сообщений в минуту, иначе 429 и картинки пропадают."""
    from tradebot.crypto import cards, charts
    for e in engines:
        with e.lock:
            jobs, e.charts = e.charts, []
            reports, e.cards = getattr(e, "cards", []), []
        for c in reports:                     # отчёт-карточка, подробный текст следом
            try:
                png = cards.render(c["data"])
            except Exception as ex:  # noqa: BLE001
                print(f"card error: {type(ex).__name__}: {ex}", flush=True)
                png = None
            if png is not None:
                panel.send_photo(png, cards.caption(c["data"]))
            panel.send(c["text"])
        for j in [j for j in jobs if j.get("quiet")]:   # 02.12 сделки в журнал: картинка только в базу сделок
            if j.get("db"):
                _save_chart(j, charts)
        jobs = [j for j in jobs if not j.get("quiet")]
        if len(jobs) > CHART_BURST:
            jobs.sort(key=lambda j: -abs(charts.summary(j["fills"], j["side"]).get("result", 0.0)))
            rest, jobs = jobs[CHART_BURST:], jobs[:CHART_BURST]
            panel.send(f"📦 Закрыто сразу {len(rest) + len(jobs)} сделок. Картинками — {len(jobs)} самых крупных, "
                       f"остальные списком (картинку любой: «скрин сделки №»):\n\n" + "\n\n".join(j["text"] for j in rest))
            for j in rest:
                if j.get("db"):
                    _save_chart(j, charts)
        for j in jobs:
            cap = charts.caption(j["text"], j["fills"])
            png = _save_chart(j, charts)
            if png is None or not panel.send_photo(png, cap):
                panel.send(j["text"])


def _save_chart(j, charts):
    """Рисует картинку сделки и кладёт её в базу сделок (для разборов и моделей). None — не нарисовалось."""
    try:
        png = charts.render(j["bars"], j["coin"], j["title"], j["fills"], j["side"], j["stop"], j["target"],
                            j.get("review"), j.get("bar_s", 3600))
    except Exception as ex:  # noqa: BLE001 — картинка не должна мешать отчёту
        print(f"chart error: {type(ex).__name__}: {ex}", flush=True)
        return None
    if j.get("db"):
        from tradebot.crypto import tradedb
        tradedb.save_png(j["db"], png)
    return png


def stock_bars(api, job, step: int = 300) -> list:
    """Минутные свечи Alpaca вокруг сделки, собранные в 5-минутные. Пусто — если Alpaca не ответила."""
    from tradebot.crypto import charts
    from tradebot.crypto.market import Bar
    ts = [charts._ts(f["time_utc"]) for f in job["fills"]] or [time.time()]
    try:
        rows = api.minute_bars([job["coin"]], min(ts) - 2 * 3600, max(ts) + 15 * 60).get(job["coin"], [])
    except Exception as e:  # noqa: BLE001
        print(f"stock bars error: {type(e).__name__}: {e}", flush=True)
        return []
    out: dict[int, list] = {}
    for t, o, h, lo, c in rows:
        k = int(t // step * step)
        b = out.get(k)
        out[k] = [o, h, lo, c] if b is None else [b[0], max(b[1], h), min(b[2], lo), c]
    return [Bar(k, *v) for k, v in sorted(out.items())]


def stocks_loop(eng, stocks) -> None:
    """Боты на акциях (бумага Alpaca) в своём потоке: шаг раз в минуту, события в общую ленту Telegram."""
    fails = 0
    while True:
        try:
            stocks.step()
            watchdog.beat("акции")
            fails = 0
        except Exception as e:  # noqa: BLE001 — сбой Alpaca не должен трогать крипту
            watchdog.note_error("акции")
            fails += 1
            print(f"stocks error: {type(e).__name__}: {e}", flush=True)
            if fails == 5:
                with eng.lock:
                    eng.events.append(f"⚠️ Акции: 5 ошибок подряд у Alpaca ({type(e).__name__}). Продолжаю пытаться.")
        with stocks.lock:
            ev, stocks.events = stocks.events, []
            jobs, stocks.charts = stocks.charts, []
        if gfeed.on():                            # 02.12: сделки акций — в журнал дня, в группу раз в день разбором
            trade = ("🟢 Акции · ", "✅ Акции · ", "🔴 Акции · ")
            for t in [x for x in ev if x.startswith(trade)] + [j["text"] for j in jobs]:
                gfeed.archive(eng.cfg.state_dir, t, "сделка акций")
            ev, jobs = [x for x in ev if not x.startswith(trade)], []
        for j in jobs:                           # карточка закрытой сделки на акциях: свечи 5 мин из Alpaca
            j["bars"], j["bar_s"], j["target"] = stock_bars(stocks.api, j), 300, None
            if len(j["bars"]) < 3:               # нет свечей — сделка уходит текстом
                ev.append(j["text"])
                j = None
            if j:
                with eng.lock:
                    eng.charts.append(j)
        if ev:
            with eng.lock:
                eng.events += ev
        time.sleep(60)


def start_stocks(eng, cfg):
    """STOCKS=off выключает. Нужны ключи Alpaca paper в .env; живой счёт код акций не открывает."""
    if os.getenv("STOCKS", "on").lower() in ("off", "no", "0"):
        return None
    try:
        from tradebot.config import Settings
        from tradebot.stocks.api import AlpacaPaperAPI
        from tradebot.stocks.engine import StockEngine
        stocks = StockEngine(AlpacaPaperAPI(Settings()), cfg.state_dir / "stocks")
        msg = stocks.start()
        # 03.12 Т-541: каждый перезапуск процесса (обновление, новая версия настроек) слал в группу «Акции продолжаю…»
        # — 4 раза за час. Людям — только первый запуск; продолжение после перезапуска — в журнал службы.
        if getattr(stocks, "resumed", False):
            print(msg.split("\n", 1)[0], flush=True)
        else:
            eng.events.append(msg)
    except Exception as e:  # noqa: BLE001
        print(f"stocks start error: {type(e).__name__}: {e}", flush=True)
        eng.events.append(f"⚠️ Акции не запущены: {type(e).__name__}: {str(e)[:200]}")
        return None
    threading.Thread(target=stocks_loop, args=(eng, stocks), daemon=True).start()
    return stocks


def sync_mirror(eng, sentinel) -> None:
    """03.12: стоп-ордера у биржи — сверка с позициями основного (mirror.py). Раз в минуту, сразу после свечи основного."""
    if getattr(eng, "mirror", None) is None:
        return
    try:
        from tradebot.crypto.mirror import farthest_stops, side_targets
        with eng.lock:
            snap = sentinel.snapshot(eng)
            ref_eq = eng.account.equity(eng.prices)
            prices = dict(eng.prices)
        if hasattr(eng.mirror, "set_targets"):   # 03.12: сверка позиций биржи с основным (догон старых)
            eng.mirror.set_targets(side_targets(snap["positions"], prices))
        eng.mirror.set_stops(farthest_stops(snap["positions"]))
        if hasattr(eng.mirror, "set_ref_equity"):   # 03.12: масштаб демо Bybit к капиталу основного
            eng.mirror.set_ref_equity(ref_eq)
    except Exception as ex:  # noqa: BLE001 — счёт биржи не мешает циклу
        print(f"mirror stops: {ex}", flush=True)


def seed_fast_history(arena, mkt, hour: int, coins: list) -> None:
    """Быстрые копии (5/15-мин свечи и адаптив) после перезапуска сразу получают историю своих свечей с биржи,
    а не копят её сутки. Сбой — не беда: копия разгонится сама, как раньше."""
    from tradebot.crypto.arena import FAST_HIST, seed_fast
    tfs = sorted({getattr(b, "tf_min", 0) for b in arena.bots} - {0})
    for tf in tfs:
        if tf * 60 not in (60, 300, 900):
            continue
        n = min(FAST_HIST, 340)
        for c in coins:
            try:
                bars = mkt.candles(c, tf * 60, hour - n * tf * 60, hour)
            except Exception as e:  # noqa: BLE001
                print(f"seed fast {tf}m {c}: {type(e).__name__}", flush=True)
                continue
            with arena.lock:
                for b in arena.bots:
                    if getattr(b, "tf_min", 0) == tf and c in b.coins:
                        seed_fast(b, c, bars)
    print(f"быстрые копии арены: история свечей {tfs} мин загружена", flush=True)


def departments_hour(eng, arena, panel, cfg, today, heads_hour: int, depts: bool = True, inquest: bool = True,
                     capture: list | None = None) -> None:
    """Часовые задачи отделов (03.12 вынесены из цикла цен): учебные тревоги, чекап + сводка начальников + бэкап,
    отсев по ожиданию, разбор причин, быстрый цикл обучения.
    depts=False — отделы ведёт мозг-процесс (scripts/run_brain.py, brainproc.py); здесь остаётся только разбор
    причин: его очередь живёт в памяти торговли. capture — список (мозг-процесс): директивы отсева не пишутся
    в книгу директив, а уходят строками рамок — книгу пишет только торговля."""
    from tradebot.crypto import brainproc, heads
    t_all = time.time()
    if depts:
        try:                                   # чекап раз в час; сводка начальников — каждый час в файл, утром в Telegram
            from tradebot.crypto import drills
            if drills.due(cfg.state_dir, time.time()):     # учебные тревоги раз в сутки (2:00 UTC), отдельным потоком
                def _drills():
                    try:
                        r = drills.run(cfg.state_dir)
                        if r["fail"]:
                            panel.alert(drills.text(r), whole=True)   # провал учебной тревоги — Центру
                    except Exception as e:  # noqa: BLE001
                        print(f"drills error: {type(e).__name__}: {e}", flush=True)
                drills.Path(cfg.state_dir / "drills.json").touch(exist_ok=True)   # не запускать второй поток
                threading.Thread(target=_drills, daemon=True).start()
            ck = eng.checkup.tick(eng, arena, time.time())
            if ck is not None:
                from tradebot.crypto import library     # бэкап раз в сутки, отдельным потоком — торговлю не держит
                threading.Thread(target=library.backup, args=(cfg.state_dir,), daemon=True).start()
                eng.checkup_calls = eng.checkup.calls()
                try:                           # 04.12 (№605): табель роста и перекличка — каждый час, не раз в сутки
                    from tradebot.crypto import growth
                    eng.growth_calls = growth.refresh(cfg.state_dir, time.time())
                except Exception as e:  # noqa: BLE001
                    print(f"growth refresh error: {type(e).__name__}: {e}", flush=True)
                rep = heads.build(cfg.state_dir, eng, time.time())
                heads.save(cfg.state_dir, rep, time.time())
                if today.tm_hour >= heads_hour and heads.due(cfg.state_dir, time.time()):
                    from tradebot.crypto import utilization   # Mercury 2.0: доля капитала в работе
                    util = utilization.line(cfg.state_dir, "основной") + "\n" + utilization.line(cfg.state_dir / "arena", "арена")
                    panel.digest(heads.text(rep) + "\n\n" + util + "\n\n" + eng.checkup.text(), "сводка начальников")
        except Exception as e:  # noqa: BLE001
            watchdog.note_error("чекап")
            print(f"checkup error: {type(e).__name__}: {e}", flush=True)
        try:                                   # 02.12: ожидание каждого бота за сутки и отсев убыточных, раз в час
            hour = int(time.time() // 3600)
            if getattr(eng, "exp_hour", None) != hour:
                eng.exp_hour = hour
                try:                           # 04.12 «чинить сразу»: рукав кошелька в минусе снимается в тот же час
                    from tradebot.crypto import pipeline
                    if pipeline.on():
                        _st, dropped_now = pipeline.run(cfg.state_dir, time.time(), eng, promote=False)
                        if dropped_now:
                            panel.alert("🎓 Конвейер (раз в час, снятие):\n" + "\n".join(dropped_now), whole=True)
                except Exception as e:  # noqa: BLE001 — конвейер не мешает отделам
                    print(f"pipeline hour error: {type(e).__name__}: {e}", flush=True)
                try:                           # 04.12: паспорта раз в час, а не только вечером — после выпуска
                    from tradebot.crypto import passport   # новых рукавов чекап не видит старый «без паспорта»
                    passport.run(cfg.state_dir, list(eng.account.sleeves), now=eng.now or None)
                except Exception as e:  # noqa: BLE001
                    print(f"passport hour error: {type(e).__name__}: {e}", flush=True)
                try:                           # 05.12 аудитор: табло писалось только вечерним разбором и застряло
                    from tradebot.crypto import scoreboard   # на 03.12 — теперь раз в час, как паспорта
                    scoreboard.build(cfg.state_dir, eng, now=eng.now or None)
                except Exception as e:  # noqa: BLE001
                    print(f"scoreboard hour error: {type(e).__name__}: {e}", flush=True)
                from tradebot.crypto import expectancy
                culled = []
                for e_, bk in ((eng, "основной"), (arena, "арена")):
                    if e_ is None:
                        continue
                    if getattr(e_, "external", False):   # арена отдельной службой: директивы — ей рамкой
                        lines: list = []
                        with brainproc.capture_directives(e_, bk, lines):
                            culled += [f"{bk}: {x}" for x in expectancy.cull(e_, bk, time.time())]
                        if capture is None:
                            from tradebot.crypto import arenaproc
                            arenaproc.forward(e_.cfg.state_dir, "\n".join(lines), "cull")
                        else:
                            capture += lines
                    elif capture is None:
                        with e_.lock:
                            culled += [f"{bk}: {x}" for x in expectancy.cull(e_, bk, time.time())]
                    else:
                        with brainproc.capture_directives(e_, bk, capture):
                            culled += [f"{bk}: {x}" for x in expectancy.cull(e_, bk, time.time())]
                if culled:
                    panel.alert("🧮 Отсев по ожиданию (раз в час):\n" + "\n".join(culled), whole=True)
        except Exception as e:  # noqa: BLE001
            print(f"expectancy error: {type(e).__name__}: {e}", flush=True)
    if depts:
        try:                                   # 03.12: ночная пачка обучения (ученик, совет, центр обучения, отделы)
            learning_night_tick(eng, panel, arena)
        except Exception as e:  # noqa: BLE001
            print(f"learning night error: {type(e).__name__}: {e}", flush=True)
    if inquest:
        try:                                   # разбор причин: повторы → проверка на истории → Центр (01.12)
            inquest_tick(eng, panel, arena)
        except Exception as e:  # noqa: BLE001
            print(f"inquest tick error: {type(e).__name__}: {e}", flush=True)
    if depts:
        try:                                   # мозг-заместитель: быстрый цикл обучения на арене (раз в час, сам)
            if arena:
                fl = eng.fast_loop.tick(arena, time.time())      # читает только базу сделок; правила ставит одним присвоением
                if fl:
                    panel.news("\n".join(fl))          # правила на арене поменялись — новость модели
        except Exception as e:  # noqa: BLE001
            watchdog.note_error("быстрый цикл")
            print(f"fast loop error: {type(e).__name__}: {e}", flush=True)
    took = time.time() - t_all
    if took > float(os.getenv("SLOW_STEP_S", "20")):
        print(f"медленно: часовые задачи {took:.0f} с (в отдельном потоке, цикл цен не ждал)", flush=True)


def main() -> None:
    cfg = CryptoConfig()
    if cfg.live:
        sys.exit("CRYPTO_MODE=live: живая торговля ещё не подключена. Сначала 4–8 недель на бумаге "
                 "и явное «да» владельца. Оставь CRYPTO_MODE=paper.")
    lock = acquire(cfg.state_dir)
    if lock is None:
        sys.exit(f"Боты уже работают (процесс {holder(cfg.state_dir)}). Вторая копия на том же счёте запрещена: "
                 "она перезаписывает состояние. Останови первую или используй systemctl restart tradebot-crypto.")
    from tradebot.crypto import reset as acct_reset   # 04.12 обнуление: файлы старого счёта — в архив ДО движка
    reset_msg = acct_reset.on_start(cfg.state_dir)
    try:                                              # 04.12: монеты «только Alpaca» в крипто-книгу (venues.py), раз в сутки
        from tradebot.crypto import venues as _venues
        print(_venues.text(cfg.state_dir) if _venues.refresh(cfg.state_dir) is not None else "", flush=True)
    except Exception as e:  # noqa: BLE001 — справочник площадок не мешает запуску
        print(f"venues: {type(e).__name__}: {e}", flush=True)
    eng = Engine(cfg)
    # Арена агрессивных ботов: свои счета $10 000 на каждого, тот же мозг, те же цены. ARENA=off выключает.
    from tradebot.crypto import arenaproc
    arena_on = os.getenv("ARENA", "on").lower() not in ("off", "no", "0")
    # 03.12 разбор фондов: ARENA_PROC=on — арену ведёт своя служба (scripts/run_arena.py), здесь только её копия
    # для чтения (ArenaView). Если служба арены уже держит её замок, вторую арену здесь не поднимаем никогда.
    alock = None if (not arena_on or arenaproc.enabled()) else acquire(arenaproc.arena_dir(cfg.state_dir))
    arena_ext = arena_on and alock is None
    arena = ArenaEngine(cfg) if arena_on and not arena_ext else None
    eng.arena = arena
    if arena:
        arena.main = eng                           # для сравнения адаптивного портфеля с основным (1.12)
    mkt = make_market()                            # 03.12: Bybit основной, Coinbase — тихий запасной
    from tradebot.crypto import mirror as _mirror     # 02.12: зеркало сделок на демо Binance (TradersDiaries)
    eng.mirror = _mirror.from_env(cfg.state_dir)
    panel = CryptoPanel(eng)
    now = int(time.time())
    hour = now - now % 3600
    resumed = eng.load()
    a_resumed = arena.load() if arena else False
    if a_resumed:
        arena.fix_duty_0112()                      # 04.12: разовая поправка учёта (дежурство 01.12 у нейтральных и др.)
    aview = None
    if arena_ext:
        aview = arenaproc.ArenaView(cfg, eng)
        eng.arena = aview.arena
        print("🏟 арена работает отдельной службой (tradebot-arena); здесь — её копия для отчётов", flush=True)
    from tradebot.crypto import sentinel          # сторожу сразу видно, что процесс жив (загрузка истории — ~1 мин)
    for e in (eng, arena):
        if e is not None:
            sentinel.write_snapshot(e)

    def _progress_loop():                          # 03.12: ход догона для сторожа (не путать догон с зависанием)
        while True:
            sentinel.write_progress(cfg.state_dir, (eng, arena))
            try:                                   # 03.12: источник цен (Bybit/запасной Coinbase) для надзора
                from tradebot.crypto import market as _market
                _market.write_stats(cfg.state_dir)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(20)
    threading.Thread(target=_progress_loop, daemon=True).start()
    # 04.12 (чекап Г1, ARIA): монета разведки без часовой истории на Coinbase выпадала из движка целиком — вместе
    # с ОТКРЫТОЙ позицией рукава. Без свечей позицию не ведёт ни стоп бота, ни золотой стоп мозга, на демо Bybit её
    # нет. Монету с открытой позицией оставляем: минутные свечи идут, стопы работают, история просто пустая.
    held = {c for s_ in eng.account.sleeves.values() for c, p_ in s_.positions.items() if p_.qty}
    # Монета с позицией могла и выпасть из списка разведки за перезапуск — возвращаем её боту, чья позиция.
    for b_ in eng.bots:
        s_ = eng.account.sleeves.get(b_.name)
        for c in sorted(c for c, p_ in (s_.positions.items() if s_ else ()) if p_.qty):
            if c not in b_.coins:
                b_.coins = list(b_.coins) + [c]
            if c not in eng.all_coins:
                eng.all_coins = sorted(set(eng.all_coins) | {c})
                eng.hist.setdefault(c, [])
                eng.cur.setdefault(c, None)
    feed = sorted(set(eng.all_coins) | set(arena.all_coins if arena else []))   # у арены монет больше
    from tradebot.crypto import regime_book as _rb
    _extra = set(_rb.shock_extra_coins())        # 04.12: запасные инструменты сетки основного в шоке (золото, валюта)
    dead = []
    # 03.12 скорость: история ~50 монет при запуске шла запросами по очереди (~15–25 с простоя после каждого
    # обновления). Теперь — параллельно (сеть, не процессор), обработка — в прежнем порядке и с прежними правилами.
    from concurrent.futures import ThreadPoolExecutor
    from tradebot.crypto.market import _thread_market

    def _hist_one(c):
        try:
            return _thread_market().candles(c, 3600, hour - HIST_HOURS * 3600, hour)
        except Exception as ex:  # noqa: BLE001 — решает обработка ниже
            return ex
    with ThreadPoolExecutor(max_workers=int(os.getenv("PRICE_WORKERS", "4")), thread_name_prefix="hist") as _ex:
        hist_got = dict(zip(feed, _ex.map(_hist_one, feed)))
    for c in feed:                                 # история для индикаторов: последние ~54 дня часовых свечей
        try:
            bars = hist_got[c]
            if isinstance(bars, Exception):
                raise bars
        except Exception as ex:  # noqa: BLE001 — монета только арены не должна ронять запуск
            # 04.12: монеты разведки у охотников кошелька (hunt_wallet.extra_coins) запуск тоже не роняют
            if c in set(eng.cfg.coins) | set(eng.cfg.trend_coins):
                raise
            if c in held:
                print(f"монета {c} без истории ({type(ex).__name__}), но с открытой позицией — оставляю для стопов")
                continue
            print(f"арена: монета {c} недоступна ({type(ex).__name__}), пропускаю")
            dead.append(c)
            continue
        if not bars and (c not in eng.all_coins or c not in set(eng.cfg.coins) | set(eng.cfg.trend_coins)):
            if c not in held:
                dead.append(c)
            continue
        for e, res in ((eng, resumed), (arena, a_resumed)):
            if e is None or c not in e.all_coins:
                continue
            with e.lock:
                e.hist[c] = bars[-HIST_HOURS:]
                e.prices[c] = bars[-1].close
            if not res:
                e.seed_history(c, bars)
            else:
                e.warm_cold(c)          # 05.12: новый бот при продолжении счёта не ждёт часа (engine.warm_cold)
    with eng.lock:
        eng.now = max(eng.now, hour)
    if arena:
        with arena.lock:
            arena.now = max(arena.now, hour)
    feed = [c for c in feed if c not in dead]
    gone = [c for c in dead if c in eng.all_coins]   # 04.12: монета разведки без свечей — убрать у основного целиком
    if gone:
        with eng.lock:
            eng.all_coins = [c for c in eng.all_coins if c not in gone]
            for c in gone:
                eng.hist.pop(c, None)
                eng.cur.pop(c, None)
            for b in eng.bots:
                if any(c in b.coins for c in gone):
                    b.coins = [c for c in b.coins if c not in gone]
    pcheck = None
    if os.getenv("PRICE_CHECK", "on").lower() not in ("off", "no", "0"):
        from tradebot.crypto.pricecheck import Checker
        pcheck = Checker()
        for e_ in (eng, arena):                  # прошлое закрытие из истории: первая свеча после старта тоже сверяется
            for c, h in (getattr(e_, "hist", None) or {}).items():
                if h:
                    pcheck.prev.setdefault(c, h[-1].close)
    if arena:                                      # быстрые копии арены: история своих свечей сразу (1.12), фоном
        threading.Thread(target=seed_fast_history, args=(arena, mkt, hour, [c for c in feed if c in arena.all_coins]),
                         daemon=True).start()
    if any(getattr(b, "tf_min", 0) for b in eng.bots):   # 04.12: быстрые рукава основного (cta15 кошелька) — тоже
        threading.Thread(target=seed_fast_history, args=(eng, mkt, hour, [c for c in feed if c in eng.cfg.coins
                                                                         or c == "BTC"]), daemon=True).start()
    panel_note = f"🏟 Арена: монеты без свечей на Coinbase пропущены: {', '.join(dead)}" if dead else ""
    # 01.12: прогон после перезапуска — с самой ранней сохранённой минуты двух счетов, но каждому счёту только
    # свечи после его собственного сохранения (иначе счёт с более свежим state.json исполнил бы те же минуты второй раз)
    done_t = {"main": eng.now, "arena": arena.now if arena else eng.now}
    last = {c: min(done_t.values()) - 60 for c in feed}
    # 01.12 ошибка: перезапуск (самообновление) посреди прохода цен убивал процесс после записи сделок в журнал, но до
    # сохранения состояния — сделки дублировались. Теперь SIGTERM только ставит флаг: проход доводим, сохраняем, выходим.
    import signal
    stop_sig: dict = {}

    def _on_term(signum, _frame):
        stop_sig["sig"] = signum
    signal.signal(signal.SIGTERM, _on_term)
    from tradebot.crypto.insight import INSIGHT, Insight
    eng.insight = Insight(eng) if INSIGHT else None   # /market, /ta и база признаков features.csv (29.11)
    if eng.insight:
        threading.Thread(target=insight_loop, args=(eng.insight,), daemon=True).start()
    panel.set_menu()
    threading.Thread(target=panel.poll_forever, daemon=True).start()
    panel.on_decided = quick_export
    panel.on_question = inbox_push
    threading.Thread(target=notes_loop, args=(panel, cfg.state_dir), daemon=True).start()
    start_msg = (f"🤖 Крипто-боты запущены ({'продолжение' if resumed else 'новый счёт'}), режим БУМАГА, "
                 f"плечо {eng.mult:g}x. /help — команды.")
    if gfeed.on():                                 # 02.12: перезапуск — не новость; новость — что влито в модель
        rel = gfeed.release_news(cfg.state_dir)
        panel.digest(start_msg, "запуск службы")
        if rel:
            panel.news(rel, hours=0.1)
    else:
        panel.send(start_msg)
    from tradebot.crypto.panel import RELEASE
    if acct_reset.pending(cfg.state_dir) is None:   # 04.12: письмо о выпуске — после обнуления, с цифрами нового счёта
        panel.release_intro(RELEASE)
    if reset_msg:
        print(reset_msg, flush=True)
        panel.digest(reset_msg, "обнуление счетов")
    acct_reset.finish_async(eng, lambda t: (print(t, flush=True), panel.digest(t, "обнуление счетов")))
    if panel_note:                                 # 03.12: служебная строка — только в журнал службы, не в Telegram
        print(panel_note, flush=True)              # (при петле перезапусков она уходила в группу каждые 1–2 мин)
    eng.stocks = start_stocks(eng, cfg)
    eng.watchdog = watchdog.Watchdog(cfg.state_dir,
                                     {"признаки рынка": 3 * 3600, "цикл цен": 10 * 60}
                                     | ({"акции": 15 * 60} if eng.stocks else {}))
    eng.watchdog.last = time.time() - 3600 + 600   # первая проверка через 10 минут после запуска
    eng.riskoffice = riskoffice.RiskOffice(cfg.state_dir)
    # надзор Центра (01.12): раз в 5 минут сводка oversight.json, вызовы Центру и права мозга (docs/OVERSIGHT_RU.md)
    eng.oversight = oversight.Oversight(cfg.state_dir)
    eng.oversight.restore([(eng, "основной"), (arena or eng.arena, "арена")], time.time())
    eng.oversight.last = time.time() - oversight.EVERY_S + 120   # первая сводка через 2 минуты после запуска
    # мозг-заместитель (01.12, docs/DEPUTY_RU.md): быстрый цикл обучения на арене раз в час — урок → испытание → откат
    from tradebot.crypto.deputy import FastLoop
    eng.fast_loop = FastLoop(cfg.state_dir / "arena")
    if arena:
        arena.fast_rules = eng.fast_loop.lookup()
        eng.fast_loop.st["last"] = time.time() - 3600 + 1200       # первый проход через 20 минут после запуска
    # дозор (01.12, разбор 30.11): быстрые признаки «застряли против рынка» → пункты «вызов» в надзор Центра
    from tradebot.crypto.lookout import Lookout
    eng.lookout = Lookout(cfg.state_dir)
    # чекап согласованности раз в час + библиотека данных + сводка начальников отделов (01.12, docs/DATA_LIBRARY_RU.md)
    from tradebot.crypto import heads
    from tradebot.crypto.checkup import Checkup
    eng.checkup = Checkup(cfg.state_dir)
    eng.checkup.last = time.time() - Checkup.EVERY_S + 900      # первый чекап через 15 минут после запуска
    heads_hour = int(os.getenv("HEADS_HOUR_UTC", "5"))          # утренний итог начальников: 8:00 Минск
    fails = 0
    lab_day = None
    lab_hour = int(os.getenv("LAB_HOUR_UTC", "2"))
    exam_day = lesson_day = None
    from tradebot.crypto import retry as _retry
    lesson_retry = _retry.Retry()          # правило №10: повтор урока после сбоя через минуты
    lesson_th = None
    exam_hour = int(os.getenv("EXAM_HOUR_UTC", "4"))            # воскресенье 7:00 Минск
    _dh, _dm = (os.getenv("DIARY_TIME_UTC", "18:30") + ":0").split(":")[:2]
    diary_at = (int(_dh), int(_dm))                                # дневник трейдера: каждый день 21:30 Минск
    _lh, _lm = (os.getenv("LESSON_TIME_UTC", "15:00") + ":0").split(":")[:2]
    lesson_at = (int(_lh), int(_lm))                               # воскресенье 18:00 Минск
    def _link_arena(ar_):
        if ar_ is not None and getattr(eng, "pilot", None) is not None and getattr(ar_, "pilot", None) is not None:
            eng.pilot.peer = ar_.pilot                  # тени арены решают, какие правила ведения мозг включит на основном
            eng.pilot.peer_eng = ar_                    # книга эффективности арены — опыт ведения, пока своего мало
        if ar_ is not None and getattr(ar_, "external", False):
            eng.mem_peers = [ar_]                       # память похожих сделок арены (копия; своя память — в службе арены)
    _link_arena(arena or eng.arena)
    from tradebot.crypto.think import Thinker          # мозг думает через Claude над сложными случаями (до $4/сутки)
    eng.thinker = Thinker(cfg.state_dir)
    if arena:
        arena.thinker = eng.thinker   # 02.12: крупные и спорные входы арены — в ту же пачку (урок, позиций не трогает)
    last_pulse = None
    held, sent_at = [], 0.0                             # сообщения Telegram копятся до минуты (кроме срочных)
    idle_st: dict = {}                                  # 03.12 тревога о простое (idle.py): с какого момента простой
    from collections import deque as _dq
    eng.lags = _dq(maxlen=2000)                         # задержка «свеча закрылась → мозг увидел и решил»                                   # надзор: что было на прошлом проходе (сделки, беды дозора)
    if arena:                                           # память похожих сделок пополняется сразу у обоих мозгов
        eng.mem_peers, arena.mem_peers = [arena], [eng]
    adir = arenaproc.arena_dir(cfg.state_dir)
    try:                                                # 03.12: сторож шлёт SIGUSR1 зависшему процессу —
        import faulthandler                             # в журнал службы уходят стеки всех потоков
        import signal as _signal
        faulthandler.register(_signal.SIGUSR1, all_threads=True)
    except (ImportError, AttributeError, ValueError, OSError):
        pass
    slow_busy = threading.Event()                       # 03.12: часовые задачи — своим потоком
    from tradebot.crypto import brainproc               # 03.12: отделы — отдельным процессом мозга (brainproc.py)
    brain_was = None
    reloader = brainproc.Reloader()
    reloader.tick(eng, arena)                           # запомнить файлы правил: при старте они уже загружены
    while True:
        if stop_sig:
            stop_now(eng, arena, stop_sig)
        r_tag = acct_reset.due(cfg.state_dir)       # 04.12: разовое обнуление по ACCOUNT_RESET из settings.env
        if r_tag:
            r_msg = acct_reset.begin(eng, r_tag)
            print(r_msg, flush=True)
            try:
                panel.digest(r_msg, "обнуление счетов")
            except Exception:  # noqa: BLE001
                pass
            stop_sig["sig"] = f"обнуление {r_tag}"
            stop_now(eng, arena, stop_sig)
        if aview is not None:                    # копия арены от её службы: свежая раз в ARENA_VIEW_S, фоном
            aview.tick()
            if aview.arena is not None and aview.arena is not eng.arena:
                eng.arena = aview.arena
                _link_arena(eng.arena)
        ra = arena if arena is not None else eng.arena   # арена для отчётов и надзора (живая или копия)
        t0 = time.time()
        today = time.gmtime(t0)
        dele = brainproc.delegated(cfg.state_dir, time.time())   # 03.12: отделы ведёт мозг-процесс
        if dele != brain_was:
            first, brain_was = brain_was is None, dele
            a = brainproc.age(cfg.state_dir)
            msg = ("🧠 Отделы работают отдельным процессом мозга: цикл цен их больше не ждёт." if dele else
                   "⚠️ Мозг-процесс молчит" + (f" {a / 60:.0f} мин" if a is not None else " (служба не запущена)")
                   + ": отделы снова ведёт процесс ботов, торговля идёт в прежних рамках.")
            print(msg, flush=True)
            if not first and (dele or a is not None):   # смена, а не запуск; службы мозга нет — не тревога
                panel.alert(msg, whole=True)

        if os.getenv("LAB", "on").lower() == "timer" and today.tm_min == 30:
            try:                                # 03.12: прогон — своя служба tradebot-lab; итог переслать один раз
                from tradebot.crypto import lab as _lab
                msg = _lab.news(CryptoConfig().state_dir / "arena")
                if msg:
                    panel.send(msg[:3500])
                from tradebot.crypto import exam as _exam
                msg = _exam.news(CryptoConfig().state_dir / "arena")     # 04.12 (Т-673): итог экзамена из tradebot-lab
                if msg:
                    panel.send(msg[:3500])
            except Exception as e:  # noqa: BLE001
                print(f"lab news error: {type(e).__name__}: {e}", flush=True)
        if (os.getenv("LAB", "on").lower() not in ("off", "no", "0", "timer") and lab_day != today.tm_yday
                and (today.tm_hour == lab_hour or lab_stale(cfg.state_dir, t0))):
            # 02.12: ночной прогон 02.12 не прошёл (44 ч без кандидатов): прогон только «в 2:00 при живом процессе».
            # Теперь пропущенная ночь догоняется сразу, как только кандидаты старше 30 ч.
            # 03.12: причина была память — подпроцесс делил потолок службы ботов; при LAB=timer прогон идёт
            # своей службой deploy/tradebot-lab.timer, здесь не запускается вовсе.
            lab_day = today.tm_yday             # отдел развития: раз в сутки ночью
            threading.Thread(target=lab_run, args=(panel,), daemon=True).start()
        if (os.getenv("EXAM", "on").lower() not in ("off", "no", "0") and os.getenv("LAB", "on").lower() != "timer"
                and today.tm_hour == exam_hour and exam_day != today.tm_yday):   # при LAB=timer экзамен — в tradebot-lab (Т-673)
            exam_day = today.tm_yday            # экзамен на кризисах истории — каждую ночь (03.12, было воскресенье)
            threading.Thread(target=exam_run, args=(panel,), daemon=True).start()
        if (os.getenv("WEEK_LESSON", "on").lower() not in ("off", "no", "0") 
                and (today.tm_hour, today.tm_min) >= lesson_at and lesson_day != today.tm_yday
                and lesson_retry.due(t0)):
            # урок дня по одной реальной сделке (03.12, было — урок недели). Правило №10 (04.12): сбой не ждёт
            # завтра — повтор через 1 → 2 → 5 → 10 мин (lesson_run сам не шлёт второй урок за день).
            from tradebot.crypto import lesson as _lesson
            if _lesson.sent_today(cfg.state_dir, t0):
                lesson_day, lesson_th = today.tm_yday, None
                lesson_retry.ok()
            elif lesson_th is None or not lesson_th.is_alive():   # прошлая попытка ещё идёт — не дублировать
                if lesson_th is not None:                             # закончилась, а урока нет — это сбой
                    if lesson_retry.failed(t0):
                        panel.alert("🎓 Урок дня: 3 попытки подряд не дошли — проверьте lesson.py и журнал службы.")
                lesson_retry.tried(t0)
                lesson_th = threading.Thread(target=lesson_run, args=(panel, cfg.state_dir), daemon=True)
                lesson_th.start()
        if (os.getenv("DIARY", "on").lower() not in ("off", "no", "0") and (today.tm_hour, today.tm_min) >= diary_at):
            from tradebot.crypto import diary as _diary
            if not _diary.sent_today(cfg.state_dir, t0):
                _diary.remember(cfg.state_dir, t0)      # сначала отметка: сбой отправки не превращается в спам
                try:
                    threading.Thread(target=diary_send, args=(panel, *diary_build(eng)), daemon=True).start()
                except Exception as e:  # noqa: BLE001
                    print(f"diary build error: {type(e).__name__}: {e}", flush=True)
        marks_main, mirror_done = None, False
        try:
            fresh, pass_lag = 0, 0.0
            main_q, arena_q = [], []
            got = closed_minutes_many(list(feed), last)     # 03.12: параллельно, порядок обработки прежний
            for c in feed:
                new_bars = got.get(c, [])
                if isinstance(new_bars, PriceLate):     # 03.12: не успела за срок прохода — догонит в следующем
                    watchdog.note_error("цены: монета не успела")
                    continue
                if isinstance(new_bars, Exception):     # сбой одной монеты арены не останавливает остальные
                    if c in eng.all_coins and c not in _extra:   # 04.12: запасной сетки в шоке — как монета арены
                        raise new_bars
                    watchdog.note_error("цены арены")
                    continue
                for bar in new_bars:
                    if pcheck is not None:              # 02.12: скачок >20% за минуту — сверка со вторым источником
                        t_bar = bar.t
                        bar, pnote = pcheck.check(c, bar)
                        if pnote:
                            print(f"pricecheck: {pnote}", flush=True)
                            watchdog.note_error("скачок цены")
                        if bar is None:
                            last[c] = t_bar
                            continue
                    lag_feed = time.time() - (bar.t + 60)   # 01.12: от закрытия свечи до того, как мозг её увидел
                    if c in eng.all_coins and bar.t + 60 > done_t["main"]:
                        main_q.append((c, bar))
                    if arena and c in arena.all_coins and bar.t + 60 > done_t["arena"]:
                        arena_q.append((c, bar))
                    last[c] = bar.t
                    fresh += 1
                    if lag_feed < 3600:
                        pass_lag = max(pass_lag, lag_feed)
            # 03.12 скорость: сначала основной счёт целиком (свечи, мозг, заявки, стопы на бирже), потом арена.
            # Раньше по каждой монете шли основной и арена вперемешку: последняя монета основного ждала, пока арена
            # (99 ботов, сотни позиций) переварит все монеты до неё, — решение основного задерживалось на 5–15 с.
            for c, bar in main_q:
                eng.on_bar(c, bar, 60)
            nowt = time.time()
            eng.update_staleness({c: nowt - (last[c] + 60) for c in eng.all_coins}, nowt)
            if arena:
                arena.stale = eng.stale
            if fresh:
                eng.end_of_slice(1 / 60)
            if fresh:                                   # и сколько мозг основного думал над всеми свечами прохода
                eng.lags.append((pass_lag, time.time() - t0))
            marks_main = time.time()
            if fresh:                                   # 03.12: стопы у биржи сверяются сразу после решения основного,
                sync_mirror(eng, sentinel)              # не дожидаясь арены
                mirror_done = True
            for c, bar in arena_q:
                arena.on_bar(c, bar, 60)
            if fresh and arena:
                arena.end_of_slice(1 / 60)
            fails = 0
            watchdog.beat("цикл цен")
            if stop_sig:                                # 02.12: часовые задачи после прохода цен идут минутами — сигнал
                stop_now(eng, arena, stop_sig)          # ждать их не должен (иначе SIGKILL и двойные закрытия)
        except Exception as e:  # сеть/биржа: не падаем, но сообщаем
            watchdog.note_error("цены")
            fails += 1
            print(f"cycle error: {type(e).__name__}: {e}", flush=True)
            if fails == 5:
                eng.events.append(f"⚠️ 5 ошибок подряд при получении цен ({type(e).__name__}). Продолжаю пытаться.")
        marks = [("цены", time.time())]
        try:                                     # 03.12: рамки от мозг-процесса — применяет только торговля
            if aview is not None:                # рамки для арены — службе арены (их применяет она)
                brainproc.forward_arena(cfg.state_dir, adir)
            for m in brainproc.drain(cfg.state_dir, {"основной": eng, "арена": arena}, time.time()):
                print(f"рамка мозга: {m[:300]}", flush=True)
            reloader.tick(eng, arena)
            brainproc.write_feed(cfg.state_dir, eng, arena, getattr(eng, "stocks", None))
        except Exception as e:  # noqa: BLE001 — обмен с мозгом не останавливает торговлю
            print(f"brain exchange error: {type(e).__name__}: {e}", flush=True)
        # пульс цикла и стопы для сторожа: каждую минуту, даже без новых цен
        for e in (eng, arena):
            if e is not None:
                with e.lock:
                    sentinel.write_snapshot(e)
        if not mirror_done:                    # цены не пришли или сбой прохода — сверка стопов биржи всё равно раз в минуту
            sync_mirror(eng, sentinel)
        if arena:
            with arena.lock:
                eng.events += arena.events
                arena.events = []
        elif aview is not None:
            eng.events += arenaproc.pull_events(adir)   # события службы арены — тем же путём, что раньше
        with eng.lock:
            ev, eng.events = eng.events, []
            due, eng.review_due = eng.review_due, False
        if due and dele:                         # 03.12: вечерний разбор и обучение ведёт мозг-процесс
            brainproc.mark_review(cfg.state_dir, time.time())
        elif due or (not dele and brainproc.take_review(cfg.state_dir) is not None):
            # второе условие: отметку «пора разбор» оставили мозг-процессу, а он замолчал раньше, чем её взял
            threading.Thread(target=daily_review, args=(eng, panel, ra), daemon=True).start()
        held += ev                               # всё за минуту одним сообщением, чтобы не засыпать чат;
        if held and (time.time() - sent_at >= 60 or any(x.startswith(("🛑", "🆘")) for x in ev)):
            panel.alert("\n\n".join(held))       # стоп мозга и беда — сразу; тревоги — Центру, сделки — в группу
            held, sent_at = [], time.time()
        send_charts_bg(panel, [eng] + ([arena] if arena else []))
        marks.append(("тревоги и графики", time.time()))
        try:                                   # дежурный по данным и сбоям: раз в час, тревога только при смене
            msg = eng.watchdog.tick([eng, ra])
            if msg:
                panel.alert(msg, whole=True)
            msg = eng.riskoffice.tick([(eng, "основной"), (ra, "арена")], time.time())   # риск-офис: весь портфель
            if msg:
                panel.alert(msg, whole=True)
        except Exception as e:  # noqa: BLE001
            print(f"watchdog error: {type(e).__name__}: {e}", flush=True)
        try:                                   # 03.12 Станислав: о простое — людям через минуты, не через час (idle.py)
            from tradebot.crypto import idle
            with eng.lock:
                msg = idle.tick(eng, time.time(), idle_st)
            if msg:
                panel.send_to_team(msg)
                panel.alert(msg, whole=True)
        except Exception as e:  # noqa: BLE001
            print(f"idle alert error: {type(e).__name__}: {e}", flush=True)
        marks.append(("дежурный и риск-офис", time.time()))
        try:                                   # 03.12: ротация журналов раз в час (файлы арены +1–2 МБ/ч, OOM 03.12)
            from tradebot.crypto import logrotate
            for m in logrotate.tick(cfg.state_dir, eng.lock, arena.lock if arena else None):
                print(f"ротация журналов: {m}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"logrotate error: {type(e).__name__}: {e}", flush=True)
        marks.append(("ротация журналов", time.time()))
        # 03.12: часовые задачи (чекап, сводка начальников, отсев по ожиданию, разбор причин с проверкой на истории,
        # быстрый цикл обучения) шли прямо в цикле цен. На 20+ монетах и 1 vCPU они тянулись минутами: 02.12 в 22:00 и
        # 23:20 UTC цикл стоял 3–4 мин, сторож писал «боты не отвечают», стопы держал стоп-дублёр. Теперь они идут
        # отдельным потоком: цикл цен каждую минуту, второй запуск не стартует, пока не закончился первый;
        # каждый шаг дольше SLOW_STEP_S пишет в журнал своё имя и время — следующий тормоз виден сразу.
        def _slow_tasks(today=today, dele=dele):
            departments_hour(eng, ra, panel, cfg, today, heads_hour, depts=not dele)

        def _slow_run():
            try:
                _slow_tasks()
            finally:
                slow_busy.clear()

        if os.getenv("SLOW_THREAD", "on").lower() in ("off", "no", "0"):
            _slow_tasks()
        elif not slow_busy.is_set():
            slow_busy.set()
            threading.Thread(target=_slow_run, daemon=True, name="slow-hourly").start()
        marks.append(("часовые задачи", time.time()))
        try:                                   # готовые размышления мозга: закрыть позицию / правило на испытание
            tk = eng.thinker.tick(eng, time.time())   # 02.12: пачка входов раз в 5 мин, план режима раз в час
            if tk:
                panel.alert("\n".join(tk), rest="archive")
            tm = eng.thinker.drain(eng, brainproc.FastProxy(cfg.state_dir) if dele else getattr(eng, "fast_loop", None),
                                   {b.name for b in arena.bots} if arena else None)
            if tm:
                panel.alert("\n\n".join(tm), rest="archive")   # размышления мозга: тревожные абзацы — Центру, остальное — в группу
        except Exception as e:  # noqa: BLE001
            print(f"think drain error: {type(e).__name__}: {e}", flush=True)
        marks.append(("размышления", time.time()))
        try:                                   # надзор Центра: дёшево раз в 5 минут, вызов Центру только при беде
            from tradebot.crypto import alertq  # очередь тревог: аномалии и строки без ответа > 1 ч — вызов Центра
            from tradebot.crypto import continuity   # Mercury 2.0: Центр молчит — автопилот по книге первых ответов
            ap_calls, ap_msgs = continuity.step(cfg.state_dir, time.time())
            if ap_msgs:
                panel.send("\n\n".join(ap_msgs))
            try:                               # Е-4 (03.12): Центр молчит — мозг сам проходит чекап У1 по библии
                from tradebot.crypto import autocheck
                with eng.lock:
                    ac = autocheck.step(cfg.state_dir, eng, time.time())
                if ac:
                    panel.send(ac)
            except Exception as e:  # noqa: BLE001 — отчёт не мешает торговле
                print(f"autocheck error: {type(e).__name__}: {e}", flush=True)
            try:                               # 04.12 пульс мозга: самочекап каждый проход, действие по красному сразу
                from tradebot.crypto import pulse as pulse_mod
                if getattr(eng, "pulse", None) is None:
                    eng.pulse = pulse_mod.Pulse(cfg.state_dir)
                with eng.lock:
                    pm = eng.pulse.step(eng, time.time(), eng.thinker)
                if pm:
                    panel.alert("\n".join(pm), rest="archive")
            except Exception as e:  # noqa: BLE001 — пульс не мешает торговле
                print(f"pulse error: {type(e).__name__}: {e}", flush=True)
            launch = []
            try:                               # 04.12 минутный сторож запуска модели: отклонение — вызов Центра сразу
                from tradebot.crypto import launchwatch
                if getattr(eng, "launch_watch", None) is None:
                    eng.launch_watch = launchwatch.LaunchWatch(cfg.state_dir)
                with eng.lock:
                    launch = eng.launch_watch.step(eng, time.time(), getattr(eng, "pulse", None))
                ann = eng.launch_watch.pop_announce()
                if ann:
                    panel.send(ann)
            except Exception as e:  # noqa: BLE001 — сторож не мешает торговле
                print(f"launchwatch error: {type(e).__name__}: {e}", flush=True)
            try:                               # 05.12 контролёр модели: три уровня (фонды / гибрид / идеал) и срезы служб
                from tradebot.crypto import controller as ctl_mod
                if getattr(eng, "controller", None) is None:
                    eng.controller = ctl_mod.Controller(cfg.state_dir)
                with eng.lock:
                    launch = launch + eng.controller.step(eng, time.time())
            except Exception as e:  # noqa: BLE001 — контролёр не мешает торговле
                print(f"controller error: {type(e).__name__}: {e}", flush=True)
            with eng.lock:
                look = eng.lookout.extra(eng, time.time()) + launch
            # 01.12 «мозг в моменте»: новая сделка или новая беда дозора — надзор в ту же минуту, иначе раз в 5 минут
            pulse = (getattr(eng, "fills_n", 0) + getattr(arena, "fills_n", 0),
                     tuple(sorted(oversight._key(t) for _, _, t in look)))
            hot, ran_at = pulse != last_pulse, eng.oversight.last
            msg = eng.oversight.tick([(eng, "основной"), (ra, "арена")], time.time(),
                                     every=oversight.REACT_S if hot else oversight.EVERY_S,
                                     extra=oversight.extra_from(eng.watchdog, eng.riskoffice, acct_reset._mirrors(eng)) + look
                                     + (sum(brainproc.read_calls(cfg.state_dir).values(), []) if dele else
                                        getattr(eng, "growth_calls", []) + getattr(eng, "checkup_calls", []))
                                     + [c[:3] for c in getattr(eng, "inquest_calls", [])]
                                     + alertq.extra(cfg.state_dir, time.time()) + ap_calls
                                     + oversight.deploy_lag(time.time())
                                     + center_pack.danger(eng, "основной") + center_pack.danger(ra, "арена"))
            if eng.oversight.last != ran_at:            # событие учтено, только когда надзор правда прошёл
                last_pulse = pulse
            if msg:
                panel.alert(msg, whole=True)          # 01.12: тревоги — мозгу и Центру, не в группу
        except Exception as e:  # noqa: BLE001
            watchdog.note_error("надзор")
            print(f"oversight error: {type(e).__name__}: {e}", flush=True)
        marks.append(("надзор", time.time()))
        try:                                   # мозг сам «стучится» к Центру: пакет сделок раз в 30 мин (center_pack.py)
            center_pack.write(eng, ra, time.time())
        except Exception as e:  # noqa: BLE001
            print(f"center pack error: {type(e).__name__}: {e}", flush=True)
        try:
            panel.tick(time.time())            # вечерний вопрос партнёру о выводах дня
        except Exception as e:  # noqa: BLE001
            print(f"panel tick error: {type(e).__name__}: {e}", flush=True)
        marks.append(("пакет и пульт", time.time()))
        try:                                   # 03.12 Станислав: «цены с задержкой 1,5 мин» — меряем каждый цикл (Д-74)
            speed.note(cfg.state_dir, t0, marks, main_t=marks_main)
        except Exception as e:  # noqa: BLE001
            print(f"speed error: {type(e).__name__}: {e}", flush=True)
        if marks[-1][1] - t0 > float(os.getenv("SLOW_LOOP_S", "60")):   # 03.12: где именно цикл стоял
            prev, parts = t0, []
            for name, t in marks:
                if t - prev > 5:
                    parts.append(f"{name} {t - prev:.0f} с")
                prev = t
            print(f"медленно: цикл {marks[-1][1] - t0:.0f} с — " + ", ".join(parts), flush=True)
            watchdog.note_error("медленный цикл")
        time.sleep(max(1.0, LOOP_S - (time.time() - t0)))   # 01.12: опрос цен каждые LOOP_S с (новая свеча не ждёт минуту)


if __name__ == "__main__":
    main()
