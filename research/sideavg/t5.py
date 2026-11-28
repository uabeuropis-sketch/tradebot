import sys,os; sys.path.insert(0,'/tmp/claude-0/sd/code'); from sideavg import *
import warnings; warnings.filterwarnings('ignore')
ETF={'SPY','QQQ','IWM','DIA','XLB','XLE','XLF','XLI','XLK','XLP','XLU','XLV','XLY','XLRE','XLC','GLD','TLT'}
st=[f[:-4] for f in os.listdir(BB) if f[:-4] not in ETF]
D={t:load_bb(t) for t in st}; idx=D['AAPL'].index[D['AAPL'].index>='2019-06-01']
A=prep(D,idx,40,'none',0.25)
for c in [0.001,0.002]:
    e,tr,W,WL=run(A,idx,K=3,slots=10,stop=0.5,cost=c); print('издержки',c,stats(e,tr,W))
e,tr,W,WL=run(A,idx,K=3,slots=10,stop=0.5)
print(tr.groupby(tr.d1.dt.year).ret.agg(['count','mean',lambda x:(x>0).mean()]))
print('по годам', (e.resample('YE').last().pct_change().fillna(e.resample('YE').last().iloc[0]-1)).round(3).to_dict())
# индексы 20 лет, 20x как у ETF-перпов
D2={t:load_kr(t) for t in ['SPY','QQQ']}; i2=D2['SPY'].index[D2['SPY'].index>='2001-01-01']
A2=prep(D2,i2,40,'none',0.15); e2,tr2,W2,WL2=run(A2,i2,K=3,slots=2,stop=0.5)
for lev in [1,2,5,10,20]:
    le,ev=lever(e2,W2,WL2,lev); print('SPY+QQQ 2001-2026',lev,'x', f"итог {le.iloc[-1]:.2f}", stats(le) if le.iloc[-1]>0.001 else '', ev[:1])
