"""Год истории: варианты ведения позиции против выхода бота (мозг выходит только РАНЬШЕ бота).

Запуск: python scripts/exit_variants.py <папка> — в папке history_trades.csv (тренажёр отдела развития)
и 1h/<МОНЕТА>.csv (t,open,high,low,close). Обучение — первые 2/3 по времени, проверка — последняя треть.
Итог проверки — pilot.HISTORY_PRIOR. Комиссия выхода 0.06%.
"""
import csv, sys, statistics as st
from datetime import datetime
from collections import defaultdict
R = sys.argv[1]
bars = {}
for c in __import__("os").listdir(R + "/1h"):
    rows = list(csv.DictReader(open(f"{R}/1h/{c}")))
    bars[c[:-4]] = [(int(r["t"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])) for r in rows]
idx = {c: {b[0]: i for i, b in enumerate(v)} for c, v in bars.items()}
btc = bars["BTC"]; bidx = idx["BTC"]
def ts(s): return int(datetime.fromisoformat(s).timestamp())
FEE = 0.0006
def run(tr):
    c = tr["coin"]; s = 1 if tr["side"] == "лонг" else -1
    if c not in bars: return None
    t1 = ts(tr["close_utc"]); t0 = t1 - int(float(tr["hold_h"]) * 3600); t0 -= t0 % 3600; t1 -= t1 % 3600
    i0 = idx[c].get(t0); i1 = idx[c].get(t1)
    if i0 is None or i1 is None or i0 < 15 or i1 <= i0: return None
    B = bars[c]; e = B[i0][4]
    a = sum(b[2] - b[3] for b in B[i0 - 14:i0]) / 14
    if a <= 0: return None
    base = float(tr["pnl_pct"])
    out = {"бот": base}
    def g(px): return (px - e) * s / e
    # variants
    best = 0; fired = {}
    peak = e; half = None; trail_exit = None; chand = None; fixed = None; be_armed = False
    v = {k: None for k in ("безубыток", "тезис", "застой", "отдача", "половина+скользящий", "шандельер 3", "стоп 2 ATR", "время 24ч")}
    for j in range(i0 + 1, i1 + 1):
        _, o, h, l, cl = B[j]
        fav_hi = (h - e) * s if s > 0 else (e - l)
        adv = (l - e) * s if s > 0 else (e - h) * 1  # worst move in our direction (negative = against)
        adv = ((l if s > 0 else h) - e) * s
        best = max(best, fav_hi / a)
        pk = max(peak, h) if s > 0 else min(peak, l); peak = pk
        hrs = j - i0
        if v["стоп 2 ATR"] is None and adv <= -2 * a: v["стоп 2 ATR"] = -2 * a / e - FEE
        if v["шандельер 3"] is None and (cl - (pk - s * 3 * a)) * s <= 0: v["шандельер 3"] = g(cl) - FEE
        if best >= 1.5: be_armed = True
        if v["безубыток"] is None and be_armed and (cl - e * (1 + s * 0.002)) * s <= 0: v["безубыток"] = 0.002 - FEE
        if v["тезис"] is None and (cl - e) * s <= -a:
            bj = bidx.get(B[j][0]); 
            if bj and bj >= 4 and (btc[bj][4] / btc[bj - 4][4] - 1) * s < -0.005: v["тезис"] = g(cl) - FEE
        if v["застой"] is None and hrs >= 12 and best < 0.5 and g(cl) < 0: v["застой"] = g(cl) - FEE
        if v["отдача"] is None and best >= 2 and (cl - e) * s / a <= 0.5: v["отдача"] = g(cl) - FEE
        if v["время 24ч"] is None and hrs >= 24: v["время 24ч"] = g(cl) - FEE
        if half is None and best >= 2: half = g(e + s * 2 * a) - FEE
        if half is not None and trail_exit is None and (cl - (pk - s * 1.5 * a)) * s <= 0: trail_exit = g(cl) - FEE
    for k, x in v.items(): out[k] = base if x is None else x
    out["половина+скользящий"] = base if half is None else 0.5 * half + 0.5 * (trail_exit if trail_exit is not None else base)
    return t0, tr["base"], out
res = defaultdict(list)
for tr in csv.DictReader(open(R + "/hist_trades.csv")):
    r = run(tr)
    if r: res[r[1]].append((r[0], r[2]))
print("вариант: средний итог сделки, % (обучение 2/3 | проверка 1/3), против выхода бота")
for b, lst in sorted(res.items()):
    lst.sort(key=lambda x: x[0]); n = len(lst); cut = lst[int(n * 2 / 3)][0]
    print(f"\n== {b}: {n} сделок")
    for k in lst[0][1]:
        tr = [x[1][k] for x in lst if x[0] < cut]; te = [x[1][k] for x in lst if x[0] >= cut]
        d_tr = st.mean(tr) - st.mean(x[1]["бот"] for x in lst if x[0] < cut); d_te = st.mean(te) - st.mean(x[1]["бот"] for x in lst if x[0] >= cut)
        print(f"  {k:22s} {st.mean(tr)*100:+.3f} | {st.mean(te)*100:+.3f}   разница {d_tr*100:+.3f} | {d_te*100:+.3f}")
