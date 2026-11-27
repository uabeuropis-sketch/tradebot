"""Прогон движка на истории (часовые свечи из CSV в формате Binance: t,open,high,low,close,...)."""
from __future__ import annotations

import glob
from dataclasses import replace
from pathlib import Path

from .config import CryptoConfig
from .engine import Engine
from .market import Bar


def load_csv_dir(folder: str, coin: str) -> list[Bar]:
    out = {}
    for f in sorted(glob.glob(str(Path(folder) / f"{coin}USDT-1h-*.csv"))):
        for line in open(f):
            x = line.split(",")
            try:
                t = int(float(x[0]))
            except ValueError:
                continue
            t = t // 1000 if t < 1e14 else t // 1_000_000
            out[t] = Bar(t, float(x[1]), float(x[2]), float(x[3]), float(x[4]))
    return [out[k] for k in sorted(out)]


def run(folder: str, cfg: CryptoConfig | None = None, warmup_h: int = 1200, quiet=True):
    cfg = cfg or CryptoConfig()
    eng = Engine(cfg, persist=False)
    data = {c: load_csv_dir(folder, c) for c in eng.all_coins}
    times = sorted(set.intersection(*[{b.t for b in v} for v in data.values()]))
    idx = {c: {b.t: b for b in v} for c, v in data.items()}
    for c in eng.all_coins:
        eng.seed_history(c, [idx[c][t] for t in times[:warmup_h]])
    curve = []
    for t in times[warmup_h:]:
        for c in eng.all_coins:
            eng.on_bar(c, idx[c][t], 3600)
        eng.end_of_slice(1.0)
        if not quiet:
            for e in eng.events:
                print(e)
        eng.events.clear()
        curve.append((t, eng.account.equity(eng.prices)))
    return eng, curve
