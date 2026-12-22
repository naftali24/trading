"""Israel breakout watchlist. All OHLC inputs and output prices are in agorot."""
from datetime import datetime, time
from zoneinfo import ZoneInfo
import math
import numpy as np
import pandas as pd
IL=ZoneInfo("Asia/Jerusalem")
WEIGHTS={"שפלים עולים":25,"שהייה ליד התנגדות":20,"קרבה להתנגדות":15,"התכווצות תנודות":15,"עוצמת התאוששות":10,"סגירה ליד השיא":10,"חוזק יחסי":5}

def number(v):
    try:
        n=float(v)
        return n if math.isfinite(n) else None
    except (ValueError,TypeError):return None

def agorot_multiplier(currency):
    c=str(currency or "").strip().upper()
    if c in ("ILA","ILAG","ILX","AGOROT"):return 1
    if c in ("ILS","NIS"):return 100
    return None

def session_bounds(day):
    if day.weekday()>4:return None
    end=time(13,34) if day.weekday()==4 else time(17,14)
    return pd.Timestamp(datetime.combine(day,time(10,0)),tz=IL),pd.Timestamp(datetime.combine(day,end),tz=IL)

def bars_for_day(raw,now,interval,day=None,mult=1):
    now=pd.Timestamp(now).tz_convert(IL)
    date=day or now.date()
    bounds=session_bounds(date)
    if raw is None or raw.empty or bounds is None:return pd.DataFrame()
    needed=["Open","High","Low","Close"]
    if not set(needed).issubset(raw.columns) or raw.index.tz is None:return pd.DataFrame()
    d=raw.copy().sort_index()
    d=d[~d.index.duplicated(keep="last")]
    d.index=d.index.tz_convert(IL)
    start,end=bounds
    barend=d.index+pd.Timedelta(minutes=interval)
    d=d[(d.index>=start)&(barend<=min(now,end))]
    d[needed]=d[needed].apply(pd.to_numeric,errors="coerce")*mult
    d=d.dropna(subset=needed)
    d=d[np.isfinite(d[needed]).all(axis=1)&(d[needed]>0).all(axis=1)&(d.High>=d[["Open","Low","Close"]].max(axis=1))&(d.Low<=d[["Open","High","Close"]].min(axis=1))]
    if "Volume" not in d:d["Volume"]=np.nan
    d["Volume"]=pd.to_numeric(d.Volume,errors="coerce").where(lambda x:np.isfinite(x)&(x>=0))
    return d

def clip(v):return max(0.,min(1.,float(v)))

def analyze(d,interval=5,max_gap_pct=.75,benchmark=None):
    if len(d)<6:return None,"פחות מ-6 נרות סגורים"
    # Require recent time coverage, not merely a count of sparse transactions.
    latest=d.index[-1]
    recent=d[d.index>=latest-pd.Timedelta(minutes=max(30,5*interval))]
    if len(recent)<6:return None,"מעט נרות באזור הזמן האחרון"
    h=d.High.to_numpy(float);l=d.Low.to_numpy(float);c=d.Close.to_numpy(float);p=float(c[-1])
    max_gap=p*max_gap_pct/100
    if max_gap<=0:return None,None
    tol=max(.1,min(p*.0015,max_gap*.4))
    start=int(d.index.searchsorted(latest-pd.Timedelta(minutes=120)))
    peaks=[]
    for i in range(start,len(d)-1):
        if (i==start or h[i]>=h[i-1]) and h[i]>=h[i+1] and h[i]-min(l[i+1:min(len(d),i+3)])>=tol:peaks.append(i)
    choices=[]
    for i in peaks:
        ids=[j for j in peaks if abs(h[j]-h[i])<=tol]
        touches=[]
        for j in ids:
            if not touches or d.index[j]-d.index[touches[-1]]>=pd.Timedelta(minutes=3*interval):touches.append(j)
        level=max(h[j] for j in ids);gap=level-p
        if 0<gap<=max_gap+1e-9 and max(c[touches[0]+1:])<=level+tol and h[-1]<=level+tol:
            choices.append((gap,-len(touches),float(level),len(touches),touches[-1]))
    if not choices:return None,None
    gap,_,level,touches,last_touch=min(choices)
    n=min(max(2,15//interval),len(d)//2)
    a,b=d.iloc[-2*n:-n],d.iloc[-n:]
    old_range=float(a.High.max()-a.Low.min());new_range=float(b.High.max()-b.Low.min())
    lift=float(b.Low.min()-a.Low.min())
    after=d.iloc[last_touch+1:]
    recovery=0.
    if not after.empty:
        low_at=after.Low.idxmin();depth=level-float(after.Low.min())
        mins=(latest-low_at).total_seconds()/60
        if depth>0 and mins>=interval:recovery=clip((p-float(after.Low.min()))/depth)*min(1.,10/max(mins,1))
    r=d.tail(max(2,20//interval))
    dwell=float(((level-r.Close>=0)&(level-r.Close<=max_gap*.5)).mean())
    close_pos=((r.Close-r.Low)/(r.High-r.Low).replace(0,np.nan)).clip(0,1)
    relative=None
    if benchmark is not None and not benchmark.empty and d.index[0] in benchmark.index and latest in benchmark.index:
        ref0=number(benchmark.loc[d.index[0],"Open"]);ref1=number(benchmark.loc[latest,"Close"])
        if ref0 and ref1:relative=100*(p/d.Open.iloc[0]-ref1/ref0)
    factors={"שפלים עולים":clip(lift/max(p*.0003,old_range*.25,.1)),"שהייה ליד התנגדות":dwell,"קרבה להתנגדות":clip(1-gap/max_gap),"התכווצות תנודות":clip((old_range-new_range)/max(old_range,.1)/.5),"עוצמת התאוששות":recovery,"סגירה ליד השיא":float(close_pos.mean()) if close_pos.notna().any() else None,"חוזק יחסי":clip(relative/2) if relative is not None else None}
    coverage=sum(WEIGHTS[k] for k,v in factors.items() if v is not None)
    pts={k:round(v*WEIGHTS[k],1) if v is not None else None for k,v in factors.items()}
    total=sum(v for v in pts.values() if v is not None)
    vol=d.Volume
    vwap=float((vol*(d.High+d.Low+d.Close)/3).sum()/vol.sum()) if vol.notna().all() and vol.sum()>0 else None
    turnover=float((d.Close*vol/100).sum()) if vol.notna().all() else None
    return {"ציון":round(100*total/coverage),"כיסוי":coverage,"שער אג׳":round(p,2),"התנגדות אג׳":round(level,2),"מרחק אג׳":round(gap,2),"מרחק %":round(gap/p*100,3),"נגיעות":touches,"VWAP אג׳":round(vwap,2) if vwap is not None else None,"שינוי מהפתיחה %":round((p/float(d.Open.iloc[0])-1)*100,2),"מחזור עד הנתון ₪ (אומדן)":round(turnover) if turnover is not None else None,"זמן נר":latest.isoformat(),**{f"{k} /{WEIGHTS[k]}":v for k,v in pts.items()}},None
