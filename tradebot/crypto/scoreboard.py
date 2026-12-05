"""Табло основного счёта по стратегиям (03.12.2026, разбор «фонды против Mercury», пункт «Табло на старт»).

В фонде у каждой команды одна строка в табло: сколько сделок, средний итог после всех издержек, худшая просадка,
и одно число на весь счёт, сверенное с журналом исполнений. По этой строке комитет решает, кому дать капитал,
кого урезать и кого снять. У нас итог был размазан по десятку отчётов — табло собирает его в одном месте.

Источник сделок — база закрытых сделок tradedb/index.csv (pnl там уже после всех комиссий, tradedb.pnl_of).
Считаем с начала эпохи (BOARD_FROM, по умолчанию честный старт 04.12): одна версия — один чистый счёт.
Пока сделок эпохи нет, табло показывает последние 7 дней с пометкой, чтобы было видно, что оно живое.
Сверка — последний итог recon.json (счёт против журнала исполнений).
Это только отчёт: правил торговли не меняет. Снятие стратегии — passport.py и карточка.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

BOARD_FROM = os.getenv("BOARD_FROM", "")      # пусто — граница эпохи (epoch.main_since_iso), одна для всех отчётов


def board_from() -> str:
    if BOARD_FROM:
        return BOARD_FROM
    from . import epoch
    return epoch.main_since_iso()
FALLBACK_DAYS = 7


def _dt(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def load_trades(state_dir: Path) -> list[dict]:
    p = Path(state_dir) / "tradedb" / "index.csv"
    if not p.exists():
        return []
    out = []
    with p.open(newline="") as f:
        for r in csv.DictReader(f):
            d = _dt(r.get("close_utc"))
            try:
                pnl = float(r.get("pnl") or 0)
            except ValueError:
                continue
            if d is None:
                continue
            out.append({"t": d, "bot": r.get("bot") or "?", "coin": r.get("coin") or "", "pnl": pnl})
    out.sort(key=lambda x: x["t"])
    return out


def max_dd(pnls: list[float]) -> float:
    """Худший провал накопленного итога от его пика, $ (≤ 0)."""
    peak = cum = 0.0
    worst = 0.0
    for x in pnls:
        cum += x
        peak = max(peak, cum)
        worst = min(worst, cum - peak)
    return worst


def build(state_dir: Path, eng=None, now: float | None = None, since: str | None = None) -> dict:
    now_dt = datetime.fromtimestamp(now, timezone.utc) if now else datetime.now(timezone.utc)
    start = _dt(since or board_from()) or now_dt
    trades = load_trades(state_dir)
    epoch = [t for t in trades if t["t"] >= start]
    note = ""
    if not epoch:
        start = now_dt - timedelta(days=FALLBACK_DAYS)
        epoch = [t for t in trades if t["t"] >= start]
        note = f"сделок эпохи с {(_dt(since or board_from()) or now_dt):%d.%m} ещё нет — показаны последние {FALLBACK_DAYS} дней"
    bots: dict[str, list[dict]] = {}
    for t in epoch:
        bots.setdefault(t["bot"], []).append(t)
    unreal = {}
    equity = cap = None
    if eng is not None:
        try:
            px = eng.prices or {}
            for b, s in eng.account.sleeves.items():
                unreal[b] = s.unrealized(px)
                bots.setdefault(b, [])
            equity = eng.account.equity(px)
            cap = sum(s.capital for s in eng.account.sleeves.values())
        except Exception:  # noqa: BLE001 — табло не должно падать из-за состояния счёта
            pass
    rows = []
    for b, ts in bots.items():
        p = [t["pnl"] for t in ts]
        n = len(p)
        rows.append({"bot": b, "trades": n, "wins": sum(1 for x in p if x > 0),
                     "avg": round(sum(p) / n, 2) if n else None, "sum": round(sum(p), 2),
                     "dd": round(max_dd(p), 2), "open": round(unreal.get(b, 0.0), 2)})
    rows.sort(key=lambda r: r["sum"])
    total = round(sum(r["sum"] for r in rows), 2)
    recon = {}
    try:
        recon = json.loads((Path(state_dir) / "recon.json").read_text())
    except (OSError, ValueError):
        pass
    rep = {"t": now_dt.isoformat(timespec="seconds"), "from": start.isoformat(timespec="seconds"), "note": note,
           "rows": rows, "closed_total": total, "trades": sum(r["trades"] for r in rows),
           "dd_total": round(max_dd([t["pnl"] for t in epoch]), 2),
           "equity": round(equity, 2) if equity is not None else None, "capital": round(cap, 2) if cap else None,
           "recon_ok": recon.get("ok"), "recon": recon.get("detail", "сверки ещё не было")}
    try:
        (Path(state_dir) / "scoreboard.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    except OSError:
        pass
    return rep


def _usd(x) -> str:
    return "—" if x is None else f"{'+' if x > 0 else '−' if x < 0 else ''}${abs(x):,.2f}"


def text(rep: dict) -> str:
    head = f"📋 Табло основного с {rep['from'][:10]}"
    lines = [head + (f" ({rep['note']})" if rep.get("note") else "")]
    if rep.get("equity") is not None and rep.get("capital"):
        r = rep["equity"] / rep["capital"] - 1
        lines.append(f"Счёт ${rep['equity']:,.2f} ({r:+.2%} к вложенному). Закрытые сделки: {rep['trades']}, "
                     f"итог после комиссий {_usd(rep['closed_total'])}, худший провал {_usd(rep['dd_total'])}.")
    else:
        lines.append(f"Закрытые сделки: {rep['trades']}, итог после комиссий {_usd(rep['closed_total'])}.")
    lines.append("Стратегия · сделки · в плюс · средний · итог · провал · открыто")
    for r in rep["rows"]:
        if not r["trades"] and not r["open"]:
            continue
        wr = f"{r['wins'] / r['trades']:.0%}" if r["trades"] else "—"
        lines.append(f"• {r['bot']} · {r['trades']} · {wr} · {_usd(r['avg'])} · {_usd(r['sum'])} · {_usd(r['dd'])} · {_usd(r['open'])}")
    ok = rep.get("recon_ok")
    lines.append(("✅ " if ok else "⚠️ " if ok is False else "• ") + "Сверка с журналом исполнений: " + rep.get("recon", ""))
    return "\n".join(lines)
