"""Separate news-first watch scanner."""
import streamlit as st
import pandas as pd
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor,as_completed
from market_data import NY,IL,creds,alpaca_news,yahoo_news,evaluate_news,NEWS_WEIGHTS
from breakout_engine import pattern_at,closed_regular_bars

def render_news(get_candidates,frame,financial_gate,load_financial,add_quotes,FEED_LABELS):
    st.header('חדשות + התנגדות — גרסה 17')
    st.caption('מאתר ידיעות מהותיות אפשריות ומניות שעדיין מתחת להתנגדות מקומית. כל הציונים הם מידע בלבד, לא הסתברות לפריצה ולא הוראות קנייה.')
    current=datetime.now(NY)
    session_ready=current.weekday()<5 and 590<=current.hour*60+current.minute<960
    at_open=current.replace(hour=9,minute=30,second=0,microsecond=0).astimezone(IL)
    scan_kind=st.radio('סוג בדיקה',['אוטומטי','חדשות בלבד','חדשות + התנגדות'],horizontal=True,key='news_scan_kind_v17')
    news_only=scan_kind=='חדשות בלבד' or (scan_kind=='אוטומטי' and not session_ready)
    if news_only:
        st.info('מצב חדשות בלבד — מתאים גם לפני פתיחת המסחר. אין קו התנגדות או ציון טכני; המחיר האחרון, אם קיים, עשוי להיות מסגירת יום המסחר הקודם.')
    elif not session_ready:
        st.warning(f'אין עדיין מסחר רגיל עם ארבעה נרות סגורים. פתיחה רגילה בשעון ישראל: {at_open:%H:%M}. בחר חדשות בלבד לבדיקה כעת.')
    else:
        st.caption('מצב חדשות + התנגדות. נדרשים ארבעה נרות 5 דקות מהיום; ייתכן עיכוב בנתונים.')
    a,b=st.columns(2)
    lo,hi=a.slider('טווח מחיר בדולר',1,40,(3,20),key='news_price')
    gap=b.slider('מרחק מרבי מההתנגדות בסנט',2,50,10,key='news_gap',disabled=news_only)
    hours=a.slider('גיל ידיעה מרבי בשעות',1,48,12,key='news_hours')
    positive=b.checkbox('הצג רק כותרות חיוביות אפשריות',True,key='news_positive')
    symbols=st.text_input('סימולים לבדיקה (ריק = סריקה רחבה)',key='news_symbols')
    fallback_limit=st.slider('מקסימום מניות לסריקת Yahoo כשאין פיד חדשות Alpaca',10,500,100,step=10,key='news_limit')
    exclude=st.checkbox('הסר פסילות פיננסיות ידועות בלבד',True,key='news_exclude')
    feed=st.selectbox('מקור ספראד Alpaca',list(FEED_LABELS),format_func=lambda x:FEED_LABELS[x],key='news_feed')
    st.caption('ציון חדשות נפרד: '+', '.join(f'{k} {v}' for k,v in NEWS_WEIGHTS.items())+'. הציון מבוסס על ראיות בטקסט, לא הערכת שווי כלכלית מאומתת ולא הסתברות לפריצה. רכיב חסר מוצג בנפרד ולא מקבל נקודות משוערות.')
    st.caption('אין סף ציון טכני או ציון חדשות, VWAP, נפח או שווי חברה. פתח את הידיעה כדי לאמת אותה; חדשות סיכון נוספות מוצגות גם ליד ידיעה חיובית.')
    sort_by=st.radio('סדר תוצאות',['ציון חדשות','ציון טכני','קרבה להתנגדות'],horizontal=True,key='news_sort_v16')
    def rank_results(results):
        df=pd.DataFrame(results)
        sort_cols={'ציון חדשות':['ציון חדשות','כיסוי ניקוד חדשות','מרחק בסנט'],'ציון טכני':['ציון טכני','מרחק בסנט','ציון חדשות'],'קרבה להתנגדות':['מרחק בסנט','ציון חדשות','ציון טכני']}[sort_by]
        return df.sort_values(sort_cols,ascending=[x=='מרחק בסנט' for x in sort_cols],na_position='last',kind='stable')
    if st.button('התחל סריקת חדשות',type='primary',key='news_run',disabled=not news_only and not session_ready):
        st.session_state.pop('news_saved_v17',None)
        stage=st.empty();stage.info('מתחיל סריקה ומכין רשימת מניות...')
        now=datetime.now(NY);start=pd.Timestamp(now)-pd.Timedelta(hours=hours)
        manual=list(dict.fromkeys(symbols.upper().replace(',',' ').split()))
        articles=[];trunc=False;mode='Yahoo';news_error=None
        if creds():
            try:
                articles,trunc=alpaca_news(start,now,manual if 0<len(manual)<=50 else None)
                mode='Alpaca'
            except Exception as ex:news_error=str(ex)
        if news_error:st.warning('חדשות Alpaca לא זמינות: '+news_error+'; עוברים ל-Yahoo.')
        if mode=='Yahoo':st.info('חדשות Yahoo לפי סימול; הכיסוי מוגבל למניות שנבחרו.' if news_only else 'אין פיד רחב זמין: בודקים קודם קרבה להתנגדות ורק אז חדשות Yahoo. הכיסוי מוגבל למספר המניות שבחרת.')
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
        if not universe:stage.info('אין מועמדות עם חדשות מתאימות בכיסוי שנבדק.');return
        stage.info(f'נמצאו {len(universe)} סימולים לבדיקה; התוצאות יופיעו תוך כדי הסריקה.')
        finance=load_financial();results=[];errors=[];completed=0
        p=st.progress(0);msg=st.empty();table=st.empty()
        benchmark=None
        if not news_only:
            try:benchmark=frame('SPY','5d','5m',require_volume=False)
            except Exception:pass
        def work(s):
            try:
                state,reason=financial_gate(s,finance,set())
                if exclude and state=='fail':return [],None
                if news_only:
                    ns=by.get(s,[]) if mode=='Alpaca' else yahoo_news(s,start,now)
                    n,news_points,risks=evaluate_news(ns,now,None,None,5,positive,hours)
                    if n is None:return [],'לא נמצאה ידיעה מתאימה בחלון שנבחר'
                    row={'ציון מורחב':None,'מחיר אחרון $':None,'התנגדות $':None,'מרחק בסנט':None,'גיל בדקות':None,'מצב מחיר':'אין מחיר זמין'}
                    try:
                        d=frame(s,'5d','5m',require_volume=False)
                        known=closed_regular_bars(d,now,5)
                        if not known.empty:
                            price=float(known.Close.iloc[-1])
                            if not lo<=price<=hi:return [],'המחיר האחרון מחוץ לטווח שנבחר'
                            ts=known.index[-1]+pd.Timedelta(minutes=5)
                            row.update({'מחיר אחרון $':round(price,2),'גיל בדקות':round((pd.Timestamp(now)-ts).total_seconds()/60,1),'מצב מחיר':f'נר סגור אחרון: {ts.tz_convert(IL):%d/%m %H:%M} (לא מחיר חי)'})
                    except Exception:
                        pass
                else:
                    d=frame(s,'5d','5m',require_volume=False)
                    row,err=pattern_at(d,datetime.now(NY),lo,hi,gap/100,benchmark)
                    if row is None:return [],err or 'לא בטווח התנגדות או מחיר'
                    ns=by.get(s,[]) if mode=='Alpaca' else yahoo_news(s,start,now)
                    n,news_points,risks=evaluate_news(ns,now,d,pd.Timestamp(row['זמן נתון ISO']),5,positive,hours)
                    if n is None:return [],'לא נמצאה ידיעה מתאימה בחלון שנבחר'
                    row['מצב מחיר']='נר סגור מהיום'
                row.update(news_points)
                row.update({'Symbol':s,'ציון טכני':row['ציון מורחב'],'סיווג ידיעה':n['label'],'כותרת':n['title'],'קישור לחדשות':n['url'],
                   'זמן ידיעה בישראל':n['created'].tz_convert(IL).strftime('%d/%m %H:%M'),'מקור ידיעה':n['source'],
                   'זמן גרסה זמינה בישראל':n['available'].tz_convert(IL).strftime('%d/%m %H:%M'),
                   'גיל ידיעה שעות':round((pd.Timestamp(now)-n['created']).total_seconds()/3600,2),
                   'מספר ידיעות שנבדקו':len(ns),'כותרות סיכון נוספות':' | '.join(risks),'מצב פיננסי':state,'פירוט פיננסי':reason})
                return [row],None
            except Exception as ex:return [],str(ex)[:180]
        cols=['Symbol','ציון חדשות','כיסוי ניקוד חדשות','ציון טכני','מחיר אחרון $','מצב מחיר','התנגדות $','מרחק בסנט','סיווג ידיעה','כותרת','מפרסם','כותרות סיכון נוספות','זמן ידיעה בישראל','גיל בדקות','ספראד Alpaca בסנט','זמן ספראד בישראל','קישור לחדשות']
        def display():
            if results:
                df=rank_results(results)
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
        stage.success(f'הסריקה הסתיימה: {completed} נבדקו, {len(results)} נמצאו.')
        st.session_state['news_saved_v17']=(results,errors,mode,now.isoformat(),news_only);table.empty()
    if 'news_saved_v17' in st.session_state:
        results,errors,mode,when,saved_only=st.session_state['news_saved_v17']
        if saved_only:st.info('תוצאות חדשות בלבד — לא איתותי פריצה; התנגדות וציון טכני אינם מחושבים.')
        st.caption(f'תוצאות סריקה שמורות • {pd.Timestamp(when).tz_convert(IL):%d/%m %H:%M} • חדשות {mode}')
        if results:
            df=rank_results(results)
            order=['Symbol','ציון חדשות','כיסוי ניקוד חדשות','ציון טכני','מחיר אחרון $','מצב מחיר','התנגדות $','מרחק בסנט','סיווג ידיעה','כותרת','מפרסם','כותרות סיכון נוספות','זמן ידיעה בישראל','גיל בדקות','ספראד Alpaca בסנט','זמן ספראד בישראל','קישור לחדשות']
            st.dataframe(df[[c for c in order if c in df]],hide_index=True,use_container_width=True,column_config={'קישור לחדשות':st.column_config.LinkColumn('פתח ידיעה')})
            selected=st.selectbox('פירוט ניקוד החדשות',df.Symbol.tolist(),key='news_pick_v16')
            r=df.loc[df.Symbol==selected].iloc[0]
            c1,c2=st.columns(2)
            c1.metric('ציון חדשות',f'{int(r["ציון חדשות"])}/100' if pd.notna(r['ציון חדשות']) else 'אין מספיק ראיות')
            c2.metric('ציון טכני',f'{int(r["ציון טכני"])}/100' if pd.notna(r['ציון טכני']) else '—')
            st.caption(f'כיסוי ראיות חדשות: {r["כיסוי ניקוד חדשות"]}/100. טווח חשבונאי אפשרי של הניקוד עם רכיבים חסרים: {r["טווח ניקוד אפשרי"]}. אינו טווח הסתברות.')
            st.write(r['כותרת'])
            for part in r['פירוט ניקוד חדשות'].split(' | '):st.write(part)
            if r['כותרות סיכון נוספות']:st.warning('ידיעות סיכון נוספות: '+r['כותרות סיכון נוספות'])
            if r['קישור לחדשות']:st.link_button('פתח את הידיעה המקורית',r['קישור לחדשות'])
            with st.expander('כל הנתונים הטכניים והפיננסיים'):st.dataframe(df,hide_index=True,use_container_width=True)
            st.download_button('הורד תוצאות CSV',df.to_csv(index=False).encode('utf-8-sig'),'news_scan.csv')
        else:st.info('הסריקה הסתיימה ללא מועמדות. אפשר להרחיב את גיל הידיעה או לבטל את הסימון של כותרות חיוביות בלבד.')
        if errors:
            with st.expander(f'סיבות אי התאמה / נתונים חסרים ({len(errors)})'):st.dataframe(pd.DataFrame(errors,columns=['Symbol','סיבה']),hide_index=True)

def render_symbol_news(symbol,d,price_asof,interval_minutes):
    """Optional read-only news drill-down from the live technical scanner."""
    with st.expander('בדיקת ציון חדשות למניה שנבחרה'):
        st.caption('בדיקה נקודתית של 24 השעות האחרונות. הציון אינו משנה את דירוג הסריקה הטכנית.')
        k=(symbol,str(price_asof),interval_minutes)
        if st.button('חשב ציון חדשות',key='live_news_score_v16'):
            now=datetime.now(NY);start=pd.Timestamp(now)-pd.Timedelta(hours=24)
            try:
                ns=None;detail=None
                if creds():
                    try:
                        ns,trunc=alpaca_news(start,now,[symbol])
                        if trunc:detail='כיסוי חדשות Alpaca חלקי'
                    except Exception as ex:detail='Alpaca לא זמין; Yahoo כחלופה: '+str(ex)[:100]
                if ns is None:ns=yahoo_news(symbol,start,now)
                a,score,risks=evaluate_news(ns,now,d,pd.Timestamp(price_asof),interval_minutes,True,24)
                st.session_state['live_news_result_v16']=(k,a,score,risks,detail,now.isoformat())
            except Exception as ex:st.warning('לא ניתן לקבל חדשות: '+str(ex)[:150])
        result=st.session_state.get('live_news_result_v16')
        if not result or result[0]!=k:return
        _,a,score,risks,detail,when=result
        if detail:st.caption(detail)
        st.caption(f'נתוני חדשות נכון ל-{pd.Timestamp(when).tz_convert(IL):%d/%m %H:%M}; תגובת המחיר נמדדת רק עד זמן נתוני הסריקה.')
        if a is None:st.info('לא נמצאה ידיעה חיובית אפשרית בכיסוי שנבדק.')
        else:
            st.metric('ציון חדשות',f'{score["ציון חדשות"]}/100' if score['ציון חדשות'] is not None else 'אין מספיק ראיות')
            st.caption(f'כיסוי ראיות {score["כיסוי ניקוד חדשות"]}/100 • מפרסם: {score["מפרסם"]}')
            st.write(a['title'])
            for part in score['פירוט ניקוד חדשות'].split(' | '):st.write(part)
            if a['url']:st.link_button('פתח ידיעה מקורית',a['url'])
        if risks:st.warning('ידיעות סיכון נוספות: '+' | '.join(risks))
