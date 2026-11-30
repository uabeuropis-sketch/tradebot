"""Картинка закрытой сделки для Telegram (В-2, просьба Станислава 29.11.2026).

Свечи по часам, вход (время и средняя цена), доборы, выход, стоп и цель, если бот их передал
(ключи stop/target в заявке), и подпись: обоснование бота, слово мозга, итог.
Рисуем без экрана (Agg). Если matplotlib не установлен, картинок нет, а текстовый микроотчёт идёт как раньше.
"""
from __future__ import annotations

import csv
import io
import os
import re
from datetime import datetime, timezone
from pathlib import Path

# Порог для арены: картинка, если итог сделки больше этой доли счёта бота (основной портфель — всегда).
ARENA_CHART_SHARE = float(os.getenv("ARENA_CHART_SHARE", "0.01"))
TRADE_CHARTS = os.getenv("TRADE_CHARTS", "on").lower() not in ("off", "no", "0")
CAPTION_MAX = 1000          # подпись к фото в Telegram — до 1024 символов


def available() -> bool:
    try:
        import matplotlib  # noqa: F401
        return True
    except ImportError:
        return False


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def position_fills(trades_csv: Path, bot: str, coin: str) -> list[dict]:
    """Строки trades.csv текущей позиции бота по монете: от последнего «открыта» до конца."""
    try:
        with trades_csv.open(newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r.get("bot") == bot and r.get("coin") == coin]
    except OSError:
        return []
    start = max((i for i, r in enumerate(rows) if r.get("action") == "открыта"), default=None)
    return rows[start:] if start is not None else rows[-1:]


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def summary(fills: list[dict], side: str) -> dict:
    """Итог позиции для новичка: сколько вложили, сколько заработали ($ и %), сколько держали, почему вошли и вышли."""
    if not fills:
        return {}
    ins = [f for f in fills if f.get("action") in ("открыта", "добор")]
    outs = [f for f in fills if f.get("action") not in ("открыта", "добор")]
    invested = sum(_f(f.get("usd")) for f in ins)
    # result_usd строки выхода уже без комиссии выхода; комиссии входа и доборов вычитаем здесь — честный итог
    result = sum(_f(f.get("result_usd")) for f in outs) - sum(_f(f.get("fee")) for f in ins)
    fee = sum(_f(f.get("fee")) for f in fills)
    avg = next((_f(f.get("avg_entry")) for f in reversed(fills) if _f(f.get("avg_entry"))), _f(fills[0].get("price")))
    exit_px = _f(outs[-1]["price"]) if outs else None
    move = ((exit_px - avg) / avg * 100 * (1 if side == "лонг" else -1)) if (exit_px and avg) else None
    t_in, t_out = _ts(fills[0]["time_utc"]), _ts((outs or fills)[-1]["time_utc"])
    return {"invested": invested, "result": result, "fee": fee, "pct": result / invested * 100 if invested else 0.0,
            "avg": avg, "exit": exit_px, "move": move, "hold_s": max(0.0, t_out - t_in), "adds": len(ins) - 1,
            "why_in": (ins or fills)[0].get("reason", ""), "why_out": outs[-1].get("reason", "") if outs else "",
            "brain_in": (ins or fills)[0].get("brain", ""), "closed": bool(outs)}


def _hold(sec: float) -> str:
    h, m = int(sec // 3600), int(sec % 3600 // 60)
    return f"{h // 24} д {h % 24} ч" if h >= 48 else (f"{h} ч {m} мин" if h else f"{m} мин")


_RU = [(re.compile(r"ladder take ([\d.]+)%"), r"лесенка: цена прошла \1% в нашу сторону — забираем прибыль"),
       (re.compile(r"\bstop\b", re.I), "стоп"), (re.compile(r"\btake\b", re.I), "фиксация прибыли")]


def _cut(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    for rx, ru in _RU:                    # короткие английские метки ботов арены — по-русски для картинки
        s = rx.sub(ru, s)
    return s if len(s) <= n else s[:n - 1] + "…"


def render(bars: list, coin: str, title: str, fills: list[dict], side: str,
           stop: float | None = None, target: float | None = None, review: dict | None = None,
           bar_s: int = 3600) -> bytes:
    """PNG для обучения: сверху свечи по часам с входом, доборами, выходом, стопом и целью;
    зона удержания закрашена зелёным (прибыль) или красным (убыток). Снизу — итог простыми словами."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    sm = summary(fills, side)
    win = sm.get("result", 0) >= 0
    good, bad = "#2e7d32", "#c62828"
    t0 = min((_ts(f["time_utc"]) for f in fills), default=bars[-1].t if bars else 0) - 12 * bar_s
    view = [b for b in bars if b.t >= t0][-120:] or bars[-48:]
    rv_h = _review_height(review)
    fig = plt.figure(figsize=(8.6, 6.2 + rv_h), dpi=110)
    gs = fig.add_gridspec(3 if rv_h else 2, 1, height_ratios=[3.3, 1.6] + ([rv_h * 1.0] if rv_h else []), hspace=0.08)
    ax, tx = fig.add_subplot(gs[0]), fig.add_subplot(gs[1])
    if rv_h:
        _review_panel(fig.add_subplot(gs[2]), review, plt)
    w = 0.6 * bar_s / 86400
    for b in view:
        x = b.t / 86400
        col = good if b.close >= b.open else bad
        ax.vlines(x, b.low, b.high, color=col, linewidth=0.8, alpha=0.85)
        ax.add_patch(plt.Rectangle((x - w / 2, min(b.open, b.close)), w, abs(b.close - b.open) or b.close * 1e-5,
                                   color=col, alpha=0.85))
    if sm.get("closed") and sm.get("exit") and sm.get("avg"):
        x_in, x_out = _ts(fills[0]["time_utc"]) / 86400, _ts(fills[-1]["time_utc"]) / 86400
        zone = good if win else bad
        ax.axvspan(x_in, x_out, color=zone, alpha=0.07, zorder=0)
        lo, hi = sorted((sm["avg"], sm["exit"]))
        ax.add_patch(plt.Rectangle((x_in, lo), max(x_out - x_in, w), hi - lo or hi * 1e-5, color=zone, alpha=0.18,
                                   zorder=1, label="прибыль" if win else "убыток"))
    for f in fills:
        x = _ts(f["time_utc"]) / 86400
        px = _f(f.get("price"))
        act = f.get("action", "")
        if act == "открыта":
            ax.scatter([x], [px], marker="^" if side == "лонг" else "v", s=110, color="#1565c0", zorder=5,
                       edgecolors="white", label="вход (купили)" if side == "лонг" else "вход (продали в шорт)")
        elif act == "добор":
            ax.scatter([x], [px], marker="o", s=45, color="#1565c0", zorder=5, edgecolors="white", label="добор")
        else:
            ax.scatter([x], [px], marker="X", s=110, color="#000000", zorder=6, edgecolors="white", label="выход")
    if sm.get("avg"):
        ax.axhline(sm["avg"], color="#1565c0", linestyle=":", linewidth=1, label=f"средняя цена входа {sm['avg']:.6g}")
    if stop:
        ax.axhline(stop, color=bad, linestyle="--", linewidth=1, label=f"стоп (защита) {stop:.6g}")
    if target:
        ax.axhline(target, color=good, linestyle="--", linewidth=1, label=f"цель {target:.6g}")
    if view:
        ax.set_xlim(view[0].t / 86400 - w, view[-1].t / 86400 + w)
    ticks = [t for t in ax.get_xticks() if ax.get_xlim()[0] <= t <= ax.get_xlim()[1]]
    ax.set_xticks(ticks)
    ax.set_xticklabels([datetime.fromtimestamp(t * 86400, timezone.utc).strftime("%d.%m %H:%M") for t in ticks],
                       fontsize=7)
    ax.set_title(title, fontsize=11, fontweight="bold")
    ax.set_ylabel(f"цена {coin}, $", fontsize=8)
    ax.tick_params(axis="y", labelsize=7)
    ax.grid(alpha=0.25)
    seen = {}
    for hh, ll in zip(*ax.get_legend_handles_labels()):
        seen.setdefault(ll, hh)
    if seen:
        ax.legend(seen.values(), seen.keys(), fontsize=7, loc="best", framealpha=0.85)

    tx.axis("off")
    if sm:
        res = sm["result"]
        head = (f"{'ПРИБЫЛЬ' if win else 'УБЫТОК'}  {res:+,.2f} $  ({sm['pct']:+.2f}% от суммы сделки ${sm['invested']:,.0f})"
                if sm["closed"] else f"Позиция открыта: ${sm['invested']:,.0f}")
        tx.text(0.0, 0.97, head, fontsize=12, fontweight="bold", color=(good if win else bad) if sm["closed"] else "#333",
                va="top", transform=tx.transAxes, parse_math=False)
        lines = []
        if sm["closed"]:
            mv = f"цена прошла {sm['move']:+.2f}% в нашу сторону" if sm["move"] is not None and sm["move"] >= 0 else (
                f"цена ушла {sm['move']:+.2f}% против нас" if sm["move"] is not None else "")
            lines.append(f"Держали {_hold(sm['hold_s'])}; {mv}; комиссии биржи {sm['fee']:.2f} $ (уже вычтены из итога)"
                         + (f"; доборов {sm['adds']}" if sm["adds"] else ""))
        lines.append(f"Почему вошли: {_cut(sm['why_in'], 110) or '—'}")
        if sm["brain_in"]:
            lines.append(f"Мозг на входе: {_cut(sm['brain_in'], 105)}")
        if sm["closed"]:
            lines.append(f"Почему вышли: {_cut(sm['why_out'], 110) or '—'}")
        if side == "шорт":
            lines.append("Шорт: сначала продали взаймы, потом откупили дешевле — зарабатываем, когда цена падает.")
        per = "час" if bar_s >= 3600 else f"{bar_s // 60} мин"
        lines.append(f"Как читать: свеча = {'1 ' if bar_s >= 3600 else ''}{per}; зелёная — цена за {per} выросла, "
                     f"красная — упала; тонкая линия — размах цены за {per}.")
        tx.text(0.0, 0.70, "\n".join(lines), fontsize=8, va="top", transform=tx.transAxes, linespacing=1.5,
                parse_math=False)
    fig.text(0.99, 0.005, "время UTC · бумажный счёт (учебные деньги)", ha="right", fontsize=6, color="#777")
    buf = io.BytesIO()
    fig.subplots_adjust(left=0.08, right=0.96, top=1 - 0.31 / (6.2 + rv_h), bottom=0.19 / (6.2 + rv_h))
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


_DESK_RU = {"вход": "Вход", "выход": "Выход", "риск": "Риск", "режим": "Режим рынка", "издержки": "Издержки",
            "кванты": "Кванты"}
_WRAP = 100


def _review_lines(rv: dict) -> dict:
    import textwrap
    br = rv.get("brain") or {}
    desks = [(_DESK_RU.get(d, d), float(v.get("score") or 0), _cut(v.get("note", ""), 85))
             for d, v in (br.get("desks") or {}).items()]
    return {"pe": [f"{k}: {x}" for k, x in (("Вход", rv.get("entry")), ("Выход", rv.get("exit")),
                                              ("Рынок", rv.get("market"))) if x],
            "desks": desks, "verdict": br.get("verdict", ""), "total": br.get("total"),
            "lesson": textwrap.wrap(_cut(rv.get("lesson", ""), 300), _WRAP)[:3],
            "apply": textwrap.wrap(_cut(rv.get("apply", ""), 200), _WRAP)[:2],
            "process": rv.get("process", ""), "outcome": rv.get("outcome", "")}


def _review_height(rv: dict | None) -> float:
    """Высота блока «Выводы» в дюймах; 0 — блока нет (разбора нет)."""
    if not rv:
        return 0.0
    L = _review_lines(rv)
    n = 2 + len(L["pe"]) + len(L["desks"]) + (1 if L["verdict"] else 0) + len(L["lesson"]) + len(L["apply"]) + 1
    return 0.5 + n * 0.21


def _review_panel(ax, rv: dict, plt) -> None:
    """Выводы по сделке: процесс и итог, рапорт каждого отдела со шкалой оценки, слово мозга, урок."""
    import textwrap
    L = _review_lines(rv)
    good, bad, mid, ink = "#2e7d32", "#c62828", "#ef6c00", "#1d2433"
    ax.axis("off")
    ax.set_xlim(0, 1), ax.set_ylim(0, 1)
    ax.add_patch(plt.Rectangle((0, 0), 1, 1, color="#f6f7fb", ec="#e3e6ee", lw=1, transform=ax.transAxes))
    rows = 2 + len(L["pe"]) + len(L["desks"]) + (1 if L["verdict"] else 0) + len(L["lesson"]) + len(L["apply"]) + 1
    step = 1 / (rows + 0.6)
    y = 1 - step * 0.8

    def T(x, yy, t, **kw):
        ax.text(x, yy, t, transform=ax.transAxes, va="center", parse_math=False, **kw)

    T(0.015, y, "ВЫВОДЫ ПО СДЕЛКЕ", fontsize=10.5, fontweight="bold", color=ink)
    col = {"хорошо": good, "нормально": mid, "плохо": bad}
    T(0.40, y, f"процесс: {L['process'] or '—'}", fontsize=8.5, fontweight="bold", color=col.get(L["process"], ink))
    T(0.62, y, f"итог: {L['outcome'] or '—'}", fontsize=8.5, fontweight="bold", color=col.get(L["outcome"], ink))
    y -= step
    for ln in L["pe"]:
        T(0.015, y, _cut(textwrap.shorten(ln, 120, placeholder="…"), 125), fontsize=7.8, color=ink)
        y -= step
    if L["desks"]:
        y -= step * 0.2
        T(0.015, y, "Отделы:", fontsize=8.5, fontweight="bold", color=ink)
        y -= step
        for name, sc, note in L["desks"]:
            c = good if sc > 0.05 else bad if sc < -0.05 else "#9aa0aa"
            T(0.03, y, name, fontsize=7.8, color=ink)
            ax.add_patch(plt.Rectangle((0.15, y - step * 0.25), 0.12, step * 0.5, color="#e3e6ee", transform=ax.transAxes))
            ax.add_patch(plt.Rectangle((0.21, y - step * 0.25), 0.06 * max(-1, min(1, sc)), step * 0.5, color=c,
                                       transform=ax.transAxes))
            T(0.285, y, f"{sc:+.1f}", fontsize=7.5, color=c, fontweight="bold")
            T(0.33, y, note, fontsize=7.6, color=ink)
            y -= step
    if L["verdict"]:
        v = L["verdict"]
        c = good if v.startswith("сильн") else bad if v.startswith("слаб") else mid
        T(0.015, y, f"Мозг: {v}" + (f"  ({L['total']:+.2f})" if L["total"] is not None else ""), fontsize=9,
          fontweight="bold", color=c)
        y -= step
    for i, ln in enumerate(L["lesson"]):
        T(0.015, y, ("Урок: " if i == 0 else "          ") + ln, fontsize=8.3, fontweight="bold" if i == 0 else None,
          color="#1565c0")
        y -= step
    for i, ln in enumerate(L["apply"]):
        T(0.015, y, ("Что меняем: " if i == 0 else "                     ") + ln, fontsize=7.8, color="#555")
        y -= step


def load_review(state_dir: Path, tid: str) -> dict | None:
    """Разбор сделки из базы tradedb (<state>/tradedb/ГГГГ-ММ/<tid>.json): урок и рапорт отделов."""
    import json
    for p in sorted((Path(state_dir) / "tradedb").glob(f"*/{tid}.json"), reverse=True):
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        les = rec.get("lesson") or None
        if les and rec.get("brain_review"):
            les = dict(les, brain=rec["brain_review"])
        return les
    return None


def caption(text: str, fills: list[dict]) -> str:
    """Подпись: микроотчёт о закрытии + обоснование входа."""
    first = fills[0] if fills else {}
    why_in = first.get("reason", "")
    brain_in = first.get("brain", "")
    extra = ""
    if why_in and first.get("action") == "открыта":
        extra = f"\n   вход: {why_in}" + (f"\n   мозг на входе: {brain_in}" if brain_in else "")
    out = text + extra
    return out if len(out) <= CAPTION_MAX else out[:CAPTION_MAX - 1] + "…"


def trade_fills(trades_csv: Path, tid: str) -> list[dict]:
    """Все строки позиции, в которую входит сделка №tid: от её «открыта» до закрытия (или до конца)."""
    try:
        with trades_csv.open(newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError:
        return []
    idx = next((i for i, r in enumerate(rows) if r.get("id", "").lower() == tid.lower()), None)
    if idx is None:
        return []
    bot, coin = rows[idx]["bot"], rows[idx]["coin"]
    same = [i for i, r in enumerate(rows) if r["bot"] == bot and r["coin"] == coin]
    start = max((i for i in same if i <= idx and rows[i]["action"] == "открыта"), default=idx)
    end = next((i for i in same if i >= idx and rows[i]["action"] == "закрыта"), same[-1])
    return [rows[i] for i in same if start <= i <= end]
