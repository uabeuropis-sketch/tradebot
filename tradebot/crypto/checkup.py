"""Ежечасный чекап согласованности — перестраховка после изменений (01.12.2026, Станислав: «создай механизмы
перестраховки: посмотри, как всё работает, проверь, перенастрой, делай чекапы»).

Новые части модели вливаются часто, и каждая может тихо поссориться с другой. Крупные фонды на это ставят
«контроль изменений»: каждое изменение — с проверкой инвариантов после выкатки и быстрым откатом. У нас:
  1. Самообновление сервера уже делает «тесты → установка → проверка → откат» (selfupdate.py).
  2. Контрольные копии «как раньше» живут на арене (orig_*), против них меряется каждое изменение (атрибуция).
  3. ЭТОТ чекап раз в час проверяет, что части не противоречат друг другу на живых данных:
     • каждый вход прошёл через мозг (у исполнения есть решение мозга);
     • валовое плечо основного счёта не выше потолка 4x;
     • в основном портфеле нет встречных позиций разных ботов по одной монете (платим комиссии за ноль);
     • библиотека данных цела: файлы читаются, метки на месте, номера не задваиваются;
     • надзор Центра и риск-офис живы (их отчёты свежие);
     • ревизия всех сделок за сутки (audit.py) свежая и без расхождений с независимым пересчётом;
     • учебные тревоги (drills.py): каждый отдел, увидев сигнал, реально сделал своё действие;
     • реестр договорённостей (promises.py): у каждой — живое доказательство на сервере.
     • очередь тревог (alertq.py): каждое тревожное уведомление закрыто Центром за час.
     • опись ботов (roster.py): на основном только v2, копии v2 слушают общий отдел режима, старые — тенями v1.
     Если что-то не так в первые 6 часов после обновления сервера — в вызове Центру прямо сказано «после обновления
     такого-то», чтобы сразу проверить, не оно ли виновато, и при нужде откатить.
Итог — checkup.json (полка «Надзор и дежурство»), провалы — вызовы Центра через надзор (oversight.tick extra).
"""
from __future__ import annotations

import csv
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import alertq, audit, drills, library, promises, roster, validate

LEV_CAP = 4.0
AFTER_UPDATE_H = 6
DEPLOY_MARK = Path.home() / ".tradebot_deployed"


def _rows(p: Path) -> list[dict]:
    try:
        with p.open(newline="", errors="replace") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _age_h(p: Path, now: float) -> float | None:
    try:
        return (now - p.stat().st_mtime) / 3600
    except OSError:
        return None


def check_brain_saw_entries(state_dir: Path, now: float, book: str) -> dict:
    """Каждое открытие и добор за сутки должны нести решение мозга в паспорте сделки."""
    since = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
    rows = [r for r in _rows(Path(state_dir) / "trades.csv")
            if (r.get("time_utc") or "") >= since and r.get("action") in ("открыта", "добор")]
    miss = [r for r in rows if not (r.get("brain") or "").strip()]
    old = [r.get("id", "?") for r in miss if _dust_before_guard(r)]
    bad = [r.get("id", "?") for r in miss if not _dust_before_guard(r)]
    return {"name": f"каждый вход прошёл через мозг ({book})", "ok": not bad, "n": len(rows),
            "detail": f"входов за сутки {len(rows)}" + (f", без решения мозга: {', '.join(bad[:10])}" if bad else "")
            + (f"; пыль до починки #464 (не вход, унаследовано): {', '.join(old[:10])}" if old else "")}


# 04.12 (Центр, Д-6): «пылевые» открытия $0,00 (ноги пар 17:00 UTC) шли мимо мозга — мозг не решает по пустой заявке,
# а бумага её исполняла. Корень закрыт в paper.open (#464, 17:39 UTC): открывающая часть меньше MIN_OPEN_USD не
# исполняется. Записи пыли ДО этой починки — унаследованные (как в ревизии), а любая пыль после — снова красная.
DUST_GUARD_UTC = "2026-12-04T17:39:40+00:00"


def _dust_before_guard(r: dict) -> bool:
    try:
        usd = abs(float(r.get("usd") or 0))
    except ValueError:
        return False
    # только пустая заявка ($0,00) — по ней мозгу нечего решать; вход на $1+ без решения остаётся красным всегда
    return usd < 0.005 and (r.get("time_utc") or "") < DUST_GUARD_UTC


def check_leverage(state_dir: Path) -> dict:
    rows = [r for r in _rows(Path(state_dir) / "risk.csv") if r.get("book") == "основной"]
    if not rows:
        return {"name": "плечо основного счёта ≤ 4x", "ok": True, "n": 0, "detail": "снимков риска ещё нет"}
    g = float(rows[-1].get("gross_x") or 0)
    return {"name": "плечо основного счёта ≤ 4x", "ok": g <= LEV_CAP + 0.05, "n": 1,
            "detail": f"сейчас {g:.2f}x (снимок {rows[-1].get('time_utc', '')[:16]})"}


def check_counter_positions(eng) -> dict:
    """Встречные позиции разных ботов основного портфеля по одной монете: лонг и шорт сразу — двойная комиссия.
    По стратегии v2 сторону задаёт отдел режима рынка, так что встречных быть не должно (кроме сетки в боковике)."""
    sides: dict[str, dict[str, float]] = {}
    for bot, s in eng.account.sleeves.items():
        for coin, p in s.positions.items():
            if p.qty:
                sides.setdefault(coin, {})[bot] = p.qty
    clash = [f"{c}: " + ", ".join(f"{b} {'лонг' if q > 0 else 'шорт'}" for b, q in v.items())
             for c, v in sides.items() if any(q > 0 for q in v.values()) and any(q < 0 for q in v.values())]
    return {"name": "нет встречных позиций в основном портфеле", "ok": not clash, "n": len(sides),
            "detail": "; ".join(clash) if clash else f"монет в позиции {len(sides)}", "soft": True}


def check_utilization(state_dir: Path, now: float) -> dict:
    """02.12 (Станислав: «простой 12 часов — и ты это на ежечасных чекапах не увидел?»): правило «весь депозит
    работает» (01.12). Основной счёт держит в рынке меньше UTIL_MIN капитала дольше UTIL_LOW_H часов — жёсткая
    тревога: вызов Центра с главными причинами отказов мозга за 2 ч; Центр разбирает и чинит в том же обходе.
    На паузе, тормозе и в первый час — мягко: простой там законный."""
    from . import utilization
    name = "весь депозит работает (основной)"
    try:
        u = json.loads((Path(state_dir) / "utilization.json").read_text())
    except (OSError, ValueError):
        return {"name": name, "ok": True, "n": 0, "detail": "снимка загрузки ещё нет", "soft": True}
    g, since = utilization.use_of(u), u.get("low_since")
    what = "риск-бюджета" if u.get("measure") == "risk" else "капитала"
    lim, hours = utilization.util_min(), float(os.getenv("UTIL_LOW_H", "0.25"))
    if not since:
        return {"name": name, "ok": True, "n": 1, "detail": f"в рынке {g:.0%} {what} (норма ≥ {lim:.0%})"}
    low_h = (now - float(since)) / 3600
    why = "; ".join(u.get("why") or []) or "отказов мозга за 2 ч нет — боты сами не просят входов"
    d = (f"в рынке {g:.0%} {what} (норма ≥ {lim:.0%}) уже {low_h:.1f} ч. Главные причины отказов за 2 ч: {why}. "
         f"Центр: найти, какое правило держит депозит, и починить в этом обходе")
    return {"name": name, "ok": low_h < hours, "n": 1, "detail": d, "soft": bool(u.get("paused"))}


def check_alive(state_dir: Path, now: float) -> dict:
    late = []
    for rel, h in (("oversight.json", 0.5), ("risk.csv", 2)):
        a = _age_h(Path(state_dir) / rel, now)
        if a is None or a > h:
            late.append(f"{rel} ({'нет' if a is None else f'{a:.1f} ч'})")
    return {"name": "надзор и риск-офис живы", "ok": not late, "n": 2,
            "detail": "отчёты свежие" if not late else "устарели: " + ", ".join(late)}


def check_library(state_dir: Path, now: float) -> tuple[dict, dict]:
    res = library.integrity(state_dir, now)
    bad = library.serious(res["problems"])
    return ({"name": "библиотека данных цела", "ok": not bad, "n": res["files"],
             "detail": f"файлов {res['files']}" + ("; " + "; ".join(f"{p['file']} ({p['book']}): {p['issue']}"
                                                                    for p in bad[:6]) if bad else "")}, res)


def deploy_info(now: float, mark: Path = DEPLOY_MARK) -> tuple[str, float] | None:
    try:
        return mark.read_text().strip()[:8], (now - mark.stat().st_mtime) / 3600
    except OSError:
        return None


class Checkup:
    EVERY_S = 3600

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.last = 0.0
        self.result: dict = {}

    def run(self, eng, arena=None, now: float | None = None) -> dict:
        now = now or time.time()
        checks = [check_brain_saw_entries(self.state_dir, now, "основной")]
        if arena is not None:
            checks.append(check_brain_saw_entries(arena.cfg.state_dir, now, "арена"))
        lock = getattr(eng, "lock", None)
        if lock is not None:                              # под замком только чтение позиций; файлы читаем без него
            with lock:
                counter = check_counter_positions(eng)
        else:
            counter = check_counter_positions(eng)
        checks += [check_leverage(self.state_dir), counter, check_alive(self.state_dir, now),
                   check_utilization(self.state_dir, now)]
        lib, _ = check_library(self.state_dir, now)
        checks.append(lib)
        checks.append(audit.check_result(self.state_dir, now))    # верно ли считают, а не только «живы ли»
        checks.append(drills.check_result(self.state_dir, now))   # видит — значит действует (учебные тревоги)
        checks.append(validate.check(now))                         # одно изменение правил за раз, проверки вперёд
        checks.append(alertq.check_result(self.state_dir, now))   # каждая тревога в Telegram закрыта Центром за час
        try:                                                       # 03.12 (В-3…В-6): данные как у фондов свежие
            from . import altdata
            if getattr(eng, "insight", None) is not None:
                checks.append(altdata.check(self.state_dir, now))
        except Exception as e:  # noqa: BLE001
            print(f"checkup altdata: {type(e).__name__}: {e}", flush=True)
        try:                                                       # опись: все на новой модели, старые — тенями
            st = getattr(eng, "stocks", None)              # акции на том же каркасе (01.12, docs/MARKETS_RU.md)
            rr = roster.build(eng, arena, stocks=st.roster_rows() if st is not None else None, now=now)
            roster.save(self.state_dir, rr)
            checks.append(roster.check(rr))
        except Exception as e:  # noqa: BLE001
            checks.append({"name": "все боты на правилах новой модели, старые — только тенями", "ok": False, "n": 0,
                           "detail": f"опись не собралась: {type(e).__name__}: {e}"})
        try:                                                       # реестр договорённостей: доказательство на сервере
            self.promises = promises.run(self.state_dir, eng, arena, now)
            checks.append(promises.check(self.promises))
        except Exception as e:  # noqa: BLE001
            checks.append({"name": "договорённости выполняются на сервере", "ok": False, "n": 0,
                           "detail": f"реестр не собрался: {type(e).__name__}: {e}"})
        dep = deploy_info(now)
        self.result = {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                       "deploy": {"commit": dep[0], "hours_ago": round(dep[1], 1)} if dep else None,
                       "checks": checks, "ok": all(c["ok"] or c.get("soft") for c in checks)}
        try:
            (self.state_dir / "checkup.json").write_text(json.dumps(self.result, ensure_ascii=False, indent=1))
        except OSError as e:
            print(f"checkup write failed: {e}", flush=True)
        return self.result

    def tick(self, eng, arena=None, now: float | None = None) -> dict | None:
        now = now or time.time()
        if now - self.last < self.EVERY_S:
            return None
        self.last = now
        return self.run(eng, arena, now)

    def calls(self) -> list[tuple]:
        """Провалы жёстких проверок — вызов Центра (мягкие — только в отчёт)."""
        r = self.result
        if not r:
            return []
        dep = r.get("deploy")
        after = (f" — через {dep['hours_ago']:.1f} ч после обновления {dep['commit']}: проверить, не оно ли виновато; "
                 f"откат — прошлый выпуск в ~/releases" if dep and dep["hours_ago"] <= AFTER_UPDATE_H else "")
        return [("call", "модель", f"чекап: «{c['name']}» не выполнено — {c['detail']}{after}")
                for c in r["checks"] if not c["ok"] and not c.get("soft")]

    def text(self) -> str:
        r = self.result
        if not r:
            return "🩺 Чекап ещё не проводился (раз в час)."
        dep = r.get("deploy")
        lines = [f"🩺 Чекап согласованности {r['time_utc'][11:16]} UTC: {'всё сходится' if r['ok'] else 'есть расхождения'}"
                 + (f" (обновление {dep['commit']} {dep['hours_ago']:.0f} ч назад)" if dep else "")]
        for c in r["checks"]:
            lines.append(f"{'✅' if c['ok'] else ('🟡' if c.get('soft') else '❌')} {c['name']}: {c['detail']}")
        return "\n".join(lines)
