"""Вечерняя книга прибыли: откуда пришёл каждый доллар (01.12.2026, регламент Mercury по образцу фондов).

В мультистратегийном фонде каждый вечер риск и бухгалтерия раскладывают итог дня: какая команда (капсула) и из
какого источника — закрытые сделки, переоценка открытых позиций, комиссии, фандинг. Пока у нас был только
«баланс бота»: видно, что счёт вырос или упал, но не видно, за счёт чего.

Раз в сутки (вместе с дневным отчётом) по каждому боту считается разница с прошлым снимком:
  сделки      — закрытые сделки (реализовано);
  переоценка  — изменение результата открытых позиций;
  комиссии    — заплачено за сутки (минус);
  фандинг     — получено/заплачено за удержание;
  исполнение  — потеря на проскальзывании: цена исполнения против цены решения (уже внутри итога);
  рынок/отбор — сколько дал общий ход BTC позициям на начало суток (по бете монеты, как фонды снимают бету
                с команд) и сколько — наш отбор монет и тайминг.
Строки пишутся в <state_dir>/pnl_book.csv, снимок — pnl_snap.json, текст — в дневной отчёт.
Доля капсулы в итоге дня показывает, кто кормит счёт, а кто его ест. Это вход для недельного комитета.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

HEADER = ["day", "book", "bot", "pnl", "trades", "mark", "fees", "funding", "market", "selection", "exec_loss",
          "pct_of_book", "share"]
BTC = "BTC"


def _snap(eng) -> dict:
    p = eng.prices
    return {b: {"realized": s.realized, "unreal": s.unrealized(p), "fees": s.fees, "funding": s.funding,
                "equity": s.equity(p), "slip": getattr(s, "slip_usd", 0.0), "pos": {c: x.qty for c, x in s.positions.items() if x.qty}}
            for b, s in eng.account.sleeves.items()}


def _betas(eng, coins) -> dict:
    from .riskoffice import beta
    btc = (getattr(eng, "hist", {}) or {}).get(BTC) or []
    return {c: (beta(eng.hist.get(c) or [], btc) if btc and c != BTC else 1.0) for c in coins}


def load_snap(folder: Path | None) -> dict | None:
    if folder is None:
        return None
    try:
        return json.loads((Path(folder) / "pnl_snap.json").read_text())
    except (OSError, ValueError):
        return None


def close_day(eng, book: str, prev: dict | None, folder: Path | None, now: float) -> tuple[list[dict], dict]:
    """Итог суток по прошлому снимку. Возвращает (строки книги, новый снимок)."""
    cur = _snap(eng)
    rows = []
    btc_now = (eng.prices or {}).get(BTC)
    if prev:
        btc_then = prev.get("btc")
        r_btc = (btc_now / btc_then - 1) if btc_now and btc_then else None
        coins = {c for v in (prev.get("bots") or {}).values() for c in (v.get("pos") or {})}
        bet = _betas(eng, coins) if r_btc is not None and coins else {}
        px0 = prev.get("px") or {}
        tot_eq = sum(v["equity"] for v in (prev.get("bots") or {}).values()) or 1.0
        for b, c in cur.items():
            o = (prev.get("bots") or {}).get(b)
            if o is None:
                continue
            tr, mk = c["realized"] - o["realized"], c["unreal"] - o["unreal"]
            fe, fu = -(c["fees"] - o["fees"]), -(c["funding"] - o["funding"])
            pnl = tr + mk + fe + fu
            # рынок против отбора: сколько дал бы общий ход BTC позициям на начало суток (по бете монеты), остальное — отбор
            mkt = (sum(q * px0.get(c, 0.0) * bet.get(c, 1.0) for c, q in (o.get("pos") or {}).items()) * r_btc
                   if r_btc is not None else 0.0)
            rows.append({"bot": b, "pnl": pnl, "trades": tr, "mark": mk, "fees": fe, "funding": fu,
                         "market": mkt, "selection": pnl - mkt, "exec_loss": -(c["slip"] - o.get("slip", c["slip"]))})
        total = sum(r["pnl"] for r in rows)
        gross = sum(abs(r["pnl"]) for r in rows) or 1.0
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        for r in rows:
            r.update(day=day, book=book, pct_of_book=r["pnl"] / tot_eq, share=r["pnl"] / gross)
        if folder is not None and rows:
            p = Path(folder) / "pnl_book.csv"
            new = not p.exists()
            with p.open("a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=HEADER)
                if new:
                    w.writeheader()
                for r in rows:
                    w.writerow({k: (round(r[k], 6) if isinstance(r[k], float) else r[k]) for k in HEADER})
        _ = total
    snap = {"t": now, "bots": cur, "btc": btc_now,
            "px": {c: eng.prices.get(c) for v in cur.values() for c in v["pos"] if eng.prices.get(c)}}
    if folder is not None:
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / "pnl_snap.json").write_text(json.dumps(snap))
    return rows, snap


def text(rows: list[dict], names: dict | None = None, top: int = 8) -> str:
    if not rows:
        return "📒 Книга прибыли: первый снимок сделан, разбор «откуда каждый доллар» — со следующего отчёта."
    names = names or {}
    tot = {k: sum(r.get(k, 0.0) for r in rows) for k in ("pnl", "trades", "mark", "fees", "funding", "market", "selection", "exec_loss")}
    lines = [f"📒 Книга прибыли за сутки: {tot['pnl']:+,.0f}$ = сделки {tot['trades']:+,.0f} · переоценка "
             f"{tot['mark']:+,.0f} · комиссии {tot['fees']:+,.0f} · фандинг {tot['funding']:+,.0f}",
             f"Откуда: общий ход рынка (бета к BTC) {tot['market']:+,.0f}$ · наш отбор и тайминг {tot['selection']:+,.0f}$",
             f"Исполнение: проскальзывание {tot['exec_loss']:+,.0f}$ + комиссии {tot['fees']:+,.0f}$ "
             f"(уже внутри итога)"]
    srt = sorted(rows, key=lambda r: -r["pnl"])
    feed = [r for r in srt if r["pnl"] > 0][:top // 2]
    eat = [r for r in reversed(srt) if r["pnl"] < 0][:top // 2]
    if feed:
        lines.append("Кормят счёт: " + ", ".join(f"{names.get(r['bot'], r['bot'])} {r['pnl']:+,.0f}$" for r in feed))
    if eat:
        lines.append("Едят счёт: " + ", ".join(f"{names.get(r['bot'], r['bot'])} {r['pnl']:+,.0f}$" for r in eat))
    if tot["fees"] < 0 and abs(tot["fees"]) > abs(tot["trades"]) * 0.5 and tot["trades"] != 0:
        lines.append(f"⚠️ Комиссии съели {abs(tot['fees']) / abs(tot['trades']):.0%} от результата сделок — "
                     f"слишком часто торгуем мелочью.")
    return "\n".join(lines)
