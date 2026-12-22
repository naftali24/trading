import streamlit as st
import pandas as pd
from datetime import datetime,timedelta
from market_data import NY,IL,bars,creds,alpaca_news,quotes
from breakout_engine import pattern_at
from backtest_engine import MODES,signals,simulate,summarize

def render_history(get_candidates):
    st.header('מעבדה היסטורית')
    st.caption('שחזור איתותים לפי מידע שהיה זמין באותו רגע. סימולציית נרות 5 דקות, לא ביצוע עסקאות בפועל.')
    mode=st.radio('סוג בדיקה',['מניה — 5 ימי מסחר שהושלמו','יום מסחר — מניות לבחירה','יום מסחר — רשימת הסינון הנוכחית'],key='hist_mode')
    today=datetime.now(NY).date()
    date=st.date_input('יום מסחר',today-timedelta(days=1),max_value=today-timedelta(days=1),key='hist_date') if not mode.startswith('מניה') else None
    symbol='';limit=10
    if mode.startswith('מניה'):symbol=st.text_input('סימול מניה','AAL',key='hist_one')
    elif mode.endswith('לבחירה'):symbol=st.text_input('סימולים מופרדים ברווח','AAL NOV AVTR',key='hist_many')
    else:
        limit=st.slider('כמות מניות מקסימלית',5,50,10,step=5,key='hist_limit')
        st.warning('רשימת המניות היא רשימה נוכחית, לא רשימת המניות שהייתה ביום ההיסטורי. קיימת הטיית בחירה והישרדות.')
    source=st.selectbox('מקור נרות',['auto','alpaca','yahoo'],format_func=lambda x:{'auto':'אוטומטי: Alpaca ואז Yahoo','alpaca':'Alpaca בלבד','yahoo':'Yahoo בלבד'}[x],key='hist_source')
    feed=st.selectbox('Alpaca Feed',['sip','iex'],format_func=lambda x:'SIP — כלל השוק (הרשאה נדרשת)' if x=='sip' else 'IEX — בורסה אחת',key='hist_feed')
    c1,c2=st.columns(2)
    lo,hi=c1.slider('טווח מחיר בדולר',1,40,(3,20),key='hist_price')
    gap=c2.slider('מרחק מרבי להתנגדות בסנט',2,50,10,key='hist_gap')
    score_key=c1.selectbox('מודל ניקוד',['ציון','ציון מורחב'],key='hist_model')
    score=c2.slider('סף ציון (0 = ללא סף)',0,100,0,key='hist_score')
    target=c1.slider('יעד השוואה עיקרי בסנט',5,50,20,step=5,key='hist_target')
    stop=c2.slider('סטופ מדומה בסנט',5,100,15,step=5,key='hist_stop')
    hold=c1.slider('משך החזקה מרבי בדקות',5,120,30,step=5,key='hist_hold')
    cost=c2.number_input('ספראד + החלקה כוללת בסנט למניה (הנחה)',min_value=0.0,max_value=100.0,value=2.0,step=1.0,key='hist_cost')
    shares=c1.number_input('מספר מניות לחישוב',min_value=1,max_value=100000,value=1000,step=100,key='hist_shares')
    commission=c2.number_input('עמלות הלוך ושוב בדולר (הנחה)',min_value=0.0,value=0.0,step=1.0,key='hist_commission')
    delays=st.multiselect('עיכובים להשוואה בדקות',[0,5,10,15],[0,5,10,15],key='hist_delays')
    modes=st.multiselect('שיטות כניסה',list(MODES),list(MODES),key='hist_entries')
    targets=st.multiselect('יעדים נוספים בסנט',[10,15,20,30,40],[10,15,20,30,40],key='hist_targets')
    check_news=st.checkbox('בדוק חדשות Alpaca וציון חדשות בזמן ההחלטה',value=False,key='hist_news')
    st.caption('עלות מחיר משוערת מופחתת משני הצדדים. אם יעד וסטופ באותו נר — סטופ קודם. אין מידע על ביצוע בפועל, תור או נזילות ל-1,000 מניות.')
    if st.button('הפעל בדיקה היסטורית',type='primary',key='hist_run'):
        if not delays or not modes:st.warning('בחר עיכוב ושיטת כניסה.');return
        if mode.endswith('הנוכחית'):
            try:caps,_=get_candidates(lo,hi,0);symbols=list(caps)[:limit]
            except Exception as ex:st.error(str(ex));return
        else:symbols=list(dict.fromkeys(symbol.upper().replace(',',' ').split()))[:50]
        if not symbols:st.warning('הזן סימול.');return
        if mode.startswith('מניה'):symbols=symbols[:1]
        end=pd.Timestamp(today if date is None else date+timedelta(days=1),tz=NY)
        start=end-pd.Timedelta(days=15 if date is None else 1)
        benchmark,bsrc,berr=bars('SPY',start,end,source,feed)
        if date is None:
            sessions=sorted(set(benchmark.index.date))[-5:] if not benchmark.empty else None
        else:sessions=[date]
        if benchmark.empty:st.warning('אין נתוני SPY — החוזק היחסי חסר.')
        p=st.progress(0);msg=st.empty();preview=st.empty();allrows=[];datasets={};issues=[]
        for i,s in enumerate(symbols):
            msg.write(f'בודק {s} ({i+1}/{len(symbols)})')
            d,src,err=bars(s,start,end,source,feed)
            if err:issues.append((s,src,err))
            if d.empty:p.progress((i+1)/len(symbols));continue
            days=sessions if sessions is not None else sorted(set(d.index.date))[-5:]
            ns=None
            if check_news:
                try:
                    news_start=start-pd.Timedelta(hours=24)
                    ns,trunc=alpaca_news(news_start,end,[s],pages=20)
                    if trunc:ns=None;issues.append((s,'חדשות','מגבלת עמודים — לא סווג'))
                except Exception as ex:issues.append((s,'חדשות',str(ex)[:150]))
            for day in days:
                daydf=d.loc[d.index.date==day]
                if daydf.empty:issues.append((s,src,f'{day}: אין נרות'));continue
                if len(daydf)<4:issues.append((s,src,f'{day}: פחות מארבעה נרות'));continue
                sigs=signals(daydf,lo,hi,gap/100,benchmark)
                datasets[(s,str(day))]=(daydf,sigs,src)
                news_cache={}
                for m in modes:
                    for delay in delays:
                        for tar in sorted(set(targets+[target])):
                            rows=simulate(daydf,sigs,m,delay,tar/100,stop/100,hold,cost/100,gap/100,score,score_key,ns,news_cache)
                            for r in rows:r.update({'Symbol':s,'יום':str(day),'מקור':src})
                            allrows.extend(rows)
            p.progress((i+1)/len(symbols))
            if allrows:
                df=pd.DataFrame(allrows);preview.dataframe(summarize(df[df['יעד בסנט']==target],['שיטת כניסה','עיכוב דקות'],shares,commission),hide_index=True,use_container_width=True)
        st.session_state['hist_saved_v16']=(pd.DataFrame(allrows),datasets,issues,target,shares,commission,gap,lo,hi,feed,score,score_key)
        preview.empty();msg.success('הבדיקה הסתיימה.')
    if 'hist_saved_v16' not in st.session_state:return
    df,datasets,issues,tgt,nshares,fee,oldgap,oldlo,oldhi,oldfeed,oldscore,oldkey=st.session_state['hist_saved_v16']
    st.caption(f'תוצאות שמורות: {len(datasets)} צירופי מניה ויום; יעד עיקרי {tgt} סנט, {nshares} מניות, עמלה משוערת {fee:g}$, סף {oldscore}.')
    if not df.empty:
        base=df[df['יעד בסנט']==tgt]
        st.subheader('השוואת עיכוב ושיטת כניסה')
        st.dataframe(summarize(base,['שיטת כניסה','עיכוב דקות'],nshares,fee),hide_index=True,use_container_width=True)
        with st.expander('תוצאות לפי מניה ויום'):
            st.dataframe(summarize(base,['Symbol','יום','שיטת כניסה','עיכוב דקות'],nshares,fee),hide_index=True,use_container_width=True)
        st.subheader('השוואת יעדי רווח')
        st.dataframe(summarize(df,['שיטת כניסה','עיכוב דקות','יעד בסנט'],nshares,fee),hide_index=True,use_container_width=True)
        if (base['חדשות בהחלטה']!='לא נבדק').any():
            st.subheader('חדשות בזמן ההחלטה — לפי הכיסוי הזמין')
            st.dataframe(summarize(base[base['חדשות בהחלטה']!='לא נבדק'],['שיטת כניסה','עיכוב דקות','חדשות בהחלטה'],nshares,fee),hide_index=True,use_container_width=True)
        if 'ציון חדשות' in base and base['ציון חדשות'].notna().any():
            st.subheader('בדיקת ציון חדשות מול ציון טכני')
            comparison=base.loc[base['ציון חדשות'].notna()].copy()
            comparison['טווח ציון חדשות']=pd.cut(comparison['ציון חדשות'],[-1,39,59,79,100],labels=['0–39','40–59','60–79','80–100']).astype(str)
            comparison['טווח ציון טכני']=pd.cut(comparison['ציון מורחב'],[-1,39,59,79,100],labels=['0–39','40–59','60–79','80–100']).astype(str)
            st.dataframe(summarize(comparison,['שיטת כניסה','עיכוב דקות','טווח ציון חדשות','טווח ציון טכני'],nshares,fee),hide_index=True,use_container_width=True)
            st.caption('ציון חדשות חושב לפי מידע שהיה זמין בהחלטה והמחיר שהיה ידוע אז. מדגם תצפיתי בלבד, לא הסתברות מכוילת.')
        with st.expander('פירוט כל האיתותים והעסקאות המדומות'):
            view=df.copy()
            for col in ['איתות ISO','החלטה ISO','כניסה ISO','יציאה ISO']:
                if col in view:view[col.replace(' ISO',' בישראל')]=pd.to_datetime(view.pop(col),utc=True,errors='coerce').dt.tz_convert(IL).dt.strftime('%d/%m %H:%M')
            st.dataframe(view,hide_index=True,use_container_width=True)
            st.download_button('הורד CSV מלא',view.to_csv(index=False).encode('utf-8-sig'),'history_results.csv')
        if 'כניסה ISO' in df:
            filled=base[base['כניסה ISO'].notna()].drop_duplicates(['Symbol','כניסה ISO'])
            if len(filled):
                with st.expander('בדוק ציטוטי BID/ASK היסטוריים סביב כניסה'):
                    idx=st.selectbox('בחר כניסה',filled.index.tolist(),format_func=lambda i:f"{df.loc[i,'Symbol']} — {pd.Timestamp(df.loc[i,'כניסה ISO']).tz_convert(IL):%d/%m %H:%M}",key='hist_quote_choice')
                    if st.button('הצג ציטוטים מ-Alpaca',key='hist_quotes'):
                        r=df.loc[idx];t=pd.Timestamp(r['כניסה ISO'])
                        try:
                            q,trunc=quotes(r.Symbol,t-pd.Timedelta(seconds=10),t+pd.Timedelta(seconds=30),oldfeed)
                            if trunc:st.warning('חלק מהציטוטים לא נכללו.')
                            st.dataframe(q,hide_index=True,use_container_width=True)
                            st.caption('ציטוטים הם מידע בלבד, לא הוכחה שאפשר היה לבצע עסקה בכמות הרצויה.')
                        except Exception as ex:st.warning(str(ex))
    else:st.info('לא נוצרו איתותים בפרמטרים שנבחרו.')
    if datasets:
        st.subheader('שחזור גרף לפי נקודת זמן')
        k=st.selectbox('מניה ויום',list(datasets),format_func=lambda k:' — '.join(k),key='hist_replay_day')
        d,sigs,src=datasets[k]
        i=st.slider('התקדם בנרות סגורים',0,len(d)-1,len(d)-1,key='hist_replay_'+str(k))
        delay=st.select_slider('עיכוב נתונים בשחזור',[0,5,10,15],value=15,key='hist_replay_delay')
        real=d.index[i]+pd.Timedelta(minutes=5)
        visible=d.loc[d.index+pd.Timedelta(minutes=5+delay)<=real].copy()
        st.caption(f'שעון ישראל בשחזור: {real.tz_convert(IL):%d/%m %H:%M} | מקור: {src}')
        if not visible.empty:
            matched=[(t,r) for t,r in sigs if t+pd.Timedelta(minutes=delay)<=real]
            current=next((r for t,r in reversed(matched) if t==visible.index[-1]+pd.Timedelta(minutes=5)),None)
            chart=visible[['Close']].rename(columns={'Close':'מחיר ידוע'});chart.index=chart.index.tz_convert(IL).strftime('%H:%M')
            if current:
                chart['התנגדות נוכחית']=current['התנגדות $']
                st.write(f"מחיר {current['מחיר אחרון $']:.2f} | התנגדות {current['התנגדות $']:.2f} | ציון {current['ציון']} | מורחב {current.get('ציון מורחב','—')}")
            else:st.info('אין איתות קרבה להתנגדות בנר הזמין האחרון.')
            st.line_chart(chart)
        else:st.info('עדיין אין נר זמין אחרי העיכוב.')
    if issues:
        with st.expander('כיסוי ושגיאות נתונים'):st.dataframe(pd.DataFrame(issues,columns=['Symbol','מקור','הערה']),hide_index=True)
    st.warning('מדגם קטן אינו הוכחה ליתרון מסחרי. שיטות ויעדים נבדקים בנפרד (לא תיק משותף). אין להסתמך על שיעור הצלחה מדומה כתחזית; יש לבדוק מדגם גדול נפרד ועלויות אמיתיות.')
