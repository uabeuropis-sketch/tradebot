"""Дневник трейдера (просьба Сергея и Станислава 02.12.2026): каждый вечер запись в группу.

Что в записи: итог дня основного крипто-счёта (баланс, за день, с начала, темп к цели 10%/мес), план мозга
(режим рынка, какие стратегии включены), сколько заявок мозг пустил и отклонил и почему чаще всего,
ключевые сделки дня (вход: что увидел бот и что решил мозг; выход: чем кончилось; урок разбора postmortem),
акции на бумаге Alpaca и CSV-файл всех сделок дня с обоснованием входа.

Сторонние дневники (TradersDiaries и т.п.) подключаются к бирже по ключу только для чтения. Наша крипта бумажная,
сделки живут в нашем движке, на бирже их нет, поэтому дневник ведём сами и отдаём CSV (/export N).

Файлы читаем построчно (csv.DictReader без list() на весь файл): decisions.csv растёт на тысячи строк в сутки,
а служба живёт под потолком памяти (урок OOM 02.12).
"""
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

NAMES = {"grid": "Сетка", "trend": "Тренд", "breakout": "Пробой", "ladder": "Лесенка"}
SEEN = "diary_sent.json"
GOAL_DAY = 0.0033             # 10% в месяц ≈ +0,33% в торговый день (1,10 ** (1/30) − 1 = 0,318%)

EXPORT_COLS = ["номер", "время_utc", "бот", "монета", "действие", "сторона", "сумма_usd", "цена", "средняя_входа",
               "результат_usd", "комиссия_usd", "обоснование_бота", "решение_мозга", "обоснование_входа_позиции",
               "метки"]   # 02.12 метки сделки (tags.py): стратегия, решение мозга, режим, отделы, выход, итог


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _rows(p: Path):
    """Строки CSV по одной (не держим файл целиком)."""
    try:
        with Path(p).open(newline="", errors="replace") as fh:
            yield from csv.DictReader(fh)
    except OSError:
        return


def _ts(s: str) -> datetime | None:
    try:
        t = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def trades_since(state_dir: Path, since: datetime, until: datetime | None = None) -> list[dict]:
    """Сделки основного счёта из trades.csv за период; у закрытий — обоснование входа (последнее «открыта»
    того же бота и монеты до закрытия)."""
    opened: dict[tuple, dict] = {}
    out = []
    for r in _rows(Path(state_dir) / "trades.csv"):
        t = _ts(r.get("time_utc", ""))
        if t is None:
            continue
        key = (r.get("bot"), r.get("coin"))
        act = r.get("action", "")
        if act == "открыта":
            opened[key] = r
        if until is not None and t > until:
            break
        if t >= since:
            row = dict(r)
            o = opened.get(key)
            row["_entry"] = o if (o is not None and act != "открыта") else None
            out.append(row)
        if act == "закрыта":
            opened.pop(key, None)
    return out


def _tag_line(r: dict) -> str:
    try:
        from . import tags
        return tags.line(tags.of(r))
    except Exception:  # noqa: BLE001 — метки не должны ломать выгрузку
        return ""


def csv_bytes(rows: list[dict]) -> bytes:
    """CSV для Excel (UTF-8 с меткой, чтобы кириллица открывалась сразу)."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLS)
    for r in rows:
        e = r.get("_entry") or {}
        w.writerow([r.get("id", ""), r.get("time_utc", "")[:19].replace("T", " "), NAMES.get(r.get("bot"), r.get("bot")),
                    r.get("coin", ""), r.get("action", ""), r.get("side", ""), r.get("usd", ""), r.get("price", ""),
                    r.get("avg_entry", ""), r.get("result_usd", ""), r.get("fee", ""), " ".join((r.get("reason") or "").split()),
                    " ".join((r.get("brain") or "").split()),
                    (f"№{e.get('id')} {e.get('time_utc', '')[:16].replace('T', ' ')}: " + " ".join((e.get("reason") or "").split()))
                    if e else "", _tag_line(r)])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def stock_rows(state_dir: Path, since: datetime) -> list[dict]:
    out = []
    for r in _rows(Path(state_dir) / "stocks" / "trades.csv"):
        t = _ts(r.get("time_utc", ""))
        if t is not None and t >= since:
            out.append(r)
    return out


def stock_csv_bytes(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["время_utc", "бот", "бумага", "количество (минус = продажа)", "цена", "результат_usd", "обоснование"])
    for r in rows:
        w.writerow([r.get("time_utc", "")[:19].replace("T", " "), r.get("bot", ""), r.get("symbol", ""), r.get("qty", ""),
                    r.get("price", ""), r.get("pnl", ""), " ".join((r.get("reason") or "").split())])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def _lessons(state_dir: Path, since: datetime) -> list[dict]:
    out = []
    for r in _rows(Path(state_dir) / "tradedb" / "lessons.csv"):
        t = _ts(r.get("close_utc", ""))
        if t is not None and t >= since:
            out.append(r)
    return out


def _lesson_for(tr: dict, lessons: list[dict]) -> dict | None:
    t = _ts(tr.get("time_utc", ""))
    best, gap = None, 600.0
    for les in lessons:
        if les.get("id") and les.get("id") == tr.get("id"):
            return les
        if les.get("bot") != tr.get("bot") or les.get("coin") != tr.get("coin"):
            continue
        lt = _ts(les.get("close_utc", ""))
        if t and lt and abs((lt - t).total_seconds()) <= gap:
            best, gap = les, abs((lt - t).total_seconds())
    return best


def _brain_day(state_dir: Path, since: datetime) -> tuple[Counter, Counter]:
    verdicts, why = Counter(), Counter()
    for r in _rows(Path(state_dir) / "decisions.csv"):
        t = _ts(r.get("time_utc", ""))
        if t is None or t < since:
            continue
        v = r.get("verdict", "")
        verdicts[v] += 1
        if v == "отклонено":
            why[(r.get("why") or "").split(":")[0].strip()[:60]] += 1
    return verdicts, why


def _cut(s: str, n: int = 220) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def build(eng, now: float | None = None) -> tuple[str, list[dict], list[dict]]:
    """Запись дневника за последние сутки. Возвращает (текст, сделки крипты, сделки акций)."""
    now_dt = datetime.fromtimestamp(now, timezone.utc) if now else datetime.now(timezone.utc)
    since = now_dt - timedelta(days=1)
    sd = Path(eng.cfg.state_dir)
    rows = trades_since(sd, since)
    closes = [r for r in rows if r.get("action") in ("закрыта", "частично закрыта")]
    start = _f(getattr(eng.cfg, "paper_capital", 10000), 10000)
    try:
        eq = eng.account.equity(eng.prices)
    except Exception:  # noqa: BLE001
        eq = start
    day0 = _f(getattr(eng, "day_start_equity", 0)) or eq
    peak = max(_f(getattr(eng, "peak", 0)), eq)
    day = eq / day0 - 1 if day0 else 0.0
    out = [f"📔 Дневник трейдера · {now_dt:%d.%m.%Y} (основной крипто-счёт, бумага)", "",
           "Итог дня",
           f"• Счёт ${eq:,.2f}: за день (с 00:00 UTC) {day:+.2%}, с начала {eq / start - 1:+.2%}, "
           f"от пика {eq / peak - 1:+.1%}.",
           f"• Цель 10% в месяц ≈ +0,33% в день: сегодня {'в темпе' if day >= GOAL_DAY else 'ниже темпа'}."]
    by_bot: dict[str, list] = {}
    for r in closes:
        by_bot.setdefault(r.get("bot", ""), []).append(_f(r.get("result_usd")))
    fees = sum(_f(r.get("fee")) for r in rows)
    if rows:
        parts = [f"{NAMES.get(b, b)} {sum(v):+.2f}$ ({sum(1 for x in v if x > 0)} из {len(v)} в плюсе)"
                 for b, v in sorted(by_bot.items(), key=lambda kv: sum(kv[1]))]
        out.append(f"• Сделок за сутки {len(rows)} (закрытий {len(closes)}), комиссии {fees:.2f}$."
                   + (" Закрыто: " + "; ".join(parts) + "." if parts else ""))
    else:
        out.append("• Сделок за сутки не было.")
    try:
        from . import regime_book
        if regime_book.on():
            out += ["", "Что видел мозг (главный трейдер)", "• План: " + _cut(regime_book.plan_text(eng, short=True), 400)]
        else:
            out += ["", "Что видел мозг (главный трейдер)"]
    except Exception:  # noqa: BLE001
        out += ["", "Что видел мозг (главный трейдер)"]
    verdicts, why = _brain_day(sd, since)
    if verdicts:
        out.append(f"• Заявок ботов {sum(verdicts.values())}: одобрено {verdicts.get('одобрено', 0)}, "
                   f"урезано {verdicts.get('урезано', 0)}, отклонено {verdicts.get('отклонено', 0)}, "
                   f"выходов {verdicts.get('выход', 0)}.")
        if why:
            out.append("• Чаще всего не пускал: " + "; ".join(f"{w or 'без причины'} ×{n}" for w, n in why.most_common(3)) + ".")
    lessons = _lessons(sd, since)
    key = sorted(closes, key=lambda r: -abs(_f(r.get("result_usd"))))[:4]
    if key:
        out += ["", "Ключевые сделки"]
        for r in key:
            res = _f(r.get("result_usd"))
            e = r.get("_entry") or {}
            line = (f"№{r.get('id')} {NAMES.get(r.get('bot'), r.get('bot'))} {r.get('coin')} {r.get('side')}: "
                    f"{res:+.2f}$ ({res / eq:+.2%} счёта)")
            if e:
                line += f"\n   вход {e.get('time_utc', '')[5:16].replace('T', ' ')} UTC — {_cut(e.get('reason'), 200)}"
                if e.get("brain"):
                    line += f"\n   мозг: {_cut(e.get('brain'), 160)}"
            line += f"\n   выход: {_cut(r.get('reason'), 160)}"
            les = _lesson_for(r, lessons)
            if les and (les.get("lesson") or les.get("apply")):
                line += f"\n   урок: {_cut(les.get('apply') or les.get('lesson'), 200)}"
            out.append(line)
    learned = []
    for les in lessons:
        a = _cut(les.get("apply") or "", 160)
        if a and a not in learned:
            learned.append(a)
    if learned:
        out += ["", "Чему научились"] + [f"• {x}" for x in learned[:3]]
    st = stock_rows(sd, since)
    if st:
        pnl = sum(_f(r.get("pnl")) for r in st)
        out += ["", f"Акции (бумага Alpaca): сделок {len(st)}, закрыто {pnl:+.2f}$. Подробно: /stocks"]
    out += ["", "Все сделки дня с обоснованием входа — CSV-файлом ниже. За несколько дней: /export 5. "
                "Дневник в любой момент: /diary"]
    return "\n".join(out), rows, st


def sent_today(state_dir: Path, now: float) -> bool:
    try:
        d = json.loads((Path(state_dir) / SEEN).read_text())
    except (OSError, ValueError):
        return False
    return d.get("day") == datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def remember(state_dir: Path, now: float) -> None:
    try:
        (Path(state_dir) / SEEN).write_text(json.dumps(
            {"day": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")}))
    except OSError as e:
        print(f"diary remember failed: {e}", flush=True)


def export_files(state_dir: Path, days: int, now: float | None = None) -> list[tuple[str, bytes, str]]:
    """Файлы для /export N: сделки крипты (и акций, если были) за N дней."""
    now_dt = datetime.fromtimestamp(now, timezone.utc) if now else datetime.now(timezone.utc)
    since = now_dt - timedelta(days=days)
    rows = trades_since(state_dir, since)
    files = [(f"mercury-crypto-{since:%Y%m%d}-{now_dt:%Y%m%d}.csv", csv_bytes(rows),
              f"Основной крипто-счёт: {len(rows)} сделок за {days} дн., с обоснованием бота, решением мозга "
              "и обоснованием входа у закрытий")]
    st = stock_rows(state_dir, since)
    if st:
        files.append((f"mercury-stocks-{since:%Y%m%d}-{now_dt:%Y%m%d}.csv", stock_csv_bytes(st),
                      f"Акции (бумага Alpaca): {len(st)} сделок за {days} дн."))
    return files


def stats(rows: list[dict]) -> dict:
    """Сводка как в дневниках трейдера: прибыль закрытий, доля плюсовых, лонг/шорт, оборот, комиссии."""
    closes = [r for r in rows if r.get("action") in ("закрыта", "частично закрыта")]
    res = [_f(r.get("result_usd")) for r in closes]
    turnover = sum(_f(r.get("usd")) for r in rows)
    fee = sum(_f(r.get("fee")) for r in rows)
    longs = sum(1 for r in closes if r.get("side") == "лонг")
    return {"pnl": sum(res), "n": len(res), "wins": sum(1 for x in res if x > 0), "long": longs,
            "short": len(closes) - longs, "turnover": turnover, "fee": fee,
            "fee_pct": fee / turnover if turnover else 0.0}


def curve_png(rows: list[dict], title: str, capital: float = 10000.0) -> bytes | None:
    """Картинка «кривая прибыли закрытых сделок + сводка» (по образцу TradersDiaries). None — нет matplotlib/сделок."""
    closes = [(t, _f(r.get("result_usd"))) for r in rows if r.get("action") in ("закрыта", "частично закрыта")
              for t in [_ts(r.get("time_utc", ""))] if t is not None]
    if not closes:
        return None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    s = stats(rows)
    xs, ys, acc = [closes[0][0] - timedelta(minutes=1)], [0.0], 0.0
    for t, v in closes:
        acc += v
        xs.append(t)
        ys.append(acc)
    bg, fg, grid = "#1e222d", "#d1d4dc", "#2a2e39"
    col = "#26a69a" if acc >= 0 else "#ef5350"
    fig = plt.figure(figsize=(10, 4.6), dpi=110, facecolor=bg)
    ax = fig.add_axes([0.25, 0.12, 0.72, 0.76], facecolor=bg)
    ax.plot(xs, ys, color=col, lw=1.8)
    ax.fill_between(xs, ys, 0, color=col, alpha=0.18)
    ax.axhline(0, color="#787b86", lw=0.8, ls="--")
    ax.tick_params(colors=fg, labelsize=8)
    for sp in ax.spines.values():
        sp.set_color(grid)
    ax.grid(color=grid, lw=0.6)
    fig.autofmt_xdate()
    ax.set_title(title, color=fg, fontsize=11, loc="left")
    wr = s["wins"] / s["n"] if s["n"] else 0.0
    side = [("+" if s["pnl"] >= 0 else "−") + f"${abs(s['pnl']):,.2f}", f"{s['pnl'] / capital:+.2%} счёта", "",
            f"Плюсовых  {wr:.0%}  ({s['wins']}/{s['n']})", f"Лонг/шорт  {s['long']}/{s['short']}",
            f"Оборот  ${s['turnover']:,.0f}", f"Комиссии  ${s['fee']:,.2f} ({s['fee_pct']:.3%})"]
    fig.text(0.02, 0.84, side[0], color=col, fontsize=18, weight="bold")
    fig.text(0.02, 0.77, side[1], color=col, fontsize=10)
    for i, line in enumerate(side[3:]):
        fig.text(0.02, 0.62 - i * 0.07, line, color=fg, fontsize=9)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=bg)
    plt.close(fig)
    return buf.getvalue()
