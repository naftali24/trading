"""Conservative, long-only simulation on 5-minute OHLC; no order execution."""
import pandas as pd
from breakout_engine import pattern_at,NY,IL
from market_data import evaluate_news

MODES=('לפני פריצה','אישור פריצה','בדיקה חוזרת')
BAR=pd.Timedelta(minutes=5)

def signals(d,lo,hi,gap,benchmark=None):
    out=[]
    for i in range(3,len(d)):
        t=d.index[i]+BAR
        row,_=pattern_at(d.iloc[:i+1],t,lo,hi,gap,benchmark)
        if row:out.append((t,row))
    return out

def order(d,signal,delay,mode,gap,wait=30):
    # Decision only after the source candle has closed + simulated delay.
    t,r=signal;available=t+pd.Timedelta(minutes=delay);level=r['התנגדות $']
    cutoff=available+pd.Timedelta(minutes=wait)
    earlier=d.loc[(d.index>=available)&(d.index<=cutoff)]
    if earlier.empty:return None,cutoff
    if mode==MODES[0]:
        ts=earlier.index[0]
        if ts!=available or not level-gap-1e-8<=float(earlier.Open.iloc[0])<level:return None,ts
        return ts,ts
    # Confirmation/retest may only use bars whose close is already known,
    # with the same feed delay as the original signal.
    seen=False;tol=.02
    for ts,bar in d.loc[d.index>=available].iterrows():
        known=ts+BAR+pd.Timedelta(minutes=delay)
        if known>cutoff:break
        if mode==MODES[1]:
            ok=bar.Close>level+.005
        else:
            ok=seen and bar.Low<=level+tol and bar.Close>=level
            seen=seen or bar.Close>level+.005
        if ok:
            if known not in d.index:return None,known
            op=float(d.loc[known,'Open'])
            if not level-tol<=op<=level+gap:return None,known
            return known,known
    return None,cutoff

def outcome(d,entry,target,stop,hold,cost):
    half=cost/2
    path=d.loc[(d.index>=entry)&(d.index<entry+pd.Timedelta(minutes=hold))]
    if path.empty:return None
    buy=float(path.Open.iloc[0])+half
    goal=buy+target;floor=buy-stop
    expected=entry
    for ts,b in path.iterrows():
        if ts!=expected:return None
        expected=ts+BAR
        op=float(b.Open)-half;low=float(b.Low)-half;high=float(b.High)-half
        both=low<=floor+1e-8 and high>=goal-1e-8
        if op<=floor+1e-8:return buy,op,ts+BAR,'סטופ / פער פתיחה',both
        if op>=goal-1e-8:return buy,goal,ts+BAR,'יעד',False
        if low<=floor+1e-8:return buy,floor,ts+BAR,'סטופ',both
        if high>=goal-1e-8:return buy,goal,ts+BAR,'יעד',False
    # If a shortened/missing session ends early, do not pretend a full hold.
    if expected<entry+pd.Timedelta(minutes=hold):return None
    return buy,float(path.Close.iloc[-1])-half,path.index[-1]+BAR,'תום זמן',False

def simulate(d,sigs,mode,delay,target,stop,hold,cost,gap,minscore,score_key,news=None,news_cache=None):
    rows=[];blocked=None
    for t,r in sigs:
        if (r.get(score_key) or 0)<minscore:continue
        available=t+pd.Timedelta(minutes=delay)
        if blocked is not None and available<blocked:continue
        ts,until=order(d,(t,r),delay,mode,gap)
        nk=(t,delay)
        if news_cache is not None and nk in news_cache:
            news_status,news_points,news_coverage,news_title=news_cache[nk]
        else:
            news_status='לא נבדק' if news is None else 'אין ידיעה חיובית בכיסוי'
            news_points=news_coverage=news_title=None
            if news is not None:
                article,scored,_=evaluate_news(news,available,d,t,5,True,24)
                if article is not None:
                    news_status='חיובית אפשרית'
                    news_points=scored['ציון חדשות'];news_coverage=scored['כיסוי ניקוד חדשות'];news_title=article['title']
            if news_cache is not None:news_cache[nk]=(news_status,news_points,news_coverage,news_title)
        base={'איתות ISO':t.isoformat(),'החלטה ISO':available.isoformat(),'שיטת כניסה':mode,'עיכוב דקות':delay,'יעד בסנט':round(target*100),'ציון':r['ציון'],'ציון מורחב':r.get('ציון מורחב'),'התנגדות $':r['התנגדות $'],'מחיר באיתות $':r['מחיר אחרון $'],'חדשות בהחלטה':news_status,'ציון חדשות':news_points,'כיסוי ניקוד חדשות':news_coverage,'כותרת חדשות':news_title}
        if ts is None:
            blocked=until
            rows.append(dict(base,**{'תוצאה':'לא נכנס','רווח בסנט':None}))
            continue
        result=outcome(d,ts,target,stop,hold,cost)
        if result is None:
            blocked=ts+pd.Timedelta(minutes=hold)
            rows.append(dict(base,**{'תוצאה':'נתונים לא מספיקים','רווח בסנט':None,'כניסה ISO':ts.isoformat()}))
            continue
        buy,sell,exit_time,status,both=result
        blocked=exit_time
        rows.append(dict(base,**{'תוצאה':status,'כניסה ISO':ts.isoformat(),'יציאה ISO':exit_time.isoformat(),'כניסה $':round(buy,4),'יציאה $':round(sell,4),'רווח בסנט':round((sell-buy)*100,3),'יעד וסטופ באותו נר':both}))
    return rows

def summarize(df,keys,shares,commission):
    rows=[]
    if df.empty:return pd.DataFrame()
    for k,g in df.groupby(keys,dropna=False):
        k=k if isinstance(k,tuple) else (k,)
        pnl=pd.to_numeric(g['רווח בסנט'],errors='coerce').dropna()
        n=len(pnl)
        rows.append(dict(zip(keys,k),**{'איתותים':len(g),'עסקאות מדומות':n,'ללא כניסה':int((g['תוצאה']=='לא נכנס').sum()),'חסר נתונים':int((g['תוצאה']=='נתונים לא מספיקים').sum()),'הגיעו ליעד %':round((g['תוצאה']=='יעד').sum()/n*100,1) if n else None,'רווח ממוצע בסנט':round(pnl.mean(),2) if n else None,'רווח נטו מדומה $':round(pnl.sum()*shares/100-n*commission,2) if n else None}))
    return pd.DataFrame(rows)
