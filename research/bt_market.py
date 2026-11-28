"""Прогон движка на годовых часовых свечах Coinbase из ветки reports.
Запуск: MKT=путь/к/market/1h CRYPTO_LEVERAGE=4 python research/bt_market.py .
"""
import csv, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tradebot.crypto.config import CryptoConfig
from tradebot.crypto.engine import Engine
from tradebot.crypto.market import Bar
import os
M = Path(os.getenv("MKT", "market/1h"))  # свечи из ветки reports (market/1h)
def load(c):
    return {int(r[0]): Bar(int(r[0]), *map(float, r[1:5])) for r in list(csv.reader(open(M / f"{c}.csv")))[1:]}
def run(warm=1400, **kw):
    cfg = CryptoConfig(state_dir=Path(tempfile.mkdtemp()), **kw)
    e = Engine(cfg, persist=False)
    d = {c: load(c) for c in e.all_coins}
    ts = sorted(set.intersection(*[set(v) for v in d.values()]))
    for c in e.all_coins:
        e.seed_history(c, [d[c][t] for t in ts[:warm]])
    for b in e.bots:
        b.close_all(e._ctx(), "warm")
    for s in e.account.sleeves.values():
        s.realized = s.fees = s.funding = 0; s.wins = s.losses = 0
    curve = []
    for t in ts[warm:]:
        for c in e.all_coins:
            e.on_bar(c, d[c][t], 3600)
        e.end_of_slice(1.0)
        e.events.clear()
        curve.append((t, e.account.equity(e.prices)))
    return e, curve
if __name__ == "__main__":
    e, cv = run()
    eq0 = 10000; pk = eq0; dd = 0
    for _, v in cv:
        pk = max(pk, v); dd = min(dd, v / pk - 1)
    q = len(cv) // 4
    qs = [cv[min((i + 1) * q, len(cv) - 1)][1] / (cv[i * q - 1][1] if i else eq0) - 1 for i in range(4)]
    months = len(cv) / 730
    tot = cv[-1][1] / eq0 - 1
    print(f"итог {tot:+.1%} за {months:.1f} мес ({(1+tot)**(1/months)-1:+.2%}/мес), DD {dd:.1%}, кварталы " + " ".join(f"{x:+.1%}" for x in qs))
    for b, s in e.account.sleeves.items():
        print(f"  {b}: P&L {s.realized:+.0f} комиссии {s.fees:.0f} фандинг {-s.funding:+.0f} сделок {s.wins+s.losses} ({s.wins}/{s.losses}) eq {s.equity(e.prices):.0f}")
    print("  тормоз", e.brake_level, "пауза", e.paused, e.bot_paused, "мозг", dict(e.brain.day))
