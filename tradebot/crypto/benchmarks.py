"""Эталоны: сверка с топ-трейдерами Hyperliquid (просьба Станислава 03.12: «смотреть кейсы топовых игроков и сравнивать
с нашей торговлей»).

Источник — только публичный API Hyperliquid (кошельки там открыты, каждая позиция видна без задержки). Bybit/Binance
роботом не читаем: их правила это запрещают.

1. Раз в сутки — отбор из таблицы лидеров. Отсев везунчиков: счёт ≥ BENCH_MIN_ACCT, история ≥ BENCH_MIN_DAYS дней,
   прибыль за всё время и за месяц > 0, худшая просадка счёта ≤ BENCH_MAX_DD, плечо ≤ BENCH_MAX_LEV. Оценка — доход
   месяца на единицу просадки. В эталоны — BENCH_TOP лучших.
2. Раз в BENCH_EVERY_S (30 мин) — их открытые позиции и сверка с позициями нашего основного счёта: монета, где
   большинство эталонов стоит против нас, — «повод пересмотреть сигнал», НЕ сигнал копировать.
3. Каждая сверка — строка в benchmarks_log.csv: вечером видно, кто чаще был прав, мы или эталоны.

Это данные и подсказки (как derivs/insight): в правила ботов — только через docs/STRATEGY_PROCESS_RU.md.
"""
from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path

INFO_URL = "https://api.hyperliquid.xyz/info"
BOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
FILE = "benchmarks.json"
LOG = "benchmarks_log.csv"
DAY = 86400


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def on() -> bool:
    return os.getenv("BENCHMARKS", "on").lower() not in ("off", "no", "0")


# ---------- сеть (подменяется в тестах) ----------
def _post(body: dict, timeout: float = 15):
    import requests
    r = requests.post(INFO_URL, json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _board(timeout: float = 60):
    import requests
    r = requests.get(BOARD_URL, timeout=timeout)
    r.raise_for_status()
    return r.json()


# ---------- отбор ----------
def _windows(row: dict) -> dict:
    out = {}
    for w, perf in row.get("windowPerformances") or []:
        try:
            out[w] = {k: float(perf.get(k) or 0) for k in ("pnl", "roi", "vlm")}
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def prefilter(board: dict, n: int = 40) -> list[dict]:
    """Грубый отсев по таблице лидеров: крупный счёт, плюс за всё время и за месяц, есть оборот (не «держатель»)."""
    rows = board.get("leaderboardRows") if isinstance(board, dict) else board
    out = []
    for r in rows or []:
        try:
            acct = float(r.get("accountValue") or 0)
        except (TypeError, ValueError):
            continue
        w = _windows(r)
        m, a = w.get("month", {}), w.get("allTime", {})
        if (acct >= _f("BENCH_MIN_ACCT", 100_000) and m.get("roi", 0) > 0 and a.get("pnl", 0) > 0
                and m.get("vlm", 0) > acct):
            out.append({"addr": r.get("ethAddress"), "name": r.get("displayName") or "", "acct": acct,
                        "roi_month": m["roi"], "pnl_all": a["pnl"], "roi_all": a.get("roi", 0)})
    out.sort(key=lambda x: x["roi_month"], reverse=True)
    return out[:n]


def history_stats(portfolio) -> dict:
    """portfolio — ответ {"type":"portfolio"}: [[окно, {accountValueHistory: [[мс, "значение"], ...]}], ...].
    Возвращает длину истории в днях и худшую просадку счёта за всё время."""
    hist = []
    for w, d in portfolio or []:
        if w == "allTime":
            hist = d.get("accountValueHistory") or []
    pts = []
    for t, v in hist:
        try:
            pts.append((float(t) / 1000, float(v)))
        except (TypeError, ValueError):
            continue
    if len(pts) < 2:
        return {"days": 0.0, "dd": -1.0}
    pk, dd = pts[0][1], 0.0
    for _, v in pts:
        pk = max(pk, v)
        if pk > 0:
            dd = min(dd, v / pk - 1)
    return {"days": (pts[-1][0] - pts[0][0]) / DAY, "dd": dd}


def positions(state) -> tuple[list[dict], float]:
    """clearinghouseState → [{coin, side, ntl, entry, lev}], плечо всего счёта."""
    out = []
    for ap in (state or {}).get("assetPositions") or []:
        p = ap.get("position") or {}
        try:
            szi = float(p.get("szi") or 0)
            ntl = abs(float(p.get("positionValue") or 0))
        except (TypeError, ValueError):
            continue
        if szi == 0:
            continue
        lev = (p.get("leverage") or {}).get("value")
        out.append({"coin": p.get("coin"), "side": 1 if szi > 0 else -1, "ntl": round(ntl, 2),
                    "entry": p.get("entryPx"), "lev": lev})
    try:
        ms = state.get("marginSummary") or {}
        acct = float(ms.get("accountValue") or 0)
        gross = float(ms.get("totalNtlPos") or 0)
        lev = gross / acct if acct > 0 else 0.0
    except (TypeError, ValueError, AttributeError):
        lev = 0.0
    return out, lev


def select(cands: list[dict], post=_post) -> list[dict]:
    """Отсев везунчиков по истории и плечу, оценка «доход месяца на единицу просадки»."""
    keep = []
    for c in cands:
        try:
            st = history_stats(post({"type": "portfolio", "user": c["addr"]}))
            _, lev = positions(post({"type": "clearinghouseState", "user": c["addr"]}))
        except Exception:  # noqa: BLE001 — один кошелёк не роняет отбор
            continue
        if (st["days"] >= _f("BENCH_MIN_DAYS", 90) and st["dd"] >= -_f("BENCH_MAX_DD", 0.25)
                and lev <= _f("BENCH_MAX_LEV", 5)):
            keep.append(dict(c, days=round(st["days"]), dd=round(st["dd"], 4), lev=round(lev, 2),
                             score=round(c["roi_month"] / max(0.02, -st["dd"]), 3)))
        time.sleep(0.2)                                  # вежливо к публичному API
    keep.sort(key=lambda x: x["score"], reverse=True)
    return keep[:int(_f("BENCH_TOP", 10))]


# ---------- сверка ----------
def our_sides(eng) -> dict[str, int]:
    """Чистая сторона основного счёта по монете (сумма всех ботов)."""
    net: dict[str, float] = {}
    for sl in eng.account.sleeves.values():
        for coin, p in getattr(sl, "positions", {}).items():
            if p.qty:
                net[coin] = net.get(coin, 0.0) + p.qty
    return {c: (1 if q > 0 else -1) for c, q in net.items() if q}


def compare(ours: dict[str, int], books: dict[str, list[dict]], top_n: int = 5) -> list[dict]:
    """По каждой нашей монете: сколько из первых top_n эталонов в ней стоят и в какую сторону."""
    out = []
    first = list(books)[:top_n]
    for coin, side in sorted(ours.items()):
        same = against = 0
        for a in first:
            for p in books.get(a, []):
                if p["coin"] == coin:
                    same += p["side"] == side
                    against += p["side"] != side
        out.append({"coin": coin, "our": side, "same": same, "against": against,
                    "flag": against > same and against >= 2})
    return out


def text(d: dict) -> str:
    """Строка для пакета Центру и сводки: кто эталоны и где мы с ними расходимся."""
    if not d or not d.get("traders"):
        return "🏆 Эталоны Hyperliquid: отбора ещё нет"
    tr = d["traders"]
    flags = [x for x in d.get("vs_main", []) if x["flag"]]
    s = (f"🏆 Эталоны Hyperliquid: {len(tr)} кошельков (история ≥{_f('BENCH_MIN_DAYS', 90):.0f} дн., просадка ≤"
         f"{_f('BENCH_MAX_DD', 0.25):.0%}, плечо ≤{_f('BENCH_MAX_LEV', 5):.0f}x), лучший: доход месяца "
         f"{tr[0]['roi_month']:+.0%}, просадка {tr[0]['dd']:.0%}")
    if flags:
        s += "\n   против нас (повод пересмотреть сигнал, не копировать): " + ", ".join(
            f"{x['coin']} мы {'лонг' if x['our'] > 0 else 'шорт'}, против {x['against']} из 5" for x in flags)
    else:
        s += "\n   расхождений с топ-5 по нашим монетам нет"
    return s


def load(state_dir: Path) -> dict:
    try:
        return json.loads((Path(state_dir) / FILE).read_text())
    except (OSError, ValueError):
        return {}


def step(state_dir: Path, eng, now: float | None = None, post=_post, board=_board) -> str:
    """Один шаг эталонов (мозг-процесс зовёт каждый проход; работа — по расписанию внутри)."""
    if not on():
        return ""
    now = now or time.time()
    d = load(state_dir)
    if now - d.get("picked", 0) >= DAY or not d.get("traders"):
        d["traders"] = select(prefilter(board()), post)
        d["picked"] = now
    if now - d.get("t", 0) < _f("BENCH_EVERY_S", 1800):
        return ""
    books = {}
    for tr in d.get("traders", []):
        try:
            books[tr["addr"]], _ = positions(post({"type": "clearinghouseState", "user": tr["addr"]}))
        except Exception:  # noqa: BLE001
            continue
    d["t"], d["books"] = now, books
    d["vs_main"] = compare(our_sides(eng), books)
    f = Path(state_dir) / FILE
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(f)
    log = Path(state_dir) / LOG
    new = not log.exists()
    with log.open("a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["t", "coin", "our", "same", "against", "price"])
        for x in d["vs_main"]:
            w.writerow([int(now), x["coin"], x["our"], x["same"], x["against"], (eng.prices or {}).get(x["coin"], "")])
    return text(d)
