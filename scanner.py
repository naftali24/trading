import streamlit as st
import pandas as pd
import numpy as np
import yfinance as yf
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo
import io, requests, re, time
st.set_page_config(page_title='מעבדת אסטרטגיות',layout='wide',initial_sidebar_state='collapsed')
st.markdown('<style> [data-testid="stMainBlockContainer"] {direction:rtl; padding-top:2rem} [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] {display:none} @media(max-width:640px){[data-testid="stMainBlockContainer"]{padding:1rem .75rem} h1{font-size:1.6rem!important}} h1,h2,h3,p {text-align:right} [data-testid="stDataFrame"] {direction:ltr} </style>',unsafe_allow_html=True)
st.title('מעבדת אסטרטגיות למסחר — נפתלי')
st.caption('נתוני Yahoo Finance עשויים להיות מעוכבים או חסרים. איתותים אינם הוראות קנייה. אין ביצוע עסקאות.')
NAMES=['מומנטום','פריצת פתיחה','פריצה ובדיקה חוזרת','חזרה מעל VWAP','תגובה להודעה','חוזק יחסי','מגמת סוף יום','סווינג']
# Windows are relative to New York regular-session opening, including DST.
WINDOWS=[(30,120),(20,60),(30,150),(60,360),(0,390),(30,360),(300,375),(330,380)]
def smart_choices(now):
    if now.weekday()>=5:return []
    minute=now.hour*60+now.minute-570
    return [name for name,(a,b) in zip(NAMES,WINDOWS) if a<=minute<b]

@st.cache_data(ttl=120, show_spinner=False)
def universe(lo,hi,capmin):
    # Yahoo screener filters server-side, before any candle requests.
    q=yf.EquityQuery('and', [yf.EquityQuery('eq',['region','us']),
        yf.EquityQuery('is-in',['exchange','NMS','NGM','NCM','NYQ','ASE']),
        yf.EquityQuery('gte',['intradayprice',lo]),
        yf.EquityQuery('lte',['intradayprice',hi]),
        yf.EquityQuery('gte',['intradaymarketcap',capmin])])
    out={}; offset=0
    while True:
        page=yf.screen(q,offset=offset,size=250,sortField='intradaymarketcap',sortAsc=False)
        quotes=page.get('quotes',[])
        if not quotes:
            if offset < int(page.get('total',0)): raise RuntimeError('סינון Yahoo החזיר עמוד חסר')
            break
        for item in quotes:
            t=item.get('symbol'); cap=item.get('marketCap'); price=item.get('regularMarketPrice')
            if t and isinstance(cap,(int,float)) and isinstance(price,(int,float)) and lo<=price<=hi and cap>=capmin:
                out[t]=cap
        offset+=len(quotes)
        if offset>=int(page.get('total',offset)):break
    return out
def frame(t,period,interval):
    d=yf.Ticker(t).history(period=period,interval=interval,auto_adjust=False,prepost=False,timeout=12)
    return d.dropna(subset=['Close','High','Low','Volume'])
def session(d):
    if d.empty:return d
    d=d.tz_convert('America/New_York');return d[d.index.date==d.index[-1].date()]
def ret(d):return float(d.Close.iloc[-1]/d.Open.iloc[0]-1)
def scan(t,lo,hi,capmin,target,benchmark,chosen,catalysts,cap):
    try:
        d=session(frame(t,'1d','5m'))
        if len(d)<4:return [],'אין מספיק נרות'
        if d.index[-1].date()!=datetime.now(ZoneInfo('America/New_York')).date():return [],'נתונים מיום קודם'
        p=float(d.Close.iloc[-1]);
        if not lo<=p<=hi:return [],None
        if cap is None or not np.isfinite(cap):return [],'שווי שוק חסר'
        if cap<capmin:return [],None
        v=(d.Volume*(d.High+d.Low+d.Close)/3).cumsum()/d.Volume.cumsum().replace(0,np.nan)
        c=d.Close; h=d.High;l=d.Low;vol=d.Volume; vw=float(v.iloc[-1]); e=c.ewm(span=9,adjust=False).mean(); vr=float(vol.iloc[-1]/max(1,vol.iloc[-6:-1].mean())); up=c.iloc[-1]>c.iloc[-2]; high=float(h.iloc[:-1].max()); opening=float(h.iloc[:3].max()); r=ret(d); signals=[]
        def add(i,reason,stop):
            if NAMES[i] in chosen:signals.append({'Symbol':t,'אסטרטגיה':NAMES[i],'מחיר':round(p,2),'יעד':round(p+target,2),'רמת ביטול משוערת':round(float(stop),2),'VWAP':round(vw,2),'שינוי מהפתיחה %':round(r*100,2),'נפח יחסי':round(vr,2),'שווי מיליון $':round(cap/1e6),'זמן ניו יורק':str(d.index[-1]),'הסבר':reason})
        if len(d)>=6 and p>vw and e.iloc[-1]>e.iloc[-4] and l.iloc[-3:].min()>l.iloc[-6:-3].min() and up and c.iloc[-2]<c.iloc[-3]:add(0,'שפל עולה וחידוש עלייה מעל VWAP',l.iloc[-3:].min())
        if c.iloc[-2]<=opening<p and vr>=1.3:add(1,'פריצת שיא 15 דקות ראשונות בנפח מוגבר',opening)
        if len(d)>=12:
            level=h.iloc[:-5].max()
            if h.iloc[-5:-2].max()>level*1.001 and l.iloc[-3:].min()<=level*1.005 and l.iloc[-3:].min()>=level*.995 and p>level and up:add(2,'פריצה קודמת ובדיקה חוזרת של הרמה',level*.995)
        if c.iloc[-3]<v.iloc[-3] and c.iloc[-2]>v.iloc[-2] and p>vw and up:add(3,'שני נרות מעל VWAP לאחר חצייה',min(vw,l.iloc[-2:].min()))
        if t in catalysts and p>vw and r>0 and up and vr>=1.2:add(4,'קטליזטור שסומן ידנית ותגובה חיובית',l.iloc[-3:].min())
        if benchmark is not None and r-benchmark>=.015 and p>vw and up:add(5,'יתרון של 1.5 נקודות אחוז מול QQQ מהפתיחה',l.iloc[-3:].min())
        if d.index[-1].hour>=14 and p>vw and r>0 and p>=h.max()*.99 and up:add(6,'קרוב לשיא היומי אחרי 14:00 ניו יורק',l.iloc[-3:].min())
        if 'סווינג' in chosen:
            daily=frame(t,'3mo','1d'); daily=daily[daily.index.date<d.index[-1].date()]; dc=daily.Close
            if len(dc)>=50 and p>dc.rolling(20).mean().iloc[-1]>dc.rolling(50).mean().iloc[-1] and p>daily.High.iloc[-10:].max():add(7,'מעל ממוצעי 20/50 יום ופריצת שיא 10 ימים',daily.Low.iloc[-3:].min())
        return signals,None
    except Exception as ex:return [],str(ex)[:140]
with st.expander('⚙️ הגדרות הסריקה',expanded=False):
    lo=st.number_input('מחיר מינימלי',value=3.0,min_value=.01)
    hi=st.number_input('מחיר מרבי',value=20.0,min_value=.01)
    cap=st.number_input('שווי שוק מינימלי במיליוני דולר',value=500)
    target=st.number_input('יעד בדולרים למניה',value=.20,min_value=.01)
    mode=st.radio('מצב סריקה',['חכמה לפי השעה','כל האסטרטגיות','בחירה ידנית'])
    manual=st.multiselect('אסטרטגיות לבחירה ידנית',NAMES,default=NAMES,disabled=mode!='בחירה ידנית')
    news=st.text_area('סימולים עם הודעה חיובית שאימתת היום','')
    auto=st.checkbox('רענון אוטומטי כל 5 דקות (כאשר האפליקציה פתוחה)',value=False)
st.caption('סינון מקדים ב-Yahoo לפי מחיר ושווי שוק בבורסות ארה״ב. רק מועמדות מתאימות נבדקות בנרות. התוצאות מופיעות תוך כדי סריקה.')
@st.fragment(run_every=300 if auto else None)
def panel():
    now=datetime.now(ZoneInfo('America/New_York'))
    chosen=smart_choices(now) if mode=='חכמה לפי השעה' else (NAMES if mode=='כל האסטרטגיות' else manual)
    st.caption('מצב: '+mode+' | ניו יורק: '+now.strftime('%H:%M')+' | ישראל: '+now.astimezone(ZoneInfo('Asia/Jerusalem')).strftime('%H:%M'))
    st.write('אסטרטגיות פעילות: '+(' · '.join(chosen) if chosen else 'אין בחלון הזמן הנוכחי'))
    if mode=='חכמה לפי השעה' and not chosen:
        st.info('מחוץ לחלונות הסריקה. אפשר לבחור מצב ידני בהגדרות. חגים וימי מסחר מקוצרים אינם מזוהים אוטומטית.')
    if st.button('סרוק את כל המניות',type='primary',use_container_width=True,disabled=not chosen) or (auto and bool(chosen)):
        if lo>hi or not chosen:st.warning('בדוק את ההגדרות');return
        try:
            with st.spinner('מסנן מניות לפי מחיר ושווי שוק ב-Yahoo...'):
                caps=universe(lo,hi,cap*1e6)
            ts=list(caps)
        except Exception as ex:st.error('הסינון המקדים נכשל: '+str(ex));return
        st.write(f'עברו סינון מקדים: {len(ts):,} מניות')
        if not ts:st.info('לא התקבלו מניות מתאימות מהסורק');return
        benchmark=None
        try:
            if 'חוזק יחסי' not in chosen: raise ValueError('benchmark not needed')
            b=session(frame('QQQ','1d','5m')); benchmark=ret(b) if len(b) and b.index[-1].date()==datetime.now(ZoneInfo('America/New_York')).date() else None
        except Exception:benchmark=None
        results=[];errors=[];bar=st.progress(0); status=st.empty(); cats=set(news.upper().replace(',',' ').split())
        live=st.empty(); live.info('ממתין לאיתות הראשון...')
        done=0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for start in range(0,len(ts),40):
                batch=ts[start:start+40]
                futures={pool.submit(scan,t,lo,hi,cap*1e6,target,benchmark,chosen,cats,caps[t]):t for t in batch}
                for future in as_completed(futures):
                    t=futures[future]; rows,err=future.result(); results.extend(rows)
                    if err:errors.append((t,err))
                    done+=1
                    bar.progress(done/len(ts))
                    status.write(f'נבדקו {done:,} מתוך {len(ts):,} | איתותים: {len(results)} | חסרים: {len(errors)}')
                    if rows:
                        live.dataframe(pd.DataFrame(results)[['Symbol','אסטרטגיה','מחיר','יעד','נפח יחסי','זמן ניו יורק']],use_container_width=True,hide_index=True)
                    st.session_state['result']=(results.copy(),errors.copy(),done,datetime.now(ZoneInfo('Asia/Jerusalem')).isoformat(timespec='seconds'))
        live.empty()
        st.session_state['result']=(results,errors,len(ts),datetime.now(ZoneInfo('Asia/Jerusalem')).isoformat(timespec='seconds'))
    if 'result' in st.session_state:
        results,errors,n,stamp=st.session_state['result'];st.write(f'בדיקה: {stamp} | סימולים: {n} | איתותים: {len(results)} | חסרים/שגיאות: {len(errors)}')
        if results:
            df=pd.DataFrame(results);st.dataframe(df[['Symbol','אסטרטגיה','מחיר','יעד','נפח יחסי','זמן ניו יורק']],use_container_width=True,hide_index=True);
            with st.expander('פירוט מלא של האיתותים'): st.dataframe(df,use_container_width=True,hide_index=True)
            st.download_button('ייצוא CSV',df.to_csv(index=False).encode('utf-8-sig'),'signals.csv')
        else:st.info('לא נמצאו איתותים בנתונים הזמינים. נתונים חסרים או מעוכבים עלולים להסתיר הזדמנויות.')
        if errors:
            with st.expander('נתונים חסרים ושגיאות'):st.dataframe(pd.DataFrame(errors,columns=['Symbol','סיבה']))
    st.caption('היעד הקבוע אינו תחזית. רמת הביטול היא רמה טכנית משוערת, לא הוראת סטופ. נר אחרון עשוי להיות חלקי. אין אימות זמינות בבנק הפועלים.')
panel()
