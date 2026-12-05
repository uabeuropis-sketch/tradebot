"""Е-4 (план исполнения 03.12): мозг сам проходит технический чекап У1, когда Центр молчит.

Библия чекапов (briefings/ЧЕКАП_СИСТЕМА.md, утверждена Станиславом 03.12): уровень У1 — каждые 30 минут, пункты Т1–Т16,
«машина исправна и деньги в работе». Обход ведёт Центр (Claude). Если Центр молчит (лимит, сбой сессии) — У1 не должен
пропадать: так у фондов работает дежурная смена (follow-the-sun у Citadel/Millennium, runbook у Google SRE) — дежурный
по тому же списку проверок пишет тот же отчёт, а не «сводку по памяти».

Что делает модуль (раз в AUTOCHECK_EVERY_MIN минут из процесса ботов):
  * собирает Т1–Т14 по живому движку и файлам сервера — те же числа, что смотрит Центр (speed.json, mirror_bybit.json,
    think.json, brain_proc.json, очередь тревог, директивы, перелив, загрузка из книги позиций);
  * всегда пишет <state_dir>/autocheck.json и autocheck.md (в отчёты — Центр по возвращении видит каждый пропущенный
    обход);
  * если последний обход Центра (act- или report-файл в журнале, ответ на тревогу) старше AUTOCHECK_SILENT_MIN минут —
    отправляет отчёт в группу с пометкой «🤖 Обход мозга вместо Центра». Красные пункты — первыми.
Т15–Т17 (реестр проблем, план исполнения, балл готовности) — вне сервера, их ведёт Центр; в отчёте сказано прямо.
Торговлю модуль не меняет: только читает и пишет отчёт.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

FILE_JSON, FILE_MD = "autocheck.json", "autocheck.md"


def every_s() -> float:
    return float(os.getenv("AUTOCHECK_EVERY_MIN", "30")) * 60


def silent_s() -> float:
    return float(os.getenv("AUTOCHECK_SILENT_MIN", "45")) * 60


def _on() -> bool:
    return os.getenv("AUTOCHECK", "on").strip().lower() not in ("off", "no", "0")


def _json(p: Path):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def center_last_pass(state_dir: Path) -> float:
    """Последний признак работы Центра: act/report-файл в журнале (время из имени, UTC) или ответ на тревогу."""
    last = 0.0
    try:
        names = (Path(state_dir) / "journal_seen.txt").read_text().split()
    except OSError:
        names = []
    for n in names:
        n = Path(n).name
        if not (n.endswith("-act.md") or n.endswith("-report.md")):
            continue
        try:
            last = max(last, datetime.strptime(n[:15], "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    try:
        from . import continuity
        from . import alertq
        last = max(last, continuity.center_last(alertq.load(state_dir)))
    except Exception:  # noqa: BLE001 — очередь тревог может быть пустой
        pass
    return last


def _item(code: str, name: str, fn) -> dict:
    try:
        ok, detail = fn()
    except Exception as e:  # noqa: BLE001 — один пункт не роняет обход
        ok, detail = None, f"не собрался: {type(e).__name__}: {e}"[:200]
    return {"code": code, "name": name, "ok": ok, "detail": detail}


def items(state_dir: Path, eng, now: float) -> list[dict]:
    sd = Path(state_dir)
    out = []

    def t1():
        from . import checkup
        d = checkup.deploy_info(now)
        if not d:
            return None, "метки установки нет"
        return True, f"версия {d[0]}, поставлена {d[1]:.1f} ч назад"
    out.append(_item("Т1", "версия", t1))

    def t2():
        sp, bp = _json(sd / "speed.json") or {}, _json(sd / "brain_proc.json") or {}
        a, b = now - float(sp.get("t", 0)), now - float(bp.get("t", 0))
        ok = a <= 600 and (not bp or b <= 600)
        return ok, f"пульс цикла {a / 60:.0f} мин назад" + (f", мозг-процесс {b / 60:.0f} мин" if bp else "")
    out.append(_item("Т2", "живость служб", t2))

    def t3():
        sp = _json(sd / "speed.json") or {}
        p, lp = float(sp.get("price_max_1h", 0)), float(sp.get("loop_max_1h", 0))
        return p <= 10 and lp <= 60, f"цена макс {p:.1f} с (≤10), цикл макс {lp:.1f} с (≤60) за час"
    out.append(_item("Т3", "скорость", t3))

    def t4():
        from . import utilization
        p = eng.prices or {}
        eq = eng.account.equity(p) or 1.0
        g = utilization.load(eng)              # 05.12 одна норма: доля риск-бюджета (карточка Станислава)
        lim = utilization.util_min()
        mark = "норма" if g >= lim else ("🟡 половина балла" if g >= 0.5 else "🔴 красная зона")
        return g >= lim, (f"в рынке {g:.0%} {utilization.label()} (норма ≥ {lim:.0%}); справочно: деньги в сделках "
                          f"${eng.account.notional(p):,.0f} из ${eq:,.0f}")
    out.append(_item("Т4", "загрузка капитала", t4))

    def t5():
        from collections import Counter
        h = int(now // 3600)
        n = rej = 0
        why: Counter = Counter()
        for b, w in (getattr(eng.brain, "starve", None) or {}).items():
            for k, (a, r, c) in w.items():
                if k >= h - 1:
                    n, rej = n + a, rej + r
                    why.update({f"{b}: {x}": y for x, y in c.items()})
        if not n:
            return True, "заявок мозгу за час нет"
        # 05.12 (методичка тревог, docs/ALERTS_TRIAGE_RU.md): законный отказ (закон/мандат по реестру owners) —
        # справка, а не поломка. Т5 краснеет только от доли НЕзаконных отказов; список — oversight.quiet_reasons(),
        # один на весь надзор. Застрявший закон ловит предохранитель надзора «застрял законный отказ».
        from .oversight import starve_level
        lawful = sum(y for k, y in why.items() if starve_level(k.split(": ", 1)[-1]) == "watch")
        bad = max(0, rej - lawful)
        top = "; ".join(f"{k} ×{v}" for k, v in why.most_common(3))
        return bad / n < 0.5, (f"отклонено {rej} из {n} ({rej / n:.0%}), из них законных {lawful}"
                               + (f": {top}" if top else ""))
    out.append(_item("Т5", "отказы мозга", t5))

    def t6():
        from . import directives
        act = directives.get(eng).active(now)
        dead = [d["id"] for d in act if not d.get("until")]
        return not dead, f"директив {len(act)}" + (f", без срока: {', '.join(dead[:5])}" if dead else ", у всех срок")
    out.append(_item("Т6", "паузы и директивы", t6))

    def t7():
        bl = sorted(getattr(eng, "_reflow_prev", None) or [])
        return True, ("перелив: доли " + ", ".join(bl) + " отданы работающим") if bl else "заблокированных стратегий нет"
    out.append(_item("Т7", "перелив долей", t7))

    def t8():
        m = _json(sd / "mirror_bybit.json")
        if not m:
            return None, "зеркала Bybit нет"
        un = m.get("unprotected") or []
        return not un, f"Bybit: позиций {m.get('positions', 0)}, стопов {m.get('stops', 0)}" + (
            f", БЕЗ СТОПА: {', '.join(map(str, un[:6]))}" if un else "")
    out.append(_item("Т8", "стопы у биржи", t8))

    def t9():
        m = _json(sd / "mirror_bybit.json") or {}
        e, q = int(m.get("errors", 0) or 0), int(m.get("queue", 0) or 0)
        return e == 0 and q == 0 and m.get("connected", True), f"ошибок отправки {e}, очередь {q}" + (
            f", последняя: {m.get('last_error')}"[:160] if m.get("last_error") else "")
    out.append(_item("Т9", "связь с биржей", t9))

    def t10():
        from . import alertq
        late = alertq.overdue(alertq.load(sd), now, 1.0)
        return not late, f"тревог без ответа >1 ч: {len(late)}" + (
            " (" + ", ".join(r["id"] for r in late[:6]) + ")" if late else "")
    out.append(_item("Т10", "тревоги", t10))

    def t11():
        hd = sd / "heads.json"
        a = (now - hd.stat().st_mtime) / 3600 if hd.exists() else None
        return (a is not None and a <= 2), ("отчёт начальников " + (f"{a:.1f} ч назад" if a is not None else "не найден"))
    out.append(_item("Т11", "связи отделов", t11))

    def t12():
        tj = _json(sd / "think.json") or {}
        s, b = float(tj.get("spent", 0)), float(tj.get("budget") or os.getenv("THINK_BUDGET_USD", "10"))
        return s <= 0.9 * b, f"ИИ за сутки ${s:.2f} из ${b:.0f}"
    out.append(_item("Т12", "расход ИИ", t12))

    def t13():
        ck = _json(sd / "checkup.json") or {}
        lib = next((c for c in ck.get("checks", []) if c.get("name", "").startswith("библиотека")), None)
        if not lib:
            return None, "проверки библиотеки нет"
        return bool(lib.get("ok")), "библиотека данных: " + str(lib.get("detail", ""))[:160]
    out.append(_item("Т13", "файлы и память", t13))

    def t14():
        ck = _json(sd / "checkup.json") or {}
        t = ck.get("time_utc")
        if not t:
            return None, "чекапа сервера нет"
        a = (now - datetime.fromisoformat(t).timestamp()) / 60
        return a <= 75, f"чекап сервера {a:.0f} мин назад (≤75)"
    out.append(_item("Т14", "расписания", t14))
    return out


def text(rows: list[dict], now: float, center_ago_min: float | None, silent: bool) -> str:
    red = [r for r in rows if r["ok"] is False]
    ok = sum(1 for r in rows if r["ok"])
    ts = datetime.fromtimestamp(now, timezone.utc).strftime("%H:%M UTC")
    head = ("🤖 Обход мозга вместо Центра" if silent else "🤖 Обход мозга (контроль)") + f" · У1 · {ts}"
    if center_ago_min is not None:
        head += f" · Центр молчит {center_ago_min:.0f} мин" if silent else f" · Центр был {center_ago_min:.0f} мин назад"
    lines = [head, f"Зелёных {ok} из {len(rows)}, красных {len(red)}."]
    order = red + [r for r in rows if r["ok"] is not False]
    for r in order:
        mark = "🔴" if r["ok"] is False else ("⚪" if r["ok"] is None else "✅")
        lines.append(f"{mark} {r['code']} {r['name']}: {r['detail']}")
    lines.append("Т15–Т17 (реестр проблем, план исполнения, балл) ведёт Центр — проверит по возвращении.")
    return "\n".join(lines)


def step(state_dir: Path, eng, now: float | None = None) -> str | None:
    """Раз в AUTOCHECK_EVERY_MIN минут: снимок У1 в файлы; текст для группы — только когда Центр молчит."""
    now = now or time.time()
    if not _on() or eng is None or hasattr(eng, "arena_names"):
        return None
    sd = Path(state_dir)
    prev = _json(sd / FILE_JSON) or {}
    if now - float(prev.get("t", 0)) < every_s():
        return None
    rows = items(sd, eng, now)
    last = center_last_pass(sd)
    ago = (now - last) / 60 if last else None
    silent = ago is None or ago * 60 > silent_s()
    txt = text(rows, now, ago, silent)
    sd.mkdir(parents=True, exist_ok=True)
    (sd / FILE_JSON).write_text(json.dumps({"t": now, "silent": silent, "center_ago_min": ago, "items": rows},
                                           ensure_ascii=False))
    (sd / FILE_MD).write_text(txt + "\n")
    return txt if silent else None
