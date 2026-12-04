"""Конвейер «арена → учебный кошелёк → ядро» (А-1, 03.12.2026, план «до фондов», просьба Станислава).

Как у мультистратегийных фондов (Millennium, Citadel, Balyasny — «инкубатор» и лестница капитала): новая команда
сначала торгует малым капиталом, проходит по живым цифрам ступень и только потом получает больше. Раньше у нас были
три отдельных мира: арена (90+ ботов на своих $10 000), учебный кошелёк (каталог, который правили руками) и ядро.
Хорошие боты арены никуда не шли, плохие рукава кошелька никто не снимал. Конвейер связывает их правилом:

  1. АРЕНА → КОШЕЛЁК (Центр применяет сам: кошелёк — постоянное «да»). Бот арены проходит, если:
       ≥ MIN_TRADES (30) закрытых сделок и ≥ MIN_HOURS (6) часов живой торговли (как двойник у правил основного);
       результат С ОТКРЫТЫМИ позициями (honest.py, А-5) в плюсе — за всё время и за 7 дней, и не хуже монетки;
       не «прячет минус» в открытых; стоп-кран риск-офиса в норме;
       это самостоятельная стратегия (не контроль, не копия бота ядра — копии ядра идут карточкой по
       docs/STRATEGY_PROCESS_RU.md; не быстрая копия на 5/15-мин свечах — основной их не кормит).
     За комитет — не больше MAX_NEW (3) новых и одна на семью (в кошельке ≤ MAX_PER_FAMILY = 2 одной семьи), в кошельке — не больше MAX_PROMOTED (10) пришедших с арены. Лучшие —
     по результату с открытыми. Режимы, в которых рукав входит, — по его семье в книге режимов (regime_book.BOOK).
  2. КОШЕЛЁК → СНЯТЬ (сам): с момента входа в кошелёк ≥ 30 закрытых сделок и минус с открытыми, или прячет минус, или
     стоп-кран выключил рукав. Снятый рукав не открывает новых входов, позиции доводятся своими стопами. Пришедший с
     арены может вернуться через RETRY_DAYS (3), если на арене снова прошёл ступень.
  3. КОШЕЛЁК → ЯДРО (только карточкой и «да» Станислава): ≥ 30 сделок в кошельке, ≥ CORE_MIN_H (72) часов, плюс с
     открытыми и не прячет минус → строка «кандидат в ядро» в протоколе комитета; Центр несёт карточку.

Прогон — на утреннем комитете (7:00 NY, committee.meeting) (смотреть — /pipeline). Решения — <state_dir>/pipeline.json
(его читает toolkit: пришедшие боты становятся рукавами sch_<имя>, снятые не входят) и раздел протокола комитета.
Выключатель: PIPELINE=off в config/settings.env (по умолчанию on; без SCHOOL=on конвейер ничего не включает).
"""
from __future__ import annotations

import csv
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

FILE = "pipeline.json"
MIN_TRADES = 30
MIN_HOURS = 6.0
MAX_NEW = 3
MAX_PROMOTED = 10
MAX_PER_FAMILY = 2      # как у фондов: не три копии одной идеи — в кошельке не больше 2 рукавов одной семьи
DROP_TRADES = 30
CORE_MIN_TRADES = 30
CORE_MIN_H = 72.0
RETRY_DAYS = 3.0
CORE_BASES = ("grid", "trend", "breakout", "ladder")
# 04.12 Станислав («упрости бюрократию: где есть здравый смысл и анализ — вливай сам»): копия бота ядра, которая только
# УЖЕСТОЧАЕТ риск (предохранитель на позицию, без доборов против рынка, тормоз доборов, не догонять, фильтр толпы, лимит
# беты, сценарный риск-офис, безубыток, подтверждение, без входов в боковике), идёт тем же конвейером: арена → кошелёк
# сам, кошелёк → ядро — Центр вливает сам без карточки, если в кошельке плюс с открытыми. Копии, которые меняют размер,
# шаг, уровни или сторону, — по-прежнему карточкой (это другая стратегия, а не строже та же).
TIGHTEN_KEYS = {"loss_cap", "no_add_against", "add_brake", "no_chase_atr", "crowd_filter", "beta_cap", "scen_risk",
                "guard_be", "confirm_hour", "range_off"}


def tightening(name: str) -> bool:
    """Копия ядра, которая только ужесточает риск (все параметры копии — из TIGHTEN_KEYS)."""
    from .arena import SHADOWS
    v = SHADOWS.get(name)
    return bool(v and v[0] in CORE_BASES and v[2] and set(v[2]) <= TIGHTEN_KEYS)


def on() -> bool:
    return os.getenv("PIPELINE", "on").lower() not in ("off", "no", "0")


def _read(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


_CACHE: dict = {"path": None, "mtime": None, "data": {}}


def load(state_dir: Path | None) -> dict:
    """Состояние конвейера (с кэшем по времени файла — toolkit читает его на каждом решении)."""
    if state_dir is None:
        return {}
    p = Path(state_dir) / FILE
    try:
        m = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["path"] != str(p) or _CACHE["mtime"] != m:
        _CACHE.update(path=str(p), mtime=m, data=_read(p, {}) or {})
    return _CACHE["data"]


def save(state_dir: Path, d: dict) -> None:
    p = Path(state_dir) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    tmp.replace(p)
    _CACHE["mtime"] = None


# ---------------------------------------------------------------------------------------------------------------
# Что можно поднять с арены
# ---------------------------------------------------------------------------------------------------------------
def _catalog_names() -> set:
    """Имена арены, у которых уже есть место в каталоге кошелька (их не дублируем)."""
    from . import toolkit
    out = set()
    for s in toolkit.CATALOG:
        out.add(s["id"])
        b = s.get("bot")
        if b and ":" in b[1]:
            out.add(b[1].split(":", 1)[1])
    return out


def kind(name: str) -> tuple[str, str]:
    """(семья, причина отказа) для бота арены. Причина пустая — бот самостоятельный и его можно поднять."""
    from . import regime_book
    from .arena import ARENA_BOTS, retired
    f = ARENA_BOTS.get(name)
    if f is None:
        return "", "бота нет в коде арены"
    if name in retired():
        return "", "снят с арены"
    base = getattr(f, "base", name)
    if name.startswith(("orig_", "v1_")) or name.endswith("_same"):
        return "", "контроль ядра — мерило, не стратегия"
    if base in CORE_BASES and not tightening(name):
        return "", "копия бота ядра меняет не только риск — в ядро только карточкой (STRATEGY_PROCESS)"
    if name in _catalog_names():
        return "", "уже в каталоге кошелька"
    try:
        b = f(["BTC", "ETH"])
    except Exception as e:  # noqa: BLE001
        return "", f"бот не собирается вне арены ({type(e).__name__})"
    fam = regime_book.family(b)
    if not fam:
        return "", "семья не задана в книге режимов — непонятно, в каком рынке включать"
    if regime_book.is_control(name, fam) or name.startswith("coin"):
        return fam, "контроль (монетка) — мерило, не стратегия"
    if getattr(b, "tf_min", 0):
        return fam, f"быстрая копия на {b.tf_min}-мин свечах — основной их пока не кормит"
    return fam, ""


def regimes_of(fam: str) -> set:
    from . import regime_book
    return {r for r, fams in regime_book.BOOK.items() if fam in fams}


def first_trade(journal: Path, bots: set) -> dict:
    """Время первой сделки каждого бота из набора — построчно, без чтения файла целиком (урок 03.12 про память)."""
    out: dict = {}
    if not bots:
        return out
    try:
        with Path(journal).open(newline="") as f:
            for r in csv.DictReader(f):
                b = r.get("bot")
                if b in bots and b not in out:
                    try:
                        out[b] = datetime.fromisoformat(r["time_utc"]).timestamp()
                    except (KeyError, ValueError):
                        continue
                    if len(out) == len(bots):
                        break
    except OSError:
        pass
    return out


def since_cut(journal: Path, rows: dict, cut: float) -> tuple[dict, dict]:
    """Мерка арены только по сделкам после эпохи (правило №9): закрыто после границы (прибыль − комиссия из журнала)
    + переоценка открытых сейчас; сделки — исполнения с прибылью после границы. Возвращает (мерка, первая сделка).
    Построчно, без чтения файла целиком. Фандинг до и после границы в журнал не пишется — в мерке его нет."""
    from . import honest
    closed: dict = {}
    n: dict = {}
    first: dict = {}
    try:
        with Path(journal).open(newline="") as f:
            for r in csv.DictReader(f):
                b = r.get("bot")
                if b not in rows:
                    continue
                try:
                    t = datetime.fromisoformat(r["time_utc"]).timestamp()
                except (KeyError, ValueError, TypeError):
                    continue
                if t < cut:
                    continue
                first.setdefault(b, t)
                try:
                    pnl = float(r.get("realized_pnl") or 0.0)
                    fee = float(r.get("fee") or 0.0)
                except ValueError:
                    continue
                closed[b] = closed.get(b, 0.0) + pnl - fee
                if pnl:
                    n[b] = n.get(b, 0) + 1
    except OSError:
        pass
    out = {}
    for b, r in rows.items():
        c = round(closed.get(b, 0.0), 2)
        o = float(r.get("open", 0.0))
        x = {**r, "closed": c, "total": round(c + o, 2), "n": n.get(b, 0), "since": cut}
        x["hides"] = honest.hides(x)
        out[b] = x
    return out, first


def arena_candidates(sd: Path, now: float, arena_rows: dict | None = None) -> list[dict]:
    """Все боты арены с меркой и вердиктом ступени «в кошелёк».
    Судим только по сделкам после эпохи (epoch.cut — единственный источник границы, правило №9 04.12): лесенка
    из прошлой версии правил не должна ни поднимать бота в кошелёк, ни держать его за дверью."""
    from . import epoch, honest
    from .arenaproc import arena_dir
    ad = arena_dir(sd)
    rows = arena_rows if arena_rows is not None else honest.state_book(ad)
    if not rows:
        return []
    cut = epoch.cut(ad)
    first_cut: dict | None = None
    if cut > 0:
        rows, first_cut = since_cut(ad / "journal.csv", rows, cut)
    wk = honest.week(ad, now, rows)
    if cut > now - 7 * 86400:                # неделя захватывает прошлую эпоху — неделя = мерка после границы
        wk = {**wk, **{b: r["total"] for b, r in rows.items()}}
    crane = ((_read(ad / "crane.json", {}) or {}).get("level")) or {}
    ctrl = wk.get("coin")
    pre = {b for b, r in rows.items() if r["n"] >= MIN_TRADES and r["total"] > 0}
    first = first_cut if first_cut is not None else first_trade(ad / "journal.csv", pre)
    out = []
    for b, r in sorted(rows.items()):
        fam, why = kind(b)
        miss = []
        if why:
            miss.append(why)
        else:
            h = (now - first[b]) / 3600 if b in first else 0.0
            if r["n"] < MIN_TRADES:
                miss.append(f"сделок {r['n']}/{MIN_TRADES}")
            if b in pre and h < MIN_HOURS:
                miss.append(f"часов {h:.0f}/{MIN_HOURS:.0f}")
            if r["total"] <= 0:
                miss.append(f"с открытыми {r['total']:+,.0f}$")
            w = wk.get(b)
            if w is not None and w <= 0:
                miss.append(f"7 дней с открытыми {w:+,.0f}$")
            if w is not None and ctrl is not None and w < ctrl:
                miss.append(f"7 дней хуже монетки ({w:+,.0f}$ против {ctrl:+,.0f}$)")
            if r.get("hides"):
                miss.append(r["hides"])
            if tightening(b):                   # строже по риску — честно только против двойника без изменений
                from .arena import SHADOWS
                tw = rows.get(SHADOWS[b][0] + "_same")
                if tw is not None and r["total"] < tw["total"]:
                    miss.append(f"хуже двойника {SHADOWS[b][0]}_same ({r['total']:+,.0f}$ против {tw['total']:+,.0f}$)")
            if int(crane.get(b, 0) or 0) > 0:
                miss.append("стоп-кран риск-офиса не в норме")
        out.append({"bot": b, "fam": fam, "n": r["n"], "total": r["total"], "closed": r["closed"],
                    "open": r["open"], "week": wk.get(b), "ok": not miss, "why": "; ".join(miss)})
    return out


# ---------------------------------------------------------------------------------------------------------------
# Прогон
# ---------------------------------------------------------------------------------------------------------------
def _main_rows(sd: Path, eng=None) -> dict:
    from . import honest
    if eng is not None and getattr(eng, "account", None) is not None:
        return honest.book(eng.account.sleeves, getattr(eng, "prices", {}) or {})
    return honest.state_book(sd, honest.prices_for(sd))


def run(state_dir: Path, now: float | None = None, eng=None, arena_rows: dict | None = None,
        promote: bool = True) -> tuple[dict, list[str]]:
    """Один прогон конвейера. Возвращает (новое состояние, строки протокола). promote=False — только снятие
    (04.12, «чинить сразу»: рукав в минусе снимается в тот же час, а не ждёт утреннего комитета; приём с арены —
    по-прежнему утром на комитете)."""
    from . import toolkit
    sd = Path(state_dir)
    now = float(now or time.time())
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    st = dict(load(sd) or {})
    prom = dict(st.get("promoted") or {})
    drop = dict(st.get("dropped") or {})
    wal = dict(st.get("wallet") or {})
    lines = ["## Конвейер «арена → учебный кошелёк → ядро» (А-1)", "",
             f"Правила: в кошелёк — ≥{MIN_TRADES} сделок, ≥{MIN_HOURS:.0f} ч, плюс С ОТКРЫТЫМИ за всё время и 7 дней, "
             f"не хуже монетки, не прячет минус, стоп-кран в норме. Снять — ≥{DROP_TRADES} сделок в кошельке и минус с "
             f"открытыми. Не больше {MAX_PER_FAMILY} рукавов одной семьи. В ядро — ≥{CORE_MIN_TRADES} сделок и ≥{CORE_MIN_H:.0f} ч в кошельке в плюсе — только карточкой.", ""]
    if not on():
        return st, lines + ["Конвейер выключен (PIPELINE=off)."]
    if not toolkit.on():
        lines.append("⚠️ Учебный кошелёк выключен (SCHOOL=off): решения записаны, но рукава не торгуют.")
    main = _main_rows(sd, eng)
    crane_main = ((_read(sd / "crane.json", {}) or {}).get("level")) or {}

    # 2. кошелёк → снять / 3. кошелёк → ядро
    applied, cards = [], []
    for b, r in sorted(main.items()):
        if not toolkit.is_school(b):
            continue
        w = wal.setdefault(b, {"since": now, "base_total": r["total"], "base_n": r["n"]})
        if r["n"] < int(w.get("base_n", 0)):
            # 04.12: счётчик рукава обнулён (сброс счёта, эпоха PR 410) — всё, что в нём теперь, сделано в кошельке;
            # иначе «сделок в кошельке» уходило в минус (sch_grid_short −27) и рукав в минусе никогда не снимался.
            w.update(base_n=0, base_total=0.0, reset_t=now)
        n = r["n"] - int(w.get("base_n", 0))
        tot = r["total"] - float(w.get("base_total", 0.0))
        hours = (now - float(w.get("since", now))) / 3600
        w.update(n=n, total=round(tot, 2), hours=round(hours, 1))
        if b in drop:
            continue
        why = ""
        if int(crane_main.get(b, 0) or 0) >= 2:
            why = "стоп-кран риск-офиса выключил рукав"
        elif n >= DROP_TRADES and tot < 0:
            why = f"{n} сделок в кошельке, с открытыми {tot:+,.0f}$"
        elif n >= DROP_TRADES and r.get("hides"):
            why = r["hides"]
        if why:
            drop[b] = {"day": day, "t": now, "why": why, "from_arena": b[len(toolkit.PREFIX):] in prom}
            applied.append(f"• снять из кошелька **{b}**: {why} (новых входов нет, позиции доводятся стопами)")
        elif n >= CORE_MIN_TRADES and hours >= CORE_MIN_H and tot > 0 and not r.get("hides"):
            k_ = b[len(toolkit.PREFIX):]
            if (prom.get(k_) or {}).get("tighten"):
                cards.append(f"• в ядро **{b}** (копия {prom[k_].get('base')} строже по риску): {n} сделок за {hours:.0f} ч, "
                             f"с открытыми {tot:+,.0f}$ — Центр вливает правило в ядро сам, без карточки (04.12)")
            else:
                cards.append(f"• кандидат в ядро **{b}**: {n} сделок за {hours:.0f} ч, с открытыми {tot:+,.0f}$ — "
                             f"Центр несёт карточку (доля в ядре только по «да» Станислава)")

    if not promote:
        if applied:
            st.update(dropped=drop, wallet=wal, last=applied)
            save(sd, st)
        else:
            st.update(wallet=wal)
            save(sd, st)
        return st, applied

    # 1. арена → кошелёк
    cand = arena_candidates(sd, now, arena_rows)
    ready = sorted([c for c in cand if c["ok"]], key=lambda c: -c["total"])
    room = max(0, MAX_PROMOTED - sum(1 for k in prom if toolkit.PREFIX + k not in drop))
    new = 0
    fams: dict = {}
    for k, v in prom.items():
        if toolkit.PREFIX + k not in drop:
            fams[v.get("fam", "")] = fams.get(v.get("fam", ""), 0) + 1
    new_fams: set = set()
    for c in ready:
        k, sname = c["bot"], toolkit.PREFIX + c["bot"]
        if k in prom and sname not in drop:
            continue
        if sname in drop:
            if now - float(drop[sname].get("t", now)) < RETRY_DAYS * 86400:
                continue
            drop.pop(sname)
            wal.pop(sname, None)
        if new >= MAX_NEW or room <= 0:
            break
        if c["fam"] in new_fams or fams.get(c["fam"], 0) >= MAX_PER_FAMILY:
            continue                                    # за утро — одна новая на семью, всего ≤2 на семью
        from .arena import ARENA_NAMES
        prom[k] = {"day": day, "t": now, "fam": c["fam"], "regimes": sorted(regimes_of(c["fam"])),
                   "name": ARENA_NAMES.get(k, k), "n": c["n"], "total": c["total"], "week": c["week"]}
        if tightening(k):
            from .arena import SHADOWS
            prom[k].update(tighten=True, base=SHADOWS[k][0])
        applied.append(f"• в кошелёк **{sname}** ({ARENA_NAMES.get(k, k)}, семья {c['fam']}): на арене {c['n']} сделок, "
                       f"с открытыми {c['total']:+,.0f}$, 7 дней "
                       + (f"{c['week']:+,.0f}$" if c["week"] is not None else "— (нет книги прибыли)"))
        new += 1
        room -= 1
        new_fams.add(c["fam"])
        fams[c["fam"]] = fams.get(c["fam"], 0) + 1

    st.update(t=now, day=day, promoted=prom, dropped=drop, wallet=wal,
              cards=[x for x in cards], last=applied)
    lines.append("**Применено сегодня (Центр, кошелёк — постоянное «да»):**")
    lines += applied or ["• без изменений"]
    lines += ["", "**Кандидаты в ядро (карточкой):**"] + (cards or ["• пока нет"])
    near = sorted([c for c in cand if not c["ok"] and not c["why"].startswith(("копия", "контроль", "уже в", "снят",
                                                                               "бота нет", "быстрая"))],
                  key=lambda c: (-(c["total"] > 0), -c["n"], -c["total"]))[:8]
    lines += ["", "**Ближе всех к кошельку на арене (чего не хватает):**"]
    lines += [f"• {c['bot']}: {c['why']}" for c in near] or ["• нет"]
    act = [k for k in prom if toolkit.PREFIX + k not in drop]
    lines += ["", f"В кошельке с арены сейчас: {', '.join(act) or 'никого'}; снято: {', '.join(drop) or 'никого'}."]
    st["report"] = lines
    save(sd, st)
    return st, lines


# ---------------------------------------------------------------------------------------------------------------
# Для toolkit: каталог пришедших и снятых
# ---------------------------------------------------------------------------------------------------------------
def promoted_specs(state_dir: Path | None) -> dict:
    """{id: паспорт} пришедших с арены рукавов — в формате каталога toolkit.CATALOG."""
    if not on():
        return {}
    d = load(state_dir)
    out = {}
    for k, v in (d.get("promoted") or {}).items():
        fam = v.get("fam", "")
        out[k] = {"id": k, "name": "с арены: " + v.get("name", k), "status": "school",
                  "regimes": set(v.get("regimes") or regimes_of(fam)), "fam": fam,
                  "neutral": fam == "neutral", "promoted": True,
                  "entry": "как у бота на арене (тот же класс и параметры)",
                  "exit": "как у бота на арене", "stop": "свой стоп бота + золотой стоп рукава",
                  "off": "режим не подходит семье (книга режимов); конвейер снимает при минусе с открытыми",
                  "risk": "0,5% кошелька на сделку (как у всех рукавов кошелька)",
                  "note": f"поднят конвейером {v.get('day')}: на арене {v.get('n')} сделок, с открытыми {v.get('total', 0):+,.0f}$",
                  "bot": ("arena", "ARENA_BOTS:" + k, {})}
    return out


def dropped(state_dir: Path | None) -> set:
    if not on():
        return set()
    return set((load(state_dir).get("dropped") or {}))


def text(state_dir: Path) -> str:
    d = load(state_dir)
    if not d:
        return "🏭 Конвейер арена → кошелёк → ядро: ещё не запускался (первый прогон — утренний комитет 7:00 NY)."
    return "\n".join(["🏭 " + (d.get("report") or ["Конвейер"])[0].lstrip("# ")] + (d.get("report") or [])[2:])
