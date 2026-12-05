"""Вечерний «Разбор дня» для Telegram-группы (02.12.2026, решение Станислава).

Раньше в группу шла каждая сделка, дневная карточка, разбор журнала, цена ошибок, договорённости, ревизия, обучение,
совет, табель отделов (каждое — отдельным сообщением) и в 21:30 Минск дневник. Теперь всё это — ОДНО вечернее сообщение
(EVENING/DIARY_TIME_UTC, 18:30 UTC = 21:30 Минск) плюс файлы дневника (CSV с метками, страница, кривая):

  1. Итог дня и темп к цели (из дневника трейдера, diary.build).
  2. Сделки по полочкам: сколько в плюс и в минус, по стратегиям, на что открывались (стратегия, сторона, решение мозга),
     чем закрывались (цель, стоп, разворот, мозг…) — по меткам tags.py.
  3. Убыточные — почему: разбор причин мозгом (inquest): отдел, обрыв, «надо было».
  4. Что показали тени: веер вариантов на каждый вход, виртуальные сделки по отказам мозга, двойник v1.
  5. Ревизия отделов: сводка начальников (кто в норме, кто ниже, кто просит Центр).
  6. Чем живёт архив дня и что дальше: план на завтра, исправления, обучение и оценку каждого отдела пишет Claude
     следующим сообщением (вечерний обход Центра, outbox/…-plan.md).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLAN_NOTE = ("🗓 План на завтра (стратегия, что чиним, что меняем, чему учим) и ревизию каждого отдела — чем доволен, "
             "чем нет, что настроить — Claude пришлёт следующим сообщением после вечернего обхода (≈ 22:00 Минск).")


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _cut(s: str, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def trades_block(state_dir: Path, since: datetime) -> str:
    """Сделки дня по меткам: плюс/минус, стратегии, на что открывались, чем закрывались."""
    from . import tags
    rows = tags.load(state_dir, since)
    if not rows:
        return "Сделки по полочкам: за сутки сделок не было."
    closes = [r for r in rows if r.get("action") in ("закрыта", "частично закрыта")]
    opens = [r for r in rows if r not in closes]
    res = [_f(r.get("result_usd")) for r in closes]
    plus = [x for x in res if x > 0]
    minus = [x for x in res if x < 0]
    out = ["Сделки по полочкам",
           f"• Входов и доборов {len(opens)}, закрытий {len(closes)}: в плюс {len(plus)} ({sum(plus):+.2f}$), "
           f"в минус {len(minus)} ({sum(minus):+.2f}$), итог {sum(res):+.2f}$."]
    fam: dict[str, list] = {}
    for r in closes:
        fam.setdefault(r["_tags"].get("стратегия", "?"), []).append(_f(r.get("result_usd")))
    if fam:
        out.append("• По стратегиям: " + "; ".join(
            f"{k} {sum(v):+.2f}$ ({sum(1 for x in v if x > 0)}+/{sum(1 for x in v if x < 0)}−)"
            for k, v in sorted(fam.items(), key=lambda kv: sum(kv[1]))))
    why_in = Counter((r["_tags"].get("стратегия"), r["_tags"].get("сторона"), r["_tags"].get("вердикт", "без решения"))
                     for r in opens)
    if why_in:
        out.append("• На что открывались: " + "; ".join(f"{a} {b} — мозг «{c}» ×{n}" for (a, b, c), n in why_in.most_common(5)))
    reg = Counter(r["_tags"].get("режим") for r in opens if r["_tags"].get("режим"))
    if reg:
        out.append("• В каком рынке входили: " + ", ".join(f"{k} ×{n}" for k, n in reg.most_common(4)))
    ex: dict[str, list] = {}
    for r in closes:
        ex.setdefault(r["_tags"].get("выход", "?"), []).append(_f(r.get("result_usd")))
    if ex:
        out.append("• Как закрывались: " + "; ".join(f"{k} ×{len(v)} ({sum(v):+.2f}$)"
                                                    for k, v in sorted(ex.items(), key=lambda kv: -len(kv[1]))[:6]))
    rules = Counter(r["_tags"].get("правило") for r in opens if r["_tags"].get("правило"))
    if rules:
        out.append("• Мозг урезал или вёл по правилу: " + ", ".join(f"{k} ×{n}" for k, n in rules.most_common(4)))
    out.append("• Любую выборку: /find сетка минус сегодня, /find похожие на №…, все метки: /find метки")
    return "\n".join(out)


def losses_block(state_dir: Path, since_iso: str, limit: int = 5) -> str:
    try:
        from . import inquest, tradedb
        rows = [r for r in inquest.load(tradedb.folder(state_dir)) if (r.get("close_utc") or "") >= since_iso]
    except Exception as e:  # noqa: BLE001 — разбор не должен ронять вечерний отчёт
        print(f"evening inquest error: {type(e).__name__}: {e}", flush=True)
        return ""
    neg = sorted([r for r in rows if _f(r.get("pnl")) < 0], key=lambda r: _f(r.get("pnl")))
    if not neg:
        return "Убыточные — почему: убыточных закрытий за сутки нет."
    out = [f"Убыточные — почему ({len(neg)} шт., разбор мозга по каждой)"]
    out += ["• " + _cut(inquest.line(r), 260) for r in neg[:limit]]
    if len(neg) > limit:
        out.append(f"• … ещё {len(neg) - limit}: /inquest")
    ch = sum(1 for r in neg if r.get("chance") == "да")
    out.append(f"• Шанс на плюс был у {ch} из {len(neg)}; можно было спасти "
               f"{sum(_f(r.get('gain_usd')) for r in neg if r.get('cause') != 'размер'):,.2f}$.")
    return "\n".join(out)


def shadows_block(eng, now: float) -> str:
    out = []
    try:
        fb = eng._fan_block().strip()
        if fb:
            out.append(fb)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import virtual
        out.append(virtual.text(virtual.load(eng.cfg.state_dir), " (основной)"))
        try:
            from . import rulebook
            rb = rulebook.text(eng.cfg.state_dir)
            if rb:
                out.append(rb)
            from . import remedy                 # 05.12 цикл исправления: «ошибка → правка → результат»
            rm = remedy.text(eng.cfg.state_dir)
            if rm:
                out.append(rm)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    if not out:
        return ""
    return "Что показали тени\n" + _cut("\n".join(out), 1500)


def heads_block(eng, now: float) -> str:
    try:
        from . import heads
        rep = heads.build(eng.cfg.state_dir, eng, now)
        return "Отделы: ревизия дня\n" + _cut(heads.text(rep), 2200)
    except Exception as e:  # noqa: BLE001
        print(f"evening heads error: {type(e).__name__}: {e}", flush=True)
        return ""


def archive_block(state_dir: Path, now: float) -> str:
    from . import feed
    k = feed.kinds_today(state_dir, datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d"))
    if not k:
        return ""
    return ("Архив дня (в группу не слал, Claude берёт в вечерний обход): "
            + ", ".join(f"{a} ×{n}" for a, n in sorted(k.items(), key=lambda kv: -kv[1])[:10]) + ".")


def _events_line(sd: Path) -> str:
    """04.12: итог капсулы событий Kalshi — только файл events.json (служба отдельная, тревог нет)."""
    try:
        from tradebot.predict.desk import evening_text
        return evening_text(sd)
    except Exception:  # noqa: BLE001
        return ""


def build(eng, now: float | None = None) -> tuple[str, list[dict], list[dict]]:
    """Текст «Разбора дня» и строки сделок (для CSV), как diary.build."""
    from . import diary
    now = now or datetime.now(timezone.utc).timestamp()
    now_dt = datetime.fromtimestamp(now, timezone.utc)
    since = now_dt - timedelta(days=1)
    body, rows, st = diary.build(eng, now)
    body = body.replace("📔 Дневник трейдера ·", "📒 Разбор дня ·", 1)
    body = body.split("\nВсе сделки дня с обоснованием входа")[0].rstrip()
    sd = Path(eng.cfg.state_dir)
    parts = [body, trades_block(sd, since), losses_block(sd, since.isoformat(timespec="seconds")),
             shadows_block(eng, now), heads_block(eng, now), archive_block(sd, now), _events_line(sd),
             "Файлы ниже: все сделки дня с метками и обоснованием (CSV), страница дневника, кривая за 30 дней. "
             "Сделки по одной — в журнале: /diary, /find, /export 5 и кабинет TradersDiaries.", PLAN_NOTE]
    return "\n\n".join(p for p in parts if p), rows, st
