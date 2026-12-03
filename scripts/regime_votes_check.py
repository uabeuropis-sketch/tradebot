"""Г-2/Г-3: точность базового и широкого режима на истории часовых свечей (только голоса из цен: деривативов в
истории нет, поэтому широкий здесь = базовый + волатильность цены). Сколько времени сработала бы урезка Г-3.

    python scripts/regime_votes_check.py --data <market/1h> [--days 365]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tradebot.crypto.regime_desk import RegimeDesk  # noqa: E402
from tradebot.crypto.twins import _load  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--confirm", type=int, default=6)
    a = ap.parse_args()
    folder = Path(a.data)
    coins = [p.stem for p in folder.glob("*.csv") if "_" not in p.stem]
    raw = {c: _load(folder, c) for c in coins}
    ts = sorted(raw["BTC"])
    start = ts[-1] - a.days * 86400
    hist = {c: [] for c in coins}
    d = RegimeDesk(confirm=a.confirm)
    tot = {"base": [0, 0], "ext": [0, 0]}
    by = {}
    edge = {"base": [0.0, 0], "ext": [0.0, 0]}
    cut_h = hours = 0
    px = {t: raw["BTC"][t].close for t in ts}
    from tradebot.crypto.regime_desk import ACC_H, hit
    for t in ts:
        for c in coins:
            b = raw[c].get(t)
            if b is not None:
                hist[c].append(b)
                del hist[c][:-800]
        if t < start - 800 * 3600:
            continue
        d.update(hist, coins)
        if t < start or d.t is None:
            continue
        hours += 1
        cut_h += d.conf_mult() < 1 and d.state != 0
        fut = px.get(t + ACC_H * 3600)
        if fut:
            mv = fut / px[t] - 1
            b, e = (d.state, d.alt_state)
            for k, s in (("base", b), ("ext", e)):
                tot[k][0] += hit(s, mv)
                tot[k][1] += 1
                if s:
                    edge[k][0] += s * mv
                    edge[k][1] += 1
                x = by.setdefault((k, s), [0, 0])
                x[0] += hit(s, mv)
                x[1] += 1
    for k, (ok, n) in tot.items():
        print(f"{k}: {ok}/{n} = {ok / max(n, 1):.1%}")
    for k, (sm, n) in edge.items():
        print(f"{k}: средний ход BTC за сутки в сторону режима {sm / max(n, 1):+.3%} на {n} направленных часах")
    names = {1: "рост", -1: "падение", 0: "боковик"}
    for (k, s), (ok, n) in sorted(by.items()):
        print(f"  {k} {names[s]}: {ok}/{n} = {ok / max(n, 1):.1%}")
    print(f"часов в направленном режиме с урезкой Г-3: {cut_h}/{hours} = {cut_h / max(hours, 1):.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
