"""Отчёты-карточки для Telegram (просьба Станислава 29.11: «красиво, понятными блоками, с инфографикой»).

Дневной и недельный отчёт, а также /report приходят картинкой: плитки с главными цифрами (цветом — хорошо или плохо),
кривая счёта, столбики «кто из ботов заработал», короткая подсказка простыми словами. Подробный текст идёт следом,
как раньше. Рисует matplotlib на сервере, без вызовов ИИ: дёшево (≈0.3 с на картинку). CARDS=off — только текст.
"""
from __future__ import annotations

import io
import os
from datetime import datetime, timezone

CARDS = os.getenv("CARDS", "on").lower() not in ("off", "no", "0")

GOOD, BAD, NEUTRAL, INK, MUTED, BG, TILE = "#2e7d32", "#c62828", "#1565c0", "#1d2433", "#6b7280", "#f6f7fb", "#ffffff"


def available() -> bool:
    try:
        import matplotlib  # noqa: F401
        return True
    except ImportError:
        return False


def snapshot(eng, title: str, period: str = "day") -> dict:
    """Срез цифр под замком движка; рисуем потом, вне замка. period: day — за сутки, week — за неделю."""
    p = eng.prices
    eq = eng.account.equity(p)
    cap = eng.cfg.paper_capital
    day = (eng.now or 0) // 86400
    base_eq, base_bots = None, {}
    if period == "week" and eng.week_start:
        base_eq, base_bots = eng.week_start[1], eng.week_start[2]
    else:
        prev = [x for x in eng.bot_daily if x[0] < day]
        if prev:
            base_bots = prev[-1][1]
        base_eq = getattr(eng, "day_start_equity", None)
    from . import pauses as _pz
    bots = []
    for b, s in eng.account.sleeves.items():
        now_b = s.equity(p)
        ref = base_bots.get(b, s.capital)
        bots.append({"name": eng.names.get(b, b), "change": now_b - ref, "equity": now_b,
                     "wins": s.wins, "n": s.wins + s.losses, "paused": b in eng.bot_paused and _pz.blocks(eng, b)})
    since = (eng.now or 0) - (7 if period == "week" else 3) * 86400
    curve = [(t, v) for t, v in eng.equity_log if t >= since]
    return {"title": title, "period": period, "now": eng.now or 0, "equity": eq, "capital": cap,
            "change": (eq / base_eq - 1) if base_eq else None, "total": eq / cap - 1, "dd": eq / eng.peak - 1,
            "lev": eng.account.notional(p) / max(eq, 1), "mult": eng.mult, "paused": eng.paused,
            "live": eng.cfg.live, "bots": bots, "curve": curve}


def _tip(d: dict) -> str:
    """Одна подсказка простыми словами — по правилам, без ИИ."""
    ch, dd = d["change"] or 0.0, d["dd"]
    per = "неделю" if d["period"] == "week" else "сутки"
    if d["paused"]:
        return f"Бот на паузе ({d['paused']}): новые сделки не открываются, стопы открытых позиций работают."
    if dd <= -0.10:
        return f"Просадка {dd:.0%} от пика — близко к тормозу. Мозг уже урезает размеры, при −15% корзина встанет на паузу."
    if ch <= -0.02:
        return f"Тяжёлые {per}: {ch:+.1%}. Это бумага и обучение — правила не меняем после одного плохого отрезка."
    if ch >= 0.02:
        return f"Хорошие {per}: {ch:+.1%}. Прибыль фиксируют сами боты по своим целям; плечо не повышаем на радостях."
    return f"Спокойные {per}: {ch:+.1%}. Боты работают по правилам, мозг проверяет каждую сделку."


def _plain(t: str) -> str:
    """Эмодзи в шрифте сервера нет — на картинке убираем (в подписи к фото они остаются)."""
    return "".join(ch for ch in t if ord(ch) < 0x2200 or 0x2500 <= ord(ch) < 0x25A0).strip()


def render(d: dict) -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(8.4, 7.2), dpi=110, facecolor=BG)
    when = datetime.fromtimestamp(d["now"], timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    mode = "ЖИВЫЕ ДЕНЬГИ" if d["live"] else "бумажный счёт · обучение"
    fig.text(0.04, 0.955, _plain(d["title"]), fontsize=17, fontweight="bold", color=INK)
    fig.text(0.04, 0.925, f"{when} · {mode}", fontsize=9, color=MUTED)

    per = "за неделю" if d["period"] == "week" else "за сутки"
    ch = d["change"]
    tiles = [("Счёт", f"${d['equity']:,.0f}", f"{d['total']:+.2%} с начала", GOOD if d["total"] >= 0 else BAD),
             (per.capitalize(), "—" if ch is None else f"{ch:+.2%}",
              "" if ch is None else f"{ch * d['equity'] / (1 + ch):+,.0f} $", NEUTRAL if ch is None else (GOOD if ch >= 0 else BAD)),
             ("Просадка от пика", f"{d['dd']:.1%}", "тормоз при −15%", GOOD if d["dd"] > -0.05 else (BAD if d["dd"] <= -0.10 else "#ef6c00")),
             ("Позиции / счёт", f"{d['lev']:.2f}x", f"потолок плеча {d['mult']:g}x", NEUTRAL)]
    for i, (name, big, small, col) in enumerate(tiles):
        x = 0.04 + i * 0.235
        ax = fig.add_axes([x, 0.775, 0.215, 0.125])
        ax.set_xlim(0, 1), ax.set_ylim(0, 1), ax.axis("off")
        ax.add_patch(plt.Rectangle((0, 0), 1, 1, color=TILE, ec="#e3e6ee", lw=1, transform=ax.transAxes))
        ax.add_patch(plt.Rectangle((0, 0), 0.03, 1, color=col, transform=ax.transAxes))
        ax.text(0.09, 0.78, name, fontsize=8.5, color=MUTED, va="center", parse_math=False)
        ax.text(0.09, 0.45, big, fontsize=15, fontweight="bold", color=col, va="center", parse_math=False)
        ax.text(0.09, 0.15, small, fontsize=7.5, color=MUTED, va="center", parse_math=False)

    ax = fig.add_axes([0.08, 0.47, 0.88, 0.25], facecolor=TILE)
    cv = d["curve"]
    if len(cv) >= 2:
        xs = [t / 86400 for t, _ in cv]
        ys = [v for _, v in cv]
        col = GOOD if ys[-1] >= ys[0] else BAD
        ax.plot(xs, ys, color=col, lw=1.8)
        ax.fill_between(xs, ys, min(ys), color=col, alpha=0.12)
        ax.axhline(d["capital"], color=MUTED, ls=":", lw=1)
        ax.set_xlim(xs[0], xs[-1])
        ticks = ax.get_xticks()
        ax.set_xticks([t for t in ticks if xs[0] <= t <= xs[-1]])
        ax.set_xticklabels([datetime.fromtimestamp(t * 86400, timezone.utc).strftime("%d.%m %H:%M") for t in ax.get_xticks()],
                           fontsize=7)
    else:
        ax.text(0.5, 0.5, "Кривая счёта появится через пару часов работы", ha="center", va="center",
                color=MUTED, transform=ax.transAxes)
        ax.set_xticks([])
    ax.set_title("Как менялся счёт" + (" за неделю" if d["period"] == "week" else " за 3 дня") + " (пунктир — стартовые деньги)",
                 fontsize=9.5, color=INK, loc="left")
    ax.tick_params(axis="y", labelsize=7)
    ax.grid(alpha=0.25)
    for s in ax.spines.values():
        s.set_color("#e3e6ee")

    bots = sorted(d["bots"], key=lambda b: b["change"])
    ax = fig.add_axes([0.25, 0.1, 0.71, 0.3], facecolor=TILE)
    if bots:
        ys = range(len(bots))
        vals = [b["change"] for b in bots]
        ax.barh(list(ys), vals, color=[GOOD if v >= 0 else BAD for v in vals], height=0.6)
        ax.set_yticks(list(ys))
        ax.set_yticklabels([b["name"] + (" (пауза)" if b["paused"] else "") for b in bots], fontsize=8)
        span = max(abs(v) for v in vals) or 1
        ax.set_xlim(-span * 1.1, span * 1.6)
        for y, b in zip(ys, bots):
            lab = f"{b['change']:+,.2f} $" + (f" · в плюсе {b['wins']}/{b['n']}" if b["n"] else "")
            x = (b["change"] if b["change"] >= 0 else 0) + span * 0.03   # подпись справа: у минуса — от нуля
            ax.text(x, y, lab, va="center", ha="left", fontsize=7.5, color=INK, parse_math=False)
        ax.axvline(0, color=MUTED, lw=0.8)
    ax.set_title(f"Кто из ботов заработал {per}", fontsize=9.5, color=INK, loc="left")
    ax.tick_params(axis="x", labelsize=7)
    ax.grid(axis="x", alpha=0.25)
    for s in ax.spines.values():
        s.set_color("#e3e6ee")

    fig.text(0.04, 0.035, "Подсказка: " + _tip(d), fontsize=9, color=INK, parse_math=False, wrap=True)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()


def caption(d: dict) -> str:
    ch = d["change"]
    per = "за неделю" if d["period"] == "week" else "за сутки"
    return (f"{d['title']}: счёт ${d['equity']:,.0f}"
            + ("" if ch is None else f", {per} {ch:+.2%}") + f", просадка {d['dd']:.1%}. Подробности ниже 👇")


# ---------- отчёт о строительстве модели (progress.daily) карточкой ----------
_MARK = {"✅": (GOOD, "доволен"), "⚠️": ("#ef6c00", "есть вопросы"), "❌": (BAD, "недоволен")}


def progress_render(day_label: str, secs: list[tuple[str, str, str, str]], releases: list[str]) -> bytes:
    """Карточка «Строим универсального солдата»: шкала готовности, по строке на отдел с цветной меткой,
    «сделано» и «дальше» — простыми строками. Данные — progress.sections() как есть."""
    import textwrap

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    W = 92
    rows = []
    for name, mark, did, change in secs:
        col, word = _MARK.get(mark, (MUTED, ""))
        body = ([(x, INK) for x in textwrap.wrap("Сделано: " + _plain(did), W)]
                + [(x, NEUTRAL) for x in textwrap.wrap("Дальше: " + _plain(change), W)])
        rows.append((name, col, word, body[:6]))
    rel = [textwrap.shorten(_plain(r), 95, placeholder="…") for r in releases[:5]]
    line_h = 0.21                                   # дюймы на строку текста
    h = 1.55 + (0.35 + 0.25 * len(rel) if rel else 0.3) + sum(0.42 + line_h * len(b) for *_, b in rows) + 0.3
    fig = plt.figure(figsize=(8.4, h), dpi=110, facecolor=BG)
    y = h - 0.35

    def T(x, yy, s, **kw):
        fig.text(x, yy / h, s, parse_math=False, **kw)

    T(0.04, y, "Строим универсального солдата", fontsize=16, fontweight="bold", color=INK, va="top")
    y -= 0.38
    T(0.04, y, f"{day_label} · отчёт Центра принятия решений о модели", fontsize=9, color=MUTED, va="top")
    y -= 0.35
    ok = sum(1 for s in secs if s[1] == "✅")
    n = max(len(secs), 1)
    ax = fig.add_axes([0.04, (y - 0.22) / h, 0.92, 0.18 / h])
    ax.axis("off"), ax.set_xlim(0, 1), ax.set_ylim(0, 1)
    ax.add_patch(plt.Rectangle((0, 0), 1, 1, color="#e3e6ee"))
    ax.add_patch(plt.Rectangle((0, 0), ok / n, 1, color=GOOD))
    y -= 0.27
    T(0.04, y, f"Отделов в порядке: {ok} из {len(secs)}", fontsize=8.5, color=INK, va="top")
    y -= 0.35
    if rel:
        T(0.04, y, "Выпущено за сутки", fontsize=10, fontweight="bold", color=NEUTRAL, va="top")
        y -= 0.27
        for r in rel:
            T(0.06, y, "• " + r, fontsize=8, color=INK, va="top")
            y -= 0.25
    else:
        T(0.04, y, "Выпусков за сутки нет", fontsize=9, color=MUTED, va="top")
        y -= 0.3
    for name, col, word, body in rows:
        bh = 0.36 + line_h * len(body)
        ax = fig.add_axes([0.04, (y - bh) / h, 0.92, bh / h])
        ax.axis("off"), ax.set_xlim(0, 1), ax.set_ylim(0, 1)
        ax.add_patch(plt.Rectangle((0, 0), 1, 1, color=TILE, ec="#e3e6ee", lw=1))
        ax.add_patch(plt.Rectangle((0, 0), 0.008, 1, color=col))
        T(0.06, y - 0.07, _plain(name), fontsize=10, fontweight="bold", color=INK, va="top")
        T(0.94, y - 0.07, word, fontsize=8.5, fontweight="bold", color=col, va="top", ha="right")
        yy = y - 0.33
        for ln, c in body:
            T(0.06, yy, ln, fontsize=8, color=c, va="top")
            yy -= line_h
        y -= bh + 0.06
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()
