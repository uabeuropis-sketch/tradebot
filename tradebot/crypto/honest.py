"""Честная мерка стратегии (А-5, 03.12.2026, план «до фондов»): результат С ОТКРЫТЫМИ позициями.

Проблема (чекап 01.12 и сверка с фондами 03.12): лесенки и DCA «выигрывают» 90–100% закрытых сделок, потому что
плюсы закрывают, а минусы держат открытыми. Комитет и балл готовности смотрели на закрытые сделки — и хвалили того,
кто прячет убыток. У фондов результат команды — всегда по переоценке (mark-to-market) на каждый вечер, закрыта
позиция или нет.

Мерка одна для всех мест (комитет, конвейер арена → кошелёк → ядро, балл готовности, доли ядра booktilt.py):
    закрыто      = реализованное − комиссии − фандинг            (то, что «показывали» раньше)
    открыто      = Σ qty × (цена − средняя)                       (переоценка открытых)
    с открытыми  = закрыто + открыто = капитал рукава − выделенный  (как Sleeve.equity − capital и booktilt.snapshot)
Флаг «прячет минус»: закрыто в плюсе, а с открытыми — в минусе (или открытый минус больше половины закрытого плюса).
Неделя с открытыми — книга прибыли pnl_book.csv за полные сутки + текущий день от последнего снимка pnl_snap.json.

Файл <state_dir>/honest.json раз в час (из toolkit.tick) и на комитете — в ветку reports, его читает балл готовности.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

FILE = "honest.json"


def _read(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


def row(s, prices: dict) -> dict:
    """Мерка одного рукава. s — Sleeve или словарь из state.json (account.to_dict)."""
    g = (lambda k, d=0.0: s.get(k, d)) if isinstance(s, dict) else (lambda k, d=0.0: getattr(s, k, d))
    pos = g("positions", {}) or {}
    opn, miss = 0.0, 0
    for c, p in pos.items():
        q, avg = (p.get("qty", 0.0), p.get("avg", 0.0)) if isinstance(p, dict) else (p.qty, p.avg)
        if not q:
            continue
        px = prices.get(c)
        if px is None:
            miss += 1
            continue
        opn += q * (float(px) - avg)
    closed = float(g("realized")) - float(g("fees")) - float(g("funding"))
    r = {"closed": round(closed, 2), "open": round(opn, 2), "total": round(closed + opn, 2),
         "n": int(g("wins", 0) or 0) + int(g("losses", 0) or 0),
         "funding": round(float(g("funding")), 2),
         "npos": sum(1 for p in pos.values() if (p.get("qty") if isinstance(p, dict) else p.qty))}
    if miss:
        r["no_price"] = miss
    r["hides"] = hides(r)
    return r


def hides(r: dict) -> str:
    c, o, t = r["closed"], r["open"], r["total"]
    if c > 0 and t < 0:
        return f"прячет минус: закрыто {c:+,.0f}$, с открытыми {t:+,.0f}$"
    if c > 0 and o < -0.5 * c:
        return f"открытый минус {o:+,.0f}$ больше половины закрытого плюса {c:+,.0f}$"
    return ""


def book(account: dict, prices: dict) -> dict:
    """{бот: мерка} по словарю счёта (state.json → account) или по живым рукавам ({бот: Sleeve})."""
    return {b: row(s, prices or {}) for b, s in (account or {}).items()}


def week(folder: Path, now: float, live: dict) -> dict:
    """Неделя с открытыми: закрытые сутки из pnl_book.csv (сделки + переоценка − комиссии ± фандинг) + текущие сутки
    = живой итог − итог из последнего снимка книги прибыли."""
    from .committee import week_mtm
    folder = Path(folder)
    week0 = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    out = dict(week_mtm(folder, week0))
    snap = (_read(folder / "pnl_snap.json", {}) or {}).get("bots") or {}
    for b, r in live.items():
        o = snap.get(b)
        if o is None:
            continue
        then = o.get("realized", 0.0) - o.get("fees", 0.0) - o.get("funding", 0.0) + o.get("unreal", 0.0)
        out[b] = out.get(b, 0.0) + (r["total"] - then)
    return {b: round(v, 2) for b, v in out.items()}


def state_book(folder: Path, prices: dict | None = None) -> dict:
    """Мерка по сохранённому state.json счёта (для арены из процесса основного и для комитета)."""
    folder = Path(folder)
    st = _read(folder / "state.json", {}) or {}
    px = dict(prices or {})
    if not px:                                   # цены арены — из её ленты (arena_feed.json), иначе из снимка книги
        from .arenaproc import FEED
        px = {**((_read(folder / "pnl_snap.json", {}) or {}).get("px") or {}),
              **((_read(folder / FEED, {}) or {}).get("prices") or {})}
    return book(st.get("account") or {}, px)


def prices_for(state_dir: Path) -> dict:
    """Цены для основного вне движка: лента арены (те же монеты с Bybit) поверх снимка книги прибыли."""
    from .arenaproc import FEED, arena_dir
    return {**((_read(Path(state_dir) / "pnl_snap.json", {}) or {}).get("px") or {}),
            **((_read(arena_dir(state_dir) / FEED, {}) or {}).get("prices") or {})}


def write(state_dir: Path, now: float | None = None, main_live: dict | None = None) -> dict:
    """honest.json: основной и арена — закрыто, с открытыми, неделя с открытыми, флаг «прячет минус»."""
    from .arenaproc import arena_dir
    sd = Path(state_dir)
    now = float(now or time.time())
    main = main_live if main_live is not None else state_book(sd, prices_for(sd))
    ad = arena_dir(sd)
    arena = state_book(ad) if (ad / "state.json").exists() else {}
    out = {"t": now, "rule": "с открытыми = закрыто (сделки − комиссии − фандинг) + переоценка открытых"}
    for name, rows, fold in (("main", main, sd), ("arena", arena, ad)):
        wk = week(fold, now, rows) if rows else {}
        for b, r in rows.items():
            if b in wk:
                r["week"] = wk[b]
        out[name] = rows
        out[name + "_hiding"] = sorted(b for b, r in rows.items() if r.get("hides"))
    try:
        p = sd / FILE
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False))
        tmp.replace(p)
    except OSError:
        pass
    return out


def text(rows: dict, names: dict | None = None, top: int = 10) -> str:
    names = names or {}
    hid = [(b, r) for b, r in rows.items() if r.get("hides")]
    if not hid:
        return "⚖️ Честная мерка: ни один бот не прячет минус в открытых позициях."
    return "⚖️ Честная мерка (с открытыми): " + "; ".join(f"{names.get(b, b)} — {r['hides']}" for b, r in hid[:top])
