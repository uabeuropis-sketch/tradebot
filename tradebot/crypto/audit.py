"""Ежедневная ревизия ВСЕХ сделок независимым пересчётом (01.12.2026, Станислав: «не выборочная ревизия, а все
сделки… каждый день анализировать работу всей модели, почему минусовые сделки; каждый урок должен быстро
применяться»).

Зачем. 01.12 разбор считал «лучший момент» сделки от итоговой средней цены, и лесенки получали ложные уроки
(«была в плюсе, не перенесли безубыток»), хотя цена ни разу не шла в нашу сторону от средней на тот момент.
Чекап это не видел: файлы свежие, метки на месте. Тесты тоже — их писали той же формулой. Поэтому здесь:

  1. НЕЗАВИСИМЫЙ ПЕРЕСЧЁТ. Другой код, только сырые данные: строки сделки из trades.csv (fills в записи tradedb)
     и часовые свечи. Сами ведём позицию и среднюю цену по каждому исполнению, сами считаем итог, лучший и худший
     момент ПО ПУТИ — от средней цены на тот час, а не от итоговой.
  2. ПРОВЕРКИ НА ЗДРАВЫЙ СМЫСЛ по каждой сделке:
       • итог в долларах сходится с пересчётом;
       • средняя цена в паспорте сходится с пересчётом;
       • «лучший момент» в базе не выше настоящего (иначе — ложный урок);
       • урок «была в плюсе / упустили безубыток» только если сделка правда была в плюсе;
       • цена выхода внутри свечи своего часа;
       • худший момент не лучше лучшего.
  3. РАЗБОР ВСЕХ СДЕЛОК ДНЯ: основной и арена, причины минусов по видам (бот + причина выхода), доля «по правилам»
     и «ошибка процесса», какие уроки повторяются и что с ними делаем.
Итог — tradedb/audit.json и audit.csv (полка «Сделки»), блок в вечернем совещании, расхождения — вызов Центра
через чекап (жёсткая проверка «сделки пересчитаны независимо»).
"""
from __future__ import annotations

import csv
import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .errcost import kind as err_kind

TOL_USD = 0.5           # допуск итога: $0.5 или 0,05% оборота сделки (округления в trades.csv)
TOL_AVG = 0.002         # средняя цена: 0,2%
TOL_MFE = 0.01          # «лучший момент» в базе выше настоящего больше чем на 1% — ложный (внутри часа порядок неизвестен)
TOL_BAR = 0.005         # цена выхода может выйти за свечу на 0,5% (проскальзывание, минутные свечи)
OPENING = ("открыта", "добор")
# 03.12 починка В-2: повтор сделки после перезапуска «глотал» настоящие выходы сеток (paper.replay_until) и после
# переворота строки старой позиции шли в паспорт новой (engine._fills_add). Позиции, открытые до починки, несут
# старые пропуски — их расхождения считаем отдельно («унаследованные»), чекап краснеет только от новых.
FIX_UTC = "2026-12-04T00:00:00+00:00"
# 04.12 (#431): переворот одной заявкой писался в trades.csv одной строкой «закрыта» с объёмом ВСЕЙ заявки (пыль-лонг
# $0,03 + новый шорт $33 → «закрыта лонг $33», А-311096). Деньги в счёте верные, неверна только строка базы. Записи
# до починки с этим отпечатком (одно закрытие без входа) — унаследованные, а не новая ошибка.
FLIP_FIX_UTC = "2026-12-04T12:00:00+00:00"


def flip_legacy(rec: dict) -> bool:
    fills = rec.get("fills") or []
    return (bool(rec.get("flip_legacy")) or (str(rec.get("close_utc") or "") < FLIP_FIX_UTC and len(fills) == 1
            and fills[0].get("action") == "закрыта"))
DUST_USD = 0.05         # строка-пыль ($0.00 в trades.csv): средняя у остатка округлений не сверяется


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _t(s) -> float:
    try:
        return datetime.fromisoformat(str(s)).timestamp()
    except ValueError:
        return 0.0


def recompute(rec: dict) -> dict:
    """Пересчёт сделки только по сырым исполнениям и свечам. Не использует поля, посчитанные tradedb.build."""
    fills = sorted(rec.get("fills") or [], key=lambda f: _t(f.get("time_utc")))
    side = (fills[0].get("side") if fills else rec.get("side")) or "лонг"
    sgn = 1 if side == "лонг" else -1
    qty = avg = 0.0
    gross = fees = 0.0
    steps = []                                  # (время, средняя после исполнения, позиция после)
    avg_bad = []
    exit_best = None
    for f in fills:
        px, usd = _f(f.get("price")), _f(f.get("usd"))
        fees += _f(f.get("fee"))
        if px <= 0:
            continue
        q = usd / px
        if f.get("action") in OPENING:
            avg = (avg * qty + px * q) / (qty + q) if qty + q else px
            qty += q
        else:
            if not qty:                          # позиция открыта до начала журнала: средняя — из строки выхода
                avg, qty = _f(f.get("avg_entry")) or px, q
            claimed = _f(f.get("avg_entry"))
            if claimed and avg and usd >= DUST_USD and abs(claimed / avg - 1) > TOL_AVG:
                avg_bad.append(f"{f.get('id')}: в паспорте {claimed:.6g}, пересчёт {avg:.6g}")
            c = min(q, qty)
            if avg and usd >= DUST_USD:
                # цена выхода — точка, где позиция точно была: «лучший момент» не может быть хуже неё
                at_exit = sgn * (px / avg - 1)
                exit_best = at_exit if exit_best is None else max(exit_best, at_exit)
            gross += sgn * c * (px - avg)
            qty -= c
        steps.append((_t(f.get("time_utc")), avg, qty))
    bars = (rec.get("bars_1h") or {}).get("before") or []
    # 04.12 (71 ложное «лучший момент» на арене): последняя свеча записи (час выхода) снята раньше самого
    # исполнения и не содержать его цену. Цена исполнения — сырой факт рынка, поэтому свечу этого часа расширяем
    # ценами исполнений (тот же класс закрыт в tradedb.with_fills; здесь — независимо, по сырым строкам).
    fill_px: dict = {}
    for f in fills:
        t, px = _t(f.get("time_utc")), _f(f.get("price"))
        if t and px > 0:
            fill_px.setdefault(int(t) - int(t) % 3600, []).append(px)
    # Только последняя свеча записи — она снята до конца часа. Полные свечи не трогаем: там выход вне свечи —
    # настоящая ошибка исполнения (проверка exit_out ниже).
    if bars:
        b = bars[-1]
        ps = fill_px.get(int(b[0]) - int(b[0]) % 3600)
        if ps:
            bars = bars[:-1] + [[b[0], b[1], max(b[2], *ps), min(b[3], *ps), b[4]] + list(b[5:])]
    t_in = steps[0][0] if steps else 0
    t_out = steps[-1][0] if steps else 0
    best = worst = None
    exit_out = None
    for b in bars:
        bt, _o, hi, lo, c_ = b[:5]
        if bt + 3600 <= t_in or bt > t_out:
            continue
        # средняя и позиция на этот час: только исполнения, которые были до конца часа
        held = [(a, q) for (t, a, q) in steps if t < bt + 3600]
        if not held:
            continue
        a, q = held[-1]
        if q <= 1e-12 and bt + 3600 <= t_out:
            continue
        ext_f, ext_a = (hi if sgn > 0 else lo), (lo if sgn > 0 else hi)
        before = [(a0, q0) for (t, a0, q0) in steps if t < bt]
        if len(before) == len(held):                     # в этот час исполнений не было: вся свеча от одной средней
            fav = sgn * (ext_f / a - 1)
        else:
            # в часе были входы/доборы, порядок внутри часа неизвестен. Пик часа относим к средней ДО исполнений
            # (добор обычно на откате), а после исполнений берём только закрытие часа — так «лучший момент»
            # не завышается от добора, который случился уже после пика.
            fav = sgn * (c_ / a - 1)
            if before and before[-1][1] > 1e-12:
                fav = max(fav, sgn * (ext_f / before[-1][0] - 1))
        adv = sgn * (ext_a / a - 1)
        best = fav if best is None else max(best, fav)
        worst = adv if worst is None else min(worst, adv)
        if bt <= t_out < bt + 3600 and fills and b is not bars[-1]:
            # последняя свеча записи — текущий час, снятый до конца часа (неполная); по ней не судим
            px = _f(fills[-1].get("price"))
            if px and not (lo * (1 - TOL_BAR) <= px <= hi * (1 + TOL_BAR)):
                exit_out = f"выход {px:.6g} вне свечи {lo:.6g}–{hi:.6g}"
    if exit_best is not None:
        best = exit_best if best is None else max(best, exit_best)
    return {"gross": gross, "fees": fees, "net": gross - fees, "best": best, "worst": worst,
            "avg_bad": avg_bad, "exit_out": exit_out,
            "turnover": sum(_f(f.get("usd")) for f in fills)}


def check(rec: dict, lesson: dict | None = None) -> dict:
    """Сделка против здравого смысла и независимого пересчёта. problems — список расхождений."""
    r = recompute(rec)
    probs = []
    fills = rec.get("fills") or []
    claimed = sum(_f(f.get("result_usd")) for f in fills if f.get("action") not in OPENING)
    exit_fees = sum(_f(f.get("fee")) for f in fills if f.get("action") not in OPENING)
    mine = r["gross"] - exit_fees                # как пишет trades.csv: ход цены минус комиссия выхода
    tol = max(TOL_USD, 0.0005 * r["turnover"])         # округления usd/цены в trades.csv
    if fills and abs(claimed - mine) > tol:
        probs.append(f"итог: в базе {claimed:+.2f}$, пересчёт {mine:+.2f}$")
    entry_fees = sum(_f(f.get("fee")) for f in fills if f.get("action") in OPENING)
    rp = _f(rec.get("pnl"))
    if fills and abs(rp - (claimed - entry_fees)) > tol and abs(rp - claimed) > tol:
        probs.append(f"итог в разборе {rp:+.2f}$ ≠ сумма по сделке {claimed - entry_fees:+.2f}$")
    probs += [f"средняя цена: {x}" for x in r["avg_bad"][:3]]
    ins = rec.get("inside") or {}
    mfe = ins.get("mfe_pct")
    if mfe is not None and r["best"] is not None and _f(mfe) > r["best"] + TOL_MFE:
        probs.append(f"лучший момент: в базе {_f(mfe):+.2%}, по пути от средней {r['best']:+.2%} — ложный")
    if r["best"] is not None and r["worst"] is not None and r["worst"] > r["best"] + 1e-9:
        probs.append("худший момент лучше лучшего")
    if r["exit_out"]:
        probs.append(r["exit_out"])
    from .paper import is_dust_trade
    if lesson and not is_dust_trade(rec):     # пыль не учит: урок по ней не судим (деньги выше проверены)
        tags = lesson.get("tags") or ""
        if ("упустили_безубыток" in tags or "отдали_прибыль" in tags) and (r["best"] is None or r["best"] <= 0.001):
            probs.append(f"ложный урок «{tags}»: сделка ни разу не была в плюсе от средней на тот момент")
        if "хороший_выход" in tags and r["net"] < 0:
            probs.append("урок «хороший выход», а с учётом всех комиссий сделка в минусе")
    return {"id": rec.get("id"), "bot": rec.get("bot"), "coin": rec.get("coin"), "close_utc": rec.get("close_utc"),
            "legacy": bool(probs) and ("" < str(rec.get("open_utc") or "") < FIX_UTC or flip_legacy(rec)),
            "net": round(r["net"], 2), "best": r["best"], "worst": r["worst"], "problems": probs,
            "kind": err_kind(rec.get("bot", ""), rec.get("reason_out", "")),
            "process": (lesson or {}).get("process", ""), "tags": (lesson or {}).get("tags", "")}


def _lessons(tdir: Path) -> dict:
    p = tdir / "lessons.csv"
    out = {}
    try:
        with p.open(newline="", errors="replace") as fh:
            for row in csv.DictReader(fh):
                if row.get("stage", "сразу") == "сразу":
                    out[row.get("id")] = row
    except OSError:
        pass
    return out


def records(tdir: Path, since: float):
    """Записи базы сделок по одной (02.12: генератор, а не список — 9 000 записей арены в памяти — это +250 МБ
    на сервере в 1 ГБ, службу убивал OOM)."""
    for m in sorted({datetime.fromtimestamp(x, timezone.utc).strftime("%Y-%m")
                     for x in (since, time.time())}):
        for p in sorted((tdir / m).glob("*.json")) if (tdir / m).exists() else []:
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            if _t(rec.get("close_utc")) >= since and not rec.get("phantom"):
                yield rec



FALSE_TAGS = ("упустили_безубыток", "отдали_прибыль")


def repair(state_dir: Path, now: float | None = None, days: float = 2.0, lock=None) -> dict:
    """Пересчёт ложных «лучших моментов» в базе сделок (аудит «сюрпризов» 01.12, пункт 6).

    Формулу tradedb исправили 01.12 в 23:09, но записи до этого остались с завышенным «лучшим моментом» (от итоговой
    средней), и на них написаны ложные уроки «упустили безубыток / отдали прибыль». Здесь — тем же независимым
    пересчётом, что и ревизия: mfe_pct и giveback_pct в записи и index.csv ставим по пути от средней на тот час,
    ложные метки снимаем из lessons.csv (урок помечается «метка снята ревизией»). Повторный запуск ничего не меняет.
    lock — замок движка: под ним только перезапись index.csv и lessons.csv (их дописывает торговый цикл), чтобы
    не потерять строку закрытой в эту секунду сделки. Сам пересчёт идёт без замка."""
    import contextlib
    guard = lock if lock is not None else contextlib.nullcontext()
    now = now or time.time()
    since = now - days * 86400
    sd = Path(state_dir)
    out = {}
    for book, d in (("основной", sd), ("арена", sd / "arena")):
        tdir = d / "tradedb"
        fixed, untag, flips = {}, set(), set()
        # 02.12: в памяти держим только путь и ключ записи, саму запись читаем по одной (было: все записи арены
        # за 2 дня разом, +250 МБ на каждом перезапуске → OOM на сервере 1 ГБ → снова перезапуск).
        metas = []
        for m in sorted({datetime.fromtimestamp(x, timezone.utc).strftime("%Y-%m") for x in (since, now)}):
            for p in sorted((tdir / m).glob("*.json")) if (tdir / m).exists() else []:
                try:
                    rec = json.loads(p.read_text())
                except (OSError, ValueError):
                    continue
                if _t(rec.get("close_utc")) < since or rec.get("phantom"):
                    continue
                f0 = (rec.get("fills") or [{}])[0]
                metas.append((p, (rec.get("bot"), rec.get("coin"), f0.get("time_utc")), f0.get("action"),
                              rec.get("close_utc", "")))

        def _load(paths):
            for p in paths:
                try:
                    yield p, json.loads(p.read_text())
                except (OSError, ValueError):
                    continue
        recs = [p for p, *_ in metas]
        # 02.12: закрытия, потерянные при SIGKILL (см. tradedb.drop_lost_closes). Запись с тем же входом и более ранним
        # закрытием — фантом (в счёте её нет); в настоящей оставляем одно, последнее закрытие и пересчитываем итог.
        from . import tradedb as _tdb
        last_of: dict = {}
        for p, k, act, cl in metas:
            if act == "открыта" and (k not in last_of or cl > last_of[k][1]):
                last_of[k] = (p, cl)
        phantom, relost = set(), {}
        gone = set()
        for p, rec in _load(recs):
            f0 = (rec.get("fills") or [{}])[0]
            k = (rec.get("bot"), rec.get("coin"), f0.get("time_utc"))
            if f0.get("action") == "открыта" and last_of.get(k, (None,))[0] != p:
                rec["phantom"] = True
                phantom.add(str(rec.get("id")))
                gone.add(p)
            else:
                fl = _tdb.drop_lost_closes(rec.get("fills") or [])
                if len(fl) == len(rec.get("fills") or []):
                    continue
                usd_in = sum(_f(f.get("usd")) for f in fl if f.get("action") in OPENING)
                rec["fills"], rec["pnl"] = fl, round(_tdb.pnl_of(fl), 2)
                rec["fees"] = round(sum(_f(f.get("fee")) for f in fl), 4)
                rec["pnl_pct"] = round(rec["pnl"] / usd_in, 5) if usd_in else rec.get("pnl_pct")
                relost[str(rec.get("id"))] = {k: rec[k] for k in ("pnl", "fees", "pnl_pct")}
            try:
                p.write_text(json.dumps(rec, ensure_ascii=False))
            except OSError:
                pass
        if phantom or relost:
            with guard:
                _rewrite(tdir / "index.csv", lambda row: relost.get(row.get("id")),
                         lambda row, rec: row.update(pnl=rec["pnl"], fees=rec["fees"], pnl_pct=rec["pnl_pct"]),
                         drop=lambda row: row.get("id") in phantom)
        for p, rec in _load(x for x in recs if x not in gone):
            if rec.get("phantom"):
                continue
            r = recompute(rec)
            if not rec.get("flip_legacy") and flip_legacy(rec) and abs(r["net"] - _f(rec.get("pnl"))) > 0.05:
                rec["flip_legacy"] = True           # метка, чтобы ревизия перезапустилась и увидела запись унаследованной
                flips.add(str(rec.get("id")))
                try:
                    p.write_text(json.dumps(rec, ensure_ascii=False))
                except OSError:
                    pass
            ins = rec.get("inside") or {}
            mfe = ins.get("mfe_pct")
            if r["best"] is not None and r["best"] <= 0.001:
                untag.add(str(rec.get("id")))
            if mfe is None or r["best"] is None or _f(mfe) <= r["best"] + TOL_MFE:
                continue
            best = round(r["best"], 5)
            ex, avg = _f(rec.get("exit_price")), _f(rec.get("avg_entry"))
            sgn = 1 if rec.get("side", "лонг") == "лонг" else -1
            ins["mfe_pct"] = best
            if ex and avg:
                ins["giveback_pct"] = round(best - sgn * (ex / avg - 1), 5)
            rec["inside"] = ins
            try:
                p.write_text(json.dumps(rec, ensure_ascii=False))
            except OSError:
                continue
            fixed[str(rec.get("id"))] = ins
        if fixed:
            with guard:
                _rewrite(tdir / "index.csv", lambda row: fixed.get(row.get("id")),
                         lambda row, ins: row.update(mfe_pct=ins["mfe_pct"], giveback_pct=ins.get("giveback_pct", "")))
        n_tag = 0
        if untag:
            def fix_tags(row, _):
                nonlocal n_tag
                tags = [t for t in (row.get("tags") or "").split(";") if t]
                keep = [t for t in tags if t not in FALSE_TAGS]
                if keep != tags:
                    n_tag += 1
                    row["tags"] = ";".join(keep)
                    row["lesson"] = (row.get("lesson") or "") + " [метка снята ревизией: сделка не была в плюсе]"
            with guard:
                _rewrite(tdir / "lessons.csv", lambda row: row.get("id") in untag or None, fix_tags)
        out[book] = {"mfe": len(fixed), "tags": n_tag, "phantom": len(phantom), "lost": len(relost),
                     "flip": len(flips)}
    return out


def _rewrite(p: Path, pick, apply, drop=None) -> None:
    try:
        with p.open(newline="", errors="replace") as fh:
            rd = csv.DictReader(fh)
            head, rows = rd.fieldnames or [], list(rd)
    except OSError:
        return
    if drop is not None:
        rows = [r for r in rows if not drop(r)]
    for row in rows:
        v = pick(row)
        if v:
            apply(row, v)
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=head, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(p)


def run(state_dir: Path, now: float | None = None, hours: int = 24) -> dict:
    """Ревизия всех сделок за hours по основному счёту и арене. Пишет tradedb/audit.json и audit.csv."""
    now = now or time.time()
    since = now - hours * 3600
    sd = Path(state_dir)
    books = {}
    rows = []
    for book, d in (("основной", sd), ("арена", sd / "arena")):
        tdir = d / "tradedb"
        les = _lessons(tdir)
        res = [check(r, les.get(str(r.get("id")))) for r in records(tdir, since)]
        rows += [dict(x, book=book) for x in res]
        n = len(res)
        bad_all = [x for x in res if x["problems"]]
        bad = [x for x in bad_all if not x.get("legacy")]
        legacy = [x for x in bad_all if x.get("legacy")]
        losers = [x for x in res if x["net"] < 0]
        kinds = Counter(x["kind"] for x in losers)
        loss_by_kind = defaultdict(float)
        for x in losers:
            loss_by_kind[x["kind"]] += x["net"]
        books[book] = {
            "trades": n, "losers": len(losers), "net": round(sum(x["net"] for x in res), 2),
            "mismatch": len(bad), "examples": [{"id": x["id"], "problems": x["problems"][:3]} for x in bad[:10]],
            "legacy": len(legacy), "legacy_examples": [x["id"] for x in legacy[:10]],
            "loss_kinds": [{"kind": k, "n": kinds[k], "usd": round(loss_by_kind[k], 2)}
                           for k in sorted(loss_by_kind, key=lambda k: loss_by_kind[k])[:8]],
            "process_bad": sum(1 for x in losers if x["process"] == "плохо"),
            "was_green_lost": sum(1 for x in losers if (x["best"] or 0) >= 0.02),
        }
    out = {"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
           "hours": hours, "books": books}
    for book, d in (("основной", sd), ("арена", sd / "arena")):
        try:
            tdir = d / "tradedb"
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "audit.json").write_text(json.dumps(dict(out, book=book), ensure_ascii=False, indent=1))
        except OSError as e:
            print(f"audit write failed: {e}", flush=True)
    try:
        (sd / "audit.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
        with (sd / "audit.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["book", "id", "bot", "coin", "close_utc", "net", "best", "worst", "kind", "process", "tags",
                        "problems"])
            for x in rows:
                w.writerow([x["book"], x["id"], x["bot"], x["coin"], x["close_utc"], x["net"],
                            "" if x["best"] is None else round(x["best"], 5),
                            "" if x["worst"] is None else round(x["worst"], 5), x["kind"], x["process"], x["tags"],
                            " | ".join(x["problems"])])
    except OSError as e:
        print(f"audit write failed: {e}", flush=True)
    return out


def text(res: dict) -> str:
    """Блок для вечернего совещания: все сделки за сутки, расхождения, причины минусов."""
    lines = ["🔎 Ревизия всех сделок за сутки (независимый пересчёт из сырых свечей)"]
    for book, b in (res.get("books") or {}).items():
        lines.append(f"{book}: сделок {b['trades']}, в минус {b['losers']}, итог {b['net']:+,.0f}$; "
                     f"расхождений с пересчётом {b['mismatch']}"
                     + (f" (+{b['legacy']} унаследованных до починки 03.12)" if b.get("legacy") else "")
                     + (f"; минусов, которые были в плюсе ≥2%: {b['was_green_lost']}" if b["was_green_lost"] else "")
                     + (f"; ошибка процесса в {b['process_bad']} из {b['losers']} минусов" if b["losers"] else ""))
        for k in b["loss_kinds"][:5]:
            lines.append(f"   минус: {k['kind']} — {k['n']} шт., {k['usd']:+,.0f}$")
        for x in b["examples"][:3]:
            lines.append(f"   ❗ {x['id']}: " + "; ".join(x["problems"]))
    return "\n".join(lines)


def check_result(state_dir: Path, now: float) -> dict:
    """Для ежечасного чекапа: последняя ревизия свежая (≤ 30 ч) и без расхождений."""
    p = Path(state_dir) / "audit.json"
    try:
        res = json.loads(p.read_text())
        age = (now - p.stat().st_mtime) / 3600
    except (OSError, ValueError):
        return {"name": "сделки пересчитаны независимо", "ok": True, "n": 0, "detail": "ревизии ещё не было"}
    bad = [(bk, b) for bk, b in res.get("books", {}).items() if b.get("mismatch")]
    n = sum(b.get("trades", 0) for b in res.get("books", {}).values())
    det = f"сделок {n}, ревизия {age:.0f} ч назад"
    leg = sum(b.get("legacy", 0) for b in res.get("books", {}).values())
    if leg:
        det += f"; унаследованных расхождений (записи до починок 03–04.12) {leg}"
    if bad:
        det += "; расхождения: " + "; ".join(
            f"{bk} {b['mismatch']} (" + ", ".join(f"{e['id']}: {e['problems'][0]}" for e in b["examples"][:2]) + ")"
            for bk, b in bad)
    return {"name": "сделки пересчитаны независимо", "ok": not bad and age <= 30, "n": n,
            "detail": det if age <= 30 else det + " — устарела"}


def due(state_dir: Path, now: float, hour_utc: int = 1) -> bool:
    """Раз в сутки после hour_utc (до вечернего совещания 22:00 NY = 03:00 UTC)."""
    t = datetime.fromtimestamp(now, timezone.utc)
    if t.hour < hour_utc:
        return False
    p = Path(state_dir) / "audit.json"
    try:
        last = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
        return last.date() < t.date() or (last.date() == t.date() and last.hour < hour_utc)
    except OSError:
        return True

