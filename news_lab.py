"""Separate news-first watch scanner."""
import streamlit as st
import pandas as pd
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor,as_completed
from market_data import NY,IL,creds,alpaca_news,yahoo_news
from breakout_engine import pattern_at

def render_news(get_candidates,frame,financial_gate,load_financial,add_quotes,FEED_LABELS):
    st.header('חדשות + התנגדות')
    st.caption('מאתר ידיעות מהותיות אפשריות ומניות שעדיין מתחת להתנגדות מקומית. כל הציונים הם מידע בלבד, לא הסתברות לפריצה ולא הוראות קנייה.')
    a,b=st.columns(2)
    lo,hi=a.slider('טווח מחיר בדולר',1,40,(3,20),key='news_price')
    gap=b.slider('מרחק מרבי מההתנגדות בסנט',2,50,10,key='news_gap')
    hours=a.slider('גיל ידיעה מרבי בשעות',1,48,12,key='news_hours')
    positive=b.checkbox('הצג רק כותרות חיוביות אפשריות',True,key='news_positive')
    symbols=st.text_input('סימולים לבדיקה (ריק = סריקה רחבה)',key='news_symbols')
    fallback_limit=st.slider('מקסימום מניות לסריקת Yahoo כשאין פיד חדשות Alpaca',10,500,100,step=10,key='news_limit')
    exclude=st.checkbox('הסר פסילות פיננסיות ידועות בלבד',True,key='news_exclude')
    feed=st.selectbox('מקור ספראד Alpaca',list(FEED_LABELS),format_func=lambda x:FEED_LABELS[x],key='news_feed')
    st.caption('כותרת מסווגת לפי מילות מפתח בלבד. יש לפתוח את הידיעה ולוודא משמעות, מקור ותאריך. אין דרישת ציון, VWAP, נפח או שווי חברה.')
    if st.button('התחל סריקת חדשות',type='primary',key='news_run'):
        now=datetime.now(NY);start=pd.Timestamp(now)-pd.Timedelta(hours=hours)
        manual=list(dict.fromkeys(symbols.upper().replace(',',' ').split()))
        articles=[];trunc=False;mode='Yahoo';news_error=None
        if creds():
            try:
                articles,trunc=alpaca_news(start,now,manual if 0<len(manual)<=50 else None)
                mode='Alpaca'
            except Exception as ex:news_error=str(ex)
        if news_error:st.warning('חדשות Alpaca לא זמינות: '+news_error+'; עוברים ל-Yahoo.')
        if mode=='Yahoo':st.info('אין פיד רחב זמין: בודקים קודם קרבה להתנגדות ורק אז חדשות Yahoo. הכיסוי מוגבל למספר המניות שבחרת.')
        if trunc:st.warning('פיד החדשות הגיע למגבלת העמודים; התוצאות חלקיות.')
        by={}
        for article in articles:
            for s in article['symbols']:by.setdefault(s,[]).append(article)
        if manual:universe=manual
        else:
            try:caps,source=get_candidates(lo,hi,0);universe=list(caps);st.caption('רשימת מועמדות: '+source)
            except Exception as ex:st.error(str(ex));return
        if mode=='Alpaca':
            universe=[s for s in universe if s in by and (not positive or any(n['label']=='חיובית אפשרית' for n in by[s]))]
        else:
            if len(universe)>fallback_limit:st.warning(f'נסרקות רק {fallback_limit} מתוך {len(universe)} מניות ברשימה.')
            universe=universe[:fallback_limit]
        if not universe:st.info('אין מועמדות עם חדשות מתאימות בכיסוי שנבדק.');return
        finance=load_financial();results=[];errors=[];completed=0
        p=st.progress(0);msg=st.empty();table=st.empty()
        try:benchmark=frame('SPY','5d','5m',require_volume=False)
        except Exception:benchmark=None
        def work(s):
            try:
                state,reason=financial_gate(s,finance,set())
                if exclude and state=='fail':return [],None
                d=frame(s,'5d','5m',require_volume=False)
                row,err=pattern_at(d,datetime.now(NY),lo,hi,gap/100,benchmark)
                if row is None:return [],err
                ns=by.get(s,[]) if mode=='Alpaca' else yahoo_news(s,start,now)
                risks=[n['title'] for n in ns if n['label'] in ('סיכון אפשרי','מעורבת / סיכון')]
                if positive:ns=[n for n in ns if n['label']=='חיובית אפשרית']
                if not ns:return [],None
                n=max(ns,key=lambda a:a['available'])
                row.update({'Symbol':s,'סיווג ידיעה':n['label'],'כותרת':n['title'],'קישור לחדשות':n['url'],
                   'זמן ידיעה בישראל':n['available'].tz_convert(IL).strftime('%d/%m %H:%M'),'מקור ידיעה':n['source'],
                   'גיל ידיעה שעות':round((pd.Timestamp(now)-n['available']).total_seconds()/3600,2),
                   'מספר ידיעות תואמות':len(ns),'כותרות סיכון נוספות':' | '.join(risks),'מצב פיננסי':state,'פירוט פיננסי':reason})
                return [row],None
            except Exception as ex:return [],str(ex)[:180]
        cols=['Symbol','מחיר אחרון $','התנגדות $','מרחק בסנט','סיווג ידיעה','כותרת','כותרות סיכון נוספות','זמן ידיעה בישראל','ציון','ציון מורחב','גיל בדקות','ספראד Alpaca בסנט','זמן ספראד בישראל','קישור לחדשות']
        def display():
            if results:
                df=pd.DataFrame(results).sort_values(['מרחק בסנט','גיל ידיעה שעות','ציון מורחב'],ascending=[True,True,False])
                table.dataframe(df[[c for c in cols if c in df]],hide_index=True,use_container_width=True,column_config={'קישור לחדשות':st.column_config.LinkColumn('פתח ידיעה')})
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs={pool.submit(work,s):s for s in universe}
            for f in as_completed(jobs):
                rows,error=f.result();completed+=1;results.extend(rows)
                if error:errors.append((jobs[f],error))
                p.progress(completed/len(universe));msg.write(f'נבדקו {completed}/{len(universe)} | נמצאו {len(results)}')
                if rows:display()
        if results:
            quote_error=add_quotes(results,feed)
            if quote_error:st.caption(str(quote_error))
        st.session_state['news_saved']=(results,errors,mode,now.isoformat());table.empty()
    if 'news_saved' in st.session_state:
        results,errors,mode,when=st.session_state['news_saved']
        st.caption(f'תוצאות סריקה שמורות • {pd.Timestamp(when).tz_convert(IL):%d/%m %H:%M} • חדשות {mode}')
        if results:
            df=pd.DataFrame(results).sort_values(['מרחק בסנט','גיל ידיעה שעות','ציון מורחב'],ascending=[True,True,False])
            order=['Symbol','מחיר אחרון $','התנגדות $','מרחק בסנט','סיווג ידיעה','כותרת','כותרות סיכון נוספות','זמן ידיעה בישראל','ציון','ציון מורחב','גיל בדקות','ספראד Alpaca בסנט','זמן ספראד בישראל','קישור לחדשות']
            st.dataframe(df[[c for c in order if c in df]],hide_index=True,use_container_width=True,column_config={'קישור לחדשות':st.column_config.LinkColumn('פתח ידיעה')})
            with st.expander('כל הנתונים הטכניים והפיננסיים'):st.dataframe(df,hide_index=True,use_container_width=True)
            st.download_button('הורד תוצאות CSV',df.to_csv(index=False).encode('utf-8-sig'),'news_scan.csv')
        else:st.info('לא נמצאו מועמדות בסריקה האחרונה.')
        if errors:
            with st.expander(f'נתונים חסרים / שגיאות ({len(errors)})'):st.dataframe(pd.DataFrame(errors,columns=['Symbol','סיבה']),hide_index=True)
