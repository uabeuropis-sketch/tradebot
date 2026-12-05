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


def load_plain_csv(folder: str, coin: str) -> list[Bar]:
    """Формат выгрузки сервера (ветка reports, market/1h/<COIN>.csv): t,open,high,low,close, t в секундах."""
    out = []
    for line in open(Path(folder) / f"{coin}.csv"):
        x = line.strip().split(",")
        if not x[0].isdigit():
            continue
        out.append(Bar(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4])))
    return out


def timeline(stamps: dict) -> list[int]:
    """Общая шкала времени прогона: пересечение часов КРИПТО-монет с историей (05.12, класс «одна монета обнуляет прогон»).
    Монета без свечей (пустой файл TradFi, свежий листинг) или с часами своей биржи (выходные золота/валюты) не
    вырезает часы у всех остальных: она получает свечи только там, где они есть (`if t in idx[c]`)."""
    from . import tradfi
    full = {c: set(v) for c, v in stamps.items() if v}
    base = [c for c in full if tradfi.market_of(c) == "crypto"] or list(full)
    return sorted(set.intersection(*[full[c] for c in base])) if base else []


def run(folder: str, cfg: CryptoConfig | None = None, warmup_h: int = 1200, quiet=True, engine=None):
    cfg = cfg or CryptoConfig()
    eng = engine or Engine(cfg, persist=False)
    plain = (Path(folder) / f"{eng.all_coins[0]}.csv").exists()
    data = {c: (load_plain_csv if plain else load_csv_dir)(folder, c) for c in eng.all_coins}
    idx = {c: {b.t: b for b in v} for c, v in data.items()}
    times = timeline(idx)
    for c in eng.all_coins:
        eng.seed_history(c, [idx[c][t] for t in times[:warmup_h] if t in idx[c]])
    curve = []
    for t in times[warmup_h:]:
        for c in eng.all_coins:
            if t in idx[c]:
                eng.on_bar(c, idx[c][t], 3600)
        eng.end_of_slice(1.0)
        if not quiet:
            for e in eng.events:
                print(e)
        eng.events.clear()
        curve.append((t, eng.account.equity(eng.prices)))
    return eng, curve
