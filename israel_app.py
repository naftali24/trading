"""Hebrew, read-only, personal-use Israeli equity breakout scanner."""
import time
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor,as_completed
import numpy as np
import pandas as pd
import streamlit as st
import altair as alt
import yfinance as yf
from israel_engine import IL,WEIGHTS,session_bounds,bars_for_day,analyze
from israel_data import universe,csv_universe,daily_liquidity,intraday,news,financial

@st.cache_data(ttl=900,show_spinner=False)
def cached_universe():
    return universe()

def _scan_one(item,ref,day,interval,gap,min_score,min_turnover,live,lookup_unknown):
    try:
        item=dict(item);turnover=item["turnover"]
        if turnover is None:
            if not lookup_unknown:return item,None,None,"סחירות חסרה"
            turnover,err=daily_liquidity(item)
            if err:return item,None,None,"סחירות חסרה: "+err
            item["turnover"]=turnover;item["source"]="מחזור יומי מחושב עד 20 ימי מסחר קודמים"
        if turnover<min_turnover:return item,None,None,"מתחת לסף סחירות"
        raw,m,err=intraday(item,interval,not live)
        if err:return item,None,None,err
        now=pd.Timestamp.now(tz=IL)
        d=bars_for_day(raw,now,interval,day,m)
        if d.empty:return item,None,None,"אין נרות סגורים בתאריך המבוקש"
        last_end=d.index[-1]+pd.Timedelta(minutes=interval)
        age=(now-last_end).total_seconds()/60
        if live and not 0<=age<=35:return item,None,None,"נתון ישן מ-35 דקות"
        row,err=analyze(d,interval,gap,ref)
        if not row:return item,None,None,err or "לא קרובה להתנגדות"
        if row["ציון"]<min_score:return item,None,None,"מתחת לסף ציון"
        row.update({"מניה":item["symbol"].removesuffix(".TA"),"שם":item["name"],"סימול Yahoo":item["symbol"],"סחירות יומית ₪":round(turnover),"מקור סחירות":item["source"],"זמן נתון":last_end.strftime("%d/%m %H:%M"),"גיל בדקות":round(age,1) if live else None})
        return item,row,d,"מועמדת"
    except Exception as ex:
        return item,None,None,"שגיאת מקור: "+str(ex)[:150]

def _rank(rows):
    if not rows:return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(["ציון","מרחק %","סחירות יומית ₪"],ascending=[False,True,False]).reset_index(drop=True)

def _show_chart(d,row):
    data=d.reset_index(drop=True).copy()
    data["שעה"]=[x.strftime("%H:%M") for x in d.index]
    data["מחזור בש״ח"]=data.Volume*data.Close/100
    data["קו התנגדות"]=row["התנגדות אג׳"]
    tooltip=[alt.Tooltip("שעה:N"),alt.Tooltip("Close:Q",title="שער באגורות",format=".2f")]
    price=alt.Chart(data).mark_line(color="#2362a3",strokeWidth=2).encode(x=alt.X("שעה:O",title=None,sort=None,axis=alt.Axis(labelLimit=50,labelOverlap=True)),y=alt.Y("Close:Q",title="שער (אגורות)",scale=alt.Scale(zero=False)),tooltip=tooltip)
    level=alt.Chart(data).mark_line(color="#dc2626",strokeWidth=2,strokeDash=[6,3]).encode(x=alt.X("שעה:O",sort=None),y=alt.Y("קו התנגדות:Q",scale=alt.Scale(zero=False)),tooltip=[alt.Tooltip("קו התנגדות:Q",format=".2f")])
    vol=alt.Chart(data).mark_bar(color="#8098aa").encode(x=alt.X("שעה:O",sort=None,title="שעת תחילת נר"),y=alt.Y("מחזור בש״ח:Q",title="מחזור משוער ₪"),tooltip=[alt.Tooltip("שעה:N"),alt.Tooltip("מחזור בש״ח:Q",format=",.0f")])
    st.altair_chart(alt.vconcat((price+level).properties(height=245),vol.properties(height=105)).resolve_scale(x="shared"),use_container_width=True)
    if d.Volume.isna().any():st.caption("מחזור חסר בנרות מסוימים לא הושלם באפס.")

def _detail(row,d):
    sym=row["סימול Yahoo"]
    st.subheader(f'{row["מניה"]} · {row["שם"]}')
    cols=st.columns(3)
    cols[0].metric("שער (אג׳)",f'{row["שער אג׳"]:,.2f}')
    cols[1].metric("התנגדות (אג׳)",f'{row["התנגדות אג׳"]:,.2f}')
    cols[2].metric("מרחק",f'{row["מרחק %"]:.2f}%')
    st.caption(f'נתון אחרון: {row["זמן נתון"]} | ציון תבנית {row["ציון"]}/100 | כיסוי מדדים {row["כיסוי"]}/100')
    _show_chart(d,row)
    with st.expander("פירוט שבעת המדדים",expanded=False):
        for k,w in WEIGHTS.items():
            v=row.get(f"{k} /{w}")
            st.write(f"{k}: {'לא זמין' if pd.isna(v) else f'{v:.1f}/{w}'}")
            if pd.notna(v):st.progress(float(v)/w)
        st.write("נגיעות מופרדות בהתנגדות:",row["נגיעות"])
        st.write("VWAP (אגורות):",row["VWAP אג׳"] if pd.notna(row["VWAP אג׳"]) else "חסר")
    st.caption("אין כאן ציטוט BID/ASK בזמן אמת. חשב את הספראד לפי הביקוש וההיצע בבנק או באפליקציית הבורסה.")
    with st.expander("חדשות ודוחות כספיים"):
        st.link_button("דיווחי חברות במאיה", "https://maya.tase.co.il/he/reports/search",use_container_width=True)
        st.caption(f'חפש לפי שם החברה: {row["שם"]} או סימול {row["מניה"]}. מאיה אינו נסרק אוטומטית בגרסה זו.')
        if st.button("בדוק חדשות ודוחות ב-Yahoo",key=f"il_extra_{sym}",use_container_width=True):
            result={}
            with st.spinner("מאתר חדשות ודוחות..."):
                try:result["news"]=news(sym)
                except Exception as ex:result["news_error"]=str(ex)[:150]
                try:result["financial"]=financial(sym)
                except Exception as ex:result["financial_error"]=str(ex)[:150]
            st.session_state["il_extra_"+sym]=result
        extra=st.session_state.get("il_extra_"+sym,{})
        if "news_error" in extra:st.warning("חדשות: "+extra["news_error"])
        if "news" in extra:
            if not extra["news"]:st.info("לא נמצאו כותרות ב-Yahoo. אין זה אומר שאין חדשות.")
            for article in extra["news"]:
                st.write(article["title"]+" | "+article["date"])
                if article["url"]:st.link_button("מקור הידיעה",article["url"])
        if "financial_error" in extra:st.warning("דוחות: "+extra["financial_error"])
        if "financial" in extra:
            f=extra["financial"];st.caption("נתונים כפי שדווחו במקור, ביחידת המטבע של הדוח; אינם חלק מציון הפריצה.")
            st.dataframe(pd.DataFrame([{"סעיף":k,"ערך":"חסר" if v is None else (f"{v:,.0f}" if isinstance(v,(float,int)) else v)} for k,v in f.items()]),hide_index=True,use_container_width=True)
            if f["הון עצמי"] is not None and f["הון עצמי"]<=0:st.warning("הון עצמי לא חיובי לפי הדוח")
            if f["רווח נקי 12 חודשים"] is not None and f["רווח נקי 12 חודשים"]<0:st.warning("הפסד נקי ב-12 חודשים")
            if any(f[k] is None for k in ["הון עצמי","רווח נקי 12 חודשים","הכנסות 12 חודשים"]):st.info("חסרים סעיפי דוח; אין אישור פיננסי מלא.")
            st.caption("לא מחילים יחס חוב/EBITDA אחיד על בנקים וחברות רגילות. אין פסילה פיננסית אוטומטית בגרסה זו.")

def run():
    st.set_page_config(page_title="פריצה | תל אביב — נפתלי",layout="wide",initial_sidebar_state="collapsed")
    st.markdown("""<style>[data-testid="stMainBlockContainer"]{direction:rtl;max-width:1450px;padding:1.3rem 2rem}h1,h2,h3,p{text-align:right}[data-testid="stDataFrame"]{direction:ltr}@media(max-width:640px){[data-testid="stMainBlockContainer"]{padding:1rem .65rem}h1{font-size:1.5rem!important}} </style>""",unsafe_allow_html=True)
    st.title("מניות שמתקרבות לפריצה — תל אביב")
    st.caption("נפתלי | גרסה ישראלית 1 | מחיר באגורות • מחזור בשקלים • רשימת מעקב בלבד")
    now=pd.Timestamp.now(tz=IL)
    st.info("נתוני Yahoo למניות בתל אביב עשויים להיות מעוכבים ב-20 דקות ויותר. אין ביצוע עסקאות. יש לאמת בבנק הפועלים לפני פעולה.")
    mode=st.radio("מצב",["סריקה חיה (נתונים מעוכבים)","בדיקת יום מסחר אחרון/קודם"],horizontal=True,key="il_mode")
    live=mode.startswith("סריקה חיה")
    day=now.date()
    if not live:
        default=day
        while default.weekday()>4:default-=timedelta(days=1)
        day=st.date_input("יום לבדיקה (זמינות נרות 5 ימי מסחר אחרונים לפי המקור)",value=default,min_value=now.date()-timedelta(days=10),max_value=now.date(),key="il_day")
    with st.expander("⚙️ הגדרות סריקה",expanded=True):
        turnover=st.number_input("סחירות יומית ממוצעת מינימלית (₪)",min_value=0,value=1000000,step=250000,key="il_turn")
        gap=st.number_input("מרחק מרבי מהתנגדות (%)",min_value=.05,max_value=5.,value=.75,step=.05,key="il_gap")
        interval=st.radio("אורך נר",["אוטומטי","דקה","5 דקות"],horizontal=True,key="il_interval")
        min_score=st.slider("ציון מינימלי (0 = ללא פסילה לפי ציון)",0,100,0,5,key="il_score")
        lookup=st.checkbox("בדוק גם סחירות חסרה מנתוני ימים קודמים (איטי יותר)",value=True,key="il_lookup")
        upload=st.file_uploader("רשימת מניות חלופית (CSV, עמודה Symbol; אופציונלי)",type=["csv"],key="il_csv")
        st.caption("הסף בשקלים ניתן לשינוי; הסחירות מחושבת בקירוב לפי מחיר ונפח ממוצע. אין הגבלה לפי שווי שוק או טווח מחיר.")
    mins=1 if interval=="דקה" or (interval=="אוטומטי" and live and now.hour==10) else 5
    if not live and interval=="אוטומטי":mins=5
    bounds=session_bounds(day)
    active=bounds is not None and (not live or bounds[0]+pd.Timedelta(minutes=6*mins)<=now<bounds[1])
    if live and not active:st.warning("מחוץ לחלון הסריקה הרציפה (ב׳–ה׳ 10:00–17:14; ו׳ עד 13:34). בדיקת יום קודם זמינה. חגים ומסחר מקוצר חריג אינם מזוהים אוטומטית.")
    st.caption(f"שעון ישראל: {now:%H:%M} | נרות {mins} דק׳ | מדד ייחוס ת״א-125")
    settings=(str(day),mode,mins,turnover,gap,min_score,lookup,upload.name if upload else None)
    click=st.button("סרוק את כל המניות לפי סחירות",type="primary",use_container_width=True,disabled=not active)
    if click:
        st.session_state.pop("il_result",None)
        try:
            with st.spinner("מאתר מניות ורמת סחירות ממקורות זמינים..."):
                if upload:
                    items=csv_universe(upload);msgs=["רשימת סימולים שסיפקת"]
                else:items,msgs=cached_universe()
            if not items:raise RuntimeError("רשימה ריקה")
        except Exception as ex:st.error(str(ex));return
        for msg in msgs:st.caption(msg)
        st.caption("כיסוי הרשימה: מניות רגילות שזוהו במקורות הזמינים, לא ספירה רשמית של כל הניירות בבורסה.")
        known=[x for x in items if x["turnover"] is not None and x["turnover"]>=turnover]
        unknown=[x for x in items if x["turnover"] is None]
        low=len(items)-len(known)-len(unknown)
        todo=sorted(known,key=lambda x:x["turnover"],reverse=True)+(unknown if lookup else [])
        c1,c2,c3=st.columns(3)
        c1.metric("ברשימה",len(items));c2.metric("עברו סף מוקדם",len(known));c3.metric("סחירות חסרה",len(unknown))
        st.caption(f"{low} מתחת לסף | {len(todo)} ייבדקו | סחירות חסרה אינה נחשבת כאישור")
        if not todo:st.warning("לא נמצאו מניות מתאימות לסף. בדוק את סף הסחירות או העלה רשימה.");return
        ref=None
        try:
            bm=yf.Ticker("^TA125.TA").history(period="1d" if live else "5d",interval=f"{mins}m",auto_adjust=False,prepost=False,timeout=10)
            ref=bars_for_day(bm,pd.Timestamp.now(tz=IL),mins,day,1)
        except Exception:pass
        rows=[];charts={};audit=[];done=0;failure_batches=0
        prog=st.progress(0.);status=st.empty();preview=st.empty()
        display_cols=["מניה","ציון","שער אג׳","התנגדות אג׳","מרחק %","זמן נתון"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            for start in range(0,len(todo),9):
                futures=[pool.submit(_scan_one,item,ref,day,mins,gap,min_score,turnover,live,lookup) for item in todo[start:start+9]]
                source_fails=0
                for f in as_completed(futures):
                    item,row,d,reason=f.result();done+=1
                    audit.append({"מניה":item["symbol"],"סיבה":reason,"סחירות ₪":item["turnover"]})
                    if row:
                        rows.append(row);charts[row["סימול Yahoo"]]=d
                        preview.dataframe(_rank(rows)[display_cols].head(12),hide_index=True,use_container_width=True)
                    if reason.startswith(("שגיאת מקור","אין נרות","סחירות חסרה: אין נתונים")):source_fails+=1
                    prog.progress(done/len(todo))
                    status.write(f"נבדקו {done}/{len(todo)} | מועמדות {len(rows)} | {item['symbol']}")
                failure_batches=failure_batches+1 if source_fails==len(futures) else 0
                if failure_batches>=1 and len(futures)>=4:
                    st.warning(f"הסריקה נעצרה עקב {source_fails} כשלי נתונים בקבוצה. נותרו {len(todo)-done} לבדיקה; מוצגות תוצאות חלקיות.")
                    break
        preview.empty()
        st.session_state["il_result"]=(settings,rows,charts,audit,done,len(todo),msgs)
    saved=st.session_state.get("il_result")
    if not saved or saved[0]!=settings:return
    _,rows,charts,audit,done,total,msgs=saved
    st.caption(f"נבדקו {done} מתוך {total} מניות שעברו/נדרשו לבדיקת סף מוקדם; {len(rows)} התאימו בזמן הבדיקה.")
    if done<total:st.warning("התוצאות חלקיות.")
    df=_rank(rows)
    if live and not df.empty:
        ages=(pd.Timestamp.now(tz=IL)-pd.to_datetime(df["זמן נר"],utc=True)-pd.Timedelta(minutes=mins)).dt.total_seconds()/60
        df["גיל בדקות"]=ages.round(1)
        df=df[(ages>=0)&(ages<=35)]
    if df.empty:st.info("אין כרגע מועמדות בתוקף. אין להסיק מכך שלא היו פריצות.")
    else:
        show=["מניה","ציון","שער אג׳","התנגדות אג׳","מרחק %","סחירות יומית ₪","זמן נתון"]
        st.subheader("מועמדות — לפי הציון הטכני")
        st.dataframe(df[show].style.format({"שער אג׳":"{:,.2f}","התנגדות אג׳":"{:,.2f}","מרחק %":"{:.2f}","סחירות יומית ₪":"{:,.0f}"}),hide_index=True,use_container_width=True)
        st.download_button("ייצא מועמדות (CSV)",df.to_csv(index=False).encode("utf-8-sig"),"israel_candidates.csv")
        symbol=st.selectbox("בחר מניה לגרף וחדשות",df["סימול Yahoo"].tolist(),key="il_selected")
        row=df.loc[df["סימול Yahoo"]==symbol].iloc[0]
        if not live:st.warning("בדיקת נתוני עבר, לא רשימת מעקב בזמן אמת.")
        _detail(row,charts[symbol])
    with st.expander("פירוט סריקה — כולל פסילות וחוסרים"):
        st.dataframe(pd.DataFrame(audit),hide_index=True,use_container_width=True)
    st.caption("הציון הוא התאמה לכללים, לא הסתברות לפריצה. מחזורים וחדשות אינם חלק מהציון. פריצה אמיתית עשויה שלא להמשיך.")

if __name__=="__main__":run()
