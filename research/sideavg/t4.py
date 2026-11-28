import sys,pickle; sys.path.insert(0,'/tmp/claude-0/sd/code'); from sideavg import *
import warnings; warnings.filterwarnings('ignore')
keep=pickle.load(open('/tmp/claude-0/sd/keep.pkl','rb'))
for lev in [1,2]:
    R={nm:lever(e,W,WL,lev)[0].pct_change().fillna(0) for nm,(e,tr,W,WL) in keep.items()}
    R=pd.DataFrame(R); oos=[]
    for y in range(2022,2027):
        tr=R[(R.index>=f'{y-3}-06-01')&(R.index<f'{y}-06-01')]; te=R[(R.index>=f'{y}-06-01')&(R.index<f'{y+1}-06-01')]
        q=(1+tr).cumprod(); score=(q.iloc[-1]**(1/3)-1)/(-(q/q.cummax()-1).min())
        best=score.idxmax(); oos.append(te[best]); g=(1+te[best]).prod()-1
        print(lev,'x',y,'выбрано:',best,f'тест {g:+.1%}')
    o=(1+pd.concat(oos)).cumprod(); print(lev,'x walk-forward 2022.06–2026.08',stats(o))
