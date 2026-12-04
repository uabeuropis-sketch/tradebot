"""Б-2 / Д-3 (03.12, план «до фондов»): доли ядра основного по свежей результативности, как риск-бюджет мульти-менеджера.

У фондов: каждой команде риск-бюджет, проигравшая механически теряет капитал, выигравшая получает больше — раз в день.
У нас: раз в час, по переоценке (P&L с открытыми позициями, а не только закрытые сделки).

Как считаем. Раз в час снимок каждого рукава ядра: накопленный результат = капитал в работе − выделенный капитал
(реализованное − комиссии − фандинг + переоценка открытых) и число закрытых сделок. Результат за окно WINDOW_H —
разница снимков, делённая на капитал рукава в начале окна. Множитель доли m = 1 + K × результат, в рамках 0,5…1,5.
Д-3: на окне ≥ CUT_TRADES закрытых сделок и минус по переоценке — m не выше 0,5 (доля вдвое).
Новые веса = базовые книги режимов × m, нормировка к той же сумме ядра, каждая не меньше 5% и не больше 50%
(закон #282). Стратегия с нулевой долей в режиме остаётся с нулём: книга режимов главнее.

Режимы `BOOK_PERF`: off — ничего; shadow (по умолчанию) — двойник: веса только считаются и пишутся в book_perf.json,
а каждый час сравнивается результат «как есть» и «с наклоном» на одних и тех же рукавах; on — веса применяются
(только по карточке после двойника ≥6 ч и ≥30 сделок, docs/STRATEGY_PROCESS_RU.md).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

WINDOW_H = 72
K = 5.0                 # +10% за окно → доля ×1,5
M_MIN, M_MAX = 0.5, 1.5
FLOOR, CAP = 0.05, 0.5
CUT_TRADES = 30
FILE = "book_perf.json"

_STATE: dict = {"mult": {}, "why": {}}


def mode() -> str:
    v = os.getenv("BOOK_PERF", "shadow").lower()
    return v if v in ("off", "shadow", "on") else "shadow"


def _core(sleeves: dict) -> dict:
    return {b: s for b, s in sleeves.items() if not b.startswith("sch_")}


def snapshot(sleeves: dict, prices: dict, t: float) -> dict:
    # 03.12 одна мерка на всю систему (honest.py, конвейер А-5): закрыто − комиссии − фандинг + переоценка открытых
    from . import honest
    pnl, eq, n = {}, {}, {}
    for b, s in _core(sleeves).items():
        r = honest.row(s, prices)
        pnl[b] = r["total"]
        eq[b] = round(s.equity(prices), 4)
        n[b] = r["n"]
    return {"t": float(t), "pnl": pnl, "eq": eq, "n": n}


def multipliers(snaps: list, window_h: float = WINDOW_H) -> tuple[dict, dict]:
    """Множитель доли и причина для каждого рукава по снимкам (старые → новые)."""
    if len(snaps) < 2:
        return {}, {}
    now = snaps[-1]
    t0 = now["t"] - window_h * 3600
    base = next((s for s in snaps if s["t"] >= t0 - 1), snaps[0])
    if base is now:
        return {}, {}
    mult, why = {}, {}
    for b, p in now["pnl"].items():
        if b not in base["pnl"]:
            continue
        cap = max(base["eq"].get(b, 0.0), 1.0)
        ret = (p - base["pnl"][b]) / cap
        trades = now["n"].get(b, 0) - base["n"].get(b, 0)
        if abs(ret) > 0.5 or trades < 0:         # обнуление счёта или перенос капитала — разрыв данных, не результат
            continue
        m = max(M_MIN, min(M_MAX, 1 + K * ret))
        note = f"{ret:+.1%} по переоценке за {(now['t'] - base['t']) / 3600:.0f} ч, сделок {trades}"
        if trades >= CUT_TRADES and ret < 0:
            m = min(m, 0.5)
            note += " — Д-3: минус на ≥30 сделках, доля вдвое"
        mult[b], why[b] = round(m, 3), note
    return mult, why


def tilt(w: dict, mult: dict) -> dict:
    """Наклонить доли ядра по множителям; сумма ядра та же, каждая с долей > 0 — от 5% до 50% (если хватает места)."""
    core = {b: v for b, v in w.items() if not b.startswith("sch_") and v > 0}
    if len(core) < 2 or not mult:
        return dict(w)
    S = sum(core.values())
    raw = {b: v * mult.get(b, 1.0) for b, v in core.items()}
    tot = sum(raw.values()) or 1.0
    x = {b: v / tot for b, v in raw.items()}            # доли внутри ядра
    lo = min(FLOOR / S, 1.0 / len(x))
    hi = max(CAP / S, 1.0 / len(x))
    for _ in range(10):                                  # рамки: зажимаем и раздаём остаток свободным
        fixed = {b: min(max(v, lo), hi) for b, v in x.items()}
        free = [b for b in x if lo < x[b] < hi]
        rest = 1.0 - sum(fixed.values())
        if abs(rest) < 1e-9 or not free:
            x = fixed
            break
        ft = sum(fixed[b] for b in free) or 1.0
        x = {b: fixed[b] + (rest * fixed[b] / ft if b in free else 0.0) for b in fixed}
    out = dict(w)
    for b, v in x.items():
        out[b] = v * S
    return out


def apply(w: dict) -> dict:
    """Вызов из regime_book.main_weights: в режиме on — наклон, иначе доли как есть."""
    if mode() != "on":
        return w
    return tilt(w, _STATE.get("mult") or {})


def hour(e) -> str:
    """Раз в час из engine._v2_hour (основной счёт): снимок, множители, двойник «как есть» против «с наклоном»."""
    if mode() == "off" or getattr(e, "arena_names", None) is not None or not getattr(e, "persist", False):
        return ""
    from . import regime_book
    f = Path(e.cfg.state_dir) / FILE
    try:
        d = json.loads(f.read_text()) if f.exists() else {}
    except (OSError, ValueError):
        d = {}
    snaps = d.get("snaps", [])
    snap = snapshot(e.account.sleeves, e.prices or {}, float(e.now or 0))
    prev = snaps[-1] if snaps else None
    sh = d.get("shadow") or {"base": 0.0, "tilt": 0.0, "hours": 0, "trades": 0, "since": snap["t"]}
    lw = d.get("last") or {}
    if prev and lw.get("base") and lw.get("tilt"):       # двойник: доход прошлого часа при прошлых весах
        rb = rt = 0.0
        for b, p in snap["pnl"].items():
            if b in prev["pnl"]:
                r = (p - prev["pnl"][b]) / max(prev["eq"].get(b, 0.0), 1.0)
                rb += lw["base"].get(b, 0.0) * r
                rt += lw["tilt"].get(b, 0.0) * r
        sh["base"] = round(sh["base"] + rb, 6)
        sh["tilt"] = round(sh["tilt"] + rt, 6)
        sh["hours"] += 1
        sh["trades"] += sum(max(0, snap["n"].get(b, 0) - prev["n"].get(b, 0)) for b in snap["n"])
    from . import epoch                                   # 04.12: снимки старого счёта не наклоняют доли нового
    t_cut = epoch.cut(e.cfg.state_dir, main=True)
    snaps = [s for s in snaps if s["t"] >= max(snap["t"] - (WINDOW_H + 2) * 3600, t_cut)] + [snap]
    mult, why = multipliers(snaps)
    _STATE["mult"], _STATE["why"] = mult, why
    key = regime_book.main_key(e)
    base = {}
    if key:
        saved = os.environ.get("BOOK_PERF")
        os.environ["BOOK_PERF"] = "shadow"               # базовые веса без наклона
        try:
            base = regime_book.main_weights(key, e)
        finally:
            if saved is None:
                os.environ.pop("BOOK_PERF", None)
            else:
                os.environ["BOOK_PERF"] = saved
    tw = tilt(base, mult) if base else {}
    out = {"mode": mode(), "t": snap["t"], "regime": key, "snaps": snaps, "shadow": sh,
           "last": {"base": {b: round(v, 4) for b, v in base.items()},
                    "tilt": {b: round(v, 4) for b, v in tw.items()},
                    "mult": mult, "why": why}}
    try:
        f.write_text(json.dumps(out, ensure_ascii=False))
    except OSError as ex:
        print(f"booktilt write error: {ex}", flush=True)
    return text(out)


def load(state_dir) -> None:
    """При старте процесса вернуть множители из файла (чтобы режим on не ждал часа)."""
    try:
        d = json.loads((Path(state_dir) / FILE).read_text())
        _STATE["mult"] = d.get("last", {}).get("mult", {}) or {}
        _STATE["why"] = d.get("last", {}).get("why", {}) or {}
    except (OSError, ValueError):
        pass


def text(d: dict) -> str:
    last, sh = d.get("last") or {}, d.get("shadow") or {}
    rows = [f"Доли по свежей результативности (Б-2), режим {d.get('mode')}:"]
    for b, v in (last.get("tilt") or {}).items():
        bv = (last.get("base") or {}).get(b, 0.0)
        rows.append(f"• {b}: {bv:.0%} → {v:.0%} ({(last.get('why') or {}).get(b, 'нет истории')})")
    rows.append(f"Двойник за {sh.get('hours', 0)} ч, сделок {sh.get('trades', 0)}: как есть {sh.get('base', 0):+.2%}, "
                f"с наклоном {sh.get('tilt', 0):+.2%}.")
    return "\n".join(rows)
