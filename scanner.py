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
WINDOWS=[(15,120),(15,60),(20,150),(60,360),(0,390),(30,360),(300,375),(330,380)]
def smart_choices(now):
    if now.weekday()>=5:return []
    minute=now.hour*60+now.minute-570
    return [name for name,(a,b) in zip(NAMES,WINDOWS) if a<=minute<b]

@st.cache_data(ttl=600, show_spinner=False)
def yahoo_universe(lo,hi,capmin):
    # Yahoo screener filters server-side, before any candle requests.
    q=yf.EquityQuery('and', [yf.EquityQuery('eq',['region','us']),
        yf.EquityQuery('is-in',['exchange','NMS','NGM','NCM','NYQ','ASE']),
        yf.EquityQuery('gte',['intradayprice',lo]),
        yf.EquityQuery('lte',['intradayprice',hi]),
        yf.EquityQuery('gte',['intradaymarketcap',capmin])])
    out={}; offset=0
    while True:
        page=None
        for attempt in range(3):
            try:
                page=yf.screen(q,offset=offset,size=250,sortField='intradaymarketcap',sortAsc=False)
                break
            except Exception as exc:
                if attempt==2: raise RuntimeError(f'Yahoo: {exc}. נסה שוב בעוד מספר דקות או השתמש ברשימת סינון שמורה.') from exc
                time.sleep(2**attempt)
        if not isinstance(page,dict): raise RuntimeError('תשובה לא תקינה מ-Yahoo')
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
@st.cache_data(ttl=600, show_spinner=False)
def nasdaq_universe(lo,hi,capmin):
    # Bulk snapshot: no individual candle requests before filtering.
    url='https://api.nasdaq.com/api/screener/stocks'
    headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36','Accept':'application/json, text/plain, */*','Referer':'https://www.nasdaq.com/','Origin':'https://www.nasdaq.com'}
    out={}
    def number(v):
        try:return float(str(v).replace('$','').replace(',','').strip())
        except (ValueError,TypeError):return float('nan')
    for exchange in ('nasdaq','nyse','amex'):
        offset=0
        while True:
            response=requests.get(url,params={'tableonly':'true','limit':1000,'offset':offset,'exchange':exchange,'download':'true'},headers=headers,timeout=30)
            response.raise_for_status()
            data=response.json().get('data') or {}
            rows=(data.get('table') or {}).get('rows') or data.get('rows') or []
            total=data.get('totalrecords')
            if not rows and (offset==0 or (total is not None and offset<int(total))):raise RuntimeError(f'Nasdaq: missing rows for {exchange}')
            for row in rows:
                t=str(row.get('symbol','')).strip(); price=number(row.get('lastsale')); cap=number(row.get('marketCap'))
                if t and lo<=price<=hi and cap>=capmin:out[t.replace('.','-')]=cap
            offset+=len(rows)
            if not rows or (total is not None and offset>=int(total)) or (total is None and len(rows)<1000):break
    return out

@st.cache_data(ttl=900, show_spinner=False)
def tradingview_universe(lo,hi,capmin):
    out={}; offset=0
    while True:
        payload={'filter':[{'left':'exchange','operation':'in_range','right':['NASDAQ','NYSE','AMEX']},{'left':'type','operation':'equal','right':'stock'},{'left':'close','operation':'in_range','right':[lo,hi]},{'left':'market_cap_basic','operation':'egreater','right':capmin}], 'columns':['name','close','market_cap_basic'], 'sort':{'sortBy':'market_cap_basic','sortOrder':'desc'}, 'range':[offset,offset+500]}
        r=requests.post('https://scanner.tradingview.com/america/scan',json=payload,timeout=15);r.raise_for_status(); data=r.json(); rows=data['data']; total=int(data['totalCount'])
        if not rows and offset<total:raise RuntimeError('TradingView: incomplete page')
        for row in rows:
            t,price,cap=row['d']
            if t and price is not None and cap is not None and lo<=price<=hi and cap>=capmin:out[t.replace('.','-')]=cap
        offset+=len(rows)
        if offset>=total:break
    return out

@st.cache_data(ttl=900, show_spinner=False)
def universe(lo,hi,capmin):
    return tradingview_universe(lo,hi,capmin),'TradingView'

def frame(t,period,interval):
    d=yf.Ticker(t).history(period=period,interval=interval,auto_adjust=False,prepost=False,timeout=12)
    return d.dropna(subset=['Close','High','Low','Volume'])
def session(d):
    if d.empty:return d
    d=d.tz_convert('America/New_York');return d[d.index.date==d.index[-1].date()]
def ret(d):return float(d.Close.iloc[-1]/d.Open.iloc[0]-1)
def scan(t,lo,hi,capmin,target,benchmark,chosen,catalysts,cap,interval="5m"):
    try:
        d=session(frame(t,'1d',interval))
        now=datetime.now(ZoneInfo('America/New_York'))
        if d.empty:return [],'אין נתונים'
        if d.index[-1].date()!=now.date():return [],'נתונים מיום קודם'
        d=d[d.index < pd.Timestamp(now).floor('5min' if interval=='5m' else 'min')]
        if len(d)<4:return [],'אין מספיק נרות סגורים'
        if (now-d.index[-1]).total_seconds()>1200:return [],'נתונים ישנים מעל 20 דקות'
        p=float(d.Close.iloc[-1]); c=d.Close; h=d.High; l=d.Low; vol=d.Volume
        if not lo<=p<=hi or cap<capmin:return [],None
        v=(vol*(h+l+c)/3).cumsum()/vol.cumsum().replace(0,np.nan)
        vw=float(v.iloc[-1]); e=c.ewm(span=9,adjust=False).mean(); vr=float(vol.iloc[-1]/max(1,vol.iloc[-6:-1].mean())); up=p>c.iloc[-2]; r=ret(d); signals=[]
        if not np.isfinite(vw):return [],'אין נפח תקין'
        def add(i,checks,stop):
            if NAMES[i] not in chosen:return
            n=sum(bool(ok) for _,ok in checks); total=len(checks)
            if n==0:return
            level='ירוק' if n==total else ('כתום' if n/total>=.75 else 'אפור')
            signals.append({'Symbol':t,'אסטרטגיה':NAMES[i],'מצב':level,'ציון':round(100*n/total),'תנאים':f'{n}/{total}','מחיר':round(p,2),'יעד':round(p+target,2),'רמת ביטול משוערת':round(float(stop),2),'VWAP':round(vw,2),'מרחק VWAP %':round((p/vw-1)*100,2),'שינוי מהפתיחה %':round(r*100,2),'נפח יחסי':round(vr,2),'שווי מיליון $':round(cap/1e6),'זמן ניו יורק':str(d.index[-1]),'הסבר':' | '.join(('✓ ' if ok else '✗ ')+label for label,ok in checks)})
        if len(d)>=6:add(0,[('מעל VWAP',p>vw),('ממוצע עולה',e.iloc[-1]>e.iloc[-4]),('שפל עולה',l.iloc[-3:].min()>l.iloc[-6:-3].min()),('חידוש עלייה',up),('נסיגה קודמת',c.iloc[-2]<c.iloc[-3])],l.iloc[-3:].min())
        opening=d.between_time('09:30','09:44');
        if len(opening)>=(3 if interval=='5m' else 15) and d.index[-1].hour*60+d.index[-1].minute>=585:
            level=float(opening.High.max());add(1,[('מעל שיא פתיחה',p>level),('חצייה בנר אחרון',c.iloc[-2]<=level<p),('נפח מוגבר',vr>=1.3)],level)
        if len(d)>=12:
            level=h.iloc[:-5].max();add(2,[('פריצה קודמת',h.iloc[-5:-2].max()>level*1.001),('בדיקה חוזרת',level*.995<=l.iloc[-3:].min()<=level*1.005),('מעל הרמה',p>level),('עלייה',up)],level*.995)
        add(3,[('מתחת קודם',c.iloc[-3]<v.iloc[-3]),('חצייה',c.iloc[-2]>v.iloc[-2]),('מעל VWAP',p>vw),('עלייה',up)],min(vw,l.iloc[-2:].min()))
        if t in catalysts:add(4,[('מעל VWAP',p>vw),('שינוי חיובי',r>0),('עלייה',up),('נפח מוגבר',vr>=1.2)],l.iloc[-3:].min())
        if benchmark is not None:add(5,[('יתרון מול QQQ',r-benchmark>=.015),('מעל VWAP',p>vw),('עלייה',up)],l.iloc[-3:].min())
        if d.index[-1].hour>=14:add(6,[('מעל VWAP',p>vw),('שינוי חיובי',r>0),('קרוב לשיא',p>=h.max()*.99),('עלייה',up)],l.iloc[-3:].min())
        if 'סווינג' in chosen:
            daily=frame(t,'3mo','1d');daily=daily[daily.index.date<d.index[-1].date()];dc=daily.Close
            if len(dc)>=50:
                m20=dc.tail(20).mean();m50=dc.tail(50).mean();add(7,[('מעל ממוצע 20',p>m20),('ממוצעים עולים',m20>m50),('פריצת 10 ימים',p>daily.High.tail(10).max())],daily.Low.tail(3).min())
        return signals,None
    except Exception as ex:return [],str(ex)[:140]
COLS=['Symbol','אסטרטגיה','מצב','ציון','מחיר','יעד','שינוי מהפתיחה %','נפח יחסי','מרחק VWAP %','זמן ניו יורק']
def ranked(rows):
    return pd.DataFrame(rows).sort_values('ציון',ascending=False,kind='stable')
def colored(df):
    return df.style.map(lambda x: {'ירוק':'color:#16803a','כתום':'color:#b56b00','אפור':'color:#777'}.get(x,''),subset=['מצב'])
with st.expander('⚙️ הגדרות הסריקה',expanded=False):
    lo=st.number_input('מחיר מינימלי',value=3.0,min_value=.01)
    hi=st.number_input('מחיר מרבי',value=20.0,min_value=.01)
    cap=st.number_input('שווי שוק מינימלי במיליוני דולר',value=500)
    target=st.number_input('יעד בדולרים למניה',value=.20,min_value=.01)
    mode=st.radio('מצב סריקה',['חכמה לפי השעה','כל האסטרטגיות','בחירה ידנית'])
    manual=st.multiselect('אסטרטגיות לבחירה ידנית',NAMES,default=NAMES,disabled=mode!='בחירה ידנית')
    news=st.text_area('סימולים עם הודעה חיובית שאימתת היום','')
    saved=st.file_uploader('גיבוי רשימת סינון קודמת (CSV)',type=['csv'])
    auto=st.checkbox('רענון אוטומטי כל 5 דקות (כאשר האפליקציה פתוחה)',value=False)
st.caption('גרסה 8 | סריקה 5 דקות ובדיקה ממוקדת בדקה | ציון = שיעור תנאים שהתקיימו, לא הסתברות לרווח. שינוי מחושב מהפתיחה, נפח יחסי מול נרות קודמים.')
st.caption('סינון מקדים ב-TradingView לפי מחיר ושווי שוק בבורסות ארה״ב. רק מועמדות מתאימות נבדקות בנרות. התוצאות מופיעות תוך כדי סריקה.')
@st.fragment(run_every=300 if auto else None)
def panel():
    now=datetime.now(ZoneInfo('America/New_York'))
    chosen=smart_choices(now) if mode=='חכמה לפי השעה' else (NAMES if mode=='כל האסטרטגיות' else manual)
    st.caption('מצב: '+mode+' | ניו יורק: '+now.strftime('%H:%M')+' | ישראל: '+now.astimezone(ZoneInfo('Asia/Jerusalem')).strftime('%H:%M'))
    st.write('אסטרטגיות פעילות: '+(' · '.join(chosen) if chosen else 'אין בחלון הזמן הנוכחי'))
    if mode=='חכמה לפי השעה' and not chosen:
        st.info('מחוץ לחלונות הסריקה. אפשר לבחור מצב ידני בהגדרות. חגים וימי מסחר מקוצרים אינם מזוהים אוטומטית.')
    if st.button('בדיקת מקורות נתונים',use_container_width=True):
        try:
            test,src=universe(lo,hi,cap*1e6);st.success(f'{src}: התקבלו {len(test)} מניות')
        except Exception as ex:st.error(f'סינון: {ex}')
        for interval in ('5m','1m'):
            try:
                d=session(frame('AAL','1d',interval))
                if d.empty:raise ValueError('אין נרות')
                st.info(f'Yahoo AAL {interval}: {len(d)} נרות; אחרון {d.index[-1]}')
            except Exception as ex:st.error(f'Yahoo {interval}: {ex}')
    if st.button('סרוק את כל המניות',type='primary',use_container_width=True,disabled=not chosen) or (auto and bool(chosen)):
        if lo>hi or not chosen:st.warning('בדוק את ההגדרות');return
        try:
            with st.spinner('מסנן מניות לפי מחיר ושווי שוק ב-TradingView...'):
                caps,source=universe(lo,hi,cap*1e6)
            st.caption(f'מקור סינון מקדים: {source} | מחירים ושווי שוק עשויים להיות מעוכבים')
            ts=list(caps)
        except Exception as ex:
            st.warning('הסינון המקדים נכשל: '+str(ex))
            key=(lo,hi,cap)
            if st.session_state.get('universe_key')==key:
                caps=st.session_state['universe_backup']
                st.warning('משתמש ברשימה שמורה מהסריקה הקודמת; שווי השוק אינו מעודכן.')
            elif saved is not None:
                try:
                    backup=pd.read_csv(saved)
                    caps={str(r.Symbol):float(r.marketCap) for r in backup.itertuples() if lo==float(r.filterMin) and hi==float(r.filterMax) and float(r.marketCap)>=cap*1e6}
                    st.warning('משתמש בקובץ גיבוי; מחיר ייבדק מחדש בנרות, שווי השוק עשוי להיות ישן.')
                except Exception as err:st.error(str(err));return
            else:
                st.info('אין רשימת גיבוי. העלה CSV מסריקה קודמת בהגדרות. לא תבוצע סריקה ללא סינון.');return
            ts=list(caps)
        else:
            st.session_state['universe_key']=(lo,hi,cap)
            st.session_state['universe_backup']=caps
        st.download_button('שמור רשימת סינון לגיבוי',pd.DataFrame([{'Symbol':t,'marketCap':v,'filterMin':lo,'filterMax':hi} for t,v in caps.items()]).to_csv(index=False),'universe.csv',key='universe_download')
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
                    status.write(f'נבדקו {done:,} מתוך {len(ts):,} | איתותים מלאים: {sum(x["ציון"]==100 for x in results)} | התאמות חלקיות: {sum(x["ציון"]<100 for x in results)} | חסרים: {len(errors)}')
                    if results and (done%10==0 or any(x['ציון']==100 for x in rows) or done==len(ts)):
                        live.dataframe(colored(ranked(results)[COLS].head(100)),use_container_width=True,hide_index=True)
                    st.session_state['result']=(results.copy(),errors.copy(),done,datetime.now(ZoneInfo('Asia/Jerusalem')).isoformat(timespec='seconds'))
        live.empty()
        st.session_state['caps_for_detail']=caps

        st.session_state['result']=(results,errors,len(ts),datetime.now(ZoneInfo('Asia/Jerusalem')).isoformat(timespec='seconds'))
    if 'result' in st.session_state:
        results,errors,n,stamp=st.session_state['result'];st.write(f'בדיקה: {stamp} | סימולים: {n} | איתותים מלאים: {sum(x["ציון"]==100 for x in results)} | התאמות חלקיות: {sum(x["ציון"]<100 for x in results)} | חסרים/שגיאות: {len(errors)}')
        if results:
            df=ranked(results);st.dataframe(colored(df[COLS]),use_container_width=True,hide_index=True);
            with st.expander('פירוט מלא של האיתותים'): st.dataframe(df,use_container_width=True,hide_index=True)
            candidates=list(dict.fromkeys(df.loc[df['ציון']>=75,'Symbol']))[:20]
            if candidates:
                selected=st.selectbox('בדיקה ממוקדת בנרות דקה',candidates)
                if st.button('בדוק מניה בנרות דקה'):
                    caps_detail=st.session_state.get('caps_for_detail',{})
                    try:
                        b=session(frame('QQQ','1d','1m')); bm=ret(b) if len(b) and b.index[-1].date()==now.date() else None
                    except Exception:bm=None
                    detail,err=scan(selected,lo,hi,cap*1e6,target,bm,chosen,set(news.upper().replace(',',' ').split()),caps_detail.get(selected,0),'1m')
                    if err:st.warning(err)
                    elif detail:st.dataframe(colored(ranked(detail)[COLS]),hide_index=True,use_container_width=True)
                    else:st.info('אין התאמות בנרות דקה')
            st.download_button('ייצוא CSV',df.to_csv(index=False).encode('utf-8-sig'),'signals.csv')
        else:st.info('לא נמצאו איתותים בנתונים הזמינים. נתונים חסרים או מעוכבים עלולים להסתיר הזדמנויות.')
        if errors:
            with st.expander('נתונים חסרים ושגיאות'):st.dataframe(pd.DataFrame(errors,columns=['Symbol','סיבה']))
    st.caption('ירוק: כל התנאים | כתום: לפחות 75% | אפור: התאמה חלקית. מניות ללא תנאים מתאימים אינן מוצגות. אסטרטגיות ללא מספיק נתונים אינן מדורגות.')
    st.caption('היעד הקבוע אינו תחזית. רמת הביטול היא רמה טכנית משוערת, לא הוראת סטופ. נר אחרון עשוי להיות חלקי. אין אימות זמינות בבנק הפועלים.')
panel()
