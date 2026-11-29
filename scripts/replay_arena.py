"""Прогон арены на часовых свечах: python scripts/replay_arena.py <папка со свечами> [боты через запятую]"""
import os
import sys
from pathlib import Path

os.environ.setdefault("ARENA_EXTRA_COINS", "")   # монеты берём только те, чьи свечи лежат в папке

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.crypto.arena import ARENA_NAMES, ArenaEngine  # noqa: E402
from tradebot.crypto.replay import run  # noqa: E402

folder = sys.argv[1]
bots = sys.argv[2].split(",") if len(sys.argv) > 2 else None
eng = ArenaEngine(persist=False, bots=bots)
eng, curve = run(folder, engine=eng, warmup_h=1400)
days = (curve[-1][0] - curve[0][0]) / 86400
print(f"Период: {days:.0f} дней, плечо {eng.mult:g}x")
print(eng.table("Итог прогона"))
for b, s in eng.account.sleeves.items():
    eq = s.equity(eng.prices)
    m = (max(eq, 1) / eng.capital_each) ** (30.4 / days) - 1
    print(f"  {ARENA_NAMES[b]}: в месяц {m:+.2%}, комиссии ${s.fees:,.0f}, фандинг ${s.funding:,.0f}")
print(eng.brain.day_summary(reset=False))
