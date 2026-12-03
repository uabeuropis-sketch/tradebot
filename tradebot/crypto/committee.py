"""Комитет по капиталу (01.12.2026, регламент Mercury по образцу фондов, Д-55). С 03.12 (ускорение сроков, «да»
Станислава): КАЖДЫЙ ДЕНЬ УТРОМ в 7:00 NY (12:00 UTC), перед брифингом 7:52 и открытием акций 9:30, по вчерашнему дню и
скользящим 7 дням: как утреннее совещание фонда — не объяснять вчера, а выставить план на сегодня (Станислав 03.12).

В мультистратегийном фонде раз в неделю собирается комитет: по каждой команде (капсуле) — итог недели, живые
показатели, нарушения лимитов, и решение: добавить капитал, урезать, выключить, повысить по лестнице. Решение
записывается протоколом. У нас распределитель (allocator.py) и платформа (pods.py) считали доли каждый час, но
никто раз в неделю не смотрел на всё сразу и не записывал решения.

Воскресенье 19:00 Минск (16:00 UTC): протокол <state_dir>/committee/ГГГГ-ММ-ДД.md и короткая сводка в Telegram.
По каждому боту основного счёта и арены:
  неделя $ и %, дни и сделки, уверенность t, просадка, ступень лестницы (allocator.stage), стоп-кран (crane.json),
  доля сделок по своему плану (brain_reports.csv),
  доля на виртуальной платформе (pods.json) — и предложение по правилам ниже. Решения по основному счёту —
  только с «да» Станислава; по арене Центр применяет сам и отвечает в протоколе.
Правила предложения (по порядку, первое совпадение):
  1. выключена стоп-краном (−7,5%)            → разбор инцидента; включать, только если причина найдена;
  2. стратегия сломалась (allocator.broken)    → снять (вес 0);
  3. неделя в минусе и t < 0 при ≥ 7 днях      → вес вдвое на неделю;
  4. заслужила ступень выше текущей            → повысить (основной — по «да»);
  5. иначе                                     → без изменений.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import allocator

HOUR_UTC = 12          # 7:00 NY — утреннее совещание перед торговым днём, вместе с советом модели
WEEKDAY = None         # каждый день (до 03.12 — воскресенье)


def _load(p: Path) -> dict:
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return {}


def due(now: float, folder: Path) -> bool:
    d = datetime.fromtimestamp(now, timezone.utc)
    if (WEEKDAY is not None and d.weekday() != WEEKDAY) or d.hour < HOUR_UTC:
        return False
    return not (Path(folder) / "committee" / f"{d:%Y-%m-%d}.md").exists()


def plan_share(folder: Path, since: str) -> dict:
    """Доля сделок, которые шли по своему плану (pilot.py → brain_reports.csv): сработавшее условие плана исполнено,
    а не «в тени». Как сверка «тезис до — итог после» у фондов. {бот: (по плану, всего)}."""
    import csv
    out: dict = {}
    try:
        with (Path(folder) / "brain_reports.csv").open(newline="") as f:
            for r in csv.DictReader(f):
                if (r.get("time_utc") or "") < since:
                    continue
                ok = "в тени" not in (r.get("decisions") or "")
                a, n = out.get(r.get("bot", "?"), (0, 0))
                out[r.get("bot", "?")] = (a + ok, n + 1)
    except OSError:
        pass
    return out


ARENA_MIN_TRADES = 30


def week_mtm(folder: Path, since: str) -> dict:
    """Неделя бота С ОТКРЫТЫМИ позициями (книга прибыли pnl_book.csv: сделки + переоценка − комиссии ± фандинг).
    Чекап 01.12: лесенки и DCA «выигрывают» 100% закрытых сделок, а минусы держат открытыми — честно только так."""
    import csv
    out: dict = {}
    try:
        with (Path(folder) / "pnl_book.csv").open(newline="") as f:
            for r in csv.DictReader(f):
                if (r.get("day") or "") > since:
                    out[r["bot"]] = out.get(r["bot"], 0.0) + float(r.get("pnl") or 0)
    except (OSError, ValueError):
        pass
    return out


def review_book(folder: Path, book: str, now: float, live: dict | None = None) -> list[dict]:
    """live — честная мерка рукавов (honest.py, А-5): {бот: закрыто/открыто/с открытыми}. С ней t, просадка и
    ступень считаются С ОТКРЫТЫМИ позициями (allocator.stats open_usd) — минус в открытых больше не прячется."""
    from . import honest
    folder = Path(folder)
    if live is None:
        live = honest.state_book(folder, honest.prices_for(folder) if book == "основной" else None)
    last = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    week0 = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    j = folder / "journal.csv"
    days, closes = allocator.daily_pnl(j) if j.exists() else ({}, {})
    if book == "основной":                       # Mercury 2.0: результат основного — только эпоха v2 (epoch.py)
        from . import epoch
        d0 = epoch.main_since_iso()[:10]
        days = {b: {d: v for d, v in dm.items() if d >= d0} for b, dm in days.items()}
    crane = _load(folder / "crane.json")
    pods = _load(folder / "pods.json")
    w = pods.get("weights") or {}
    plan = plan_share(folder, week0)
    mtm = week_mtm(folder, week0)
    ctrl = mtm.get("coin")
    out = []
    for b in sorted(set(days) | set(crane.get("level") or {})):
        dm = days.get(b, {})
        hr = live.get(b) or {}
        ou = float(hr.get("open", 0.0)) - float(hr.get("funding", 0.0))   # открытые минус фандинг (в журнале их нет)
        st = allocator.stats(dm, closes.get(b, []), last, open_usd=ou) if dm else {"days": 0, "trades": 0}
        st["trades"] = len(closes.get(b, []))
        wk = sum(v for d, v in dm.items() if d > week0)
        lvl = int((crane.get("level") or {}).get(b, 0))
        cur = 3 if book == "основной" else 1
        stg, miss = allocator.stage(st, cur) if st.get("days") else (cur, ["нет живых дней"])
        brk = allocator.broken(st) if st.get("days") else ""
        if hr.get("hides") and st.get("trades", 0) >= ARENA_MIN_TRADES:
            dec = (f"вес вдвое: {hr['hides']} — по закрытым сделкам выглядит хорошо, по переоценке нет (А-5)"
                   + (" (основной — по «да» Станислава)" if book == "основной" else ""))
        elif lvl == 2:
            dec = "выключена стоп-краном: разбор инцидента, включать только если причина найдена"
        elif brk:
            dec = f"снять (вес 0): {brk}"
        elif wk < 0 and st.get("t", 0) < 0 and st.get("days", 0) >= 7:
            dec = "вес вдвое на неделю: неделя в минусе и живая уверенность отрицательная"
        elif (book == "арена" and b != "coin" and not b.startswith("coin_") and ctrl is not None and b in mtm
              and st["trades"] >= ARENA_MIN_TRADES and mtm[b] < ctrl):
            dec = (f"снять с арены: {st['trades']} сделок, неделя с открытыми {mtm[b]:+,.0f}$ хуже монетки "
                   f"{ctrl:+,.0f}$ — места на арене под новые идеи (как фонды режут хвост команд)")
        elif stg > cur:
            dec = f"повысить до ступени «{allocator.STAGES[stg]}»" + (" (по «да» Станислава)" if book == "основной" else "")
        else:
            dec = "без изменений" + (f"; до следующей ступени: {', '.join(miss[:2])}" if miss else "")
        out.append({"book": book, "bot": b, "week_usd": wk, "days": st.get("days", 0), "trades": st["trades"],
                    "t": st.get("t", 0.0), "dd": st.get("dd", 0.0), "stage": allocator.STAGES.get(stg, stg),
                    "crane": ("выключена" if lvl == 2 else "вдвое" if lvl == 1 else "норма"),
                    "pod_w": w.get(b), "decision": dec, "mtm": mtm.get(b),
                    "closed_all": hr.get("closed"), "total_all": hr.get("total"), "hides": hr.get("hides", ""),
                    "plan": (f"{plan[b][0] / plan[b][1]:.0%} из {plan[b][1]}" if plan.get(b) else "—")})
    return out


def meeting(state_dir: Path, now: float, eng=None) -> tuple[Path, str]:
    from . import honest
    sd = Path(state_dir)
    live_main = (honest.book(eng.account.sleeves, getattr(eng, "prices", {}) or {})
                 if eng is not None and getattr(eng, "account", None) is not None else None)
    rows = review_book(sd, "основной", now, live_main) + review_book(sd / "arena", "арена", now)
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    lines = [f"# Комитет по капиталу — {day} (скользящие 7 дней)", "",
             "Решения по основному счёту — только с «да» Станислава. По арене Центр применяет сам и отвечает ниже.", "",
             "Мерка (А-5): «С открытыми» = закрытые сделки − комиссии − фандинг + переоценка открытых позиций. t, просадка "
             "и ступень — тоже с открытыми. «Прячет минус» = закрытые в плюсе, а с открытыми в минусе.", "",
             "| Счёт | Бот | Неделя $ (закрытые) | Неделя с открытыми $ | Всё время: закрыто $ | Всё время: с открытыми $ | Дней | Сделок | t | Просадка | Ступень | Стоп-кран | Доля платформы | По плану | Предложение |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        pw = f"{r['pod_w']:.0%}" if isinstance(r["pod_w"], (int, float)) else "—"
        mt = f"{r['mtm']:+,.0f}" if isinstance(r.get("mtm"), (int, float)) else "—"
        ca = f"{r['closed_all']:+,.0f}" if isinstance(r.get("closed_all"), (int, float)) else "—"
        ta = (f"{r['total_all']:+,.0f}" + (" ⚠️" if r.get("hides") else "")) if isinstance(r.get("total_all"), (int, float)) else "—"
        lines.append(f"| {r['book']} | {r['bot']} | {r['week_usd']:+,.0f} | {mt} | {ca} | {ta} | {r['days']} | {r['trades']} | {r['t']:.1f} | "
                     f"{r['dd']:.0%} | {r['stage']} | {r['crane']} | {pw} | {r['plan']} | {r['decision']} |")
    from . import utilization                    # Mercury 2.0: доля капитала в работе (молчаливые противоречия)
    lines += ["", "## Капитал в работе", "", utilization.line(sd, "основной"), utilization.line(sd / "arena", "арена")]
    pipe_txt = ""
    try:                                         # А-1: конвейер арена → учебный кошелёк → ядро, каждое утро
        from . import pipeline
        _st, pl = pipeline.run(sd, now, eng)
        lines += [""] + pl
        pipe_txt = "; ".join(x.lstrip("• ").replace("**", "") for x in (_st.get("last") or []))[:400]
    except Exception as ex:  # noqa: BLE001 — конвейер не должен ломать комитет
        lines += ["", f"## Конвейер: ошибка {type(ex).__name__}: {ex}"]
    try:
        honest.write(sd, now, live_main)
    except Exception:  # noqa: BLE001
        pass
    lines += ["", "## Ответ Центра", "", "(Центр дописывает решения и что применено)", ""]
    p = sd / "committee" / f"{day}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    act = [r for r in rows if not r["decision"].startswith("без изменений")]
    best = sorted(rows, key=lambda r: -r["week_usd"])[:3]
    worst = sorted(rows, key=lambda r: r["week_usd"])[:3]
    txt = [f"🧭 Комитет по капиталу ({day}, 7 дней): ботов {len(rows)}, предложений {len(act)}"]
    if best:
        txt.append("Лучшие недели: " + ", ".join(f"{r['bot']} {r['week_usd']:+,.0f}$" for r in best))
    if worst:
        txt.append("Худшие недели: " + ", ".join(f"{r['bot']} {r['week_usd']:+,.0f}$" for r in worst))
    txt += [f"• {r['book']} · {r['bot']}: {r['decision']}" for r in act[:10]]
    if pipe_txt:
        txt.append("🏭 Конвейер: " + pipe_txt)
    hid = [r["bot"] for r in rows if r.get("hides")]
    if hid:
        txt.append("⚖️ Прячут минус в открытых: " + ", ".join(hid[:8]))
    txt.append(f"Протокол: committee/{day}.md. Решения по основному — по «да» Станислава.")
    return p, "\n".join(txt)
