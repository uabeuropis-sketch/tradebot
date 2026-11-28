import sys,os; sys.path.insert(0,'/tmp/claude-0/sd/code'); from sideavg import *
import warnings, pickle; warnings.filterwarnings('ignore')
ETF={'SPY','QQQ','IWM','DIA','XLB','XLE','XLF','XLI','XLK','XLP','XLU','XLV','XLY','XLRE','XLC','GLD','TLT'}
st=[f[:-4] for f in os.listdir(BB) if f[:-4] not in ETF]
D={t:load_bb(t) for t in st}; idx=D['AAPL'].index[D['AAPL'].index>='2019-06-01']
print(len(D),'акций', idx[0].date(), idx[-1].date())
rows={}; keep={}
for N,flt,K,stop,mult in [(40,'none',1,None,1),(40,'none',3,None,1),(40,'none',5,None,1),(40,'none',4,None,2),(20,'none',3,None,1),(40,'none',3,0.5,1),(40,'none',3,1.0,1),(40,'range',3,None,1),(40,'sma200',3,None,1),(40,'sma200',3,0.5,1)]:
    A=prep(D,idx,N,flt,0.25); e,tr,W,WL=run(A,idx,K=K,slots=10,stop=stop,mult=mult)
    nm=f"N{N} {flt} K{K}{'x2' if mult==2 else ''} stop{stop}"; rows[nm]=stats(e,tr,W); keep[nm]=(e,tr,W,WL)
print(pd.DataFrame(rows).T.to_string())
c=pd.DataFrame({t:D[t].close for t in D}).reindex(idx).ffill().bfill(); ew=(c/c.iloc[0]).mean(axis=1); print('равный вес B&H',stats(ew))
s=D['AAPL'].close; 
pickle.dump(keep,open('/tmp/claude-0/sd/keep.pkl','wb'))
