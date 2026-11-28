import sys,pickle; sys.path.insert(0,'/tmp/claude-0/sd/code'); from sideavg import *
import warnings; warnings.filterwarnings('ignore')
keep=pickle.load(open('/tmp/claude-0/sd/keep.pkl','rb'))
for nm in ['N40 none K3 stopNone','N40 none K3 stop0.5','N40 sma200 K3 stopNone','N40 sma200 K3 stop0.5']:
    e,tr,W,WL=keep[nm]; print('\n==',nm)
    for lev in [1,2,4,10,20,40]:
        le,ev=lever(e,W,WL,lev); s=stats(le) if le.iloc[-1]>0 else {}
        first=ev[0] if ev else '-'
        le2,ev2=lever(e,W,WL,lev,brake=-0.15,restart=True)
        print(f"{lev:>2}x  без тормоза: итог {le.iloc[-1]:.2f}x, {s.get('в_месяц','—')}/мес, просадка {(le/le.cummax()-1).min():.0%}, событие {first} | с тормозом -15% и перезапуском: тормозов {len(ev2)}, ликвидаций {sum(1 for a,b in ev2 if a=='ликвидация')}, итог {le2.iloc[-1]:.2f}x")
