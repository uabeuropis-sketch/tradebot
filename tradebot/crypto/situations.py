"""Книга ситуаций (1.12.2026, просьба Станислава: «рынок повёл себя так — мы уже знаем, как себя вести, мы это проходили»).

Риск-офис, второе направление вместе со сценариями (scenarios.py). Рынок раскладывается на типовые ситуации:
обвал, взлёт, рывок вверх внутри падения, рывок вниз внутри роста, ширина рынка повернула вверх / вниз, боковик,
тренд вверх / вниз. Для каждой ситуации на часовой истории собраны все случаи и что было дальше с корзиной монет
за 24 и 72 часа. Отсюда — отработанная реакция для позиций ПРОТИВ движения (как наши шорты 30.11 на росте):
  держать · урезать вдвое · закрыть · развернуться.
Реакция выбирается по среднему итогу за 24 ч (правило записано заранее); худшие 10% случаев показываем рядом:
«закрыть» почти всегда безопаснее, но по деньгам не всегда лучше — это и проверяет арена.
Меньше MIN_CASES случаев — реакции нет («мало опыта»), только цифры.

Книга пополняется сама: каждая ситуация, которую мы прожили вживую, пишется в situations.csv, через 24 и 72 ч
туда дописывается, что было, и при ночной сборке живые случаи входят в книгу наравне с историей.
Применяют книгу пока только копии на арене (*_situ, атрибут situ_react) рядом с контролем orig_*;
в основном портфеле — подсказка Центру в /risk, в вызовах и на вечернем совещании.
"""
from __future__ import annotations

import csv
import json
import math
from datetime import datetime, timezone
from pathlib import Path

MIN_CASES = 8
FEE = 0.0011
DEDUP_H = 24
NAMES = {
    "crash": ("обвал (BTC −6% за сутки)", -1),
    "surge": ("взлёт (BTC +6% за сутки)", 1),
    "pop_in_down": ("рывок вверх внутри падения (BTC +2% за 4 ч)", 1),
    "drop_in_up": ("рывок вниз внутри роста (BTC −2% за 4 ч)", -1),
    "breadth_up": ("ширина рынка повернула вверх против режима", 1),
    "breadth_down": ("ширина рынка повернула вниз против режима", -1),
    "range": ("боковик (BTC за 3 дня в пределах ±2%)", 0),
    "trend_up": ("тренд вверх", 1),
    "trend_down": ("тренд вниз", -1),
}
REACTIONS = ("держать", "урезать", "закрыть", "развернуть")


def _regime(c: list[float], i: int, ma_h: int = 1200, slope_h: int = 168) -> int:
    if i < ma_h + slope_h:
        return 0
    ma = sum(c[i - ma_h + 1:i + 1]) / ma_h
    prev = sum(c[i - ma_h - slope_h + 1:i - slope_h + 1]) / ma_h
    if c[i] > ma and ma >= prev:
        return 1
    if c[i] < ma and ma <= prev:
        return -1
    return 0


def classify(btc: list[float], basket: list[list[float]], i: int) -> str | None:
    """Ситуация на часе i. btc — закрытия BTC, basket — закрытия других монет (те же часы)."""
    if i < 72 or btc[i - 72] <= 0:
        return None
    m4, m24, m72 = btc[i] / btc[i - 4] - 1, btc[i] / btc[i - 24] - 1, btc[i] / btc[i - 72] - 1
    up = [s[i] > s[i - 24] for s in basket if s[i - 24] > 0]
    br = sum(up) / len(up) if up else 0.5
    reg = _regime(btc, i)
    if m24 <= -0.06:
        return "crash"
    if m24 >= 0.06:
        return "surge"
    if reg < 0 and m4 >= 0.02:
        return "pop_in_down"
    if reg > 0 and m4 <= -0.02:
        return "drop_in_up"
    if reg <= 0 and m24 > 0 and br >= 0.6:
        return "breadth_up"
    if reg >= 0 and m24 < 0 and br <= 0.4:
        return "breadth_down"
    if abs(m72) < 0.02:
        return "range"
    if reg > 0:
        return "trend_up"
    if reg < 0:
        return "trend_down"
    return None


def _fwd(series: list[list[float]], i: int, h: int) -> float | None:
    xs = [math.log(s[i + h] / s[i]) for s in series if i + h < len(s) and s[i] > 0 and s[i + h] > 0]
    return sum(xs) / len(xs) if xs else None


def episodes(ts: list[int], btc: list[float], basket: list[list[float]]) -> list[dict]:
    """Начала ситуаций (одна и та же ситуация не чаще раза в DEDUP_H часов) и что было дальше с корзиной."""
    allc = [btc] + basket
    out, last = [], {}
    for i in range(len(ts)):
        k = classify(btc, basket, i)
        if k is None or i - last.get(k, -10 ** 9) < DEDUP_H:
            continue
        last[k] = i
        out.append({"t": ts[i], "kind": k, "f24": _fwd(allc, i, 24), "f72": _fwd(allc, i, 72), "src": "история"})
    return out


def _tail(xs: list[float], q: float = 0.1) -> float:
    s = sorted(xs)
    k = max(1, int(len(s) * q))
    return sum(s[:k]) / k


def reaction_scores(moves: list[float]) -> dict:
    """moves — движение корзины в сторону ситуации (24 ч). Итог позиции ПРОТИВ движения на $1 при каждой реакции."""
    out = {}
    for r in REACTIONS:
        pnl = [{"держать": -m, "урезать": -m / 2 - FEE / 2, "закрыть": -FEE, "развернуть": m - 2 * FEE}[r] for m in moves]
        mean = sum(pnl) / len(pnl)
        out[r] = {"mean": mean, "tail": _tail(pnl), "score": mean}
    return out


def summarize(eps: list[dict]) -> dict:
    book = {}
    for k, (title, d) in NAMES.items():
        xs = [e for e in eps if e["kind"] == k and e.get("f24") is not None]
        if not xs:
            continue
        f24 = [e["f24"] for e in xs]
        f72 = [e["f72"] for e in xs if e.get("f72") is not None]
        row = {"title": title, "dir": d, "n": len(xs), "live": sum(1 for e in xs if e.get("src") == "вживую"),
               "mean24": sum(f24) / len(f24), "up24": sum(1 for x in f24 if x > 0) / len(f24),
               "mean72": sum(f72) / len(f72) if f72 else None,
               "up72": sum(1 for x in f72 if x > 0) / len(f72) if f72 else None, "best": None}
        if d and len(xs) >= MIN_CASES:
            sc = reaction_scores([d * x for x in f24])
            row["scores"] = sc
            row["best"] = max(sc, key=lambda r: sc[r]["score"])
        book[k] = row
    return book


# ---------- данные ----------
def _load_folder(folder: Path, end_ts: int | None = None) -> tuple[list[int], dict[str, list[float]]]:
    data = {}
    for p in sorted(Path(folder).glob("*.csv")):
        d = {}
        with p.open() as fh:
            for r in csv.reader(fh):
                if r and r[0].isdigit() and (end_ts is None or int(r[0]) < end_ts):
                    d[int(r[0])] = float(r[4])
        if d:
            data[p.stem] = d
    if "BTC" not in data:
        return [], {}
    ts = sorted(set(data["BTC"]))
    keep = {c: d for c, d in data.items() if len(set(d) & set(ts)) >= 0.9 * len(ts)}
    ts = [t for t in ts if all(t in d for d in keep.values())]
    return ts, {c: [d[t] for t in ts] for c, d in keep.items()}


def from_folder(folder, end_ts: int | None = None, live_csv: Path | None = None) -> dict:
    ts, px = _load_folder(Path(folder), end_ts)
    if not ts:
        return {}
    eps = episodes(ts, px["BTC"], [v for c, v in px.items() if c != "BTC"])
    if live_csv is not None:
        eps += live_episodes(live_csv)
    return summarize(eps)


def from_hist(hist: dict) -> tuple[list[int], list[float], list[list[float]]]:
    if not hist.get("BTC"):
        return [], [], []
    common = {b.t for b in hist["BTC"]}
    coins = [c for c in hist if hist[c] and len({b.t for b in hist[c]} & common) >= 0.9 * len(common)]
    for c in coins:
        common &= {b.t for b in hist[c]}
    ts = sorted(common)
    px = {c: {b.t: b.close for b in hist[c]} for c in coins}
    return ts, [px["BTC"][t] for t in ts], [[px[c][t] for t in ts] for c in coins if c != "BTC"]


def current(hist: dict) -> str | None:
    ts, btc, basket = from_hist(hist)
    return classify(btc, basket, len(ts) - 1) if ts else None


# ---------- живые случаи ----------
LIVE_HEAD = ["time_utc", "t", "kind", "btc", "basket", "f24", "f72"]


def note_live(state_dir: Path, hist: dict, now: float) -> str | None:
    """Раз в час: какая сейчас ситуация. Новую (не чаще DEDUP_H) пишем в situations.csv, старым дописываем итог."""
    ts, btc, basket = from_hist(hist)
    if not ts:
        return None
    kind = classify(btc, basket, len(ts) - 1)
    idx = math.exp(sum(math.log(s[-1]) for s in [btc] + basket) / (len(basket) + 1))
    p = Path(state_dir) / "situations.csv"
    try:
        rows = list(csv.DictReader(p.open(newline=""))) if p.exists() else []
        for r in rows:
            age = now - float(r["t"])
            for h, col in ((24, "f24"), (72, "f72")):
                if not r.get(col) and age >= h * 3600:
                    r[col] = f"{math.log(idx / float(r['basket'])):.5f}"
        last = max((float(r["t"]) for r in rows if r["kind"] == kind), default=-1e18)
        if kind and now - last >= DEDUP_H * 3600:
            rows.append({"time_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                         "t": f"{now:.0f}", "kind": kind, "btc": f"{btc[-1]:.2f}", "basket": f"{idx:.8g}",
                         "f24": "", "f72": ""})
        with p.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=LIVE_HEAD)
            w.writeheader()
            w.writerows(rows[-5000:])
    except (OSError, ValueError, KeyError) as e:
        print(f"situations.csv failed: {type(e).__name__}: {e}", flush=True)
    return kind


def live_episodes(p: Path) -> list[dict]:
    try:
        rows = list(csv.DictReader(Path(p).open(newline="")))
    except OSError:
        return []
    return [{"t": int(float(r["t"])), "kind": r["kind"], "f24": float(r["f24"]),
             "f72": float(r["f72"]) if r.get("f72") else None, "src": "вживую"} for r in rows if r.get("f24")]


# ---------- книга на диске ----------
def book_path(state_dir: Path) -> Path:
    return Path(state_dir) / "lab" / "situations.json"


def load(state_dir: Path) -> dict:
    for p in (book_path(state_dir), book_path(Path(state_dir) / "arena")):
        try:
            return json.loads(p.read_text()).get("book", {})
        except (OSError, ValueError):
            continue
    return {}


def nightly(folder, arena_dir: Path, main_dir: Path | None = None) -> str:
    live = [d / "situations.csv" for d in (main_dir,) if d is not None]
    eps_live = [e for p in live for e in live_episodes(p)]
    ts, px = _load_folder(Path(folder))
    eps = episodes(ts, px["BTC"], [v for c, v in px.items() if c != "BTC"]) if ts else []
    book = summarize(eps + eps_live)
    p = book_path(arena_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"built": datetime.now(timezone.utc).isoformat(timespec="seconds"), "book": book},
                            ensure_ascii=False, indent=1))
    (p.parent / "situations.md").write_text(text(book))
    return text(book)


def advice(book: dict, kind: str | None) -> str:
    if not kind or kind not in book:
        return "📖 Книга ситуаций: такой ситуации в книге нет."
    b = book[kind]
    s = (f"📖 Сейчас: {b['title']}. Раньше было {b['n']} раз (вживую {b['live']}): корзина через сутки "
         f"{b['mean24']:+.1%} в среднем, в ту же сторону в {b['up24'] if b['dir'] >= 0 else 1 - b['up24']:.0%} случаев")
    if b.get("mean72") is not None:
        s += f"; через 3 дня {b['mean72']:+.1%}"
    if b.get("best"):
        s += f". Отработанная реакция для позиций против движения: «{b['best']}»."
    elif b["dir"]:
        s += f". Опыта мало (нужно {MIN_CASES}+ случаев) — реакции пока нет."
    return s


def text(book: dict) -> str:
    lines = ["📖 Книга ситуаций (позиции против движения: какая реакция лучше по истории)"]
    for k, b in book.items():
        same = b["up24"] if b["dir"] >= 0 else 1 - b["up24"]
        line = f"• {b['title']}: случаев {b['n']} (вживую {b['live']}), через сутки {b['mean24']:+.1%}"
        if b["dir"]:
            line += f", продолжение в {same:.0%}"
        if b.get("best"):
            sc = b["scores"]
            line += (f" → «{b['best']}» (" + ", ".join(f"{r} {sc[r]['mean']:+.2%}" for r in REACTIONS)
                     + f"; худшие 10% «держать» {sc['держать']['tail']:+.1%})")
        lines.append(line)
    return "\n".join(lines)
