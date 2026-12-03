"""Единый счётчик вызовов ИИ (Станислав 03.12: «мозг должен торговать, остальное — не тратить его коины»).

Каждый вызов модели — строка в <state_dir>/llm_ledger.csv: время, кто звал, «торговля» или «прочее», модель,
токены и оценка цены. Сводка за сутки — summary(): сколько вызовов и $ ушло на торговлю и на всё остальное.
Цены — те же допущения, что в think.py (THINK_PRICE_*), для моделей Haiku/Sonnet — свои (LLM_PRICE_<семья>_IN/OUT).
"""
from __future__ import annotations

import csv
import os
import time
from datetime import datetime, timezone
from pathlib import Path

FILE = "llm_ledger.csv"
HEAD = ["time_utc", "src", "kind", "model", "in", "out", "cache_w", "cache_r", "usd"]
TRADING = "торговля"
OTHER = "прочее"
# $ за миллион токенов: вход, выход (запись кэша — 2× входа, чтение — 0,05× входа)
PRICES = {"opus": (4.0, 20.0), "sonnet": (3.0, 15.0), "haiku": (1.0, 5.0), "fable": (4.0, 20.0)}


def _price(model: str) -> tuple[float, float]:
    fam = next((f for f in PRICES if f in (model or "").lower()), "opus")
    i, o = PRICES[fam]
    if fam == "opus":
        i = float(os.getenv("THINK_PRICE_IN", i))
        o = float(os.getenv("THINK_PRICE_OUT", o))
    return (float(os.getenv(f"LLM_PRICE_{fam.upper()}_IN", i)), float(os.getenv(f"LLM_PRICE_{fam.upper()}_OUT", o)))


def cost(model: str, usage) -> float:
    i, o = _price(model)
    g = (lambda k: int(getattr(usage, k, 0) or 0)) if usage is not None else (lambda k: 0)
    return (g("input_tokens") * i + g("output_tokens") * o + g("cache_creation_input_tokens") * 2 * i
            + g("cache_read_input_tokens") * 0.05 * i) / 1e6


def _dir(state_dir) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    from tradebot.crypto.config import CryptoConfig
    return Path(CryptoConfig().state_dir)


def note(src: str, kind: str, model: str, usage, state_dir=None, now: float | None = None) -> float:
    """Записать вызов. Никогда не бросает исключение: счётчик не должен мешать работе."""
    try:
        usd = cost(model, usage)
        g = (lambda k: int(getattr(usage, k, 0) or 0)) if usage is not None else (lambda k: 0)
        f = _dir(state_dir) / FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(HEAD)
            w.writerow([datetime.fromtimestamp(now or time.time(), timezone.utc).isoformat(timespec="seconds"), src,
                        kind, model, g("input_tokens"), g("output_tokens"), g("cache_creation_input_tokens"),
                        g("cache_read_input_tokens"), round(usd, 5)])
        return usd
    except Exception:  # noqa: BLE001
        return 0.0


def summary(state_dir=None, day: str | None = None) -> dict:
    """{kind: {"calls": n, "usd": $, "by_src": {src: [n, $]}}} за сутки UTC (по умолчанию — сегодня)."""
    day = day or datetime.now(timezone.utc).date().isoformat()
    out: dict = {}
    try:
        with (_dir(state_dir) / FILE).open() as fh:
            for r in csv.DictReader(fh):
                if not r["time_utc"].startswith(day):
                    continue
                k = out.setdefault(r["kind"], {"calls": 0, "usd": 0.0, "by_src": {}})
                k["calls"] += 1
                k["usd"] += float(r["usd"] or 0)
                s = k["by_src"].setdefault(r["src"], [0, 0.0])
                s[0] += 1
                s[1] += float(r["usd"] or 0)
    except (OSError, ValueError, KeyError):
        pass
    return out


def text(state_dir=None, day: str | None = None) -> str:
    s = summary(state_dir, day)
    if not s:
        return "🧮 ИИ за сутки: вызовов нет"
    tot = sum(v["usd"] for v in s.values()) or 1e-9
    lines = ["🧮 ИИ за сутки: " + ", ".join(f"{k} {v['calls']} выз. ${v['usd']:.2f} ({v['usd'] / tot:.0%})"
                                          for k, v in sorted(s.items()))]
    for k, v in sorted(s.items()):
        lines.append(f"   {k}: " + ", ".join(f"{src} {n}×${u:.2f}" for src, (n, u) in
                                           sorted(v["by_src"].items(), key=lambda x: -x[1][1])))
    return "\n".join(lines)
