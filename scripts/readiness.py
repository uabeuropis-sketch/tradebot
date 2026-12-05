"""Балл готовности системы Mercury 0–100 (03.12.2026, просьба Станислава).

Считается ТОЛЬКО по файлам сервера (папка latest/ из ветки reports) и репозитория.
Нет файла или поля — критерий 0 баллов с пометкой «не подтверждено».
Веса и пороги меняются только по «да» Станислава (строка в журнале решений).
Описание направлений и критериев — briefings/ЧЕКАП_СИСТЕМА.md (общая папка) и docs/READINESS_RU.md.

    python scripts/readiness.py <папка с latest/> [--json]
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(d: Path, name: str):
    p = d / name
    if not p.exists():
        return None
    txt = p.read_text(encoding="utf-8", errors="replace")
    if name.endswith(".json"):
        try:
            return json.loads(txt)
        except ValueError:
            return None
    return txt


def _check(data, name):
    for c in (data.get("checkup.json") or {}).get("checks", []):
        if c.get("name", "").startswith(name):
            return c
    return None


def _promise(data, pid):
    for r in (data.get("promises.json") or {}).get("rows", []):
        if r.get("id") == pid:
            return r
    return None


def _kpi(data, dept, metric):
    for d in (data.get("heads.json") or {}).get("depts", []):
        if d.get("dept") == dept:
            for k in d.get("kpi", []):
                if k.get("metric") == metric:
                    return k.get("value")
    return None


def utilization(data):
    c = _check(data, "весь депозит работает")
    if not c:
        return None
    m = re.search(r"в рынке (\d+)%", c.get("detail", ""))
    if m:
        return int(m.group(1))
    return 100 if c.get("ok") else None


NA = (0, "не подтверждено: нет данных на сервере")


# ---------- критерии: функция возвращает (баллы, факт) ----------

def c_exchange_stops(d, pts):
    m = d.get("mirror_bybit.json")
    if not m:
        return NA
    un = m.get("unprotected") or []
    ok = m.get("connected") and not un
    return (pts if ok else 0, f"Bybit: позиций {m.get('positions')}, стопов {m.get('stops')}, без стопа {len(un)}")


def c_send_errors(d, pts):
    m = d.get("mirror_bybit.json")
    if not m:
        return NA
    return (pts if not m.get("errors") else 0, f"ошибок отправки {m.get('errors')}")


def c_speed(d, pts):
    s = d.get("speed.json")
    if not s:
        return NA
    ok = (s.get("price_max_1h", 99) <= 10) and (s.get("loop_max_1h", 99) <= 60)
    return (pts if ok else 0, f"цена макс {s.get('price_max_1h')} с, цикл макс {s.get('loop_max_1h')} с за час")


def c_recon(d, pts):
    c = _check(d, "сделки пересчитаны")
    if not c:
        return NA
    return (pts if c["ok"] else 0, "ревизия: " + c["detail"][:110])


def c_live_ready(d, pts):
    return (0, "живые деньги: отдельные счета и стопы у биржи на живом счёте ещё не начаты (по плану после демо)")


def c_all_stops(d, pts):
    c = _check(d, "нет позиции без стопа") or _check(d, "у каждой позиции стоп")
    m = d.get("mirror_bybit.json") or {}
    if c:
        return (pts if c["ok"] else 0, c["detail"][:100])
    if m:
        un = m.get("unprotected") or []
        return (pts if not un else 0, f"позиции без стопа у биржи: {len(un)}")
    return NA


def c_leverage(d, pts):
    c = _check(d, "плечо основного")
    if not c:
        return NA
    return (pts if c["ok"] else 0, c["detail"])


def c_brakes(d, pts):
    rows = [_promise(d, x) for x in ("Д-3", "Д-5")]
    if not all(rows):
        return NA
    ok = all(r["status"] == "ok" for r in rows)
    return (pts if ok else 0, "дневной стоп и −4% вдвое: " + ("работают" if ok else "нет доказательства"))


def c_scenarios(d, pts):
    s = d.get("scenarios.json") or {}
    p = (s.get("основной") or {}).get("portfolio")
    if not p:
        return NA
    if p.get("n") == 0:  # П-038: позиций нет — считать нечего, это не провал сценариев
        return (pts, "позиций нет — сценарии портфеля не нужны (пересчёт по каждой новой позиции)")
    return (pts if p.get("paths", 0) >= 2000 else 0, f"сценариев {p.get('paths')}, худший {p.get('worst', 0)*100:.1f}% счёта")


def c_coin_cap(d, pts):
    r = _promise(d, "Д-83")
    if not r:
        return NA
    ok = r["status"] == "ok"
    return (pts if ok else 0, "потолок на монету: " + str(r.get("evidence", ""))[:90])


def c_one_bet(d, pts):
    s = d.get("scenarios.json") or {}
    p = (s.get("основной") or {}).get("portfolio")
    if not p:
        return NA
    if p.get("n") == 0:
        return (pts, "позиций нет — одной ставки нет")
    corr = abs(p.get("corr_btc", 0))
    got = pts if corr < 0.7 else (pts // 2 if not p.get("one_bet") else 0)
    return (got, f"связь портфеля с BTC {p.get('corr_btc', 0):+.2f}, одна ставка: {'да' if p.get('one_bet') else 'нет'}")


def c_prices(d, pts):
    p = d.get("price_source.json")
    if not p:
        return NA
    ok = p.get("source") == "bybit" and not p.get("errors")
    return (pts if ok else 0, f"источник {p.get('source')}, ошибок {p.get('errors')}")


def c_symbols(d, pts):
    p = d.get("price_source.json")
    if not p:
        return NA
    miss = p.get("no_symbol") or []
    return (pts if not miss else 0, "нет цены у: " + (", ".join(miss) if miss else "—"))


def c_library(d, pts):
    lib = d.get("library.json")
    if not lib:
        return NA
    missing = [f["file"] for sh in lib.get("shelves", {}).values() for f in sh
               if (not f.get("exists") and not f.get("optional")) or f.get("issues")]
    got = pts if not missing else (pts // 2 if len(missing) <= 2 else 0)
    return (got, "файлов с проблемой: " + (", ".join(missing[:4]) if missing else "0"))


def c_regime_fresh(d, pts):
    r = _promise(d, "Д-2")
    if not r:
        return NA
    m = re.search(r"([\d.]+) ч назад", r.get("evidence", ""))
    h = float(m.group(1)) if m else 99
    # П-038: «ч назад» считается от открытия последней закрытой часовой свечи, норма 1–2 ч
    got = pts if h <= 2.1 else (pts // 2 if h <= 3 else 0)
    return (got, f"режим по свече {h} ч назад (норма ≤2 ч: свеча закрыта и пересчитана)")


def c_regime_accuracy(d, pts):
    r = d.get("regime_accuracy.json")
    if not r:
        return (0, "точность режима (прогноз → факт) ещё не считается на сервере")
    a, n = r.get("7d", [0, 0])
    if n < 24:
        return (0, f"точность режима: фактов за 7 дней {n} (нужно ≥24)")
    acc = a / n
    return (pts if acc >= 0.6 else (pts // 2 if acc >= 0.5 else 0), f"точность режима за 7 дней {acc:.0%} на {n} часах (цель 60%)")


def c_regime_confirm(d, pts):
    s = d.get("settings.md") or ""
    m = re.search(r"DESK_CONFIRM_H = (\d+)", s)
    if not m:
        return (pts, "DESK_CONFIRM_H по умолчанию в коде (6 ч, #258)")
    return (pts if int(m.group(1)) <= 6 else 0, f"подтверждение режима {m.group(1)} ч")


def c_crossmarket(d, pts):
    return (pts // 2, "фандинг, страх/жадность, календарь событий — есть; потоки ETF и ликвидации — нет")


def c_families(d, pts):
    s = d.get("summary.md") or ""
    m = re.search(r"доли основного: (.+)", s)
    if not m:
        return NA
    shares = re.findall(r"(\w+) (\d+)%", m.group(1))
    live = [b for b, v in shares if int(v) > 0]
    traded = [b for b in live if re.search(rf"^\| {b} \|.*\| (\d+)/(\d+) \|", s, re.M)
              and not re.search(rf"^\| {b} \|.*\| 0/0 \|", s, re.M)]
    got = pts if len(traded) >= 3 and len(traded) == len(live) else (pts * 3 // 4 if len(traded) >= 3 else pts // 4)
    return (got, f"семей с долей {len(live)}, из них торгуют {len(traded)}: {', '.join(traded)}")


def c_passports(d, pts):
    p = ROOT / "config" / "passports.csv"
    if not p.exists():
        return NA
    n = sum(1 for _ in csv.DictReader(p.open(encoding="utf-8")))
    got = pts if n >= 5 else (pts // 3 if n >= 3 else 0)
    return (got, f"паспортов стратегий {n} (нужно на каждую стратегию основного и кошелька)")


def c_neutral(d, pts):
    return (0, "рыночно-нейтрального источника (пары, базис, фандинг) на основном нет")


def c_expectancy(d, pts):
    hj = d.get("honest.json")
    if hj and hj.get("main"):            # А-5 (03.12): честная мерка — 7 дней С ОТКРЫТЫМИ позициями, а не закрытые сделки
        base = {b: r for b, r in hj["main"].items() if not b.startswith("sch_") and r.get("n", 0) >= 3}
        if base:
            wk = {b: r.get("week", r.get("total", 0.0)) for b, r in base.items()}
            plus = [b for b, v in wk.items() if v > 0]
            hid = [b for b, r in base.items() if r.get("hides")]
            got = pts if len(plus) * 2 >= len(base) and not hid else (pts // 2 if plus else 0)
            return (got, f"7 дней с открытыми в плюсе {len(plus)} из {len(base)}: "
                    + ", ".join(f"{b} {v:+.0f}$" for b, v in wk.items())
                    + (f"; прячут минус: {', '.join(hid)}" if hid else ""))
    sb = d.get("scoreboard.json")
    if not sb:
        return NA
    base = [r for r in sb.get("rows", []) if not r["bot"].startswith("sch_") and r.get("trades", 0) >= 3]
    if not base:
        return NA
    plus = [r["bot"] for r in base if (r.get("sum") or 0) > 0]
    got = pts if len(plus) * 2 >= len(base) else (pts // 2 if plus else 0)
    worst = ", ".join(f"{r['bot']} {r['sum']:+.0f}$" for r in base)
    return (got, f"7 дней в плюсе {len(plus)} из {len(base)}: {worst}")


def c_util(d, pts):
    u = utilization(d)
    if u is None:
        return NA
    got = pts if u >= 90 else (pts // 2 if u >= 50 else 0)
    return (got, f"в работе {u}% риск-бюджета (одна норма с 05.12, карточка Станислава; деньги и экспозиция — справочно; "
                 f"≥50% — половина баллов, ≥90% — все)")


def c_max_share(d, pts):
    s = d.get("summary.md") or ""
    m = re.search(r"доли основного: (.+)", s)
    if not m:
        return NA
    mx = max(int(v) for v in re.findall(r"(\d+)%", m.group(1)))
    return (pts if mx <= 50 else 0, f"самая большая доля {mx}% (закон #282: ≤50%)")


def c_allocator(d, pts):
    bp = d.get("book_perf.json")
    if not bp:
        return (pts // 2, "доли по книге режимов есть; по свежей результативности на основном — нет (book_perf.json нет на сервере)")
    sh = bp.get("shadow") or {}
    fact = (f"Б-2 режим {bp.get('mode')}: двойник {sh.get('hours', 0)} ч, сделок {sh.get('trades', 0)}, "
            f"как есть {sh.get('base', 0):+.2%}, с наклоном {sh.get('tilt', 0):+.2%}")
    return (pts if bp.get("mode") == "on" else pts // 2, fact)


def c_overflow(d, pts):
    st = d.get("settings.md") or ""
    if re.search(r"BOOK_REFLOW\s*=\s*(off|no|0)\b", st):
        return (0, "перелив выключен в настройках (BOOK_REFLOW=off)")
    if not d.get("book_perf.json"):              # book_perf.json появился с #295, перелив (#288) старше — значит стоит
        return NA
    u = utilization(d)
    if u is None:
        return (pts // 2, "перелив стоит на сервере (#288), загрузка не подтверждена")
    return (pts if u >= 50 else pts // 2, f"перелив стоит на сервере (#288), загрузка {u}%")


def c_version(d, pts):
    r = _promise(d, "Д-1")
    if not r:
        return NA
    return (pts if r["status"] == "ok" else 0, r.get("evidence", ""))


def c_watchdog(d, pts):
    c = _check(d, "надзор и риск-офис живы")
    if not c:
        return NA
    return (pts if c["ok"] else 0, c["detail"])


def c_alerts(d, pts):
    c = _check(d, "каждая тревога закрыта")
    if not c:
        return NA
    return (pts if c["ok"] else 0, c["detail"])


def c_drills(d, pts):
    c = _check(d, "учебные тревоги")
    if not c:
        return NA
    return (pts if c["ok"] else 0, c["detail"])


def c_calls(d, pts):
    o = d.get("oversight.json")
    if not o:
        return NA
    t = o.get("time_utc", "")
    old = [i for i in o.get("items", []) if i.get("level") == "call" and i.get("since", "") and i["since"][:13] < t[:13]]
    return (pts if not old else 0, f"вызовов надзора старше часа: {len(old)}")


def c_every_trade(d, pts):
    r = _promise(d, "Д-17")
    if not r:
        return NA
    return (pts if r["status"] == "ok" else 0, "разбор каждой сделки: " + ("есть" if r["status"] == "ok" else "нет"))


def _kpi_crit(dept, metric, target):
    def f(d, pts):
        v = _kpi(d, dept, metric)
        if v is None:
            return NA
        return (pts if v >= target else 0, f"{metric}: {v*100:.0f}% (цель {target*100:.0f}%)")
    return f


def c_fast_cycle(d, pts):
    v = _kpi(d, "Мозг", "быстрый цикл: подтверждено правил")
    if v is None:
        return NA
    return (pts if v > 0 else 0, f"быстрый цикл подтвердил правил: {v:g}")


def c_one_change(d, pts):
    c = _check(d, "изменения правил")
    if not c:
        return NA
    return (pts if c["ok"] else 0, c["detail"][:110])


def c_promises(d, pts):
    rows = (d.get("promises.json") or {}).get("rows", [])
    if not rows:
        return NA
    red = [r["id"] for r in rows if r["status"] == "red"]
    ok = sum(r["status"] == "ok" for r in rows)
    got = pts if not red else (pts // 3 if len(red) <= 4 else 0)
    return (got, f"договорённостей {len(rows)}: зелёных {ok}, красных {len(red)} ({', '.join(red)})")


def c_plan(d, pts):
    r = _promise(d, "Д-71")
    if not r:
        return NA
    return (pts if r["status"] == "ok" else 0, "план на завтра: " + str(r.get("evidence", ""))[:80])


def c_ai_budget(d, pts):
    t = d.get("think.json")
    if not t:
        return NA
    sp = t.get("spent", 0)
    cap = float(t.get("budget") or _ai_cap())      # потолок пишет владелец (think.json); иначе — настройки
    return (pts if sp <= cap else 0, f"размышления мозга ${sp:.2f} из ${cap:g} за сутки")


def _ai_cap() -> float:
    """04.12: потолок ИИ — тот же THINK_BUDGET_USD, что у think.py (окружение, иначе config/settings.env, иначе $4).
    Был зашит $4 — после подъёма лимита до $10 (#387) балл снимал очко за законный расход."""
    import os
    v = os.getenv("THINK_BUDGET_USD")
    if not v:
        try:
            for ln in (ROOT / "config" / "settings.env").read_text(encoding="utf-8").splitlines():
                if ln.startswith("THINK_BUDGET_USD="):
                    v = ln.split("=", 1)[1].split("#")[0].strip()
        except OSError:
            v = None
    try:
        return float(v or 10)                      # умолчание то же, что у think.py
    except ValueError:
        return 10.0


def c_committee(d, pts):
    r = _promise(d, "Д-55")
    if not r:
        return NA
    return (pts if r["status"] == "ok" else 0, "утренний комитет: " + str(r.get("evidence", ""))[:70])


def c_audit_pack(d, pts):
    r = _promise(d, "Д-42")
    if not r:
        return NA
    return (pts if r["status"] == "ok" else 0, "аудит 5–6.12: " + str(r.get("evidence", ""))[:90])


def c_dd(d, pts):
    s = d.get("summary.md") or ""
    m = re.search(r"просадка от пика (-?[\d.]+)%", s)
    if not m:
        return NA
    dd = float(m.group(1))
    return (pts if dd > -10 else (pts // 2 if dd > -20 else 0), f"просадка от пика {dd}% (рамка демо −20%)")


def c_pace(d, pts):
    s = d.get("summary.md") or ""
    m = re.search(r"Баланс \$([\d,.]+)", s)
    if not m:
        return NA
    bal = float(m.group(1).replace(",", ""))
    start = 10000.0
    got = pts if bal >= start * 1.023 else 0
    return (got, f"баланс ${bal:,.0f} от старта $10 000 (темп цели 10%/мес ≈ +2,3% в неделю)")


def c_pf(d, pts):
    """Прибыль эпохи (PR 410: считаются только сделки после сброса) честной меркой honest.py — закрыто + переоценка.
    Табло без сделок эпохи показывает последние 7 дней — до сброса; такие цифры в балл не идут (04.12, −$558 до сброса)."""
    h = (d.get("honest.json") or {}).get("main")
    if h:
        tot = sum((v.get("total") or 0) for v in h.values() if isinstance(v, dict))
        return (pts if tot > 0 else 0, f"итог эпохи всех ботов основного с открытыми {tot:+.0f}$")
    sb = d.get("scoreboard.json")
    if not sb:
        return NA
    if "ещё нет" in (sb.get("note") or ""):
        return (0, "сделок после сброса ещё нет (табло показывает дни до сброса — в балл не идут)")
    tot = sum((r.get("sum") or 0) for r in sb.get("rows", []))
    return (pts if tot > 0 else 0, f"закрыто с начала эпохи всеми ботами основного {tot:+.0f}$")


def c_stocks(d, pts):
    s = d.get("stocks/state.json")
    if not s:
        return NA
    pos = [(sl, c, v) for sl, x in (s.get("sleeves") or {}).items() for c, v in (x.get("pos") or {}).items()]
    bare = [f"{sl}:{c}" for sl, c, v in pos if not v.get("stop")]
    return (pts if not bare else 0, f"акции: позиций {len(pos)}, без стопа {len(bare)}" + (f" ({', '.join(bare[:3])})" if bare else ""))


# направление: (название, вес, [(критерий, баллы, функция)])
DIRECTIONS = [
    ("Исполнение и связь с биржей", 8, [
        ("стоп у биржи у каждой позиции", 2, c_exchange_stops),
        ("ошибок отправки заявок 0", 1, c_send_errors),
        ("цена ≤10 с, цикл ≤60 с", 2, c_speed),
        ("ревизия сделок без расхождений", 1, c_recon),
        ("готовность к живым деньгам: свои счета, стопы у биржи", 2, c_live_ready),
    ]),
    ("Риск-менеджмент", 14, [
        ("ни одной позиции без стопа", 3, c_all_stops),
        ("плечо ≤4x, сделка ≤1%", 2, c_leverage),
        ("дневной стоп и тормоза работают", 3, c_brakes),
        ("2000 сценариев на сутки свежие", 2, c_scenarios),
        ("потолок на монету узкий (урок старого бота)", 2, c_coin_cap),
        ("портфель не одна ставка", 2, c_one_bet),
    ]),
    ("Данные", 7, [
        ("цены с Bybit без ошибок", 2, c_prices),
        ("у всех монет есть цена", 1, c_symbols),
        ("библиотека данных цела", 2, c_library),
        ("независимый пересчёт без расхождений", 2, c_recon),
    ]),
    ("Режим рынка", 8, [
        ("режим пересчитан по последней закрытой свече", 2, c_regime_fresh),
        ("точность режима измеряется (прогноз → факт)", 3, c_regime_accuracy),
        ("подтверждение режима ≤6 ч", 1, c_regime_confirm),
        ("межрыночные данные в решении", 2, c_crossmarket),
    ]),
    ("Стратегии под каждый режим", 14, [
        ("в текущем режиме ≥3 семьи и все торгуют", 4, c_families),
        ("паспорт у каждой стратегии", 3, c_passports),
        ("рыночно-нейтральный источник в работе", 3, c_neutral),
        ("большинство ботов основного в плюсе за 7 дней (с открытыми)", 4, c_expectancy),
    ]),
    ("Распределение капитала", 12, [
        ("депозит в работе", 6, c_util),
        ("ни одна стратегия >50%", 2, c_max_share),
        ("доли по свежей результативности", 2, c_allocator),
        ("перелив долей простаивающих", 2, c_overflow),
    ]),
    ("Надёжность и надзор", 9, [
        ("сервер стоит на последней версии", 2, c_version),
        ("сторож и риск-офис живы", 2, c_watchdog),
        ("тревоги закрыты за час", 2, c_alerts),
        ("учебные тревоги зелёные", 1, c_drills),
        ("нет вызовов надзора старше часа", 2, c_calls),
    ]),
    ("Обучение и обратная связь", 9, [
        ("разбор каждой сделки", 2, c_every_trade),
        ("одобренные входы в плюс ≥50%", 1, _kpi_crit("Мозг", "одобренные входы в плюс", 0.5)),
        ("урезания: польза в $ >50%", 1, _kpi_crit("Мозг", "урезания: польза в $", 0.5)),
        ("спор: связь большинства с итогом ≥55%", 1, _kpi_crit("Мозг", "спор: связь большинства с итогом", 0.55)),
        ("быстрый цикл подтвердил правило", 2, c_fast_cycle),
        ("одно изменение правил за раз", 2, c_one_change),
    ]),
    ("Управление и отчётность", 7, [
        ("договорённости без красных", 3, c_promises),
        ("план на завтра каждый вечер", 1, c_plan),
        ("расход ИИ в пределах лимита THINK_BUDGET_USD", 1, c_ai_budget),
        ("ежедневный утренний комитет по капиталу", 1, c_committee),
        ("пакет внешнего аудита", 1, c_audit_pack),
    ]),
    ("Результат", 12, [
        ("темп к цели 10%/мес", 5, c_pace),
        ("просадка в рамке", 3, c_dd),
        ("прибыль за 7 дней", 2, c_pf),
        ("акции: стопы у брокера, пилоты", 2, c_stocks),
    ]),
]


def score(d: dict) -> dict:
    out, total = [], 0
    for name, w, crits in DIRECTIONS:
        assert sum(p for _, p, _ in crits) == w, name
        rows, got = [], 0
        for text, pts, fn in crits:
            try:
                g, fact = fn(d, pts)
            except Exception as e:  # сломанный критерий — ноль, не красивая цифра
                g, fact = 0, f"ошибка подсчёта: {e}"
            g = max(0, min(pts, g))
            got += g
            rows.append({"criterion": text, "max": pts, "got": g, "fact": fact})
        total += got
        out.append({"direction": name, "weight": w, "got": got, "rows": rows})
    assert sum(w for _, w, _ in DIRECTIONS) == 100
    return {"total": total, "directions": out}


def read_dir(path: Path) -> dict:
    names = ["checkup.json", "oversight.json", "speed.json", "promises.json", "mirror_bybit.json",
             "scoreboard.json", "heads.json", "price_source.json", "library.json", "think.json",
             "scenarios.json", "regime_accuracy.json", "honest.json", "book_perf.json", "summary.md", "settings.md", "stocks/state.json"]
    return {n: _load(path, n) for n in names}


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    d = read_dir(Path(argv[0]))
    res = score(d)
    if "--json" in argv:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    print(f"Балл готовности: {res['total']} из 100")
    for x in res["directions"]:
        print(f"\n{x['direction']}: {x['got']} из {x['weight']}")
        for r in x["rows"]:
            print(f"  [{r['got']}/{r['max']}] {r['criterion']} — {r['fact']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
