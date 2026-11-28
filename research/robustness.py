"""Устойчивость: старая и новая (две стороны + без конфликтов) версии при 4 разных датах старта."""
import os, sys; sys.argv=[sys.argv[0], "."]
exec(open(os.path.join(os.path.dirname(__file__), "bt_market.py")).read().split('if __name__')[0])
for warm in (1400, 2600, 3800, 5000):
    for ts in ("off","on"):
        os.environ["CRYPTO_TWO_SIDED"]=ts; os.environ["CRYPTO_NO_CONFLICT"]=ts
        e, cv = run(warm=warm)
        pk=10000; dd=0
        for _,v in cv: pk=max(pk,v); dd=min(dd,v/pk-1)
        m=len(cv)/730; tot=cv[-1][1]/10000-1
        print(f"старт через {warm//24} дн, новая={ts}: {tot:+.1%} за {m:.1f} мес ({(1+tot)**(1/m)-1:+.2%}/мес) DD {dd:.1%}")
