import sys; sys.path.insert(0,'/tmp/claude-0/sd/code'); from sideavg import *
import warnings; warnings.filterwarnings('ignore')
# Тест 1: SPY+QQQ 2000-2026 (доткомы, 2008, 2020, 2022)
D={t:load_kr(t) for t in ['SPY','QQQ']}; idx=D['SPY'].index[D['SPY'].index>='2001-01-01']
rows={}
for N,flt,K,stop in [(40,'none',1,None),(40,'none',3,None),(40,'none',5,None),(20,'none',3,None),(60,'none',3,None),(40,'none',3,0.5),(40,'none',3,1.0),(40,'range',3,None),(40,'sma200',3,None),(40,'sma200',3,0.5)]:
    A=prep(D,idx,N,flt,0.15); e,tr,W,WL=run(A,idx,K=K,slots=2,stop=stop)
    rows[f"N{N} {flt} K{K} stop{stop}"]=stats(e,tr,W)
print(pd.DataFrame(rows).T.to_string())
for t in D: c=D[t].close[idx]; print(t,'B&H',stats(c/c.iloc[0]))
