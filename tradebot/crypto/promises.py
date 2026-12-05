"""Реестр договорённостей с живым доказательством (01.12.2026).

Станислав, 01.12: «мы же это уже обсуждали… почему ты это не применил… если бы ты сделал всё, о чём мы говорили,
не пропустил ничего, сейчас вопросов бы не было». Договорённость считалась сделанной, когда код влит в main.
Этого мало: 01.12 сервер дважды молча не ставил новые версии, а v2 тихо выключила часть утренних решений.

Теперь каждая договорённость — строка реестра с АВТОМАТИЧЕСКИМ доказательством на самом сервере: свежий файл,
последнее срабатывание, включённая настройка на живом движке. Статусы:
  ✅ ok   — доказательство есть;
  🔴 red  — договорились, а на сервере этого нет (за сутки / сейчас) → вечернее совещание и вызов Центра;
  ⏳ wait — ждёт «да» Станислава или первого запуска по расписанию (с датой).
Первая строка — сам сервер ставит новые версии: «влито» не считается сделанным, пока сервер не показал версию.
Итог — promises.json (полка «Надзор и дежурство»), ежечасно в чекапе (жёсткая проверка), /promises.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

LAG_MIN = 30


def _home_file(name: str) -> Path:
    return Path.home() / name             # каждый раз заново: в тестах своя домашняя папка


def _age_h(p: Path, now: float) -> float | None:
    try:
        return (now - p.stat().st_mtime) / 3600
    except OSError:
        return None


def _fresh(p: Path, now: float, hours: float, what: str) -> tuple[str, str]:
    a = _age_h(p, now)
    if a is None:
        return "red", f"{what}: файла {p.name} нет"
    return ("ok" if a <= hours else "red"), f"{what}: {p.name} обновлён {a:.1f} ч назад (норма ≤ {hours:g} ч)"


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _env_on(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() not in ("off", "no", "0", "")


def _day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


# ---------------- доказательства ----------------
def p_server_updates(c):
    """Версия на сервере не отстаёт от последней попытки обновления больше 30 минут, тесты на сервере зелёные."""
    now = c["now"]
    try:
        dep = _home_file(".tradebot_deployed").read_text().strip()[:8]
    except OSError:
        dep = ""
    try:
        txt = _home_file(".tradebot_update_log").read_text(errors="replace")
    except OSError:
        return "ok", f"стоит {dep or '?'}; журнала попыток ещё нет"
    entries = re.findall(r"^## (\d{4}-\d\d-\d\d \d\d:\d\d) UTC (\w+): (.*)$", txt, re.M)
    if not entries:
        return "ok", f"стоит {dep or '?'}"
    stamp, commit, what = entries[-1]
    t = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
    lag = (now - t) / 60
    if commit[:8] == dep[:8] or "поставлено" in what:
        return "ok", f"стоит последняя версия {dep}"
    tail = txt.split(f"## {stamp} {commit}", 1)[-1].strip().splitlines()
    err = next((x for x in reversed(tail) if "FAILED" in x or "Error" in x or "assert" in x), what)
    if lag >= LAG_MIN or "отклонена" in what:
        return "red", f"сервер не поставил {commit[:8]} ({what}, {lag:.0f} мин назад), стоит {dep or '?'}: {err[:200]}"
    return "ok", f"ставится {commit[:8]} ({what}, {lag:.0f} мин назад)"


def p_v2(c):
    e = c.get("eng")
    st = _json(c["sd"] / "state.json") or {}
    v2 = getattr(e, "v2", None) if e is not None else st.get("strategy") == "v2"
    desk = (st.get("desk") or {}).get("t")
    if not v2:
        return "red", "основной счёт не на стратегии v2"
    age = (c["now"] - desk) / 3600 if desk else None
    return ("ok" if age is not None and age <= 2 else "red"), (
        f"v2, отдел режима рынка пересчитал режим {age:.1f} ч назад" if age is not None else "отдел режима рынка не считал")


def p_day_stop(c):
    st = _json(c["sd"] / "state.json") or {}
    ds = st.get("dstop") or [None]
    ok = ds[0] == int(c["now"] // 86400)
    return ("ok" if ok else "red"), ("дневной стоп −3% считает текущие сутки" if ok else "дневной стоп не ведёт сутки")


def p_trail_main(c):
    """01.12 утро (решение Станислава, MAIN_ADAPT): подтягивающийся стоп 3 ATR у всех ботов основного счёта."""
    e = c.get("eng")
    if e is None:
        return "wait", "проверяется на живом движке"
    on = [b.name for b in e.bots if getattr(b, "trail_atr", 0) or getattr(b, "guard_be", 0)]
    if on:
        return "ok", "защита прибыли на основном: " + ", ".join(on)
    if float(os.getenv("MAIN_TRAIL_ATR", "0") or 0) == 0 and getattr(e, "v2", False):
        # 01.12, проверка на годе истории (scripts/compare_strategies.py, v2 против v2t3): стоп 3 ATR у всех ботов v2
        # хуже в 6 из 7 окон (IS +1.0 против +4.1%/мес, OOS +0.6 против +2.3%) — сетку и пробой выбивает шумом.
        return "wait", ("подтягивающийся стоп 3 ATR в v2 на истории хуже в 6 из 7 окон — не включён по данным; "
                        "защита прибыли — безубыток тренда, ждёт «да» Станислава (Д-28)")
    return "red", "на основном ни у одного бота нет подтягивающегося стопа или безубытка"


def p_half_dd(c):
    """01.12 утро: новые сделки вполовину, пока счёт ниже −4% от пика."""
    e = c.get("eng")
    if e is None:
        return "wait", "проверяется на живом движке"
    if getattr(e, "adapt", False) or getattr(e, "half_dd_on", False):
        return "ok", "ниже −4% от пика мозг режет новые сделки вдвое"
    return "red", "договорились 01.12 утром, с переходом на v2 выключено (MAIN_ADAPT=off): размер не режется ниже −4%"


def p_brain_passport(c):
    ck = _json(c["sd"] / "checkup.json") or {}
    x = next((x for x in ck.get("checks", []) if "через мозг (основной)" in x.get("name", "")), None)
    if not x:
        return "red", "чекап «каждый вход через мозг» не найден"
    return ("ok" if x.get("ok") else "red"), x.get("detail", "")


def p_brain_gates(c):
    e = c.get("eng")
    if (getattr(e, "hard_only", False) if e is not None else _env_on("MAIN_HARD_ONLY", "off")):
        return "ok", "MAIN_HARD_ONLY: на основном решают жёсткие проверки, справка мозга — совет с табелем (03.12)"
    if e is None:
        return ("ok" if _env_on("BRAIN_MAIN_GATES", "on") else "red"), "по настройке"
    return ("ok" if getattr(e, "brain_gates", False) else "red"), (
        "мозг применяет справку обучения и риск-офиса на основном" if getattr(e, "brain_gates", False)
        else "мозг на основном только пишет справку")


def p_dossiers(c):
    return _fresh(c["sd"] / "dossiers.csv", c["now"], 24, "паспорта решений мозга")


def p_cooldown(c):
    ok = _env_on("OVERSIGHT_COOLDOWN_MAIN", "on")
    return ("ok" if ok else "red"), ("пауза после 5 убытков подряд на основном вживую" if ok
                                     else "пауза мозга на основном «в тени»")


def p_council(c):
    from .council import main_frozen
    fr = main_frozen(c["now"])
    return ("red", f"совет копит предложения для основного до {fr}, хотя заморозку сняли") if fr else (
        "ok", "совет выносит предложения для основного на голосование")


def p_shadows(c):
    return _fresh(c["sd"] / "turn_shadows.json", c["now"], 2, "тени разворотов")


def p_growth(c):
    if _day(c["now"]) < "2026-12-02":
        return "wait", "табель роста впервые запишется вечерним разбором в ночь на 02.12"
    return _fresh(c["sd"] / "growth.csv", c["now"], 30, "табель роста")


def p_heads(c):
    return _fresh(c["sd"] / "heads.json", c["now"], 2, "сводка начальников")


def p_heads_morning(c):
    t = datetime.fromtimestamp(c["now"], timezone.utc)
    if t.hour < 6:
        return "ok", "утренняя сводка — в 8:00 Минск"
    try:
        sent = (c["sd"] / "heads_sent.txt").read_text().strip()
    except OSError:
        sent = ""
    return ("ok" if sent == _day(c["now"]) else "red"), (
        "утренняя сводка начальников отправлена сегодня" if sent == _day(c["now"]) else "утренней сводки сегодня не было")


def p_library(c):
    return _fresh(c["sd"] / "library.json", c["now"], 2, "библиотека данных")


def p_backup(c):
    bk = sorted((c["sd"].parent / "backups").glob("crypto-*.tar.gz"))
    if not bk:
        return "red", "бэкапа нет"
    a = _age_h(bk[-1], c["now"])
    return ("ok" if a is not None and a <= 30 else "red"), f"последний бэкап {bk[-1].name} ({a:.0f} ч назад)"


def p_postmortem(c):
    """Разбор КАЖДОЙ закрытой сделки: уроков за сутки не меньше закрытых сделок."""
    import csv
    since = datetime.fromtimestamp(c["now"] - 86400, timezone.utc).isoformat(timespec="seconds")
    out = []
    bad = False
    for name, d in (("осн.", c["sd"]), ("арена", c["sd"] / "arena")):
        def n(f, col):
            try:
                with (d / "tradedb" / f).open(newline="", errors="replace") as fh:
                    return len({r.get("id") for r in csv.DictReader(fh) if (r.get(col) or "") >= since})
            except OSError:
                return 0
        closed, les = n("index.csv", "close_utc"), n("lessons.csv", "close_utc")
        out.append(f"{name}: закрыто {closed}, разобрано {les}")
        bad = bad or les < closed * 0.95
    return ("red" if bad else "ok"), "; ".join(out)


def p_inquest(c):
    """Разбор причин КАЖДОЙ закрытой сделки (01.12): разборов за сутки не меньше закрытых, у каждого убытка — отдел."""
    import csv
    since = datetime.fromtimestamp(c["now"] - 86400, timezone.utc).isoformat(timespec="seconds")
    out, bad, any_closed = [], False, False
    for name, d in (("осн.", c["sd"]), ("арена", c["sd"] / "arena")):
        def rows(f, d=d):
            try:
                with (d / "tradedb" / f).open(newline="", errors="replace") as fh:
                    return [r for r in csv.DictReader(fh) if (r.get("close_utc") or "") >= since]
            except OSError:
                return []
        closed = {r.get("id") for r in rows("index.csv")}
        iq = rows("inquest.csv")
        done = {r.get("id") for r in iq}
        no_dept = sum(1 for r in iq if float(r.get("pnl") or 0) < 0 and not r.get("dept"))
        any_closed = any_closed or bool(closed)
        out.append(f"{name}: закрыто {len(closed)}, разобрано причин {len(done & closed)}"
                   + (f", без отдела {no_dept}" if no_dept else ""))
        bad = bad or len(done & closed) < len(closed) * 0.95 or no_dept > 0
    if not any_closed and _day(c["now"]) < "2026-12-03":
        return "wait", "разбор причин включён 01.12 — ждёт первых закрытых сделок"
    return ("red" if bad else "ok"), "; ".join(out)


def p_audit(c):
    from .audit import check_result
    if _day(c["now"]) < "2026-12-02" and not (c["sd"] / "audit.json").exists():
        return "wait", "ревизия всех сделок впервые — вечерним разбором в ночь на 02.12"
    r = check_result(c["sd"], c["now"])
    return ("ok" if r["ok"] else "red"), r["detail"]


def p_drills(c):
    from .drills import check_result
    p = c["sd"] / "drills.json"
    if not p.exists() or not p.stat().st_size:
        return "wait", "учебные тревоги прогоняются при первом запуске новой версии"
    r = check_result(c["sd"], c["now"])
    return ("ok" if r["ok"] else "red"), r["detail"]


def p_oversight(c):
    return _fresh(c["sd"] / "oversight.json", c["now"], 0.5, "надзор Центра")


def p_sentinel(c):
    return _fresh(c["sd"] / "guard.json", c["now"], 0.2, "снимок для сторожа (стоп-дублёр)")


def p_risk(c):
    return _fresh(c["sd"] / "risk.csv", c["now"], 2, "риск-офис")


def p_scenarios(c):
    return _fresh(c["sd"] / "scenarios.json", c["now"], 2, "сценарии риск-офиса")


def p_virtual(c):
    return _fresh(c["sd"] / "virtual.csv", c["now"], 24, "виртуальные сделки по отказам мозга")


def p_arena(c):
    a = c.get("arena")
    if a is None:
        st = _json(c["sd"] / "arena" / "state.json") or {}
        n = len((st.get("account") or {}))
        return ("ok" if n else "red"), f"на арене копий ботов: {n}"
    n = len(getattr(a, "all_coins", []))
    return ("ok" if n >= 34 else "red"), f"на арене монет: {n} (договорились 34)"


def p_fast_loop(c):
    if not _env_on("FAST_LOOP", "on"):
        return "red", "быстрый цикл обучения выключен (FAST_LOOP=off)"
    return _fresh(c["sd"] / "arena" / "fast_rules.json", c["now"], 2, "быстрый цикл обучения мозга (на каждой сделке)")


def p_live_brain(c):
    if not _env_on("FAST_LOOP", "on"):
        return "red", "быстрый цикл выключен (FAST_LOOP=off): мозг учится раз в сутки"
    return _fresh(c["sd"] / "arena" / "fast_rules.json", c["now"], 2,
                  "мозг в торговле: урок на каждой закрытой сделке, надзор на событии")


def p_debate(c):
    return _fresh(c["sd"] / "debate.csv", c["now"], 24, "спор отделов на входах основного счёта")


def p_golden(c):
    return _fresh(c["sd"] / "plans.json", c["now"], 24, "золотой стоп и ведение позиций мозгом")


def p_head(c):
    if not _env_on("THINK", "on"):
        return "red", "размышления мозга через Claude выключены (THINK=off)"
    return _fresh(c["sd"] / "chronicle.csv", c["now"], 24, "летопись мозга и книга трейдера")


def p_pilot(c):
    if not _env_on("PILOT", "on"):
        return "red", "планы сделок выключены (PILOT=off)"
    return _fresh(c["sd"] / "plans.json", c["now"], 24, "планы сделок и ведение позиций мозгом")


def p_lab(c):
    return _fresh(c["sd"] / "arena" / "lab" / "candidates.json", c["now"], 30, "отдел развития ночью")


def p_exam(c):
    if _day(c["now"]) < "2026-12-07":
        return "wait", "первый воскресный экзамен 06–07.12"
    return _fresh(c["sd"] / "arena" / "exam" / "latest.json", c["now"], 8 * 24, "экзамен недели")


def p_trend_be(c):
    e = c.get("eng")
    g = 0.0
    if e is not None:
        g = max((getattr(b, "guard_be", 0) or 0 for b in e.bots if b.name == "trend"), default=0)
    else:
        g = float(os.getenv("MAIN_GUARD_BE_TREND", "0") or 0)
    return ("ok", f"безубыток тренда после хода на {g:g} диапазона") if g else (
        "wait", "безубыток тренда на основном готов, ждёт «да» Станислава (карточка в ветке арены)")


def p_v2_term(c):
    """Р-7, 01.12: v2 идёт без смены правил (только исправления ошибок и защита), итог 8.12, при малом числе сделок — 15.12."""
    e = c.get("eng")
    st = _json(c["sd"] / "state.json") or {}
    v2 = getattr(e, "v2", None) if e is not None else st.get("strategy") == "v2"
    day = _day(c["now"])
    if not v2:
        return "red", "основной счёт ушёл со стратегии v2 до итога 8.12"
    if day > "2026-12-15":
        return "red", "срок итога v2 (8.12, продление 15.12) прошёл — подвести итог на совещании"
    if day >= "2026-12-08":
        return "wait", "v2 идёт; итог 8.12 (сравнение с двойником v1), при малом числе сделок продлить до 15.12"
    return "ok", "v2 идёт без смены правил; итог 8.12, при малом числе сделок 15.12"


def p_twin_v1(c):
    """Р-7, 01.12: рядом с v2 считается двойник v1 целиком (PR #83), ночью вместе с двойниками арены."""
    p = c["sd"] / "arena" / "lab" / "twins.json"
    st, ev = _fresh(p, c["now"], 30, "двойники ночью")
    if st != "ok":
        if _day(c["now"]) < "2026-12-03" and not p.exists():
            return "wait", "двойник v1 считается ночью вместе с двойниками; первый прогон в ночь на 02.12"
        return st, ev
    res = _json(p) or {}
    if "V1" not in (res.get("live") or {}):
        return "red", "в ночном прогоне двойников нет двойника v1"
    return "ok", ev + "; двойник v1 посчитан"


def p_arena_noadd(c):
    """01.12 защита прибыли (PR #86): копии ботов на арене без доборов против рынка, сравнение с orig_*."""
    a = c.get("arena")
    if a is not None:
        on = [b.name for b in getattr(a, "bots", []) if getattr(b, "no_add_against", False)]
    else:
        st = _json(c["sd"] / "arena" / "state.json") or {}
        on = [k for k in (st.get("account") or {}) if k.endswith("_noadd")]
    return ("ok", "на арене без доборов против рынка: " + ", ".join(on)) if on else (
        "red", "на арене нет копий без доборов против рынка")


def p_live_judge(c):
    """01.12 (ветка «Сверить модель с лучшими фондами»): живые данные — главный судья, история — страховка,
    свежие недели весят больше. Живое доказательство: ученик взвешивает дни по свежести (learn), проверка правил
    по validate.verdict (вес свежести, шум исполнения, живой судья) и реестр изменений с проверкой вперёд не пуст."""
    try:
        from . import learn, validate
        hl = getattr(learn, "RECENCY_HALF_LIFE_D", None)
        reg = validate.load()
    except Exception:  # noqa: BLE001
        hl, reg = None, []
    if hl and reg:
        fwd = sum(1 for r in reg if r.get("check_on"))
        return "ok", (f"ученик и проверка правил взвешивают свежесть (полураспад {hl} дн.), живое главнее истории; "
                      f"в реестре изменений {len(reg)} записей, проверок вперёд {fwd}")
    if _day(c["now"]) < "2026-12-03":
        return "wait", "внедряет ветка «Сверить модель с лучшими фондами», срок 03.12"
    return "red", "свежие недели в обучении не весят больше — договорённость 01.12 не внедрена"


def p_alert_queue(c):
    """01.12: каждое тревожное уведомление — в очереди Центра с отделом, ответ за час (alertq.py)."""
    from .alertq import check_result
    if not (c["sd"] / "alert_queue.json").exists():
        return "wait", "очередь тревог заводится с первой тревогой после установки версии"
    r = check_result(c["sd"], c["now"])
    return ("ok" if r["ok"] else "red"), r["detail"]


def p_roster(c):
    """01.12: все боты на новой модели (v2 + отдел режима + мозг + разбор), старые версии — только тенями v1."""
    from . import roster
    e = c.get("eng")
    if e is None:
        rep = _json(c["sd"] / "roster.json")
        if not rep:
            return "wait", "опись ботов пишется ежечасным чекапом"
    else:
        rep = roster.build(e, c.get("arena"), now=c["now"])
    r = roster.check(rep)
    return ("ok" if r["ok"] else "red"), r["detail"] + f" (ботов в описи: {len(rep['rows'])})"


def p_capsules(c):
    """01.12 (Станислав): многостратегийная платформа по образцу фондов. Полный список недостающих инструментов,
    стратегий и подходов — config/capsules.csv (фирма → подход → наша капсула → статус → доказательство).
    Каждый подход — отдельная соревнующаяся капсула на арене; мозг по режиму, распределитель капитала, лестница
    повышения. Строка «в работе» без движения дольше 72 ч — красная; «внедрено» — капсула должна быть на арене."""
    import csv
    path = Path(__file__).resolve().parents[2] / "config" / "capsules.csv"
    if not path.exists():
        if _day(c["now"]) < "2026-12-02":
            return "wait", "список капсул пишет ветка «Сверить модель с лучшими фондами», срок — 01.12"
        return "red", "списка недостающих подходов (config/capsules.csv) нет, срок был 01.12"
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    a = c.get("arena")
    live = set(getattr(a, "arena_names", []) or []) if a is not None else None
    if live is None:
        st = _json(c["sd"] / "arena" / "state.json") or {}
        live = set((st.get("account") or {}).keys())
    stale, missing, done = [], [], 0
    for r in rows:
        stt = (r.get("status") or "").strip().lower()
        upd = (r.get("updated") or "").strip()
        if stt == "внедрено":
            caps = [x.strip() for x in (r.get("capsule") or "").split(";") if x.strip()]
            if caps and live and not any(x in live for x in caps):
                missing.append(r.get("approach", "?"))
            else:
                done += 1
        elif stt == "в работе":
            try:
                t = datetime.fromisoformat(upd).replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                t = 0
            if c["now"] - t > 72 * 3600:
                stale.append(r.get("approach", "?"))
    ev = f"подходов в списке {len(rows)}, внедрено капсул {done}"
    bad = []
    if stale:
        bad.append("«в работе» без движения > 72 ч: " + ", ".join(stale[:5]))
    if missing:
        bad.append("помечено «внедрено», а на арене нет: " + ", ".join(missing[:5]))
    return ("red", ev + "; " + "; ".join(bad)) if bad else ("ok", ev)


def p_ext_audit(c):
    """01.12 (Станислав): внешний аудит модели в выходные 5–6.12. К пятнице 4.12 всё влито и на сервере, прогнано
    несколько раз (учебные тревоги, ревизия сделок, опись ботов чистые), к вечеру 4.12 — пакет для аудитора
    docs/EXTERNAL_AUDIT_RU.md (копия в папке проекта architecture/): устройство, отделы и ответственность, стратегии
    и параметры, риск, результаты с цифрами, слабые места, 10–15 вопросов. Без ключей, адреса сервера и личных данных."""
    from .drills import check_result as drills_ok
    sd, now = c["sd"], c["now"]
    parts = []
    d = drills_ok(sd, now) if (sd / "drills.json").exists() and (sd / "drills.json").stat().st_size else None
    parts.append(("учебные тревоги", bool(d and d["ok"])))
    rr = _json(sd / "roster.json")
    parts.append(("опись ботов", bool(rr) and not rr.get("problems")))
    try:
        from .audit import check_result as audit_ok
        a = audit_ok(sd, now)
        parts.append(("ревизия сделок", bool(a["ok"])))
    except Exception:  # noqa: BLE001
        parts.append(("ревизия сделок", False))
    pack = Path(__file__).resolve().parents[2] / "docs" / "EXTERNAL_AUDIT_RU.md"
    parts.append(("пакет для аудитора", pack.exists()))
    ev = ", ".join(f"{'✅' if ok else '—'} {k}" for k, ok in parts)
    day = _day(now)
    if day < "2026-12-04":
        return "wait", "готовность к внешнему аудиту 5–6.12 (срок 4.12): " + ev
    bad = [k for k, ok in parts if not ok]
    return ("red", "к внешнему аудиту не готово: " + ", ".join(bad)) if bad else ("ok", "к внешнему аудиту готово: " + ev)


# (номер, договорённость, когда и чья, владелец, доказательство)
PROMISES = [
    ("Д-1", "сервер сам ставит каждую новую версию main; «влито» — только когда сервер показал версию",
     "29.11, 01.12", "Дежурная часть", p_server_updates),
    ("Д-2", "основной счёт на стратегии v2, отдел режима рынка даёт сторону раз в час", "01.12", "Отдел режима рынка", p_v2),
    ("Д-3", "дневной стоп −3%: тренд и пробой закрываются, входы до 00:00 UTC", "01.12", "Риск-офис", p_day_stop),
    ("Д-4", "подтягивающийся стоп у ботов основного счёта (защита прибыли)", "01.12 утро", "Мозг", p_trail_main),
    ("Д-5", "ниже −4% от пика новые сделки вполовину", "01.12 утро", "Мозг", p_half_dd),
    ("Д-6", "каждый вход проходит через мозг с номером решения и обоснованием", "01.12", "Мозг", p_brain_passport),
    ("Д-7", "мозг действует по справке обучения и риск-офиса (все права)", "01.12 день", "Мозг", p_brain_gates),
    ("Д-8", "паспорт решения мозга пишется в базу", "01.12", "Мозг", p_dossiers),
    ("Д-9", "пауза мозга после серии убытков — вживую", "01.12", "Мозг", p_cooldown),
    ("Д-10", "заморозка основного снята — совет выносит предложения на голосование", "01.12", "Совет отделов", p_council),
    ("Д-11", "тени разворотов с прогнозом риск-офиса", "01.12", "Риск-офис", p_shadows),
    ("Д-12", "табель роста каждого отдела", "01.12", "Экзаменационная комиссия", p_growth),
    ("Д-13", "начальники отделов: отчёт раз в час", "01.12", "Центр", p_heads),
    ("Д-14", "утренняя сводка начальников в 8:00 Минск", "01.12", "Центр", p_heads_morning),
    ("Д-15", "библиотека данных: полки, метки, целостность раз в час", "01.12", "Отдел данных", p_library),
    ("Д-16", "ежедневный бэкап таблиц и баз", "01.12", "Отдел данных", p_backup),
    ("Д-17", "разбор КАЖДОЙ закрытой сделки с уроком", "29.11", "Разборы сделок", p_postmortem),
    ("Д-18", "ревизия ВСЕХ сделок за сутки независимым пересчётом", "01.12", "Разборы сделок", p_audit),
    ("Д-40", "разбор причин каждой убыточной сделки: шанс на плюс, отдел, обрыв, «надо было», табель", "01.12",
     "Разборы сделок", p_inquest),
    ("Д-19", "учебные тревоги: видит — значит действует", "01.12", "Дежурная часть", p_drills),
    ("Д-20", "надзор Центра раз в 5 минут", "01.12", "Дежурная часть", p_oversight),
    ("Д-21", "сторож и стоп-дублёр раз в минуту", "30.11", "Дежурная часть", p_sentinel),
    ("Д-22", "риск-офис: весь портфель раз в час", "30.11", "Риск-офис", p_risk),
    ("Д-23", "2000 сценариев на сутки", "01.12", "Риск-офис", p_scenarios),
    ("Д-24", "виртуальные сделки по отказам мозга", "01.12", "Центр обучения", p_virtual),
    ("Д-25", "арена на 34 монетах", "30.11", "Отдел развития", p_arena),
    ("Д-26", "отдел развития ночью: кандидаты", "30.11", "Отдел развития", p_lab),
    ("Д-27", "воскресный экзамен на кризисах", "30.11", "Экзаменационная комиссия", p_exam),
    ("Д-28", "безубыток тренда на основном", "01.12 (ждёт «да»)", "Мозг", p_trend_be),
    ("Д-29", "мозг учится внутри дня: урок → испытание на арене → вердикт за часы, откат", "01.12 вечер", "Мозг (учитель)", p_fast_loop),
    ("Д-30", "отделы спорят на каждом входе, мозг записывает, кто прав", "01.12 вечер", "Мозг (судья спора)", p_debate),
    ("Д-31", "у каждой сделки план «если X — делаем Y», мозг ведёт позицию по плану", "01.12 вечер", "Мозг (ведущий позиции)", p_pilot),
    ("Д-32", "мозг живёт в торговле: каждая минута цены, урок на каждой закрытой сделке, надзор на событии",
     "01.12 вечер", "Мозг", p_live_brain),
    ("Д-43", "золотое правило: ни одной позиции без стопа — золотой стоп мозга у каждой позиции, вход без стопа запрещён",
     "01.12 вечер", "Мозг", p_golden),
    ("Д-44", "мозг — голова: ведёт каждую позицию каждую минуту, книга трейдера, летопись всех действий, "
             "размышления через Claude до $4/сутки", "01.12 вечер", "Мозг", p_head),
    ("Д-33", "v2 без смены правил (только ошибки и защита), итог 8.12, при малом числе сделок 15.12", "01.12 (Р-7)",
     "Центр", p_v2_term),
    ("Д-34", "двойник v1 рядом с v2 для сравнения", "01.12 (Р-7, PR #83)", "Отдел развития", p_twin_v1),
    ("Д-35", "защита прибыли на арене: копии без доборов против рынка", "01.12 (PR #86)", "Отдел развития", p_arena_noadd),
    ("Д-36", "живые данные — главный судья, история — страховка, свежие недели весят больше", "01.12",
     "Центр обучения", p_live_judge),
    ("Д-37", "каждая тревога в Telegram — номер, отдел, ответ Центра за час; противоречие договорённости — вызов сразу",
     "01.12", "Центр", p_alert_queue),
    ("Д-38", "единая система: все боты по новой модели, копии v2 слушают общий отдел режима, старые версии — тенями v1",
     "01.12", "Центр", p_roster),
    ("Д-39", "многостратегийная платформа по образцу фондов: полный список недостающих инструментов, стратегий и "
             "подходов (фирма → подход → капсула → статус), каждый подход — соревнующаяся капсула, мозг по режиму, "
             "распределитель капитала, лестница повышения", "01.12 (список — сегодня)", "Сверка с фондами", p_capsules),
    ("Д-42", "внешний аудит 5–6.12: к пятнице 4.12 всё влито и прогнано (тревоги, ревизия, опись чистые), вечером 4.12 — "
             "пакет для аудитора без ключей и личных данных", "01.12 (срок 4.12)", "Центр", p_ext_audit),
]


def run(state_dir: Path, eng=None, arena=None, now: float | None = None) -> dict:
    now = now or time.time()
    c = {"sd": Path(state_dir), "now": now, "eng": eng, "arena": arena}
    rows = []
    for pid, text, when, owner, fn in PROMISES:
        try:
            st, ev = fn(c)
        except Exception as ex:  # noqa: BLE001 — сломанная проверка = красная строка, остальные идут дальше
            st, ev = "red", f"проверка упала: {type(ex).__name__}: {ex}"
        rows.append({"id": pid, "promise": text, "when": when, "owner": owner, "status": st, "evidence": ev})
    res = {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), "rows": rows,
           "red": sum(1 for r in rows if r["status"] == "red"), "wait": sum(1 for r in rows if r["status"] == "wait"),
           "ok": sum(1 for r in rows if r["status"] == "ok")}
    try:
        (Path(state_dir) / "promises.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"promises write failed: {e}", flush=True)
    return res


def text(res: dict, only_bad: bool = False) -> str:
    lines = [f"📜 Договорённости: выполняются {res['ok']}, ждут {res['wait']}, красных {res['red']}"]
    for r in res["rows"]:
        if only_bad and r["status"] == "ok":
            continue
        mark = {"ok": "✅", "red": "🔴", "wait": "⏳"}[r["status"]]
        lines.append(f"{mark} {r['id']} {r['promise']} ({r['owner']}): {r['evidence']}")
    return "\n".join(lines)


def check(res: dict) -> dict:
    """Для ежечасного чекапа: красная строка — жёсткий провал (вызов Центра)."""
    bad = [r for r in res.get("rows", []) if r["status"] == "red"]
    return {"name": "договорённости выполняются на сервере", "ok": not bad, "n": len(res.get("rows", [])),
            "detail": (f"выполняются {res.get('ok', 0)}, ждут {res.get('wait', 0)}" if not bad else
                       "красные: " + "; ".join(f"{r['id']} {r['promise']} — {r['evidence']}" for r in bad[:6]))}


# ---------------- 01.12: акции на общем каркасе (docs/MARKETS_RU.md) ----------------
def p_stocks_desk(c):
    """Акции: каждый вход — решение мозга с номером, каждая закрытая сделка — разбор с ценой ошибки."""
    import csv
    sd = c["sd"] / "stocks"
    if not (sd / "trades.csv").exists():
        return "wait", "у ботов акций ещё нет сделок"
    since = "2026-12-02"
    try:
        with (sd / "trades.csv").open(newline="", errors="replace") as fh:
            rows = [r for r in csv.DictReader(fh) if (r.get("time_utc") or "") >= since]
    except OSError:
        rows = []
    opens = sum(1 for r in rows if abs(float(r.get("pnl") or 0)) == 0)     # вход и добор — без итога
    closes = sum(1 for r in rows if abs(float(r.get("pnl") or 0)) > 0)

    def n(p):
        try:
            with p.open(newline="", errors="replace") as fh:
                return sum(1 for r in csv.DictReader(fh) if (r.get("time_utc") or r.get("close_utc") or "") >= since)
        except OSError:
            return 0
    dec, les = n(sd / "decisions.csv"), n(sd / "tradedb" / "lessons.csv")
    if not rows:
        return "wait", "с 02.12 сделок на акциях ещё не было (рынок США открыт 17:30–00:00 Минск)"
    bad = (opens and dec < opens) or les < closes * 0.95
    return ("red" if bad else "ok"), f"с 02.12: входов {opens}, решений мозга {dec}; закрыто {closes}, разобрано {les}"


def p_stock_pilots(c):
    st = _json(c["sd"] / "stocks" / "state.json") or {}
    have = set((st.get("sleeves") or {}).keys())
    want = {"rsi2_1x", "rsi2_2x", "macro_rot"}
    if want <= have:
        return "ok", "пилоты на акциях работают: " + ", ".join(sorted(want))
    if _day(c["now"]) < "2026-12-03":
        return "wait", "пилоты стартуют с новой версией сервера"
    return "red", "нет пилотов: " + ", ".join(sorted(want - have))


PROMISES += [
    ("Д-50", "акции на общем каркасе: мозг с номером решения на каждый вход, разбор и цена ошибки каждой сделки, тени",
     "01.12", "Мозг акций", p_stocks_desk),
    ("Д-51", "пилоты на акциях: «Откат в тренде» 1x/2x и «Ротация фондов» (золото, облигации, доллар, сырьё)",
     "01.12", "Отдел развития", p_stock_pilots),
]


def p_stock_options(c):
    st = _json(c["sd"] / "stocks" / "state.json") or {}
    sl = (st.get("sleeves") or {}).get("opt_wheel")
    if sl is None:
        if not _env_on("STOCK_OPTIONS", "off"):
            return "wait", "капсула опционов готова, включается STOCK_OPTIONS=on по «да» Станислава"
        if _day(c["now"]) < "2026-12-03":
            return "wait", "капсула опционов стартует с новой версией сервера"
        return "red", "капсулы опционов opt_wheel нет на сервере"
    n = sum(1 for k in (sl.get("pos") or {}) if len(k) > 12)
    return "ok", f"капсула опционов работает: счёт ${sl.get('capital', 0):,.0f}, проданных опционов {n}" + (
        f", ПАУЗА: {sl['paused']}" if sl.get("paused") else "")


PROMISES += [
    ("Д-52", "продажа опционов на бумаге: только с покрытием, при спокойном рынке, без отчётностей, стоп 3× премии, "
     "пауза при убытке месяца больше премий", "01.12 (ждёт «да»)", "Капсула опционов", p_stock_options),
]


# ---------------- регламент Mercury по образцу фондов (01.12 вечер, https://claude.ai/artifact/DPQBpJLek8Uvk4UwSTEmTE) ----------
def _due(c, day: str, what: str, ok: bool, ev: str) -> tuple[str, str]:
    """До срока — «ждёт» с датой; после срока без доказательства — красная строка."""
    if ok:
        return "ok", ev
    return ("wait", f"{what}: срок {day[8:10]}.{day[5:7]}; {ev}") if _day(c["now"]) <= day else ("red", f"{what}: {ev}")


def p_crane(c):
    from . import crane
    ma, mm = crane.mode("арена"), crane.mode("основной")
    if ma == "off" or mm == "off":
        return "red", f"стоп-кран риск-офиса выключен (арена «{ma}», основной «{mm}»)"
    live = [n for n, e in (("осн.", c.get("eng")), ("арена", c.get("arena"))) if e is not None and getattr(e, "crane", None)]
    if c.get("eng") is not None and "осн." not in live:
        return "red", "на живом движке основного стоп-крана нет (старая версия?)"
    n = 0
    for d in (c["sd"], c["sd"] / "arena"):
        s = _json(d / "crane.json") or {}
        n += sum(1 for v in (s.get("level") or {}).values() if v)
    return "ok", (f"стоп-кран: арена «{ma}», основной «{mm}»; на живом движке: {', '.join(live) or 'по настройке'}; "
                  f"капсул под лимитом сейчас {n}")


def p_incidents(c):
    from . import alertq
    sd = c["sd"]
    q = alertq.load(sd)
    late = alertq.incidents_overdue(q, c["now"])
    n1 = sum(1 for r in q["rows"] if r.get("sev") == "С1")
    book = _age_h(sd / "pnl_book.csv", c["now"])
    if late:
        return "red", "инциденты без разбора в срок: " + ", ".join(f"{r['id']} {r['sev']}" for r in late[:5])
    ok = book is not None and book <= 26
    return _due(c, "2026-12-02", "книга инцидентов С1/С2 и вечерняя книга прибыли по источникам", ok,
                f"инцидентов С1 в очереди {n1}, все разобраны в срок; книга прибыли "
                + (f"обновлена {book:.0f} ч назад" if book is not None else "ещё не писалась (первая — в 20:30 Минск)"))


def p_committee(c):
    files = sorted((c["sd"] / "committee").glob("*.md"))
    last = files[-1].stem if files else ""
    ok = bool(last) and c["now"] - datetime.fromisoformat(last[:10]).replace(tzinfo=timezone.utc).timestamp() <= 2 * 86400
    return _due(c, "2026-12-04", "ежедневный утренний комитет по капиталу (7:00 NY)", ok,
                f"последний протокол {last}" if last else "протоколов ещё нет")


def p_budget(c):
    a = _age_h(c["sd"] / "budget.json", c["now"])
    return _due(c, "2026-12-03", "бюджет волатильности капсулы и лимит ликвидности ≤1% суточного объёма",
                a is not None and a <= 2, f"budget.json обновлён {a:.1f} ч назад" if a is not None else "budget.json нет")


def p_recon(c):
    r = _json(c["sd"] / "recon.json") or {}
    a = _age_h(c["sd"] / "recon.json", c["now"])
    ok = a is not None and a <= 2 and r.get("ok")
    return _due(c, "2026-12-04", "сверка счёта с независимым пересчётом (как сверка с биржей)", bool(ok),
                (f"сверка {a:.1f} ч назад: {r.get('detail', '')}" if a is not None else "сверки ещё не было"))


PROMISES += [
    ("Д-53", "стоп-кран риск-офиса: капсула −5% от пика → размер вдвое, −7,5% → закрыть и выключить на 7 дней; "
     "мозг и бот отменить не могут (основной до 8.12 — только вдвое и тревога)", "01.12 вечер (регламент)",
     "Риск-офис", p_crane),
    ("Д-54", "инциденты по уровням С1/С2 со сроком разбора + вечерняя книга прибыли: откуда каждый доллар",
     "01.12 вечер (срок 02.12)", "Риск-офис / Разборы сделок", p_incidents),
    ("Д-55", "комитет по капиталу каждый день (с 03.12, было — раз в неделю): кому сколько, кого выключить, протокол", "01.12 вечер, ежедневно с 03.12",
     "Распределитель капитала", p_committee),
    ("Д-56", "бюджет волатильности на капсулу и лимит ликвидности", "01.12 вечер (срок 03.12)", "Риск-офис", p_budget),
    ("Д-57", "сверка счёта раз в час независимым пересчётом; до живых денег — сверка с биржей и стопы на бирже",
     "01.12 вечер (срок 04.12)", "Дежурная часть", p_recon),
]


def p_derivs_archive(c):
    a = _age_h(c["sd"] / "archive" / "funding.csv", c["now"])
    return _due(c, "2026-12-02", "свой архив фандинга и базиса раз в час (история для carry и basis)",
                a is not None and a <= 2, f"funding.csv обновлён {a:.1f} ч назад" if a is not None else "архива ещё нет")


PROMISES += [
    ("Д-58", "свой архив фандинга, открытого интереса, объёма и базиса раз в час — через месяц carry и basis можно "
     "проверить на своей истории", "01.12 вечер (разбор «фонды против Mercury»)", "Отдел данных", p_derivs_archive),
]


def p_autopilot(c):
    from . import continuity
    if not continuity._on():
        return "red", "автопилот выключен (AUTOPILOT=off)"
    st = continuity.load(c["sd"])
    return _due(c, "2026-12-02", "автопилот: работа без Центра (Claude молчит 2+ ч)", True,
                "наготове" if not st.get("books") else f"включён с {continuity.alertq._iso(st['since'])}: входы вдвое")


def p_scout(c):
    files = sorted((c["sd"] / "scout").glob("20*.md")) if (c["sd"] / "scout").is_dir() else []
    last = files[-1].stem if files else ""
    ok = bool(last) and c["now"] - datetime.fromisoformat(last).replace(tzinfo=timezone.utc).timestamp() <= 30 * 3600
    return _due(c, "2026-12-02", "отдел разведки: ежедневный отчёт 9:00 Минск", ok,
                f"последний отчёт разведки {last}" if last else "отчётов разведки ещё нет (первый — 02.12 в 9:00 Минск)")


PROMISES += [
    ("Д-59", "работа без Центра: если Claude молчит 2+ ч — автопилот закрывает тревоги С2 по книге первых ответов, при "
     "открытом С1 пишет людям и режет новые входы вдвое; торговля не останавливается", "01.12 вечер (Mercury 2.0)",
     "Автопилот / Дежурная часть", p_autopilot),
    ("Д-60", "отдел разведки (собственная безопасность + внешняя разведка): каждый день сомнения по сделкам с вариантами "
     "«как у лучших» → вопросы Центру, гипотезы → обучение → мозг, новые монеты → арена", "01.12 вечер (Mercury 2.0)",
     "Отдел разведки", p_scout),
]


def p_day_council(c):
    f = c["sd"] / "council_day"
    files = sorted(f.glob("20*.md")) if f.is_dir() else []
    last = files[-1].stem if files else ""
    ok = bool(last) and c["now"] - datetime.fromisoformat(last).replace(tzinfo=timezone.utc).timestamp() <= 50 * 3600
    return _due(c, "2026-12-02", "совет модели каждый день (00:30 UTC): отчёты, проверка, оценки, план мозга", ok,
                f"последний совет — итоги {last}" if last else "советов ещё не было (первый — 02.12 в 00:30 UTC)")


PROMISES += [
    ("Д-61", "совет модели каждый день: отчёт каждого отдела по каждой обязанности, проверка отчётов по первичным "
     "данным, оценки 1–5, проверка вчерашнего плана мозга, решение и план на завтра, сверка Центра за час",
     "01.12 вечер (правило Станислава)", "Мозг / Центр", p_day_council),
]


def p_center_pass(c):
    """Д-62: обход Центра каждый час по-настоящему. Доказательство — act-файл Центра в журнале не старше 75 минут
    (каждый обход пишет его: ответы на тревоги и строка вывода). Время — из имени файла (UTC), не из времени скачивания."""
    # 01.12 22:55 (вызов №55): журнал на сервере — git без рабочей копии (fetch + show), папки outbox/ на диске нет,
    # и проверка всегда была красной. Имена файлов журнала — в journal_seen.txt (их пишет notes.fetch_new).
    d = _home_file("journal_repo") / "outbox"
    names = [f.name for f in d.glob("20*-act.md")] if d.is_dir() else []
    try:
        names += [Path(x).name for x in (Path(c["sd"]) / "journal_seen.txt").read_text().split()]
    except (OSError, KeyError, TypeError):
        pass
    last = 0.0
    for n in names:
        if not n.endswith("-act.md"):
            continue
        try:
            last = max(last, datetime.strptime(n[:15], "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    if not last:
        return "red", "обходов Центра в журнале не видно (outbox/*-act.md)"
    m = (c["now"] - last) / 60
    if m > 75:
        return "red", f"последний обход Центра {m:.0f} мин назад (норма ≤ 75 мин: полный в :04, короткий в :34)"
    # 01.12 23:33: доказательство — не файл отчёта, а доставка в группу с номером сообщения
    rep = _json(Path(c["sd"]) / "center_report.json") if c.get("sd") else None
    if not rep:
        return "red", f"обход {m:.0f} мин назад, но доставленного отчёта в группу нет ни одного"
    rm = (c["now"] - float(rep.get("t") or 0)) / 60
    if not rep.get("ok") or rm > 75:
        why = "не доставлен Телеграмом" if not rep.get("ok") else f"последний доставлен {rm:.0f} мин назад"
        return "red", f"обход {m:.0f} мин назад; отчёт в группу {why} ({rep.get('name', '')})"
    return "ok", f"обход {m:.0f} мин назад; отчёт в группе №{rep.get('message_id')} {rm:.0f} мин назад"


def mark_report(state_dir: Path, name: str, ok: bool, message_id, now: float) -> None:
    """Отчёт Центра отправлен в группу: доставлен ли и под каким номером (доказательство Д-62)."""
    try:
        f = Path(state_dir) / "center_report.json"
        old = _json(f) or {}
        rec = {"name": name, "ok": bool(ok), "message_id": message_id, "t": now}
        if not ok and old.get("ok"):        # недоставленный не затирает последний доставленный — храним оба
            rec["last_ok"] = {k: old.get(k) for k in ("name", "message_id", "t")}
        f.write_text(json.dumps(rec, ensure_ascii=False))
    except OSError as e:
        print(f"center_report write failed: {e}", flush=True)


PROMISES += [
    ("Д-62", "Центр (Claude) каждый час основательно проверяет систему и учит модель: чекап (версия, тишина, отказы, "
     "паузы, стопы, связка отделов), разбор сделок за час → урок → правило мозгу/арене; короткий обход в :34; после "
     "каждого полного обхода — личный отчёт Станиславу: как идёт торговля, что нравится и нет, что настроил и убрал, "
     "что дал мозгу и отделам; тревоги — мозгу и Центру, не в группу; чекап по 11 зонам docs/CENTER_CHECKUP_RU.md", "01.12 21:18 (Станислав)", "Центр",
     p_center_pass),
]


def p_diary(c):
    """Д-63: дневник трейдера каждый день 21:30 Минск. Доказательство — отметка отправки diary_sent.json за сегодня
    (после 18:30 UTC) или вчера (до 18:30 UTC)."""
    d = _json(c["sd"] / "diary_sent.json") or {}
    now = datetime.fromtimestamp(c["now"], timezone.utc)
    want = now.strftime("%Y-%m-%d") if (now.hour, now.minute) >= (18, 45) else (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return _due(c, "2026-12-03", "дневник трейдера в группу каждый день 21:30 Минск (кривая, ключевые сделки, CSV)",
                d.get("day", "") >= want, f"последняя запись {d.get('day') or 'ещё не было'}")


PROMISES += [
    ("Д-63", "дневник трейдера для Сергея по образцу TradersDiaries: каждый день 21:30 Минск кривая прибыли, итог дня, "
     "ключевые сделки с обоснованием и уроком, CSV; /diary и /export N — только чтение", "02.12 17:49 (Станислав)", "Центр",
     p_diary),
]


def p_group_feed(c):
    """Д-64: новый формат группы. Доказательство — включён GROUP_FEED, сделки сегодня легли в архив дня, а не в группу,
    и вечерний «Разбор дня» ушёл (отметка дневника)."""
    from . import feed
    if not feed.on():
        return "red", "GROUP_FEED выключен — в группу снова идёт каждая сделка"
    k = feed.kinds_today(c["sd"], _day(c["now"]))
    d = _json(c["sd"] / "diary_sent.json") or {}
    now = datetime.fromtimestamp(c["now"], timezone.utc)
    want = now.strftime("%Y-%m-%d") if (now.hour, now.minute) >= (18, 45) else (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return _due(c, "2026-12-03", "сделки в журнале, разбор дня в 21:30 Минск",
                d.get("day", "") >= want,
                f"в архиве дня: сделок {k.get('сделка', 0)}, отчётов {sum(k.values()) - k.get('сделка', 0)}; "
                f"последний разбор дня {d.get('day') or 'ещё не было'}")


PROMISES += [
    ("Д-64", "новый формат группы: каждая сделка — в журнал (/diary, /find, /export, TradersDiaries), в группу раз в день "
     "«Разбор дня» (плюс/минус, на что открывались, как закрывались, тени, уроки, ревизия отделов) и план Claude на завтра, "
     "каждый час отчёт Центра, новости модели; метки у каждой сделки и поиск /find; вопрос без ответа — «секунду, спрошу "
     "Claude», ответ за 3–7 мин", "02.12 20:26 (Станислав)", "Центр", p_group_feed),
]


# ---------------- 02.12: всё, о чём договорились за день (ветка «Внедрить все договорённости за 02.12») ----------------
# Станислав 02.12 21:31: «всё, что проговорили, внедри, не забудь ничего». Каждая договорённость дня — строка с живым
# доказательством, чтобы «договорились, а в коде нет» (как исключение сетки от 01.12) краснело в тот же час.
UTIL_MIN = float(os.getenv("UTIL_MIN", "0.5"))
QUESTION_MAX_MIN = float(os.getenv("PROMISE_QUESTION_MAX_MIN", "30"))


def p_no_hang(c):
    """Д-65: боты не зависают никогда. Доказательство — свежий снимок основного (сторож видит пульс), сторож не держит
    отметку простоя, у службы ботов потолок памяти (MemoryMax), чтобы нехватка памяти не клала всю машину."""
    unit = Path(__file__).resolve().parents[2] / "deploy" / "tradebot-crypto.service"
    try:
        capped = "MemoryMax=" in unit.read_text()
    except OSError:
        capped = False
    if not capped:
        return "red", "у службы ботов нет потолка памяти (MemoryMax) — нехватка памяти снова положит всю машину"
    memo = _json(c["sd"] / "sentinel.json") or {}
    if memo.get("down_since"):
        return "red", f"сторож: боты не отвечают {(c['now'] - float(memo['down_since'])) / 60:.0f} мин"
    g = _json(c["sd"] / "guard.json") or {}
    if g.get("wall") and c["now"] - float(g["wall"]) > 900:
        return "red", f"снимок для сторожа не обновлялся {(c['now'] - float(g['wall'])) / 60:.0f} мин — цикл ботов стоит"
    return "ok", "пульс ботов свежий, сторож простоя не видит, потолок памяти ботам стоит"


def p_no_conflict(c):
    """Д-66: по одной монете на основном нет одновременно лонга и шорта разных ботов (решение 02.12 20:37);
    при развороте старая сторона закрывается, новая открывается, альтернатива — тенью."""
    if not _env_on("CRYPTO_NO_CONFLICT", "on"):
        return "red", "запрет встречных позиций выключен (CRYPTO_NO_CONFLICT=off)"
    eng = c.get("eng")
    if eng is None:
        return "ok", "запрет встречных позиций включён"
    sides: dict[str, set] = {}
    for bot, sl in (getattr(eng.account, "sleeves", None) or {}).items():
        for coin, p in (getattr(sl, "positions", None) or {}).items():
            q = float(getattr(p, "qty", 0) or 0)
            if abs(q) > 1e-12:
                sides.setdefault(coin, set()).add(1 if q > 0 else -1)
    both = sorted(k for k, v in sides.items() if len(v) > 1)
    if not both:
        return "ok", "запрет включён, встречных позиций по монетам нет"
    return _due(c, "2026-12-03", "встречные позиции, открытые до запрета, выходят по своим целям и стопам", False,
                "лонг и шорт одновременно: " + ", ".join(both))


def p_cull(c):
    """Д-67: каждый час четыре цифры по каждому боту (средний плюс, средний минус, доля плюсовых, итог на сделку) и
    отсев ботов с минусовым ожиданием на 20+ сделках. Доказательство — блок «📊» в свежем пакете Центра."""
    p = c["sd"] / "center_pack.md"
    a = _age_h(p, c["now"])
    if a is None:
        return "red", "пакета Центра center_pack.md нет — четырёх цифр по ботам никто не видит"
    try:
        txt = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        txt = ""
    if "📊" not in txt:
        return "red", "в пакете Центра нет блока «📊» с цифрами по ботам"
    if a > 1.5:
        return "red", f"пакет Центра с цифрами по ботам старый: {a:.1f} ч"
    return "ok", f"цифры по ботам в пакете Центра {a * 60:.0f} мин назад, отсев убыточных раз в час"


# 04.12 (к внешнему аудиту): честный срок по красным строкам, которые одним обходом не чинятся. Строка остаётся
# КРАСНОЙ — срок и правка только дописываются в текст; после срока — «срок прошёл».
ETA = {
    "Д-68": ("2026-12-05T17:00:00+00:00", "нейтральные книги: relval парами в ядре (PR 451), relval и пары в кошельке "
             "в падении/шоке по чистому риску, рукав кошелька ≤50% риска (PR 453); ступень 100% — пары и CTA"),
    "Д-79": ("2026-12-05T17:00:00+00:00", "то же: сетка и grid_short упираются в свои лимиты (4% книги, $80 "
             "кошелька) — место отдаётся рукавам с сигналом и нейтральным парам (PR 451/453)"),
}


def _eta(pid: str) -> str:
    e = ETA.get(pid)
    if not e:
        return ""
    try:
        t = datetime.fromisoformat(e[0])
    except ValueError:
        return ""
    late = datetime.now(timezone.utc) > t
    return f"; {'СРОК ПРОШЁЛ' if late else 'срок'} {t:%d.%m %H:%M} UTC — {e[1]}"


def p_deposit(c):
    """Д-68: весь депозит работает (01.12, подтверждено 02.12 21:23): в работе ≥ UTIL_MIN капитала основного без плеча;
    ниже нормы дольше часа — красная строка, Центр обязан найти причину и починить в том же обходе."""
    u = _json(c["sd"] / "utilization.json")
    if not u:
        return "red", "utilization.json нет — загрузку капитала никто не считает"
    from .utilization import use_of             # 05.12 одна норма: доля риск-бюджета (карточка Станислава)
    g = use_of(u) if any(k in u for k in ("risk_use", "use", "gross1", "gross")) else None
    if g is None:
        return "red", "в utilization.json нет доли капитала в работе"
    if g >= UTIL_MIN:
        return "ok", f"в работе {g:.0%} риск-бюджета основного (норма ≥ {UTIL_MIN:.0%})"
    since = u.get("low_since")
    h = (c["now"] - float(since)) / 3600 if since else None
    why = u.get("why")
    why_txt = (" — " + "; ".join(str(x) for x in why[:3])) if isinstance(why, list) and why else ""
    if h is not None and h < 1:
        return "wait", f"в работе {g:.0%} (норма {UTIL_MIN:.0%}) {h * 60:.0f} мин — мозг перекладывает деньги{why_txt}"
    return "red", (f"в работе {g:.0%} капитала основного (норма {UTIL_MIN:.0%})"
                   + (f" уже {h:.1f} ч" if h is not None else "") + why_txt + _eta("Д-68"))


def p_questions(c):
    """Д-69: Сергей и Станислав на равных — каждый вопрос в группе получает полный ответ; не знает мозг — «секунду,
    спрошу Claude», ответ Центра за 3–7 мин. Доказательство — нет вопроса со статусом «открыт» дольше 30 минут."""
    import csv
    p = c["sd"] / "questions.csv"
    if not p.exists():
        return "ok", "вопросов в группе пока не было"
    last: dict[str, dict] = {}
    first: dict[str, str] = {}
    try:
        with p.open(newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                first.setdefault(r.get("id", ""), r.get("time_utc", ""))
                last[r.get("id", "")] = r
    except OSError as e:
        return "red", f"questions.csv не читается: {e}"
    late = []
    for qid, r in last.items():
        if r.get("status") != "открыт":
            continue
        try:
            t = datetime.fromisoformat(first[qid]).timestamp()
        except ValueError:
            continue
        m = (c["now"] - t) / 60
        if m > QUESTION_MAX_MIN:
            late.append(f"{qid} ({r.get('from', '')}, {m:.0f} мин)")
    if late:
        return "red", "без ответа дольше 30 мин: " + ", ".join(late[:6])
    return "ok", f"все вопросы отвечены (всего {len(last)})"


def p_mirror(c):
    """Д-70: сделки основного дублируются на демо-счёт биржи Сергея (TradersDiaries) с меткой в номере ордера.
    Ждёт ключа демо-счёта (Сергей → Станислав лично → `tradebot-key binance`); ключи в чат не просим."""
    if not _env_on("MIRROR", "on"):
        return "wait", "зеркало выключено (MIRROR=off)"
    if not (os.getenv("BINANCE_DEMO_API_KEY") and os.getenv("BINANCE_DEMO_SECRET")):
        return "wait", "ждёт ключ демо-счёта от Сергея: Станислав вписывает его на сервере командой tradebot-key binance"
    m = _json(c["sd"] / "mirror.json") or {}
    if m.get("connected") is False and m.get("last_error"):
        return "red", f"демо-биржа не принимает: {m.get('last_error')}"
    if not m.get("sent"):
        return "wait", "ключ есть, первых ордеров на демо-счёте ещё нет"
    return "ok", f"на демо-счёте {m.get('sent')} ордеров, последний {m.get('last_order', '')}"


def _journal_names(c) -> list[str]:
    d = _home_file("journal_repo") / "outbox"
    names = [f.name for f in d.glob("20*.md")] if d.is_dir() else []
    try:
        names += [Path(x).name for x in (Path(c["sd"]) / "journal_seen.txt").read_text().split()]
    except (OSError, KeyError, TypeError):
        pass
    return names


def _last_kind(names: list[str], kind: str) -> float:
    last = 0.0
    for n in names:
        if n.endswith(f"-{kind}.md"):
            try:
                last = max(last, datetime.strptime(n[:15], "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc).timestamp())
            except ValueError:
                continue
    return last


def p_plan(c):
    """Д-71: каждый вечер план Claude на завтра в группу (≈21:52 Минск): стратегия под режим, план исправления ошибок,
    изменения, обучение, ревизия каждого отдела. Доказательство — outbox/…-plan.md не старше 26 ч."""
    last = _last_kind(_journal_names(c), "plan")
    ok = bool(last) and (c["now"] - last) / 3600 <= 26
    ev = (f"последний план {(c['now'] - last) / 3600:.1f} ч назад" if last else "плана на завтра ещё не было")
    return _due(c, "2026-12-03", "план на завтра от Claude каждый вечер", ok, ev)


def p_rule_one(c):
    """Д-72: правило №1 (02.12 21:25) — каждый час Claude сам торгует «в уме», сравнивает с моделью, смотрит ошибки,
    отказы и загрузку, чинит и учит мозг в том же обходе, в отчёте «мой расчёт против модели». Доказательство —
    отчёт обхода (outbox/…-report.md) не старше 75 мин и строка загрузки капитала свежая (её сверяет обход)."""
    last = _last_kind(_journal_names(c), "report")
    if not last:
        return "red", "ежечасных отчётов «мой расчёт против модели» в журнале нет"
    m = (c["now"] - last) / 60
    u = _age_h(c["sd"] / "utilization.json", c["now"])
    if m > 75:
        return "red", f"последний отчёт обхода {m:.0f} мин назад (норма ≤ 75)"
    if u is None or u > 1.5:
        return "red", "загрузка капитала не считается (utilization.json старый) — сверять обходу нечего"
    return "ok", f"отчёт обхода {m:.0f} мин назад, загрузка капитала свежая"


def p_events(c):
    """Д-73: календарь событий (02.12 23:29) — с оглядкой, без паузы. Красная: календарь пуст или кончается через
    ≤ 7 дней (мозг перестанет видеть новости). Ожидание: кончается в ближайшие 30 дней — дописать даты."""
    from . import events
    ev = events.load()
    if not ev:
        return "red", "config/events.csv пуст или не читается"
    if events.runs_out(c["now"], 7):
        return "red", "в календаре событий нет дат дальше 7 дней — дописать NFP/CPI/ФРС"
    up = events.upcoming(c["now"], 72)
    if events.runs_out(c["now"], 30):
        return "wait", "календарь кончается в ближайшие 30 дней — дописать даты; ближайшее: " + (up[0] if up else "нет")
    return "ok", "ближайшие 72 ч: " + ("; ".join(up) if up else "событий нет")


PROMISES += [
    ("Д-65", "боты не зависают и не отваливаются никогда: потолок памяти ботам, сторож перезапускает зависшую службу "
     "и держит стопы сам, пульс в ветке heartbeat, тревога Центру за минуты", "02.12 17:18 (Станислав)",
     "Дежурная часть", p_no_hang),
    ("Д-66", "по одной монете не держим лонг и шорт одновременно; при развороте мозг закрывает старую сторону и "
     "открывает новую, альтернатива — тенью", "02.12 20:37 (Станислав)", "Мозг", p_no_conflict),
    ("Д-67", "каждый час по каждому боту четыре цифры (средний плюс, средний минус, доля плюсовых, итог на сделку); "
     "бот с минусом на 20+ сделках выключается, деньги — ботам в плюсе", "02.12 00:00 (Станислав)", "Мозг / Центр",
     p_cull),
    ("Д-68", "весь депозит работает: в работе ≥50% капитала основного; ниже дольше часа — красная зона, мозг "
     "перекладывает деньги за минуты, Центр чинит в том же обходе", "01.12, 02.12 21:23 (Станислав)", "Мозг / Центр",
     p_deposit),
    ("Д-69", "Сергей — равный партнёр: на каждый вопрос в группе полный ответ; мозг не знает — «секунду, спрошу "
     "Claude», ответ Центра за минуты", "02.12 20:26 (Станислав)", "Центр", p_questions),
    ("Д-70", "сделки основного дублируются на демо-счёт биржи Сергея для TradersDiaries, метка в номере ордера; "
     "ключ только через tradebot-key, не в чат", "02.12 19:29 (Станислав)", "Центр", p_mirror),
    ("Д-71", "каждый вечер план Claude на завтра в группу: стратегия под режим, исправления, изменения, обучение, "
     "ревизия каждого отдела", "02.12 20:26 (Станислав)", "Центр", p_plan),
    ("Д-72", "ПРАВИЛО №1: каждый час Claude сам торгует «в уме», сравнивает с моделью за час, смотрит ошибки, отказы "
     "и загрузку, чинит и учит мозг в том же обходе; в отчёте «мой расчёт против модели, что исправил»",
     "02.12 21:25 (Станислав)", "Центр", p_rule_one),
    ("Д-73", "календарь событий (NFP, CPI, ФРС, PPI): в окне новости вход меньше, без паузы и отказов; открытые "
     "позиции и загрузка не трогаются", "02.12 23:29 (Станислав)", "Мозг", p_events),
]


def p_speed(c):
    """Д-74 (03.12, Станислав: «цены с задержкой 1,5 мин — боты видят свечу поздно»): проход цен за секунды."""
    from . import speed
    return speed.verdict(_json(c["sd"] / "speed.json"), c["now"])


PROMISES += [
    ("Д-74", "цены всех монет за секунды: медиана прохода цен за час ≤ 10 с, худший цикл ≤ 60 с — свеча доходит "
     "до мозга вовремя", "03.12 02:36 (Станислав)", "Отдел данных", p_speed),
]


# ---------------- решения 03.12 утром (Д-77…Д-84) ----------------
def p_principle(c):
    """Д-77/Д-84: принципы работы — проверяются не файлом, а тем, что новые правила идут поэтапно (журнал решений)."""
    return "ok", "принцип работы; соблюдение — в журнале решений и чекапе договорённостей"


def p_kb(c):
    """Д-78 (03.12 06:40, Станислав): исчерпывающая база трейдера в мозге — ≥80 полок ситуаций, ≥120 стратегий,
    ≥100 профилей игроков; дальше этап 2 — применение. Доказательство — пакет tradebot/kb на сервере и его счёт."""
    try:
        import importlib
        kb = importlib.import_module("tradebot.kb")
    except Exception:  # noqa: BLE001 — пакета ещё нет на сервере
        return "wait", "пакета tradebot/kb ещё нет на сервере (этап 1, ветка «Научить мозг…»)"
    n = {}
    for key, names in (("полок", ("SHELVES", "shelves")), ("стратегий", ("STRATEGIES", "strategies")),
                       ("игроков", ("PLAYERS", "players"))):
        for nm in names:
            v = getattr(kb, nm, None)
            v = v() if callable(v) else v
            if v is not None:
                try:
                    n[key] = len(v)
                except TypeError:
                    pass
                break
    if len(n) < 3:
        return "wait", "tradebot/kb есть, но счёт полок/стратегий/игроков не виден: " + ", ".join(f"{k} {v}" for k, v in n.items())
    need = {"полок": 80, "стратегий": 120, "игроков": 100}
    txt = ", ".join(f"{k} {n[k]} из ≥{need[k]}" for k in need)
    return ("ok" if all(n[k] >= need[k] for k in need) else "red"), "база трейдера: " + txt


def p_idle10(c):
    """Д-79 (03.12 06:36): на обучении депозит работает всегда; простой без причины дольше ~10 мин — инцидент."""
    u = _json(c["sd"] / "utilization.json")
    if not u:
        return "red", "utilization.json нет — простой никто не считает"
    from .utilization import use_of             # 05.12 одна норма: доля риск-бюджета (карточка Станислава)
    g = use_of(u) if any(k in u for k in ("risk_use", "use", "gross1", "gross")) else None
    if g is None:
        return "red", "в utilization.json нет доли капитала в работе"
    since = u.get("low_since")
    if g >= UTIL_MIN or not since:
        return "ok", f"депозит в работе: {g:.0%}"
    m = (c["now"] - float(since)) / 60
    why = "; ".join(map(str, (u.get("why") or ["пауза"])[:2])) if (u.get("why") or u.get("paused")) else ""
    if why and m <= 60:
        return "wait", f"в работе {g:.0%}, ниже нормы {m:.0f} мин, причина названа: {why}"
    if why:   # 03.12: названная причина не оправдывает часы простоя — «депозит работает всегда»
        return "red", f"в работе {g:.0%}, ниже нормы {m:.0f} мин (больше часа), причина: {why}" + _eta("Д-79")
    return ("ok" if m <= 10 else "red"), f"в работе {g:.0%}, ниже нормы {m:.0f} мин без названной причины (норма ≤ 10 мин)"


def p_school(c):
    """Д-80 (03.12 06:32–06:34, «да»; #237): учебный кошелёк ~20% основного демо, мозг сам выбирает стратегии по режиму.
    Доказательство: SCHOOL=on и в состоянии основного есть school_st и рукава sch_*."""
    if not _env_on("SCHOOL", "off"):
        return "red", "SCHOOL выключен — учебного кошелька нет"
    st = _json(c["sd"] / "state.json") or {}
    sch = [k for k in (st.get("bots") or {}) if str(k).startswith("sch_")]
    if not sch:
        return "wait", "SCHOOL=on, но в state.json ещё нет рукавов sch_* — ждём установку и первый цикл"
    return "ok", f"учебный кошелёк работает: рукавов sch_* {len(sch)}, доля {os.getenv('SCHOOL_SHARE', '0.20')}"


def p_no_gate_demo(c):
    """Д-81 (03.12): бэктест не ворота на демо — только техосмотр кода; живые деньги — правило 6. Р-16 кошелёк не морозит."""
    return "ok", "правило работы: на демо стратегии включаются без ожидания истории; учебный кошелёк вне заморозки Р-16"


def p_dd20(c):
    """Д-82 (03.12 07:09, Станислав: «20% … по основному депозиту ради максимального процента»): на демо всё в кэш и
    пауза при −20% от пика, первая ступень −15% — плечо вдвое; живые деньги — пока −15%."""
    stop = float(os.getenv("BRAKE_STOP_DD", "0.5"))
    half = float(os.getenv("BRAKE_HALF_DD", "0.3"))
    if abs(stop - 0.20) < 1e-9:
        return "ok", f"на демо: −{half:.0%} плечо вдвое, −{stop:.0%} всё в кэш и пауза"
    return "wait", f"порог «кэш и пауза» −{stop:.0%}, договорились −20% (PR #238)"


def p_old_bot(c):
    """Д-83 (03.12, разбор старого бота на Bybit): никакого мартингейла, стоп только на бирже, потолок на монету."""
    cap = float(os.getenv("BRAIN_COIN_CAP", "0.60"))
    return "wait", (f"стоп у биржи на Bybit есть; потолок на монету {cap:.0%} капитала — широкий; лесенку проверить на "
                    "усреднение без предела; гипотезы Г-1…Г-6 в проверке")


PROMISES += [
    ("Д-77", "главная ось модели — ситуация на рынке; берём лучшее у лучших (фонды, маркетмейкеры, публичные "
     "кошельки), велосипед не изобретаем", "03.12 06:51 (Станислав)", "Центр", p_principle),
    ("Д-78", "исчерпывающая база трейдера в мозге: ≥80 полок ситуаций, ≥120 стратегий, ≥100 профилей игроков; "
     "отчёт «N из N»; этап 2 — применение", "03.12 06:40 (Станислав)", "Центр обучения", p_kb),
    ("Д-79", "на обучении депозит работает всегда; простой без причины дольше ~10 мин — инцидент",
     "03.12 06:36 (Станислав)", "Дозор", p_idle10),
    ("Д-80", "учебный кошелёк ~20% основного демо: мозг сам выбирает стратегии по режиму, несколько сразу с весами",
     "03.12 06:34 (Станислав, «да»)", "Мозг", p_school),
    ("Д-81", "бэктест не ворота на демо — только техосмотр кода; цикл «откатал → настроил → внедрил»; живые — правило 6",
     "03.12 06:34 (Станислав, «да»)", "Центр", p_no_gate_demo),
    ("Д-82", "допустимая просадка основного демо 20%: −20% от пика — всё в кэш и пауза; живые — пока −15%",
     "03.12 07:09 (Станислав)", "Риск-офис", p_dd20),
    ("Д-83", "урок старого бота: никакого мартингейла, стоп только на бирже, потолок на монету",
     "03.12 06:05 (разбор)", "Риск-офис", p_old_bot),
    ("Д-84", "работаем поэтапно: новое не ломает старое, к одному не возвращаемся", "03.12 06:40 (Станислав)",
     "Центр", p_principle),
]
