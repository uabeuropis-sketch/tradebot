# Боковое усреднение: коридор N дней, покупка в нижней части, докупки при падении, выход на середине коридора.
# Решение по закрытию дня, исполнение по открытию следующего. Издержки на каждую сторону.
import pandas as pd, numpy as np
KR='/home/user/tradebot/data_free/kr/'; BB='/tmp/claude-0/sd/bb/'
def load_bb(t):
    d=pd.read_csv(BB+t+'.csv',parse_dates=['Date']).set_index('Date'); f=d['Adj Close']/d['Close']
    return pd.DataFrame({'open':d.Open*f,'high':d.High*f,'low':d.Low*f,'close':d['Adj Close']}).dropna()
def load_kr(t):
    d=pd.read_csv(KR+t+'.csv',parse_dates=['timestamps']).set_index('timestamps'); return d[['open','high','low','close']]
def prep(D,idx,N,flt,wmax):
    A={}
    for t,d in D.items():
        H=d.high.rolling(N).max().shift(1); L=d.low.rolling(N).min().shift(1)
        w=(H-L)/((H+L)/2)
        if flt=='range':
            sm=d.close.rolling(N).mean(); ok=(w<=wmax)&((sm/sm.shift(N//2)-1).abs()<wmax/4)
        elif flt=='sma200': ok=d.close>d.close.rolling(200).mean()
        else: ok=H.notna()
        f=lambda s: s.reindex(idx).values
        A[t]=dict(o=f(d.open),c=f(d.close),lo=f(d.low),H=f(H),L=f(L),ok=f(ok.astype(float)))
    return A
def run(A,idx,K=3,zone=0.25,step=0.25,stop=None,tstop=None,slots=10,cost=0.0005,mult=1.0):
    """mult — сколько от доли слота покупать в каждом шаге относительно первого (1=равные, 2=мартингейл)"""
    syms=list(A); cash=1.0; pos={}; eq=[]; trades=[]; W=[]; WL=[]
    wts=np.array([mult**i for i in range(K)]); wts=wts/wts.sum()
    pend=[]
    for k in range(len(idx)):
        for (t,act,x) in pend:
            o=A[t]['o'][k]
            if np.isnan(o): continue
            if act=='sell' and t in pos:
                p=pos.pop(t); val=p['sh']*o*(1-cost); cash+=val
                trades.append((t,p['d0'],idx[k],val/p['cost']-1,p['n'],x))
            elif act=='buy':
                amt,meta=x; amt=min(amt,cash)
                if amt<=1e-9: continue
                sh=amt*(1-cost)/o; cash-=amt
                if t in pos: p=pos[t]; p['sh']+=sh; p['cost']+=amt; p['n']+=1; p['last']=o
                else: pos[t]=dict(sh=sh,cost=amt,n=1,last=o,d0=idx[k],k0=k,**meta)
        pend=[]
        Vprev=eq[-1] if eq else 1.0
        WL.append(sum(p['sh']*(A[t]['lo'][k]-p['px']) for t,p in pos.items() if 'px' in p and not np.isnan(A[t]['lo'][k]))/Vprev)
        for t,p in pos.items():
            if not np.isnan(A[t]['c'][k]): p['px']=A[t]['c'][k]
            if not np.isnan(A[t]['lo'][k]): p['lo']=A[t]['lo'][k]
        V=cash+sum(p['sh']*p.get('px',p['last']) for p in pos.values())
        eq.append(V)
        W.append(sum(p['sh']*p.get('px',p['last']) for p in pos.values())/V)
        for t,p in pos.items():
            c=A[t]['c'][k]
            if np.isnan(c): continue
            if c>=p['M']: pend.append((t,'sell','mid')); continue
            if stop is not None and c<p['L']-stop*(p['H']-p['L']): pend.append((t,'sell','stop')); continue
            if tstop and k-p['k0']>=tstop: pend.append((t,'sell','time')); continue
            if p['n']<K and c<=p['last']*(1-step*(p['H']-p['L'])/p['M']): pend.append((t,'buy',(V/slots*wts[p['n']],None)))
        free=slots-len(pos)
        if free>0:
            cands=[]
            for t in syms:
                if t in pos: continue
                a=A[t]; c,H,L,ok=a['c'][k],a['H'][k],a['L'][k],a['ok'][k]
                if np.isnan(c) or np.isnan(H) or not ok==1: continue
                if L<=c<=L+zone*(H-L): cands.append(((H+L)/2/c,t,H,L))
            cands.sort(reverse=True)
            for _,t,H,L in cands[:free]:
                pend.append((t,'buy',(V/slots*wts[0],dict(H=H,L=L,M=(H+L)/2))))
    e=pd.Series(eq,index=idx); tr=pd.DataFrame(trades,columns=['sym','d0','d1','ret','n','why'])
    return e,tr,pd.Series(W,index=idx),pd.Series(WL,index=idx)
def lever(e,W,WL,lev,fund=0.10,brake=None,restart=False):
    """Плечо lev: дневная доходность x lev, плата за заём fund/год. Ликвидация, если внутридневной минимум
    опускает счёт ниже поддерживающей маржи (половина начальной: 0.5/lev от позиции).
    brake=-0.15: просадка от пика -> всё в кэш, стоп. restart=True: после стопа/ликвидации начинаем снова с остатка (считаем события)."""
    r=e.pct_change().fillna(0).values; Wp=np.r_[0,W.values[:-1]]; wl=WL.values
    eqv=1.0; peak=1.0; out=[]; ev=[]; paused=False
    for i in range(len(r)):
        if not paused:
            if lev>1 and Wp[i]>0 and 1+lev*wl[i] <= 0.5*Wp[i]:
                eqv*=max(0.5*Wp[i]-0.01,0); ev.append(('ликвидация',e.index[i])); paused=not restart; peak=eqv
            else:
                eqv*=1+lev*r[i]-max(lev*Wp[i]-1,0)*fund/252
                peak=max(peak,eqv)
                if brake and eqv/peak-1<=brake:
                    ev.append(('тормоз',e.index[i])); paused=not restart; peak=eqv
        out.append(eqv)
    return pd.Series(out,index=e.index),ev
def stats(e,tr=None,W=None):
    yrs=(e.index[-1]-e.index[0]).days/365.25; fin=max(e.iloc[-1],1e-9)
    m=e.resample('ME').last().pct_change().dropna()
    d=dict(в_месяц=f"{fin**(1/(yrs*12))-1:+.2%}",в_год=f"{fin**(1/yrs)-1:+.1%}",просадка=f"{(e/e.cummax()-1).min():.0%}",
           худш_мес=f"{m.min():+.1%}",плюс_мес=f"{(m>0).mean():.0%}")
    if tr is not None and len(tr):
        d.update(сделок_в_мес=f"{len(tr)/(yrs*12):.1f}",винрейт=f"{(tr.ret>0).mean():.0%}",средн=f"{tr.ret.mean():+.2%}",худшая=f"{tr.ret.min():+.0%}",
                 стопов=int((tr.why=='stop').sum()))
    if W is not None: d['в_рынке']=f"{W.mean():.0%}"
    return d
