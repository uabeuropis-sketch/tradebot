"""Начальники отделов (01.12.2026, Станислав: «сотрудники собирают информацию и докладывают начальнику отдела,
а начальник уже в лице отдела доносит репорт тебе; информация структурирована по каналам и приходит в правильном
виде»).

Иерархия: сотрудники (модули отдела из штатного расписания staff.ROSTER) → начальник отдела (эта сводка) →
Центр (Claude) и мозг. Начальник не пересылает сырые данные: он сводит в один отчёт четыре вещи —
  1. состояние: ✅ норма / ⚠️ ниже нормы / 🔴 простой, падение или провал чекапа;
  2. показатели отдела (табель роста growth.csv) с трендом;
  3. главное за сутки — 1–3 цифры, ради которых отдел существует;
  4. просьбу к Центру, если она есть (что сломано и что делать — из устава отдела).
Сводка всех начальников — heads.json раз в час (полка «Экзамены и табели») и утром одним сообщением в Telegram
(«утренний итог», 8:00 Минск), по команде /heads — в любой момент. Мозг читает только эти сводки и справки advisor,
Центр при конфликте идёт в сырые данные по номеру (/case, library.lookup).
"""
from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import growth, staff

ALIAS = {"Экзамен": "Экзаменационная комиссия", "Штат": None}   # имя в табеле → отдел в штатном расписании
OWNER_OF_CHECK = {"мозг": "Мозг", "плечо": "Риск-офис", "встречных": "Отдел режима рынка",
                  "надзор": "Дежурная часть", "библиотека": "Отдел данных",
                  "пересчитаны": "Разборы сделок", "тревоги": "Дежурная часть",
                  "договорённости": "Дежурная часть"}


def _rows(p: Path) -> list[dict]:
    try:
        with p.open(newline="", errors="replace") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _since(now: float, h: int = 24) -> str:
    return (datetime.fromtimestamp(now, timezone.utc) - timedelta(hours=h)).isoformat(timespec="seconds")


# ---------- «главное за сутки» каждого отдела: только обработанные цифры ----------
def _brain(sd: Path, now: float, eng) -> list[str]:
    out = []
    for name, d in (("осн.", sd), ("арена", sd / "arena")):
        c, since = {}, _since(now)
        try:                          # 03.12: построчно — decisions.csv арены 40+ МБ, список словарей не держим
            with (d / "decisions.csv").open(newline="", errors="replace") as fh:
                for r in csv.DictReader(fh):
                    if (r.get("time_utc") or "") >= since:
                        c[r.get("verdict", "")] = c.get(r.get("verdict", ""), 0) + 1
        except OSError:
            pass
        if c:
            out.append(f"{name}: " + ", ".join(f"{k} {v}" for k, v in sorted(c.items(), key=lambda x: -x[1])[:4]))
    return out or ["заявок за сутки не было"]


def _regime(sd: Path, now: float, eng) -> list[str]:
    out = []
    desk = getattr(eng, "desk", None) if eng is not None else None
    if desk is not None and hasattr(desk, "text"):
        out.append(desk.text())
    if eng is not None and getattr(eng, "mkt", None):
        out.append(f"рынок: {eng.mkt}" + (f" ({eng.mkt_why})" if getattr(eng, "mkt_why", "") else ""))
    return out or ["рынок не повернул (быстрая ступень не включена)"]


def _risk(sd: Path, now: float, eng) -> list[str]:
    rows = [r for r in _rows(sd / "risk.csv") if r.get("book") == "основной"]
    if not rows:
        return []
    r = rows[-1]
    try:
        return [f"плечо {float(r['gross_x']):.2f}x, перекос {float(r['net_pct']):+.0%}, "
                f"стресс BTC −10% → {float(r['stress_down_pct']):+.1%} счёта"]
    except (KeyError, ValueError):
        return []


def _learning(sd: Path, now: float, eng) -> list[str]:
    out = []
    for name, d in (("осн.", sd), ("арена", sd / "arena")):
        rows = [r for r in _rows(d / "tradedb" / "index.csv") if (r.get("close_utc") or "") >= _since(now)]
        if rows:
            win = sum(1 for r in rows if float(r.get("pnl") or 0) > 0) / len(rows)
            out.append(f"{name}: закрыто {len(rows)}, в плюс {win:.0%}")
    return out or ["закрытых сделок за сутки нет"]


def _analysts(sd: Path, now: float, eng) -> list[str]:
    n = sum(1 for d in (sd, sd / "arena") for r in _rows(d / "tradedb" / "reviews.csv")
            if (r.get("close_utc") or "") >= _since(now))
    return [f"разобрано сделок за сутки: {n}"]


def _postmortem(sd: Path, now: float, eng) -> list[str]:
    n = sum(1 for d in (sd, sd / "arena") for r in _rows(d / "tradedb" / "lessons.csv")
            if (r.get("close_utc") or "") >= _since(now))
    return [f"уроков за сутки: {n}"]


def _lab(sd: Path, now: float, eng) -> list[str]:
    c = _json(sd / "arena" / "lab" / "candidates.json")
    if not isinstance(c, (dict, list)):
        return []
    items = c.get("candidates", c) if isinstance(c, dict) else c
    return [f"кандидатов за ночь: {len(items) if hasattr(items, '__len__') else '?'}"]


def _exam(sd: Path, now: float, eng) -> list[str]:
    e = _json(sd / "arena" / "exam" / "latest.json")
    return [f"последний экзамен: {e.get('day') or e.get('time_utc', '')[:10]}"] if isinstance(e, dict) else ["экзамена ещё не было"]


def _ops(sd: Path, now: float, eng) -> list[str]:
    c = _json(sd / "checkup.json")
    if not isinstance(c, dict):
        return []
    bad = [x["name"] for x in c.get("checks", []) if not x.get("ok") and not x.get("soft")]
    return ["чекап: всё сходится" if not bad else "чекап: не сходится — " + "; ".join(bad)]


def _execution(sd: Path, now: float, eng) -> list[str]:
    ex = _json(sd / "execution.json") or {}
    out = []
    for name, v in ex.items():
        if v.get("fills") and v.get("fee_rate") is not None:
            out.append(f"{name}: комиссия {v['fee_rate']:.3%} оборота" +
                       (f", съела {v['fee_share']:.0%} хода" if v.get("fee_share") is not None else ""))
    return out


def _data(sd: Path, now: float, eng) -> list[str]:
    c = _json(sd / "library.json")
    if not isinstance(c, dict):
        return []
    rows = sum(x.get("rows", 0) for v in c.get("shelves", {}).values() for x in v)
    probs = c.get("problems", [])
    bk = sorted((sd.parent / "backups").glob("crypto-*.tar.gz"))
    return [f"полок {len(c.get('shelves', {}))}, файлов {c.get('files', 0)}, строк {rows:,}, замечаний {len(probs)}",
            f"бэкап: {bk[-1].name[7:17]}" if bk else "бэкапа ещё нет"]


def _scout(sd: Path, now: float, eng) -> list[str]:
    """02.12: разведка молчала целый день — в сводке не было ни строки. Теперь: карта пула (каждый час) и дневной отчёт."""
    out = []
    pool = _json(sd / "scout" / "pool.json")
    if isinstance(pool, dict) and pool.get("rows"):
        from . import scout
        age = (now - float(pool.get("t") or 0)) / 3600
        out.append(scout.pool_text(pool["rows"], 5) + (f" (карта {age:.0f} ч назад — устарела)" if age > 2 else ""))
    else:
        out.append("карты пула нет — разведка не работает")
    last = _json(sd / "scout" / "last.json")
    if isinstance(last, dict):
        out.append(f"дневной отчёт {last.get('day')}: сомнений {last.get('doubts', 0)}, гипотез {last.get('hypotheses', 0)}, "
                   f"на арену {', '.join(last.get('arena_added') or []) or 'никого'}"
                   + ("" if last.get("market_ok") else "; внешний рынок (Hyperliquid) не ответил"))
    return out


FACTS = {"Отдел разведки": _scout, "Отдел данных": _data, "Мозг": _brain, "Отдел режима рынка": _regime, "Риск-офис": _risk, "Центр обучения": _learning,
         "Отделы-аналитики": _analysts, "Разборы сделок": _postmortem, "Отдел развития": _lab,
         "Экзаменационная комиссия": _exam, "Дежурная часть": _ops, "Отдел исполнения": _execution}


def _latest_growth(sd: Path) -> list[dict]:
    rows = _rows(sd / "growth.csv")
    if not rows:
        return []
    day = max(r["day"] for r in rows)
    return growth.assess(rows, day)


def build(state_dir: Path, eng=None, now: float | None = None) -> list[dict]:
    """Отчёт каждого начальника отдела."""
    now = now or time.time()
    sd = Path(state_dir)
    rc = {r["dept"]: r for r in staff.roll_call(sd, now)}
    kpis: dict[str, list[dict]] = {}
    for e in _latest_growth(sd):
        dept = ALIAS.get(e["dept"], e["dept"])
        if dept:
            kpis.setdefault(dept, []).append(e)
    ck = _json(sd / "checkup.json") or {}
    failed: dict[str, list[str]] = {}
    for c in ck.get("checks", []):
        if not c.get("ok") and not c.get("soft"):
            for word, dept in OWNER_OF_CHECK.items():
                if word in c["name"]:
                    failed.setdefault(dept, []).append(f"{c['name']}: {c['detail']}")
    out = []
    for dept, who, methods, duties, report in staff.ROSTER:
        r = rc.get(dept, {"done": [], "missed": [], "vacancies": []})
        ks = kpis.get(dept, [])
        try:
            facts = FACTS.get(dept, lambda *a: [])(sd, now, eng)
        except Exception as ex:  # noqa: BLE001 — сводка одного отдела не валит остальные
            facts = [f"сводка не собралась: {type(ex).__name__}"]
        red = bool(r["missed"]) or any(k["alarm"] for k in ks) or dept in failed
        amber = any(k["below"] for k in ks)
        ask = []
        if r["missed"]:
            ask.append("не выполнено: " + "; ".join(r["missed"]))
        ask += failed.get(dept, [])
        for k in ks:
            if k["alarm"]:
                ask.append(f"{k['metric']} {k['trend']} — " + growth.CHARTER.get(
                    "Экзамен" if dept == "Экзаменационная комиссия" else dept, ("", "разобрать"))[1])
        out.append({"dept": dept, "head": who, "status": "🔴" if red else "⚠️" if amber else "✅",
                    "staff": len(methods) - len(r["vacancies"]), "vacancies": r["vacancies"],
                    "duties_done": len(r["done"]), "duties_total": len(r["done"]) + len(r["missed"]),
                    "kpi": [{"metric": k["metric"], "value": k["value"], "trend": k["trend"], "target": k["target"]}
                            for k in ks],
                    "facts": facts, "ask": ask})
    return out


def save(state_dir: Path, rep: list[dict], now: float | None = None) -> None:
    now = now or time.time()
    try:
        (Path(state_dir) / "heads.json").write_text(json.dumps(
            {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), "depts": rep},
            ensure_ascii=False, indent=1))
    except OSError as e:
        print(f"heads.json write failed: {e}", flush=True)


def text(rep: list[dict]) -> str:
    red = sum(1 for d in rep if d["status"] == "🔴")
    amber = sum(1 for d in rep if d["status"] == "⚠️")
    lines = [f"🏛 Сводка начальников отделов: {len(rep) - red - amber} в норме, {amber} ниже нормы, {red} просят Центр"]
    for d in rep:
        tr = {"растёт": "↑", "падает": "↓", "стоит": "→", "новая": "•"}
        kp = "; ".join(f"{k['metric']} {growth._fmt(k['value'], k['metric'])}{tr.get(k['trend'], '')}" for k in d["kpi"])
        s = f"{d['status']} {d['dept']} (сотрудников {d['staff']}"
        s += f", вакансий {len(d['vacancies'])}" if d["vacancies"] else ""
        s += f", обязанности {d['duties_done']}/{d['duties_total']})"
        if d["facts"]:
            s += ": " + "; ".join(d["facts"])
        if kp:
            s += f"\n   показатели: {kp}"
        if d["ask"]:
            s += "\n   просит Центр: " + " | ".join(d["ask"])
        lines.append(s)
    return "\n".join(lines)


def due(state_dir: Path, now: float) -> bool:
    """Утренняя сводка — раз в сутки, даже если сервер за день перезапускался (обновления каждые 10 минут)."""
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    p = Path(state_dir) / "heads_sent.txt"
    try:
        if p.read_text().strip() == day:
            return False
    except OSError:
        pass
    try:
        p.write_text(day)
    except OSError:
        return False
    return True
