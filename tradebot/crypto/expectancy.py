"""Ожидание на сделку по каждому боту и отсев убыточных (Станислав 02.12 00:00: «если бы ты делал аудит каждый час,
к вечеру я бы не наблюдал эту картину»).

Главная причина минуса 01.12 — асимметрия: средняя прибыль в 5–40 раз меньше среднего убытка. Механизмы работали, но
никто не считал, зарабатывает ли каждый бот. Теперь раз в час по каждому боту за сутки: средняя прибыль, средний
убыток, доля плюсовых и ожидание на сделку (итог закрытия в trades.csv — уже после комиссии выхода).

Отсев: ожидание < 0 на ≥ MIN_N сделках за сутки → директива мозгу «не входить» в обе стороны на 24 ч (только снижение
риска, выходы и стопы работают). Капитал бота остаётся у счёта и идёт ботам с плюсом через распределитель/книгу режимов.
Повторно один бот не выключается, пока действует прошлая директива.

03.12 (Ц-47: сетка за сутки — 34 лонга −1,13$ на сделку и 13 шортов −0,16$, а отсев запретил ОБЕ стороны на 24 ч;
в режиме «падение» это закрыло сетке именно ту сторону, которую дал отдел режима): каждая сторона отсеивается по
своему ожиданию и только на своих ≥ MIN_N сделках. Сторона без достаточной истории не запрещается.
"""
from __future__ import annotations

import csv
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

MIN_N = 20
HOURS = 24
TAG = "отсев по ожиданию"
REPEAT_S = 1200


def _ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


def stats(state_dir: Path, now: float, hours: float = HOURS, by_side: bool = False) -> dict:
    """{бот: {n, win, avg_win, avg_loss, exp, total}} по закрытиям за hours; by_side — ключ (бот, сторона)."""
    out: dict[str, list[float]] = {}
    try:
        with (Path(state_dir) / "trades.csv").open(newline="") as fh:
            rows = deque(csv.DictReader(fh), maxlen=50000)
    except OSError:
        return {}
    since = now - hours * 3600
    # 02.12: после SIGKILL позиция закрывалась в журнале второй раз сразу после перезапуска (в счёте — одно, последнее
    # закрытие); у строк разные номера, позицию узнаём по боту, монете, стороне и средней цене входа. Из двух закрытий
    # одной позиции в пределах REPEAT_S считаем последнее; закрытия дальше по времени — разные сделки (лесенка).
    def pos(r):
        return r.get("bot"), r.get("coin"), r.get("side"), r.get("avg_entry")
    seen: dict = {}
    for r in rows:
        if "закрыта" not in (r.get("action") or ""):
            continue
        t = _ts(r.get("time_utc", ""))
        k = pos(r) if (r.get("action") == "закрыта" and r.get("avg_entry")) else None
        if k is not None:
            prev = seen.get(k)
            if prev is not None and t - prev[0] <= REPEAT_S:
                pt, pbot, pv = prev
                out[pbot].remove(pv)                 # раннее закрытие — фантом, остаётся последнее
        if t < since:
            continue
        try:
            v = float(r.get("result_usd") or 0)
        except ValueError:
            continue
        b = r.get("bot") or "?"
        if by_side:
            b = (b, r.get("side") or "?")
        out.setdefault(b, []).append(v)
        if k is not None:
            seen[k] = (t, b, v)
    out = {b: v for b, v in out.items() if v}
    res = {}
    for bot, v in out.items():
        w = [x for x in v if x > 0]
        lo = [x for x in v if x <= 0]
        res[bot] = {"n": len(v), "win": len(w) / len(v), "avg_win": sum(w) / len(w) if w else 0.0,
                    "avg_loss": sum(lo) / len(lo) if lo else 0.0, "exp": sum(v) / len(v), "total": sum(v)}
    return res


def line(bot: str, s: dict, name: str | None = None) -> str:
    return (f"{name or bot}: +${s['avg_win']:.2f} / −${abs(s['avg_loss']):.2f} / {s['win']:.0%} / "
            f"{s['exp']:+.2f}$ на сделку ({s['n']}, итог {s['total']:+,.0f}$)")


def cull(eng, book: str, now: float, st: dict | None = None) -> list[str]:
    """Выключить директивой ботов с ожиданием < 0 на ≥ MIN_N сделках. Возвращает строки «кого и почему»."""
    from . import directives
    st = st if st is not None else stats(eng.cfg.state_dir, now, by_side=True)
    bk = directives.get(eng)
    names = getattr(eng, "names", {}) or {}
    out = []
    for key, s in sorted(st.items(), key=lambda kv: kv[1]["exp"]):
        if s["n"] < MIN_N or s["exp"] >= 0:
            continue
        bot, side = key if isinstance(key, tuple) else (key, None)
        want = {"лонг": ("no_long",), "шорт": ("no_short",)}.get(side, ("no_long", "no_short"))
        kinds = {d["kind"] for d in bk.active(now, bot) if d["bot"] == bot}
        new = [k for k in want if k not in kinds]
        if not new:
            continue
        what = f"{side}и" if side in ("лонг", "шорт") else "сделок"
        why = (f"{TAG}: за сутки {s['n']} {what}, ожидание {s['exp']:+.2f}$ на сделку "
               f"(прибыль {s['avg_win']:.2f}$, убыток {s['avg_loss']:.2f}$, плюсовых {s['win']:.0%})")
        for k in new:
            bk.add(book, bot, "*", k, str(HOURS), why, now)
        side_txt = f" в {side}" if side in ("лонг", "шорт") else ""
        out.append(f"⛔ {names.get(bot, bot)}: входы{side_txt} выключены на {HOURS} ч — {why}")
    return out


def report(eng, book: str, now: float, top: int = 5) -> str:
    """Блок для отчёта: четыре цифры по каждому боту (основной — все, арена — худшие и лучшие)."""
    st = stats(eng.cfg.state_dir, now)
    if not st:
        return f"📊 {book}: закрытых сделок за сутки нет"
    names = getattr(eng, "names", {}) or {}
    rows = sorted(st.items(), key=lambda kv: kv[1]["exp"])
    if book == "арена" and len(rows) > 2 * top:
        rows = rows[:top] + rows[-top:]
    return (f"📊 {book} за сутки (прибыль / убыток / плюсовых / ожидание):\n"
            + "\n".join("   " + line(b, s, names.get(b)) for b, s in rows))
