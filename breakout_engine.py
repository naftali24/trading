"""Shared, point-in-time breakout-pattern engine. No network or UI dependencies."""
import math
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd

NY=ZoneInfo('America/New_York')
IL=ZoneInfo('Asia/Jerusalem')
PRE_MAX_AGE=30

def finite(value):
    try:
        v=float(value)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):return None

def ret(d):return float(d.Close.iloc[-1]/d.Open.iloc[0]-1)

def resistance_cluster(d,max_gap,interval_minutes=5):
    """Find separated, rejected highs; a single local peak is an eligible watch reference."""
    high=d.High.to_numpy(dtype=float)
    low=d.Low.to_numpy(dtype=float)
    close=d.Close.to_numpy(dtype=float)
    p=close[-1]
    # Ignore old intraday peaks beyond the most recent two hours.
    start=int(d.index.searchsorted(d.index[-1]-pd.Timedelta(minutes=120-interval_minutes)))
    tol=min(.03,max(.01,p*.0015))
    peaks=[]
    for i in range(start,len(d)-1):
        end=min(i+3,len(d))
        if (i==0 or high[i]>=high[i-1]) and high[i]>=high[i+1] and high[i]-min(low[i+1:end])>=tol:
            peaks.append(i)
    choices=[]
    for i in peaks:
        level=high[i]
        # Count distinct touches; one is enough. Adjacent plateau bars are not independent.
        ids=[j for j in peaks if abs(high[j]-level)<=tol]
        touches=[]
        for j in ids:
            if not touches or j-touches[-1]>=3:
                touches.append(j)
        if not touches:continue
        level=max(high[j] for j in ids)
        gap=level-p
        if gap<=1e-8 or gap>max_gap+1e-8:continue
        # A meaningful move above the cluster after the first touch invalidates it.
        if max(close[touches[0]+1:])>level+tol or high[-1]>level+tol:continue
        choices.append((gap,-len(touches),level,len(touches),touches[-1]))
    return min(choices) if choices else None

# Price-pattern ranking, not a probability or a trade instruction.
PRE_WEIGHTS={'שפלים עולים':35,'קרבה להתנגדות':30,'התכווצות תנודות':20,'עוצמת התאוששות':15}

def clamp01(x):
    return max(0.0,min(1.0,float(x)))

def score_breakout_pattern(d,level,max_gap,last_touch,interval_minutes=5):
    """Four independent, graded price criteria. No individual criterion vetoes a candidate."""
    p=float(d.Close.iloc[-1])
    n=min(max(2,15//interval_minutes),len(d)//2)
    recent=d.iloc[-n:];previous=d.iloc[-2*n:-n]
    prev_low=float(previous.Low.min());recent_low=float(recent.Low.min())
    prev_range=float(previous.High.max()-previous.Low.min())
    recent_range=float(recent.High.max()-recent.Low.min())
    # Rising floors, normalized by the recent price range (minimum 2 cents).
    lift=recent_low-prev_low
    lows_score=clamp01(lift/max(.02,prev_range*.25))
    # Score approaches full points as the price approaches resistance from below.
    gap=max(0.0,level-p)
    close_score=clamp01(1-gap/max_gap)
    # A 50% reduction in the comparable ranges earns full compression points.
    compression=(prev_range-recent_range)/prev_range if prev_range>0 else 0.0
    squeeze_score=clamp01(compression/.5)
    # After the most recent touch, how much of the pullback has been recovered,
    # and how long did the recovery take? A trough in the current bar is unconfirmed.
    after=d.iloc[last_touch+1:]
    recovered=0.0;minutes=None;recovery_score=0.0
    if len(after)>0:
        low_index=after.Low.idxmin();trough=float(after.loc[low_index,'Low'])
        depth=level-trough
        minutes=float((d.index[-1]-low_index).total_seconds()/60)
        if depth>1e-8:
            recovered=clamp01((p-trough)/depth)
            if minutes>=interval_minutes:
                # Full recovery over 10 minutes is the normalization reference.
                recovery_score=clamp01(recovered*min(1.0,10/minutes))
    factors={'שפלים עולים':lows_score,'קרבה להתנגדות':close_score,
             'התכווצות תנודות':squeeze_score,'עוצמת התאוששות':recovery_score}
    points={k:int(round(v*PRE_WEIGHTS[k])) for k,v in factors.items()}
    details={'שפלים עולים':f'שינוי בשפל {lift*100:+.1f} סנט',
             'קרבה להתנגדות':f'מרחק {gap*100:.1f} סנט',
             'התכווצות תנודות':f'טווח {recent_range*100:.1f} לעומת {prev_range*100:.1f} סנט',
             'עוצמת התאוששות':f'{recovered*100:.0f}% מהנסיגה ב-{minutes:.0f} דקות' if minutes is not None and minutes>=interval_minutes else 'התאוששות לאחר שפל טרם אושרה בנר נוסף'}
    return points,details,n

def closed_regular_bars(raw,now,interval_minutes=5):
    """Use only complete regular-session bars; timestamps are bar starts."""
    if raw.empty or raw.index.tz is None:return raw.iloc[:0].copy()
    now=pd.Timestamp(now).tz_convert(NY)
    raw=raw.sort_index()
    raw=raw[~raw.index.duplicated(keep='last')]
    raw=raw.tz_convert(NY).between_time('09:30','15:'+str(60-interval_minutes).zfill(2))
    raw=raw[(raw.index+pd.Timedelta(minutes=interval_minutes)<=now)&(raw.index.date<=now.date())]
    return raw.dropna(subset=['Open','High','Low','Close']).copy()

def live_interval(now):
    at=pd.Timestamp(now).tz_convert(IL)
    return 1 if (at.hour,at.minute)<(17,30) else 5

def evaluate_prebreakout(raw,now,lo,hi,marketcap,capmin,target,max_gap,min_score=0,vwap_mode="שניהם",interval_minutes=5,benchmark=None,score_model="classic"):
    if raw.empty:return [],'אין נתוני נרות'
    if raw.index.tz is None:return [],'חסר אזור זמן בנרות'
    if interval_minutes not in (1,5):raise ValueError('interval must be 1 or 5')
    now=pd.Timestamp(now).tz_convert(NY)
    raw=closed_regular_bars(raw,now,interval_minutes)
    # Missing or zero volume cannot disqualify an otherwise valid price pattern.
    if 'Volume' not in raw:raw['Volume']=np.nan
    raw['Volume']=pd.to_numeric(raw['Volume'],errors='coerce').where(lambda v:(v>=0)&np.isfinite(v))
    d=raw[raw.index.date==now.date()]
    if d.empty:return [],'אין נרות סגורים מהיום'
    last_end=d.index[-1]+pd.Timedelta(minutes=interval_minutes)
    age=(pd.Timestamp(now)-last_end).total_seconds()/60
    if not 0<=age<=PRE_MAX_AGE:return [],'נתוני הנרות ישנים מדי (מעל 30 דקות)'
    if len(d)<4:return [],'טרם הצטברו 4 נרות סגורים מהיום'
    p=float(d.Close.iloc[-1])
    if not lo<=p<=hi or not math.isfinite(marketcap) or marketcap<capmin:return [],None
    match=resistance_cluster(d,max_gap,interval_minutes)
    if match is None:return [],None
    gap,_,level,touches,last_touch=match
    points,details,n=score_breakout_pattern(d,level,max_gap,last_touch,interval_minutes)
    classic_score=sum(points.values())
    expanded=additional_price_features(d,level,max_gap,last_touch,benchmark,interval_minutes)
    score=expanded['ציון מורחב'] if score_model=='expanded' else classic_score
    # Optional aggregate score threshold, disabled by default; no component is a veto.
    if score<min_score:return [],None
    # Context only: calculate volume and technical indicators when available.
    den=float(d.Volume.sum())
    vw=float((d.Volume*(d.High+d.Low+d.Close)/3).sum()/den) if d.Volume.notna().all() and den>0 else None
    if vwap_mode!='שניהם':
        if vw is None:return [],'חסר VWAP לבחירה הידנית'
        if (vwap_mode=='מעל VWAP' and p<=vw) or (vwap_mode=='מתחת VWAP' and p>=vw):return [],None
    ema=finite(raw.Close.ewm(span=20,adjust=False,min_periods=20).mean().iloc[-1])
    delta=raw.Close.diff()
    gain=finite(delta.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean().iloc[-1])
    loss=finite((-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean().iloc[-1])
    rsi=None if gain is None or loss is None else (50.0 if gain==0 and loss==0 else (100.0 if loss==0 else 100-100/(1+gain/loss)))
    recent=d.Volume.iloc[-n:];prior=d.Volume.iloc[-2*n:-n]
    vr=float(recent.mean()/prior.mean()) if recent.notna().all() and prior.notna().all() and prior.mean()>0 else None
    def volume_window(bars):
        if len(d)<bars:return None
        window=d.Volume.tail(bars)
        if not window.notna().all() or window.index[-1]-window.index[0]!=pd.Timedelta(minutes=(bars-1)*interval_minutes):return None
        return float(window.sum())
    row={'Symbol':'','ציון':score,'שפלים /35':points['שפלים עולים'],'קרבה /30':points['קרבה להתנגדות'],
         'התכווצות /20':points['התכווצות תנודות'],'התאוששות /15':points['עוצמת התאוששות'],
         'מחיר אחרון $':round(p,2),'התנגדות $':round(level,2),'מרחק בסנט':round(gap*100,1),
         'נגיעות':touches,'VWAP $':round(vw,2) if vw is not None else None,'מרחק מ-VWAP בסנט':round((p-vw)*100,1) if vw is not None else None,'EMA20 $':round(ema,2) if ema is not None else None,
         'RSI':round(rsi,1) if rsi is not None else None,'נפח יחסי':round(vr,2) if vr is not None else None,
         'חלון נפח דקות':n*interval_minutes,'נפח 15 דקות':volume_window(15//interval_minutes),'נפח 30 דקות':volume_window(30//interval_minutes),'שינוי מהפתיחה %':round(ret(d)*100,2),
         'יעד חשבונאי $':round(p+target,2),'שווי מיליון $':round(marketcap/1e6) if marketcap>0 else None,
         'זמן נתון בישראל':last_end.tz_convert(IL).strftime('%d/%m %H:%M'),
         'זמן נתון ISO':last_end.isoformat(),'גיל בדקות':round(age,1),
         'תנאים מפורטים':' | '.join(f'{k}: {points[k]}/{PRE_WEIGHTS[k]} — {details[k]}' for k in points),
         'ציון בסיסי':classic_score,'נר בדקות':interval_minutes}
    row.update(expanded)
    nxt=next_resistance(d,level)
    row['התנגדות הבאה $']=round(nxt,2) if nxt is not None else None
    row['מרווח עד התנגדות הבאה בסנט']=round((nxt-level)*100,1) if nxt is not None else None
    return [row],None


EXT_WEIGHTS={'שפלים עולים':25,'שהייה ליד התנגדות':20,'קרבה להתנגדות':15,'התכווצות תנודות':15,'עוצמת התאוששות':10,'סגירה ליד השיא':10,'חוזק יחסי':5}

def additional_price_features(d,level,max_gap,last_touch,benchmark=None,interval_minutes=5):
    classic,_,n=score_breakout_pattern(d,level,max_gap,last_touch,interval_minutes)
    recent=d.tail(min(20//interval_minutes,len(d)))
    near=max(.01,max_gap*.5)
    dwell=float(((level-recent.Close>=0)&(level-recent.Close<=near+1e-8)).mean())
    ranges=recent.High-recent.Low
    close_loc=((recent.Close-recent.Low)/ranges.replace(0,np.nan)).clip(0,1)
    close_strength=float(close_loc.mean()) if close_loc.notna().any() else 0.0
    rel=None
    if benchmark is not None and not benchmark.empty:
        b=benchmark.sort_index().tz_convert(NY)
        b=b.loc[(b.index.date==d.index[-1].date()) & (b.index<=d.index[-1])]
        b=b[~b.index.duplicated(keep='last')]
        if not b.empty and d.index[-1] in b.index and b.index[0]==d.index[0] and b.Open.iloc[0]>0:
            rel=(float(d.Close.iloc[-1]/d.Open.iloc[0])-float(b.loc[d.index[-1],'Close']/b.Open.iloc[0]))*100
    factors={k:classic[k]/PRE_WEIGHTS[k] for k in PRE_WEIGHTS}
    factors.update({'שהייה ליד התנגדות':dwell,'סגירה ליד השיא':close_strength,'חוזק יחסי':None if rel is None else clamp01(rel/2)})
    total=sum(EXT_WEIGHTS[k]*v for k,v in factors.items() if v is not None)
    available=sum(EXT_WEIGHTS[k] for k,v in factors.items() if v is not None)
    return {'ציון מורחב':round(total/available*100) if available else None,'כיסוי מורחב':available,
            **{f'{k} /{EXT_WEIGHTS[k]}':round(v*EXT_WEIGHTS[k],1) if v is not None else None for k,v in factors.items()},
            'פירוט מורחב':' | '.join(f'{k}: {v*EXT_WEIGHTS[k]:.1f}/{EXT_WEIGHTS[k]}' if v is not None else f'{k}: חסר' for k,v in factors.items()),
            'שהייה ליד התנגדות %':round(dwell*100,1),'גובה סגירות %':round(close_strength*100,1),
            'חוזק מול מדד %':round(rel,2) if rel is not None else None}

def next_resistance(d,level):
    # Previous observed session highs above the selected level, not a forecast.
    h=d.High.to_numpy(dtype=float)
    peaks=[h[i] for i in range(len(h)-1) if (i==0 or h[i]>=h[i-1]) and h[i]>=h[i+1] and h[i]>level+.01]
    if not peaks:return None
    return float(min(peaks))

def pattern_at(raw,now,lo=3,hi=20,max_gap=.10,benchmark=None,interval_minutes=5):
    # History and news default to the original 5-minute bars; live uses its active interval.
    rows,err=evaluate_prebreakout(raw,now,lo,hi,0,0,.20,max_gap,0,'שניהם',interval_minutes,benchmark)
    return (rows[0] if rows else None),err
