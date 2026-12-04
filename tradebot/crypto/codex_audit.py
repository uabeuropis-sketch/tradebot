#!/usr/bin/env python
"""Аудит сделок по своду законов трейдинга (tradebot/crypto/codex.py, docs/CODEX_RU.md).

Берёт журнал сделок (trades.csv основного и арены) и часовые свечи (market/1h/*.csv из ветки reports или кэша),
для каждого входа и добора смотрит рынок на момент сделки (только закрытые свечи) и отвечает по каждому закону:
сколько входов его нарушили и чем кончились такие позиции в долларах (сумма закрытого итога позиции).

  python scripts/codex_audit.py   (обёртка; с 02.12 ядро здесь, сервер считает его раз в час в export_reports.py)
  python scripts/codex_audit.py --trades state/crypto/trades.csv state/crypto/arena/trades.csv \
      --market reports/market/1h --hours 24 --out reports/codex_audit.md
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import codex
from .market import Bar

ARENA_CAP = 10_000.0
MAIN_CAP = 10_000.0          # «цена ошибки» основного — от всего счёта (как errcost)
from .tradfi import KINDS as _TRADFI  # noqa: E402
NO_BTC_LINK = {"PAXG"} | set(_TRADFI)   # без связи с BTC (золото, нефть, валюта, индексы TradFi): Т-1 не применяется
LAW_NAMES = {
    "Т-1": "вход против рынка (BTC)", "Т-2": "вход/добор против тренда монеты", "С-1": "трендовый бот без тренда",
    "Р-2": "добор против сильного хода", "П-1": "месть: повтор после убытка < 1 ч", "П-2": "вход после стоп-дня бота (−2%)",
    "Р-1": "убыток сделки > 1% капитала", "Т-3": "догонял (спорно, тень)",
    "Т-1~": "против BTC у самой средней (±0.2%: рынок ровный, не нарушение)",
}
SOFT = {"Т-3", "Т-1~"}       # не нарушения азбуки: спорный закон и граница шума


def load_bars(d: Path) -> dict[str, list[Bar]]:
    out = {}
    for f in sorted(d.glob("*.csv")):
        rows = []
        with f.open() as fh:
            for r in csv.DictReader(fh):
                try:
                    rows.append(Bar(int(float(r["t"])), float(r["open"]), float(r["high"]), float(r["low"]),
                                    float(r["close"])))
                except (KeyError, ValueError):
                    continue
        rows.sort(key=lambda b: b.t)
        out[f.stem] = rows
    return out


def upto(bars: list[Bar], ts: float) -> list[Bar]:
    """Только свечи, закрытые к моменту ts."""
    i = bisect.bisect_right([b.t for b in bars], ts - 3600)
    return bars[:i]


def audit(trade_files: list[Path], bars: dict, hours: float, now: datetime | None = None) -> dict:
    rows = []
    for f in trade_files:
        arena = "arena" in str(f)
        with f.open() as fh:
            for r in csv.DictReader(fh):
                r["_arena"] = arena
                r["_t"] = datetime.fromisoformat(r["time_utc"])
                rows.append(r)
    rows.sort(key=lambda r: r["_t"])
    now = now or (rows[-1]["_t"] if rows else datetime.now(timezone.utc))
    since = now - timedelta(hours=hours)
    btc_t = [b.t for b in bars.get("BTC", [])]
    tcache: dict[str, list[int]] = {}

    def hist(coin: str, ts: float) -> list[Bar]:
        b = bars.get(coin) or []
        if coin not in tcache:
            tcache[coin] = [x.t for x in b]
        return b[:bisect.bisect_right(tcache[coin], ts - 3600)]

    episodes: dict[tuple, dict] = {}       # (книга, бот, монета) -> открытая позиция
    eps: list[dict] = []
    last_loss: dict[tuple, datetime] = {}
    day_pnl: dict[tuple, float] = defaultdict(float)
    entries = []
    big_losses = []
    for r in rows:
        book = "арена" if r["_arena"] else "основной"
        key = (book, r["bot"], r["coin"])
        act = r["action"]
        sign = 1 if r["side"] == "лонг" else -1
        res = float(r["result_usd"] or 0)
        cap = ARENA_CAP if r["_arena"] else MAIN_CAP
        if act in ("открыта", "добор"):
            ep = episodes.get(key)
            if ep is None or act == "открыта":
                ep = {"book": book, "bot": r["bot"], "coin": r["coin"], "side": sign, "res": 0.0, "laws": set(),
                      "closed": False, "start": r["_t"], "qty": 0.0, "avg": 0.0}
                episodes[key] = ep
                eps.append(ep)
            ep["qty"] += float(r["usd"] or 0) / float(r["price"]) * sign
            ep["avg"] = float(r["avg_entry"] or r["price"])
            if r["_t"] < since:
                continue
            ts = r["_t"].timestamp()
            h = hist(r["coin"], ts)
            fam = codex.family(r["bot"])
            laws = set()
            directional = not codex.is_neutral(r["bot"]) and fam not in codex.CONTROL
            if directional:
                bs = codex.side_of(hist("BTC", ts)) if btc_t else 0
                if bs and bs != sign and r["coin"] not in NO_BTC_LINK:
                    bh = hist("BTC", ts)
                    ma = sum(x.close for x in bh[-codex.MA_H:]) / codex.MA_H
                    # 02.12: у самой средней живые цены мозга и часовые свечи аудита расходятся — это шум, не нарушение
                    laws.add("Т-1" if abs(bh[-1].close / ma - 1) >= codex.NEAR_MA else "Т-1~")
                cs = codex.side_of(h)
                if codex.against_trend(fam, cs, codex.run_atr(h), sign):
                    laws.add("Т-2")
                if fam in codex.TREND_FAMILY and act == "открыта" and cs != sign and len(h) > codex.MA_H:
                    laws.add("С-1")
                run = codex.run_atr(h)
                if run is not None:
                    if act == "добор" and run * sign <= -codex.STRONG_ATR:
                        laws.add("Р-2")
                    if act == "открыта" and run * sign >= codex.STRONG_ATR:
                        laws.add("Т-3")
            ll = last_loss.get((book, r["bot"], r["coin"], sign))
            if act == "открыта" and ll and (r["_t"] - ll).total_seconds() < codex.REVENGE_MIN * 60:
                laws.add("П-1")
            if day_pnl[(book, r["bot"], r["_t"].date())] <= -codex.BOT_DAY_LOSS * cap:
                laws.add("П-2")
            ep["laws"] |= laws
            entries.append({"book": book, "bot": r["bot"], "coin": r["coin"], "act": act, "laws": laws,
                            "usd": float(r["usd"] or 0), "t": r["_t"].isoformat()})
        elif act in ("закрыта", "частично закрыта"):
            ep = episodes.get(key)
            day_pnl[(book, r["bot"], r["_t"].date())] += res
            if ep is not None:
                ep["res"] += res
                ep["qty"] -= float(r["usd"] or 0) / float(r["price"]) * sign
            if act == "закрыта":
                if ep is not None:
                    ep["closed"] = True
                    episodes.pop(key, None)
                if res < 0:
                    last_loss[(book, r["bot"], r["coin"], sign)] = r["_t"]
            if r["_t"] >= since and res < -0.01 * cap:
                big_losses.append({"book": book, "bot": r["bot"], "coin": r["coin"], "res": res,
                                   "pct": res / cap, "t": r["_t"].isoformat(), "reason": r["reason"][:80]})
    for e in eps:
        if not e["closed"] and bars.get(e["coin"]):
            e["unreal"] = e["qty"] * (bars[e["coin"]][-1].close - e["avg"])
    out = {"since": since.isoformat(), "now": now.isoformat(), "books": {}}
    for book in ("основной", "арена"):
        en = [x for x in entries if x["book"] == book]
        ep = [e for e in eps if e["book"] == book and e["start"] >= since
              and any(x["bot"] == e["bot"] and x["coin"] == e["coin"] for x in en)]
        b = {"entries": len(en), "clean": sum(1 for x in en if not (x["laws"] - SOFT)), "laws": {}}
        for law in LAW_NAMES:
            if law == "Р-1":
                bl = [x for x in big_losses if x["book"] == book]
                b["laws"][law] = {"n": len(bl), "usd": round(sum(x["res"] for x in bl), 2)}
                continue
            vio = [x for x in en if law in x["laws"]]
            vep = [e for e in ep if law in e["laws"]]
            b["laws"][law] = {"n": len(vio), "eps": len(vep), "usd": round(sum(e["res"] for e in vep if e["closed"]), 2),
                              "open": sum(1 for e in vep if not e["closed"]),
                              "bots": sorted({x["bot"] for x in vio})[:12]}
        bad = [e for e in ep if e["laws"] - SOFT and e["closed"]]
        good = [e for e in ep if not (e["laws"] - SOFT) and e["closed"]]
        b["bad_eps"], b["bad_usd"] = len(bad), round(sum(e["res"] for e in bad), 2)
        ob = [e for e in ep if e["laws"] - SOFT and not e["closed"]]
        og = [e for e in ep if not (e["laws"] - SOFT) and not e["closed"]]
        b["bad_open"], b["bad_unreal"] = len(ob), round(sum(e.get("unreal", 0.0) + e["res"] for e in ob), 2)
        b["good_open"], b["good_unreal"] = len(og), round(sum(e.get("unreal", 0.0) + e["res"] for e in og), 2)
        b["good_eps"], b["good_usd"] = len(good), round(sum(e["res"] for e in good), 2)
        b["big_losses"] = [x for x in big_losses if x["book"] == book]
        out["books"][book] = b
    out["by_family"] = by_family(eps, since)
    out["_eps"] = eps
    return out


def by_family(eps: list[dict], since: datetime) -> dict:
    """Закрытые позиции окна по семействам ботов: с нарушением азбуки и чистые (Т-3 — спорный, не считаем)."""
    agg: dict = {}
    for e in eps:
        if e["start"] < since:
            continue
        k = agg.setdefault(f'{e["book"]}:{codex.family(e["bot"])}', {"bad_n": 0, "bad_usd": 0.0, "clean_n": 0,
                                                                       "clean_usd": 0.0})
        p = "bad" if e["laws"] - SOFT else "clean"
        k[p + "_n"] += 1
        k[p + "_usd"] = round(k[p + "_usd"] + e["res"] + (0.0 if e["closed"] else e.get("unreal", 0.0)), 2)
    return agg


def text(a: dict) -> str:
    lines = [f"# Аудит сделок по своду законов трейдинга", "",
             f"Окно: {a['since'][:16]} → {a['now'][:16]} UTC. Законы — docs/CODEX_RU.md.", ""]
    for book, b in a["books"].items():
        n = b["entries"] or 1
        lines += [f"## {book.capitalize()}", "",
                  f"Входов и доборов: {b['entries']}, по азбуке чистых: {b['clean']} ({b['clean'] / n:.0%}).",
                  f"Закрытые позиции с нарушением: {b['bad_eps']}, итог {b['bad_usd']:+,.0f}$; "
                  f"чистые: {b['good_eps']}, итог {b['good_usd']:+,.0f}$.",
                  f"Ещё открыты (с бумажным итогом по последней цене): с нарушением {b['bad_open']} → "
                  f"{b['bad_unreal']:+,.0f}$, чистые {b['good_open']} → {b['good_unreal']:+,.0f}$.", "",
                  "| закон | что | входов | позиций | итог закрытых, $ | ещё открыто | боты |", "|---|---|---|---|---|---|---|"]
        for law, v in b["laws"].items():
            if law == "Р-1":
                lines.append(f"| {law} | {LAW_NAMES[law]} | {v['n']} сделок | | {v['usd']:+,.0f} | | |")
            else:
                lines.append(f"| {law} | {LAW_NAMES[law]} | {v['n']} ({v['n'] / n:.0%}) | {v['eps']} | {v['usd']:+,.0f} "
                             f"| {v['open']} | {', '.join(v['bots'])} |")
        lines.append("")
    fam = a.get("by_family") or {}
    if fam:
        lines += ["## По семействам ботов (позиции, открытые в окне; открытые — по последней цене)", "",
                  "| книга:семейство | с нарушением | итог, $ | чистые | итог, $ |", "|---|---|---|---|---|"]
        for k, v in sorted(fam.items(), key=lambda kv: kv[1]["bad_usd"] + kv[1]["clean_usd"]):
            lines.append(f"| {k} | {v['bad_n']} | {v['bad_usd']:+,.0f} | {v['clean_n']} | {v['clean_usd']:+,.0f} |")
    return "\n".join(lines)


def summary(a: dict) -> dict:
    """Короткая сводка для отчётов: доля чистых входов и нарушения азбуки по книгам."""
    out = {"since": a["since"], "now": a["now"]}
    for book, b in a["books"].items():
        out[book] = {"entries": b["entries"], "clean": b["clean"],
                     "clean_pct": round(b["clean"] / b["entries"], 3) if b["entries"] else None,
                     "violations": {k: v["n"] for k, v in b["laws"].items() if k not in SOFT and v.get("n")}}
    return out


def write_reports(latest: Path, market: Path) -> str:
    """Раз в час из export_reports.py: аудит за 1 и 24 часа → latest/codex_audit.md и codex_audit.json."""
    trades = [p for p in (latest / "trades.csv", latest / "arena" / "trades.csv") if p.exists()]
    if not trades or not market.exists():
        return "аудит свода: нет сделок или свечей"
    bars = load_bars(market)
    day, hour = audit(trades, bars, 24), audit(trades, bars, 1)
    for x in (day, hour):
        x.pop("_eps", None)
    (latest / "codex_audit.md").write_text(text(day) + "\n\n---\n\n" + text(hour).replace(
        "# Аудит сделок по своду законов трейдинга", "# За последний час"), encoding="utf-8")
    sm = {"day": summary(day), "hour": summary(hour)}
    (latest / "codex_audit.json").write_text(json.dumps(sm, ensure_ascii=False, indent=1), encoding="utf-8")
    parts = []
    for book in ("основной", "арена"):
        d = sm["day"].get(book) or {}
        if d.get("entries"):
            parts.append(f"{book}: чистых {d['clean_pct']:.0%} из {d['entries']} за сутки")
    return "аудит свода: " + ("; ".join(parts) or "входов не было")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trades", nargs="+", required=True)
    ap.add_argument("--market", required=True)
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--out")
    a = ap.parse_args()
    res = audit([Path(p) for p in a.trades], load_bars(Path(a.market)), a.hours)
    res.pop("_eps", None)
    t = text(res)
    print(t)
    if a.out:
        Path(a.out).write_text(t)
        Path(a.out).with_suffix(".json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str))

