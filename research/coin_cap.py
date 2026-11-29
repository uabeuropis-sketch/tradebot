"""Р-2: общий лимит позиции по одной монете на всех ботах. MKT=путь/к/market/1h python research/coin_cap.py
Для каждого лимита (доля счёта на 1x плеча) — 4 даты старта, итог/мес и просадка."""
import os, subprocess, sys
VAR = os.getenv("CAP_VAR", "BRAIN_COIN_CAP")          # или BRAIN_NET_CAP
CAPS = sys.argv[1:] or ["0.60", "0.25", "0.15"]
code = r'''
import os, sys; sys.argv=[sys.argv[0], "."]
exec(open("research/bt_market.py").read().split("if __name__")[0])
for warm in (1400, 2600, 3800, 5000):
    e, cv = run(warm=warm)
    pk=10000; dd=0
    for _,v in cv: pk=max(pk,v); dd=min(dd,v/pk-1)
    m=len(cv)/730; tot=cv[-1][1]/10000-1
    cut=e.brain.day_reasons
    print(f"  старт +{warm//24} дн: {(1+tot)**(1/m)-1:+.2%}/мес, итог {tot:+.1%}, DD {dd:.1%}")
'''
for cap in CAPS:
    print(f"{VAR}={cap} (× плечо × счёт)", flush=True)
    subprocess.run([sys.executable, "-c", code], env={**os.environ, VAR: cap})
