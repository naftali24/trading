import streamlit as st
import pandas as pd
import numpy as np
import yfinance as yf
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo
import io, requests, re, time
from alpaca_config import credentials, read_credentials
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

def ordinary_symbol(symbol,description='',typespecs=None,quote_type=None):
    """Reject identifiable non-common issues without confusing a Class A/B share with a preferred series."""
    raw=str(symbol or '').strip().upper()
    if not raw:return None
    if isinstance(typespecs,str):specs={x.lower() for x in re.findall(r'[a-z_]+',typespecs,re.I)}
    elif isinstance(typespecs,(list,tuple,set)):specs={str(x).lower().strip().replace('-','_').replace(' ','_') for x in typespecs}
    else:specs=set()
    qt=str(quote_type or '').strip().lower()
    if qt in {'etf','mutualfund','fund','bond','index','future','option','currency','cryptocurrency','warrant','preferred','preferred_stock','unit','right'}:return None
    if specs.intersection({'preferred','preferred_stock','preference','warrant','right','unit','bond','fund','etf','closed_end_fund','spac'}):return None
    desc=str(description or '')
    if re.search(r'\b(?:preferred|preference)\s+(?:stock|shares?|securities|series)\b|\b(?:depositary|depository)\s+shares?\b.{0,100}\b(?:preferred|preference)\b',desc,re.I):return None
    if re.search(r'\b(?:closed.end fund|exchange.traded fund|blank.check company|special purpose acquisition company)\b|(?:\s+-\s+|,\s*)(?:redeemable )?(?:warrants?|rights?|units?|notes?|debentures?)\b|\b(?:acquisition|merger)\s+(?:corp(?:oration)?|company|co)\.?\s*(?:$|[-,])',desc,re.I):return None
    if re.search(r'[/.-]P[A-Z0-9]{1,5}$',raw) or re.search(r'[/.-](?:WS|WT|RT|RGT|WARRANTS?)$',raw) or any(x in raw for x in ('^','$')):return None
    # Common stock share classes written with a slash/dot use Yahoo's dash notation.
    normalized=raw.replace('/','-').replace('.','-')
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{0,14}',normalized):return None
    return normalized

def clean_candidate_symbols(caps):
    result={}
    for t,cap in caps.items():
        symbol=ordinary_symbol(t)
        if symbol is not None:result[symbol]=cap
    return result

@st.cache_data(ttl=600, show_spinner=False)
def yahoo_universe(lo,hi,capmin):
    # Yahoo screener filters server-side, before any candle requests.
    q=yf.EquityQuery('and', [yf.EquityQuery('eq',['region','us']),
        yf.EquityQuery('is-in',['exchange','NMS','NGM','NCM','NYQ','ASE']),
        yf.EquityQuery('gte',['intradayprice',lo]),
        yf.EquityQuery('lte',['intradayprice',hi]),
        *([yf.EquityQuery('gte',['intradaymarketcap',capmin])] if capmin>0 else [])])
    out={}; excluded=0; offset=0
    while True:
        page=None
        for attempt in range(3):
            try:
                page=yf.screen(q,offset=offset,size=250,sortField='intradaymarketcap',sortAsc=False)
                break
            except Exception as exc:
                if attempt==2 or any(k in str(exc).lower() for k in ('403','429','forbidden','rate limit','too many requests')): raise RuntimeError(f'Yahoo: {exc}. נסה שוב מאוחר יותר או השתמש ברשימת גיבוי.') from exc
                time.sleep(2**attempt)
        if not isinstance(page,dict): raise RuntimeError('תשובה לא תקינה מ-Yahoo')
        quotes=page.get('quotes',[])
        if not quotes:
            if offset < int(page.get('total',0)): raise RuntimeError('סינון Yahoo החזיר עמוד חסר')
            break
        for item in quotes:
            t=item.get('symbol'); cap=item.get('marketCap'); price=item.get('regularMarketPrice')
            if t and isinstance(price,(int,float)) and lo<=price<=hi and (capmin==0 or (isinstance(cap,(int,float)) and cap>=capmin)):
                symbol=ordinary_symbol(t,item.get('longName') or item.get('shortName'),quote_type=item.get('quoteType'))
                if symbol:out[symbol]=float(cap) if isinstance(cap,(int,float)) and math.isfinite(cap) else 0.0
                else:excluded+=1
        offset+=len(quotes)
        if offset>=int(page.get('total',offset)):break
    return out,excluded
@st.cache_data(ttl=600, show_spinner=False)
def nasdaq_universe(lo,hi,capmin):
    # Bulk snapshot: no individual candle requests before filtering.
    url='https://api.nasdaq.com/api/screener/stocks'
    headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36','Accept':'application/json, text/plain, */*','Referer':'https://www.nasdaq.com/','Origin':'https://www.nasdaq.com'}
    out={};excluded=0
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
                if t and lo<=price<=hi and (capmin==0 or cap>=capmin):
                    symbol=ordinary_symbol(t,row.get('name') or row.get('companyName'))
                    if symbol:out[symbol]=cap if math.isfinite(cap) else 0.0
                    else:excluded+=1
            offset+=len(rows)
            if not rows or (total is not None and offset>=int(total)) or (total is None and len(rows)<1000):break
    return out,excluded

@st.cache_data(ttl=900, show_spinner=False)
def tradingview_universe(lo,hi,capmin):
    out={}; excluded=0; offset=0
    while True:
        payload={'filter':[{'left':'exchange','operation':'in_range','right':['NASDAQ','NYSE','AMEX']},{'left':'type','operation':'equal','right':'stock'},{'left':'close','operation':'in_range','right':[lo,hi]},*([{'left':'market_cap_basic','operation':'egreater','right':capmin}] if capmin>0 else [])], 'columns':['name','close','market_cap_basic','description','typespecs'], 'sort':{'sortBy':'volume' if capmin==0 else 'market_cap_basic','sortOrder':'desc'}, 'range':[offset,offset+500]}
        r=requests.post('https://scanner.tradingview.com/america/scan',json=payload,timeout=15);r.raise_for_status(); data=r.json(); rows=data['data']; total=int(data['totalCount'])
        if not rows and offset<total:raise RuntimeError('TradingView: incomplete page')
        for row in rows:
            t,price,cap,desc,spec=row['d']
            if t and price is not None and lo<=price<=hi and (capmin==0 or (cap is not None and cap>=capmin)):
                symbol=ordinary_symbol(t,desc,spec)
                if symbol:out[symbol]=float(cap) if cap is not None and math.isfinite(cap) else 0.0
                else:excluded+=1
        offset+=len(rows)
        if offset>=total:break
    return out,excluded

@st.cache_data(ttl=600, show_spinner=False)
def universe(lo,hi,capmin):
    # A provider refusing access is not a reason to retry it repeatedly.
    issues=[]; empty=[]
    for name,provider in [('TradingView',tradingview_universe),('Yahoo Finance',yahoo_universe),('Nasdaq',nasdaq_universe)]:
        try:
            caps,excluded=provider(lo,hi,capmin)
            if excluded:issues.append(f'{name}: הוסרו בסינון ניירות ערך {excluded} פריטים (בכורה, סוגים אחרים או סימולים לא מתאימים)')
            if not isinstance(caps,dict):raise ValueError('תשובה לא תקינה')
            if caps:
                try:write_universe_snapshot(caps,lo,hi,capmin,name)
                except (OSError,ValueError) as ex:issues.append('גיבוי מקומי: '+str(ex)[:140])
                return caps,name,issues
            empty.append(name)
            issues.append(name+': לא נמצאו מועמדות')
        except Exception as ex:
            issues.append(name+': '+str(ex)[:180])
    if len(empty)==3:return {},' / '.join(empty),issues
    raise RuntimeError(' | '.join(issues))

# Financial veto: deliberately separate from the intraday strategy engine.
import json, os, math, tempfile
from pathlib import Path
FIN_TTL=7*24*3600
NEWS_TTL=24*3600
FIN_CACHE=Path(os.environ.get('NAFTALI_FIN_CACHE',str(Path.home()/'.naftali_strategy_scanner'/'financial_v1.json')))
FIN_SCHEMA=1

UNIVERSE_CACHE=FIN_CACHE.with_name('universe_v1.json')
UNIVERSE_TTL=24*3600

def write_universe_snapshot(caps,lo,hi,capmin,source):
    UNIVERSE_CACHE.parent.mkdir(parents=True,exist_ok=True)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',delete=False,dir=UNIVERSE_CACHE.parent) as f:
            temp=f.name
            json.dump({'ts':time.time(),'filters':[lo,hi,capmin],'source':source,'caps':caps},f,allow_nan=False)
        os.replace(temp,UNIVERSE_CACHE)
    finally:
        if temp and os.path.exists(temp):os.unlink(temp)

def read_universe_snapshot(lo,hi,capmin):
    try:
        obj=json.loads(UNIVERSE_CACHE.read_text(encoding='utf-8'))
        age=time.time()-obj['ts']
        if obj['filters']!=[lo,hi,capmin] or not 0<=age<UNIVERSE_TTL:return None
        if not isinstance(obj['caps'],dict):return None
        caps={t:float(v) for t,v in obj['caps'].items() if finite(v) is not None and float(v)>=capmin}
        caps=clean_candidate_symbols(caps)
        if caps:return caps,age
    except (OSError,ValueError,KeyError,TypeError):pass
    return None

def read_uploaded_universe(upload,lo,hi,capmin):
    upload.seek(0)
    df=pd.read_csv(upload)
    expected={'Symbol','marketCap','filterMin','filterMax'}
    if not expected.issubset(df.columns):
        raise ValueError('נדרשות העמודות Symbol, marketCap, filterMin, filterMax מקובץ הגיבוי של הסורק')
    caps={}
    for r in df.itertuples(index=False):
        price_lo,price_hi,marketcap=finite(r.filterMin),finite(r.filterMax),finite(r.marketCap)
        if price_lo==lo and price_hi==hi and marketcap is not None and marketcap>=capmin:
            t=str(r.Symbol).strip().upper()
            symbol=ordinary_symbol(t)
            if symbol:caps[symbol]=marketcap
    if not caps:raise ValueError('אין בקובץ מועמדות לפי הגדרות המחיר ושווי השוק')
    return caps

def get_candidates(lo,hi,capmin,uploaded=None):
    try:
        caps,source,issues=universe(lo,hi,capmin)
    except Exception as ex:
        st.warning('מקורות מקוונים לא זמינים: '+str(ex))
        snapshot=read_universe_snapshot(lo,hi,capmin)
        if snapshot:
            caps,age=snapshot;source='גיבוי מקומי'
            st.warning(f'רשימת גיבוי מלפני {age/3600:.1f} שעות. שווי השוק עשוי להיות לא עדכני; המחיר ייבדק מחדש בנרות.')
        elif uploaded is not None:
            caps=read_uploaded_universe(uploaded,lo,hi,capmin);source='CSV שהועלה'
            st.warning('שווי השוק מקובץ גיבוי עשוי להיות ישן; מחיר המניה ייבדק מחדש בנרות.')
        else:
            raise RuntimeError('אין רשימה שמורה מתאימה. ניתן להעלות universe.csv בהגדרות או לנסות שוב מאוחר יותר.') from ex
    else:
        if issues:
            with st.expander('פירוט סינון מקדים ומקורות נתונים'):
                for issue in issues:st.write(issue)
    caps=clean_candidate_symbols(caps)
    st.session_state['universe_key']=(lo,hi,capmin/1e6)
    st.session_state['universe_backup']=caps
    return caps,source

def download_universe(caps,lo,hi,key):
    if caps:
        st.download_button('שמור רשימת סינון לגיבוי',pd.DataFrame([{'Symbol':t,'marketCap':v,'filterMin':lo,'filterMax':hi} for t,v in caps.items()]).to_csv(index=False),'universe.csv',key=key)

def finite(value):
    try:
        v=float(value)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):return None

def dated_table(table):
    if table is None or table.empty:return pd.DataFrame()
    table=table.copy()
    table.columns=pd.to_datetime(table.columns,errors='coerce',utc=True).tz_convert(None)
    table=table.loc[:,table.columns.notna()]
    return table.loc[:,~table.columns.duplicated()].dropna(axis=1,how='all').sort_index(axis=1,ascending=False)

def metric(table,names,periods=1):
    # Never fill missing latest periods with older figures or zero.
    if table.empty or table.shape[1]<periods:return None
    normalize=lambda name:re.sub(r'[^a-z0-9]','',str(name).lower())
    for name in names:
        for i,label in enumerate(table.index):
            if normalize(label)!=normalize(name):continue
            values=[finite(v) for v in table.iloc[i,:periods]]
            if all(v is not None for v in values):return values
    return None

def ebitda_from_quarters(income,cashflow):
    """Use EBITDA as supplied, or reconstruct missing quarters from matched EBIT and D&A."""
    if not quarter_dates_ok(income,4):return None,None
    values=[];methods=[]
    for date in income.columns[:4]:
        q=income.loc[:,[date]]
        v=metric(q,['EBITDA'])
        if v is not None:
            values.append(v[0]);methods.append('EBITDA');continue
        ebit=metric(q,['EBIT'])
        da=metric(q,['ReconciledDepreciation','DepreciationAndAmortization'])
        if da is None and date in cashflow.columns:
            da=metric(cashflow.loc[:,[date]],['DepreciationAndAmortization'])
        if ebit is None or da is None or da[0]<0:return None,None
        v=finite(ebit[0]+da[0])
        if v is None:return None,None
        values.append(v);methods.append('חישוב EBIT + פחת והפחתות')
    return finite(sum(values)), 'דוחות רבעוניים: '+', '.join(methods)

def evaluate_financial(m):
    reasons=[]; missing=[]
    def required(key,label):
        v=m.get(key)
        if v is None:missing.append(label)
        return v
    equity=required('equity','הון עצמי')
    if equity is not None and equity<=0:reasons.append('הון עצמי אינו חיובי')
    rev=required('revenue','הכנסות 12 חודשים')
    profit=required('net_income','רווח נקי 12 חודשים')
    if rev is not None:
        if rev<=0:reasons.append('אין הכנסות חיוביות')
        elif profit is not None and profit/rev<-.10:reasons.append('הפסד נקי מעל 10% מההכנסות')
    debt=required('debt','חוב כולל')
    cash=required('cash','מזומן והשקעות קצרות')
    ebitda=required('ebitda','EBITDA 12 חודשים')
    if debt is not None and cash is not None and ebitda is not None:
        net=debt-cash
        if net>0 and (ebitda<=0 or net/ebitda>5):reasons.append('חוב נטו מעל פי 5 מ-EBITDA או EBITDA לא חיובי עם חוב נטו')
    fcf=m.get('fcf')
    if not isinstance(fcf,list) or len(fcf)!=4 or any(v is None for v in fcf):missing.append('תזרים חופשי ב-4 רבעונים')
    elif all(v<0 for v in fcf):reasons.append('תזרים חופשי שלילי בכל 4 הרבעונים')
    growth=required('revenue_growth','שינוי הכנסות בין שתי שנות הדוח האחרונות')
    if growth is not None and growth<-.15:reasons.append('ירידה שנתית בהכנסות מעל 15%')
    # Share-count expansion is a proxy rather than proof of a capital raise.
    dilution=m.get('share_growth')
    if dilution is not None and dilution>.20:reasons.append('גידול מעל 20% בממוצע מניות בסיסי בין שנות הדוח (חשד לדילול)')
    if reasons:return 'fail',reasons
    if missing:return 'unknown',['נתונים חסרים: '+', '.join(missing)]
    return 'pass',[]

def quarter_dates_ok(tab,count):
    if tab.shape[1]<count:return False
    dates=tab.columns[:count]
    age=(pd.Timestamp.now(tz='UTC').tz_localize(None)-dates[0]).days
    return -1<=age<=180 and all(65<=(dates[i]-dates[i+1]).days<=120 for i in range(count-1))

def financial_fetch(symbol,diagnostic=False):
    m={};details=[];rate_limited=False
    try:
        ticker=yf.Ticker(symbol)
        def fetch_table(attr,label,check):
            nonlocal rate_limited
            result={'דוח':label,'שורות מקור':0,'תקופות מקור':0,'תקופות עם נתונים':0,'תאריכים':'—','מצב':'','שגיאה':''}
            try:
                if rate_limited:
                    result['מצב']='לא נשלחה בקשה לאחר הגבלה'
                    return pd.DataFrame()
                raw=getattr(ticker,attr)
                if isinstance(raw,pd.DataFrame):
                    result['שורות מקור'],result['תקופות מקור']=raw.shape
                tab=dated_table(raw)
                result['תקופות עם נתונים']=tab.shape[1]
                result['תאריכים']=', '.join(str(d.date()) for d in tab.columns)
                result['מצב']='תקופות תקפות' if check(tab) else ('מקור החזיר טבלה ריקה/ללא ערכים' if tab.empty else 'תקופות חסרות, לא רצופות או ישנות')
                return tab
            except Exception as ex:
                err=str(ex)[:250]
                rate_limited=any(k in err.lower() for k in ('429','too many requests','rate limit','403','forbidden','401','unauthorized'))
                result.update({'מצב':'שגיאת מקור','שגיאה':err})
                return pd.DataFrame()
            finally:details.append(result)
        def annual_ok(tab):
            return tab.shape[1]>=2 and 300<=(tab.columns[0]-tab.columns[1]).days<=430 and 0<=(pd.Timestamp.now(tz='UTC').tz_localize(None)-tab.columns[0]).days<=550
        balance=fetch_table('quarterly_balance_sheet','מאזן רבעוני',lambda tab:quarter_dates_ok(tab,1))
        if quarter_dates_ok(balance,1):
            for key,aliases in [('equity',['StockholdersEquity','CommonStockEquity']),('debt',['TotalDebt']),('cash',['CashCashEquivalentsAndShortTermInvestments','CashAndCashEquivalents'])]:
                value=metric(balance,aliases)
                m[key]=value[0] if value else None
            m['balance_date']=str(balance.columns[0].date())
        if not diagnostic and m.get('equity') is not None and m['equity']<=0:
            return dict(ts=time.time(),status='fail',reasons=['הון עצמי אינו חיובי'],metrics=m,details=details)
        income=fetch_table('quarterly_income_stmt','רווח והפסד רבעוני',lambda tab:quarter_dates_ok(tab,4))
        if quarter_dates_ok(income,4):
            for key,aliases in [('revenue',['TotalRevenue']),('net_income',['NetIncome','NetIncomeCommonStockholders']),('ebitda',['EBITDA'])]:
                value=metric(income,aliases,4)
                m[key]=sum(value) if value else None
            m['income_date']=str(income.columns[0].date())
        cashflow=fetch_table('quarterly_cashflow','תזרים מזומנים רבעוני',lambda tab:quarter_dates_ok(tab,4))
        if quarter_dates_ok(cashflow,4):
            m['fcf']=metric(cashflow,['FreeCashFlow'],4)
            if m['fcf'] is None:
                ops=metric(cashflow,['OperatingCashFlow'],4)
                capex=metric(cashflow,['CapitalExpenditure'],4)
                if ops is not None and capex is not None:m['fcf']=[a-abs(b) for a,b in zip(ops,capex)]
        if quarter_dates_ok(income,4):
            if m.get('ebitda') is not None:
                m['ebitda_source']='סכום ארבעה רבעונים — EBITDA ממקור Yahoo'
            elif not rate_limited:
                ttm=fetch_table('ttm_income_stmt','רווח והפסד — 12 חודשים אחרונים',lambda tab:not tab.empty and tab.columns[0]==income.columns[0])
                if not ttm.empty and ttm.columns[0]==income.columns[0]:
                    direct=metric(ttm,['EBITDA'])
                    if direct is not None:
                        m['ebitda']=direct[0]
                        m['ebitda_source']='EBITDA ל-12 חודשים ממקור Yahoo, לתאריך הרבעון האחרון'
                if m.get('ebitda') is None:
                    estimate,method=ebitda_from_quarters(income,cashflow)
                    if estimate is not None:
                        m['ebitda']=estimate
                        m['ebitda_source']=method
        annual=fetch_table('income_stmt','רווח והפסד שנתי',annual_ok)
        if annual_ok(annual):
            for key,aliases in [('revenue_growth',['TotalRevenue']),('share_growth',['BasicAverageShares'])]:
                value=metric(annual,aliases,2)
                if value and value[1]>0:m[key]=value[0]/value[1]-1
        status,reasons=evaluate_financial(m)
        source_empty=all(d['תקופות עם נתונים']==0 for d in details)
        if source_empty or rate_limited:
            reasons=['מקור Yahoo החזיר שגיאה או לא סיפק נתוני דוחות; הסיבה המדויקת אינה בהכרח ידועה']+reasons
        return dict(ts=time.time(),status=status,reasons=reasons,metrics=m,details=details,source_failure=source_empty or rate_limited,rate_limited=rate_limited)
    except Exception as ex:
        return dict(ts=time.time(),status='unknown',reasons=['שגיאת Yahoo: '+str(ex)[:150]],metrics=m,details=details,source_failure=True,rate_limited=any(k in str(ex).lower() for k in ('429','rate limit','too many requests','403','401')))

def load_financial():
    try:
        data=json.loads(FIN_CACHE.read_text(encoding='utf-8'))
        if data.get('schema')==FIN_SCHEMA and isinstance(data.get('financial'),dict) and isinstance(data.get('news'),dict):return data
    except (OSError,ValueError,AttributeError):pass
    return {'schema':FIN_SCHEMA,'financial':{},'news':{}}

def save_financial(data):
    FIN_CACHE.parent.mkdir(parents=True,exist_ok=True)
    path=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',delete=False,dir=FIN_CACHE.parent) as f:
            path=f.name;json.dump(data,f,ensure_ascii=False,allow_nan=False)
        os.replace(path,FIN_CACHE)
    finally:
        if path is not None and os.path.exists(path):os.unlink(path)

def fresh(entry,ttl):
    return isinstance(entry,dict) and isinstance(entry.get('ts'),(float,int)) and 0<=time.time()-entry['ts']<ttl

# Precautionary headline alerts, not verified facts. No news request during scanning.
NEWS_RISK=re.compile(r"\b(?:files? for bankruptcy|chapter 11 bankruptcy|going concern warning|defaults? on (?:its )?(?:debt|loan|payment)|cuts? (?:its )?(?:annual |full.year )?(?:profit|earnings) (?:forecast|guidance)|profit warning|announces? (?:a )?(?:public|registered direct) offering|at.the.market offering)\b",re.I)
def news_fetch(symbol):
    try:
        articles=yf.Ticker(symbol).get_news(count=10)
        if not isinstance(articles,list):raise ValueError('תשובה לא תקינה')
        titles=[]
        for item in articles:
            content=item.get('content') or item
            title=str(content.get('title') or '')
            if NEWS_RISK.search(title):titles.append(title[:240])
        return dict(ts=time.time(),status='flag' if titles else 'clear',titles=titles)
    except Exception as ex:
        return dict(ts=time.time(),status='unknown',titles=[],error=str(ex)[:150])

def financial_gate(symbol,data,manual_veto):
    if symbol in manual_veto:return 'fail','פסילה ידנית בעקבות הודעה מהותית'
    f=data['financial'].get(symbol)
    n=data['news'].get(symbol)
    if isinstance(n,dict) and n.get('status')=='flag':return 'fail','כותרת חשודה: '+' | '.join(n.get('titles',[]))
    if not fresh(f,FIN_TTL):
        if isinstance(f,dict) and f.get('status')=='fail':return 'fail','פסילה פיננסית קודמת (נדרש עדכון): '+' | '.join(f.get('reasons',[]))
        return 'unknown','אין בדיקה פיננסית תקפה (7 ימים)'
    if f.get('status')!='pass':return f.get('status','unknown'),' | '.join(f.get('reasons',[]))
    return 'pass','עבר סינון פיננסי'

def financial_update(caps,force=False,retry_unknown=False):
    data=load_financial()
    # Unknown or expired entries are retried on an explicit update only.
    caps=clean_candidate_symbols(caps)
    def needs_update(s):
        f=data['financial'].get(s)
        if force:return True
        if isinstance(f,dict) and f.get('status')=='unknown':return retry_unknown or f.get('calc_version')!=20 or not fresh(f,24*3600)
        if isinstance(f,dict) and not retry_unknown and time.time()-f.get('last_failed_attempt',0)<24*3600:return False
        return not fresh(f,FIN_TTL)
    todo=[s for s in caps if needs_update(s)]
    status=st.empty();bar=st.progress(0);done=0;source_failures=0
    status.write(f'עדכון דוחות: {len(todo)} חברות דורשות בדיקה.')
    try:
        # A small initial batch detects a source outage without issuing thousands of requests.
        with ThreadPoolExecutor(max_workers=2) as pool:
            for start in range(0,len(todo),4):
                futures={pool.submit(financial_fetch,s):s for s in todo[start:start+4]}
                batch_failures=0;limited=False
                for fut in as_completed(futures):
                    s=futures[fut];result=fut.result()
                    result['calc_version']=20
                    previous=data['financial'].get(s)
                    if result.get('source_failure'):
                        batch_failures+=1
                        limited=limited or result.get('rate_limited',False)
                    # Do not cache a failed source response as a new financial assessment.
                    if result.get('status')=='unknown' and result.get('source_failure'):
                        pass
                    elif result.get('status')=='unknown' and isinstance(previous,dict) and previous.get('status') in ('pass','fail'):
                        previous.update({'last_failed_attempt':result.get('ts',time.time()),'last_refresh_error':' | '.join(result.get('reasons',[]))})
                    else:data['financial'][s]=result
                    done+=1
                    bar.progress(done/max(1,len(todo)))
                    status.write(f'דוחות: {done}/{len(todo)} | {s} | כשלים ברצף מקור: {source_failures+batch_failures}')
                source_failures=source_failures+batch_failures if batch_failures==len(futures) else 0
                save_financial(data)
                if limited or source_failures>=4:
                    status.warning(f'עדכון הופסק: מקור הדוחות לא סיפק נתונים או הגביל בקשות. נבדקו {done} מתוך {len(todo)}, נותרו {len(todo)-done}. הדוחות השמורים נשמרו. בצע בדיקת מניה בודדת לפני ניסיון חוזר.')
                    return data
        # News separately cached for a day; retain previous flagged headlines on transient failures.
        candidates=[s for s in caps if fresh(data['financial'].get(s),FIN_TTL) and data['financial'][s]['status']=='pass']
        pending=[s for s in candidates if not fresh(data['news'].get(s),NEWS_TTL) or data['news'][s].get('status')=='unknown']
        done=0;bar.progress(0)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for start in range(0,len(pending),12):
                futures={pool.submit(news_fetch,s):s for s in pending[start:start+12]}
                for fut in as_completed(futures):
                    s=futures[fut];result=fut.result()
                    if result['status']!='unknown' or data['news'].get(s,{}).get('status')!='flag':data['news'][s]=result
                    done+=1;bar.progress(done/max(1,len(pending)))
                    status.write(f'בדיקת כותרות: {done}/{len(pending)} | {s}')
                save_financial(data)
        save_financial(data);bar.progress(1.0)
        states=[financial_gate(s,data,set())[0] for s in caps]
        status.success(f'עדכון הסתיים | {states.count("pass")} עברו | {states.count("fail")} נפסלו | {states.count("unknown")} ללא דוח תקף. דוחות חסרים לא סומנו כתקינים.')
    except Exception as ex:status.error('עדכון לא הושלם: '+str(ex))
    return data

def financial_summary(caps,data,veto,allow_unknown=False):
    allowed={};audit=[]
    for symbol,marketcap in caps.items():
        state,reason=financial_gate(symbol,data,veto)
        f=data['financial'].get(symbol,{})
        n=data['news'].get(symbol,{})
        if state=='pass' or (allow_unknown and state=='unknown'):allowed[symbol]=marketcap
        stamp=f.get('ts')
        audit.append({'Symbol':symbol,'מצב':{'pass':'עבר','fail':'נפסל','unknown':'חסר/ישן'}.get(state,'חסר/ישן'),'סיבה':reason,'עודכן':datetime.fromtimestamp(stamp,ZoneInfo('Asia/Jerusalem')).strftime('%d/%m %H:%M') if isinstance(stamp,(float,int)) else '—','נכללת בסריקה':'כן' if symbol in allowed else 'לא','כותרות':'נבדקו' if fresh(n,NEWS_TTL) and n.get('status')=='clear' else ('חשודה' if n.get('status')=='flag' else 'לא אומתו/ישנות')})
    return allowed,audit


def frame(t,period,interval,require_volume=True):
    d=yf.Ticker(t).history(period=period,interval=interval,auto_adjust=False,prepost=False,timeout=12)
    return d.dropna(subset=['Close','High','Low']+(['Volume'] if require_volume else []))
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
# Watchlist, not entry signals. Resistance uses only today's regular session.
PRE_MODE='לפני פריצה — רשימת מעקב'
PRE_MAX_AGE=30
NY=ZoneInfo('America/New_York')
IL=ZoneInfo('Asia/Jerusalem')

from breakout_engine import resistance_cluster, PRE_WEIGHTS, EXT_WEIGHTS, score_breakout_pattern, evaluate_prebreakout, pattern_at, closed_regular_bars, live_interval

def scan_prebreakout(t,lo,hi,capmin,target,marketcap,max_gap,min_score,vwap_mode="שניהם",interval_minutes=5,benchmark=None):
    try:
        # Freeze interval for the whole scan; 1-minute data before 17:30 IL.
        d=frame(t,'1d' if interval_minutes==1 else '5d',f'{interval_minutes}m',require_volume=False)
        now=datetime.now(NY)
        rows,err=evaluate_prebreakout(d,now,lo,hi,marketcap,capmin,target,max_gap,min_score,vwap_mode,
                                      interval_minutes,benchmark,'expanded')
        chart=None
        for row in rows:
            row['Symbol']=t
            # Preserve the exact source candles used for this candidate, not a later download.
            session=closed_regular_bars(d,pd.Timestamp(row['זמן נתון ISO']),interval_minutes)
            session=session[session.index.date==now.date()]
            chart=session.reindex(columns=['Open','High','Low','Close','Volume']).copy()
        return rows,err,chart
    except Exception as ex:return [],str(ex)[:180],None

def draw_prebreakout_chart(d,row):
    import altair as alt
    interval=int(row['נר בדקות'])
    st.subheader(f'גרף {row["Symbol"]} — נרות {interval} דקות' if interval>1 else f'גרף {row["Symbol"]} — נרות דקה')
    if d is None or d.empty:
        st.info('לא נשמרו נרות לגרף זה. יש לבצע סריקה חדשה.');return
    data=d.copy()
    ends=(data.index+pd.Timedelta(minutes=interval)).tz_convert(IL)
    data['minute']=ends.hour*60+ends.minute
    data['start']=data.minute-interval
    data['clock']=ends.strftime('%H:%M')
    data['Volume']=pd.to_numeric(data.Volume,errors='coerce').where(lambda v:(v>=0)&np.isfinite(v))
    data['direction']=np.where(data.Close>=data.Open,'#16803a','#c24135')
    data=data.reset_index(drop=True)
    x0=float(data.start.min());x1=float(data.minute.max())
    tickstep=5 if x1-x0<=35 else 15 if x1-x0<=150 else 30 if x1-x0<=300 else 60
    ticks=list(range(int(np.ceil(x0/tickstep)*tickstep),int(x1)+1,tickstep))
    scale=alt.Scale(domain=[x0,x1],nice=False,zero=False)
    axis=alt.Axis(title='שעון ישראל — סוף נר',values=ticks,labelExpr="floor(datum.value/60) + ':' + format(datum.value % 60, '02d')",labelAngle=0,grid=False)
    x=alt.X('minute:Q',scale=scale,axis=axis)
    r=float(row['התנגדות $'])
    price_min=min(float(data.Low.min()),r);price_max=max(float(data.High.max()),r)
    pad=max(.015,(price_max-price_min)*.07)
    yr=alt.Scale(domain=[price_min-pad,price_max+pad],zero=False,nice=False)
    base=alt.Chart(data)
    line=base.mark_line(color='#2563eb',strokeWidth=2,point=len(data)<=20).encode(x=x,y=alt.Y('Close:Q',title='מחיר $',scale=yr),
        tooltip=[alt.Tooltip('clock:N',title='שעה בישראל'),alt.Tooltip('Open:Q',title='פתיחה',format='.3f'),alt.Tooltip('High:Q',title='גבוה',format='.3f'),alt.Tooltip('Low:Q',title='נמוך',format='.3f'),alt.Tooltip('Close:Q',title='סגירה',format='.3f'),alt.Tooltip('Volume:Q',title='מחזור במניות',format=',.0f')])
    # Red reference is the level actually detected in the scan.
    rule=alt.Chart(pd.DataFrame({'resistance':[r]})).mark_rule(color='#dc2626',strokeWidth=2.3,strokeDash=[7,4]).encode(y=alt.Y('resistance:Q',scale=yr))
    prices=alt.layer(line,rule).properties(height=260)
    volume=base.mark_bar().encode(x=alt.X('start:Q',scale=scale,axis=axis),x2='minute:Q',y=alt.Y('Volume:Q',title='מחזור במניות',axis=alt.Axis(format='~s')),color=alt.Color('direction:N',scale=None,legend=None),
        tooltip=[alt.Tooltip('clock:N',title='סוף נר'),alt.Tooltip('Volume:Q',title='מחזור במניות',format=',.0f')]).properties(height=125)
    st.caption(f'כחול — מחיר סגירה | אדום מקווקו — התנגדות {r:.2f}$ | מחזור ירוק/אדום לפי כיוון הנר. נרות סגורים בלבד; נכון ל-{row["זמן נתון בישראל"]}.')
    if data.Volume.notna().any():
        st.altair_chart(alt.vconcat(prices,volume,spacing=8).resolve_scale(x='shared').configure_view(stroke=None),use_container_width=True)
    else:
        st.altair_chart(prices.configure_view(stroke=None),use_container_width=True)
        st.info('מחזורים לא זמינים ממקור הנתונים; המחיר וההתנגדות מוצגים ללא השלמת נתונים.')

# Read-only Alpaca market-data quotes. Credentials are server-side only.
ALPACA_URL='https://data.alpaca.markets/v2/stocks/quotes/latest'
FEED_LABELS={'iex':'IEX (בורסה אחת)','sip':'SIP (כלל השוק, לפי הרשאה)','delayed_sip':'SIP מעוכב 15 דקות'}
QUOTE_COL='ספראד Alpaca בסנט'
QUOTE_AGE_COL='גיל ספראד בדקות'
QUOTE_DEFAULTS={QUOTE_COL:None,'Alpaca BID $':None,'Alpaca ASK $':None,'זמן ספראד בישראל':'—','זמן ספראד ISO':None,'מקור ספראד':'—','מצב ספראד':'טרם התקבל'}

def alpaca_credentials():
    return credentials()

def parse_alpaca_quote(quote,feed,now=None):
    result=dict(QUOTE_DEFAULTS)
    result['מקור ספראד']=FEED_LABELS.get(feed,feed)
    result['מצב ספראד']='אין ציטוט תקין'
    if not isinstance(quote,dict):return result
    bid=finite(quote.get('bp'));ask=finite(quote.get('ap'))
    if bid is None or ask is None or bid<=0 or ask<bid:return result
    try:
        ts=pd.Timestamp(quote.get('t'))
        if pd.isna(ts) or ts.tzinfo is None:return result
        stamp=pd.Timestamp(now or datetime.now(NY))
        if ts>stamp+pd.Timedelta(seconds=5):return result
    except (TypeError,ValueError,OverflowError):return result
    result.update({QUOTE_COL:round((ask-bid)*100,3),'Alpaca BID $':bid,'Alpaca ASK $':ask,
                   'זמן ספראד בישראל':ts.tz_convert(IL).strftime('%d/%m %H:%M:%S'),
                   'זמן ספראד ISO':ts.isoformat(),'מצב ספראד':'התקבל'})
    return result

def alpaca_quotes(symbols,feed):
    credentials=alpaca_credentials()
    if not credentials:return {},'חסרים מפתחות Alpaca בקובץ .env או במשתני הסביבה'
    if feed not in FEED_LABELS:return {},'מקור Alpaca לא תקין'
    key,secret=credentials
    out={}
    symbols=list(dict.fromkeys(symbols))
    for start in range(0,len(symbols),100):
        batch=symbols[start:start+100]
        # Yahoo often writes share classes with a hyphen, Alpaca with a dot.
        mapping={t:t.replace('-','.') for t in batch}
        try:
            r=requests.get(ALPACA_URL,params={'symbols':','.join(mapping.values()),'feed':feed,'currency':'USD'},
                           headers={'APCA-API-KEY-ID':key,'APCA-API-SECRET-KEY':secret,'Accept':'application/json'},timeout=8)
            if r.status_code!=200:
                return out,f'Alpaca HTTP {r.status_code} (בדוק מפתחות, הרשאת feed או מגבלת בקשות)'
            data=r.json().get('quotes')
            if not isinstance(data,dict):return out,'Alpaca: תשובה לא תקינה'
            for t,alpaca_t in mapping.items():
                out[t]=parse_alpaca_quote(data.get(alpaca_t),feed)
        except (requests.RequestException,ValueError,AttributeError):
            return out,'Alpaca: לא ניתן לקבל ציטוטים כרגע'
    return out,None

def add_quotes(rows,feed):
    quotes,err=alpaca_quotes([r['Symbol'] for r in rows],feed)
    for row in rows:
        row.update(QUOTE_DEFAULTS)
        row.update(quotes.get(row['Symbol'],{'מקור ספראד':FEED_LABELS[feed],'מצב ספראד':'לא התקבל'}))
    return err

PRE_COLS=['Symbol','ציון','מצב פיננסי','מחיר אחרון $','התנגדות $','מרחק בסנט',QUOTE_COL,'גיל בדקות','נגיעות','נר בדקות',
          'שפלים עולים /25','שהייה ליד התנגדות /20','קרבה להתנגדות /15','התכווצות תנודות /15','עוצמת התאוששות /10','סגירה ליד השיא /10','חוזק יחסי /5',
          'כיסוי מורחב','התנגדות הבאה $','מרווח עד התנגדות הבאה בסנט','נפח 15 דקות','נפח 30 דקות',QUOTE_AGE_COL,'מצב ספראד','זמן נתון בישראל','RSI','נפח יחסי','VWAP $','מרחק מ-VWAP בסנט','EMA20 $']

def watch_rank(rows,now=None):
    if not rows:return pd.DataFrame()
    now=pd.Timestamp(now or datetime.now(NY))
    df=pd.DataFrame(rows)
    for column,value in QUOTE_DEFAULTS.items():
        if column not in df:df[column]=value
    df[QUOTE_AGE_COL]=((now-pd.to_datetime(df['זמן ספראד ISO'],utc=True,errors='coerce',format='mixed')).dt.total_seconds()/60).round(2)
    stale=df[QUOTE_AGE_COL].notna() & (df[QUOTE_AGE_COL]>np.where(df['מקור ספראד']==FEED_LABELS['delayed_sip'],20,1))
    df.loc[stale,'מצב ספראד']='ישן — בדוק בבנק'
    df['גיל בדקות']=((now-pd.to_datetime(df['זמן נתון ISO'],utc=True)).dt.total_seconds()/60).round(1)
    df=df[(df['גיל בדקות']>=0)&(df['גיל בדקות']<=PRE_MAX_AGE)]
    return df.sort_values(['ציון','מרחק בסנט','נגיעות','גיל בדקות'],ascending=[False,True,False,True],kind='stable')

def watch_table(df):
    return df.reindex(columns=PRE_COLS).style.format({'מחיר אחרון $':'{:.2f}','התנגדות $':'{:.2f}','מרחק בסנט':'{:.1f}','גיל בדקות':'{:.1f}','RSI':'{:.1f}','נפח יחסי':'{:.2f}','VWAP $':'{:.2f}','EMA20 $':'{:.2f}',QUOTE_COL:'{:.2f}',QUOTE_AGE_COL:'{:.2f}','מרחק מ-VWAP בסנט':'{:.1f}','נפח 15 דקות':'{:,.0f}','נפח 30 דקות':'{:,.0f}','התנגדות הבאה $':'{:.2f}','מרווח עד התנגדות הבאה בסנט':'{:.1f}',**{f'{k} /{v}':'{:.1f}' for k,v in EXT_WEIGHTS.items()}},na_rep='—')

def prebreakout_panel(now,veto,updating):
    st.subheader('מניות שמתקרבות להתנגדות')
    interval_minutes=live_interval(now)
    st.info(f'רשימת מעקב בלבד — נרות {interval_minutes} דקות. הנתונים עשויים להיות מעוכבים ב-15 דקות או יותר. לפני פעולה יש לאמת בבנק הפועלים שהמחיר עדיין קרוב להתנגדות.')
    st.caption('רזולוציה אוטומטית לפי שעון ישראל: עד 17:29 — דקה; מ-17:30 — 5 דקות. סריקה שהחלה שומרת על הרזולוציה שלה.')
    session_open=now.weekday()<5 and 570+4*interval_minutes<=now.hour*60+now.minute<960
    if not session_open:
        opening=now.replace(hour=9,minute=30,second=0,microsecond=0).astimezone(IL)
        closing=now.replace(hour=16,minute=0,second=0,microsecond=0).astimezone(IL)
        st.warning(f'הסריקה החיה עדיין לא זמינה: שעות המסחר הרגילות בשעון ישראל {opening:%H:%M}–{closing:%H:%M}, ויש צורך בארבעה נרות סגורים מהיום. הנתונים עלולים להתעכב. חגים וימי מסחר מקוצרים אינם מזוהים אוטומטית.')
        st.info('אפשר להשתמש כעת במחולל החדשות במצב חדשות בלבד, או במעבדה ההיסטורית. בחר מחולל בראש הדף.')
    key=('v18',lo,hi,cap,target,pre_gap,pre_min,pre_vwap,alpaca_feed,tuple(sorted(veto)),interval_minutes,pre_allow_unknown)
    st.caption('ציון מורחב: '+', '.join(f'{k} {v}' for k,v in EXT_WEIGHTS.items())+'. אין פסילה לפי מדד בודד; אם חסר SPY, הציון מנורמל לפי המדדים הזמינים. נפח וספראד מוצגים בנפרד. מקור ספראד: '+FEED_LABELS[alpaca_feed]+'.')
    if not alpaca_credentials():
        st.info('לא נמצאו שני מפתחות Alpaca. במחשב המקומי יש להניח את קובץ .env ליד START.bat; בשרת אפשר להגדיר משתני סביבה. הסריקה הטכנית תעבוד גם ללא ספראד.')
    else:
        _,credential_source=read_credentials()
        st.success(f'Alpaca: נמצאו מפתחות חיבור ({credential_source}). יש לבדוק תקינות והרשאת מקור נתונים.')
        if st.button('בדיקת חיבור Alpaca בלבד',key='quick_alpaca_v21',use_container_width=True):
            q,err=alpaca_quotes(['AAL'],alpaca_feed)
            if err:st.warning(err)
            elif q.get('AAL',{}).get(QUOTE_COL) is not None:
                quote=q['AAL']
                st.success(f"Alpaca: התקבל ציטוט AAL | ספראד {quote[QUOTE_COL]:.2f} סנט | זמן הנתון בישראל: {quote['זמן ספראד בישראל']}")
                st.caption('מחוץ לשעות המסחר או במקור מעוכב הציטוט עשוי להיות ישן.')
            else:st.warning('החיבור לא החזיר ציטוט תקין ל-AAL. בדוק את מקור הנתונים שנבחר.')
    if pre_allow_unknown:st.warning('נכללות גם מניות ללא דוח פיננסי תקף; הן מסומנות כחסר/ישן. פסילות ידועות עדיין מוחרגות.')
    previous=st.session_state.get('pre_result')
    refresh=st.button('רענן ספראדים בלבד',use_container_width=True,disabled=not(previous and previous[0]==key and previous[1] and alpaca_credentials()))
    if refresh and previous:
        visible=watch_rank(previous[1])
        symbols=set(visible.Symbol) if not visible.empty else set()
        records=[r for r in previous[1] if r['Symbol'] in symbols]
        if records:
            err=add_quotes(records,alpaca_feed)
            if err:st.warning(err)
        else:st.info('אין מועמדות תקפות לרענון ספראדים.')
    run=st.button('סרוק מועמדות לפני פריצה',type='primary',use_container_width=True,disabled=not session_open)
    if session_open and (run or (auto and not updating and not refresh)):
        st.session_state.pop('pre_result',None)
        if lo>hi:st.warning('בדוק את טווח המחירים');return
        try:
            with st.spinner('מסנן מחיר ושווי שוק...'):
                caps,src=get_candidates(lo,hi,cap*1e6,saved)
        except Exception as ex:st.error(str(ex));return
        download_universe(caps,lo,hi,'pre_universe_download')
        available=len(caps)
        finance_snapshot=load_financial()
        caps,audit=financial_summary(caps,finance_snapshot,veto,pre_allow_unknown)
        ts=list(caps)
        st.write(f'מקור: {src} | {available} עברו סינון מחיר ושווי שוק לפי ההגדרה | {len(ts)} נכללו בסריקה (לפי הגדרת דוחות חסרים) | {sum(x["מצב"]=="חסר/ישן" for x in audit)} חסרים/ישנים')
        if not ts:st.warning('אין מניות מתאימות לפי הגדרת הסינון הפיננסי. אפשר לעדכן נתונים או לבחור בהגדרות הכללת מניות עם דוח חסר.');return
        rows=[];errors=[];charts={};done=0;halted=False;quote_failed=not bool(alpaca_credentials())
        try:
            benchmark=frame('SPY','1d' if interval_minutes==1 else '5d',f'{interval_minutes}m',require_volume=False)
        except Exception:
            benchmark=None
            st.warning('נתוני SPY חסרים: רכיב החוזק היחסי לא יחושב, ושאר המשקלים ינורמלו.')
        progress=st.progress(0);status=st.empty();live=st.empty()
        live.caption('ממתין למועמדת הראשונה...')
        with ThreadPoolExecutor(max_workers=4) as pool:
            for start in range(0,len(ts),20):
                batch=ts[start:start+20]
                futures={pool.submit(scan_prebreakout,t,lo,hi,cap*1e6,target,caps[t],pre_gap/100,pre_min,pre_vwap,interval_minutes,benchmark):t for t in batch}
                batch_rows=[]
                for future in as_completed(futures):
                    t=futures[future]; found,err,chart=future.result()
                    fstate,freason=financial_gate(t,finance_snapshot,veto)
                    for candidate in found:candidate.update({'מצב פיננסי':'עבר' if fstate=='pass' else 'חסר/ישן','סיבה פיננסית':freason})
                    rows.extend(found);batch_rows.extend(found)
                    if found and chart is not None:charts[t]=chart
                    if err:errors.append((t,err))
                    done+=1;progress.progress(done/len(ts))
                    status.write(f'נבדקו {done}/{len(ts)} | מועמדות: {len(rows)} | חסרים/שגיאות: {len(errors)}')
                    if found or (rows and done%10==0):
                        visible=watch_rank(rows)
                        if not visible.empty:
                            live.dataframe(watch_table(visible.head(6)),hide_index=True,use_container_width=True)
                        else:live.info('אין מועמדות עם נתון שגילו עד 30 דקות.')
                if batch_rows and not quote_failed:
                    quote_err=add_quotes(batch_rows,alpaca_feed)
                    if quote_err:
                        st.warning(quote_err+'; הסריקה הטכנית ממשיכה ללא ספראד.')
                        quote_failed=True
                    visible=watch_rank(rows)
                    if not visible.empty:live.dataframe(watch_table(visible.head(6)),hide_index=True,use_container_width=True)
                # Avoid repeatedly hammering a provider that explicitly refuses requests.
                denied=sum(any(x in err.lower() for x in ('401','403','429','rate limit','too many requests','forbidden')) for _,err in errors)
                if denied>=8:
                    halted=True;st.warning('הסריקה הופסקה בעקבות חסימת ספק הנתונים. מוצגות תוצאות חלקיות.');break
        live.empty()
        st.session_state['pre_result']=(key,rows,errors,done,len(ts),halted,datetime.now(IL).strftime('%d/%m %H:%M'),charts)
    result=st.session_state.get('pre_result')
    if result is None or result[0]!=key:return
    _,rows,errors,done,total,halted,stamp,charts=result
    finance=load_financial()
    rows=[r for r in rows if (state:=financial_gate(r['Symbol'],finance,veto)[0])=='pass' or (state=='unknown' and pre_allow_unknown)]
    for r in rows:
        state,reason=financial_gate(r['Symbol'],finance,veto)
        r.update({'מצב פיננסי':'עבר' if state=='pass' else 'חסר/ישן','סיבה פיננסית':reason})
    df=watch_rank(rows)
    st.write(f'סריקה {stamp} | נבדקו {done}/{total} | שגיאות/חסרים {len(errors)}'+(' | חלקית' if halted else ''))
    if df.empty:
        st.info('אין כרגע מועמדות שעומדות בכל ספי הסינון ונשארו בתוקף. ייתכן שנתוני המקור התיישנו או שאין מספיק נרות.')
    else:
        st.subheader('6 המועמדות המובילות')
        top=df.head(6)
        st.dataframe(watch_table(top),hide_index=True,use_container_width=True)
        st.caption('העתק את הסימולים ופתח בבנק הפועלים. השמות מסודרים לפי הציון המשוקלל, ואחריו מרחק מההתנגדות, מספר נגיעות וגיל הנתון.')
        st.code(' '.join(top.Symbol),language=None)
        selected=st.selectbox('בחר מניה להצגת הגרף ופירוט',df.Symbol.tolist(),key='pre_pick_v15')
        row=df[df.Symbol==selected].iloc[0]
        st.write(f'{selected} | התנגדות משוערת: ${row["התנגדות $"]:.2f} | מחיר נתון אחרון: ${row["מחיר אחרון $"]:.2f} | נתון מלפני {row["גיל בדקות"]:.1f} דקות')
        st.write(row['פירוט מורחב'])
        if row.get('מצב פיננסי')=='חסר/ישן':st.warning('אין דוח פיננסי תקף: '+str(row.get('סיבה פיננסית','')))
        else:st.caption('בדיקה פיננסית: עבר')
        st.caption(f'ציון מורחב {row["ציון"]}/100 | כיסוי משקלים {row["כיסוי מורחב"]}/100 | ציון ארבעת המדדים הקודם {row["ציון בסיסי"]}/100')
        if pd.notna(row.get('התנגדות הבאה $')):st.caption(f'התנגדות נוספת שנצפתה היום: {row["התנגדות הבאה $"]:.2f}$ | מרווח בין הרמות: {row["מרווח עד התנגדות הבאה בסנט"]:.1f} סנט')
        draw_prebreakout_chart(charts.get(selected),row)
        from news_lab import render_symbol_news
        render_symbol_news(selected,charts.get(selected),row['זמן נתון ISO'],int(row['נר בדקות']))
        if pd.notna(row.get(QUOTE_COL)):
            st.write(f'Alpaca: BID {row["Alpaca BID $"]:.4f} | ASK {row["Alpaca ASK $"]:.4f} | ספראד {row[QUOTE_COL]:.2f} סנט | {row["זמן ספראד בישראל"]} | {row["מקור ספראד"]} | גיל {row[QUOTE_AGE_COL]:.2f} דק׳')
        else:st.caption('אין ספראד תקין מ-Alpaca עבור המניה. אין השפעה על הציון.')
        st.caption('נגיעה אחת היא שיא מקומי, לא התנגדות שנבחנה מספר פעמים. נפח, RSI, EMA20, VWAP וספראד אינם חלק מציון המחיר. ציטוט Alpaca ישן מסומן לפי גיל הנתון (מעל דקה ב-IEX/SIP או מעל 20 דקות ב-SIP מעוכב).')
        st.caption('בצילום מהבנק רצוי לכלול שעה, סימול, גרף, מחיר עדכני, נפח, ביקוש והיצע. אין צורך לחשוף יתרות או פרטי חשבון.')
        with st.expander(f'כל {len(df)} המועמדות עם נתון בתוקף'):
            st.dataframe(df.drop(columns=['זמן נתון ISO','זמן ספראד ISO']),hide_index=True,use_container_width=True)
        st.download_button('ייצוא מועמדות CSV',df.drop(columns=['זמן נתון ISO','זמן ספראד ISO']).to_csv(index=False).encode('utf-8-sig'),'prebreakout.csv',key='pre_export')
    if errors:
        with st.expander('נתונים חסרים ושגיאות'):
            st.dataframe(pd.DataFrame(errors,columns=['Symbol','סיבה']),hide_index=True,use_container_width=True)
    st.caption('ציון מחיר משוקלל מ-0 עד 100: ככל שהציון גבוה, ההתאמה לתבנית גבוהה יותר. זו אינה הסתברות לפריצה או רווח. אין דרישה שכל מדד יתקיים; ציון מינימלי אופציונלי בלבד. היעד הוא חישוב מחיר נתון + יעד שהוגדר, לא תחזית.')

app_mode=st.radio('בחר מחולל',['סריקה חיה (טכנית)','חדשות + התנגדות','מעבדה היסטורית'],horizontal=True,key='app_mode_v14')
if app_mode=='חדשות + התנגדות':
    from news_lab import render_news
    render_news(get_candidates,frame,financial_gate,load_financial,add_quotes,FEED_LABELS)
    st.stop()
elif app_mode=='מעבדה היסטורית':
    from history_lab import render_history
    render_history(get_candidates)
    st.stop()

with st.expander('⚙️ הגדרות הסריקה',expanded=False):
    lo=st.number_input('מחיר מינימלי',value=3.0,min_value=.01)
    hi=st.number_input('מחיר מרבי',value=20.0,min_value=.01)
    mode=st.radio('מצב סריקה',[PRE_MODE,'חכמה לפי השעה','כל האסטרטגיות','בחירה ידנית'])
    cap=st.number_input('שווי שוק מינימלי במיליוני דולר (0 = ללא מגבלה)',min_value=0,value=0 if mode==PRE_MODE else 500,key='cap_pre' if mode==PRE_MODE else 'cap_legacy')
    target=st.number_input('יעד בדולרים למניה',value=.20,min_value=.01)
    pre_vwap=st.radio('מיקום ביחס ל-VWAP',['שניהם','מתחת VWAP','מעל VWAP'],disabled=mode!=PRE_MODE)
    alpaca_feed=st.selectbox('Alpaca: מקור הספראד',list(FEED_LABELS),format_func=lambda k:FEED_LABELS[k],disabled=mode!=PRE_MODE)
    pre_gap=st.number_input('לפני פריצה: מרחק מרבי מהתנגדות בסנטים',min_value=1,max_value=50,value=10,disabled=mode!=PRE_MODE)
    pre_min=st.slider('לפני פריצה: ציון מינימלי להצגה (0 = ללא פסילה לפי ציון)',min_value=0,max_value=100,value=0,step=5,disabled=mode!=PRE_MODE,key='pre_score_min_v15')
    manual=st.multiselect('אסטרטגיות לבחירה ידנית',NAMES,default=NAMES,disabled=mode!='בחירה ידנית')
    news=st.text_area('סימולים עם הודעה חיובית שאימתת היום','')
    veto_text=st.text_area('פסילה ידנית: סימולים עם הודעה שלילית שאימתת','')
    pre_allow_unknown=st.checkbox('כלול בסריקה הטכנית גם מניות ללא דוח פיננסי תקף (מסומנות באזהרה)',value=False,key='pre_allow_unknown_v18',disabled=mode!=PRE_MODE)
    force_fin=st.checkbox('רענון דוחות מלא (גם אם טרם עבר שבוע)',value=False)
    retry_unknown=st.checkbox('נסה שוב דוחות חסרים שנבדקו ב-24 השעות האחרונות',value=False)
    saved=st.file_uploader('גיבוי רשימת סינון קודמת (CSV)',type=['csv'])
    auto=st.checkbox('רענון אוטומטי כל 5 דקות (כאשר האפליקציה פתוחה)',value=False)
st.caption('גרסה 21 | קריאה אוטומטית של מפתחות Alpaca מקובץ .env מקומי | השלמת EBITDA מדוח 12 חודשים או מסעיפים תקפים ברבעונים | סינון מניות בכורה וניירות שאינם רגילים | בדיקת חדשות גם לפני הפתיחה | ציון חדשות עצמאי + שבעה מדדי מחיר + גרף התנגדות ומחזורים | נרות דקה עד 17:30, אחר כך 5 דקות | פסילות פיננסיות ידועות מוחרגות; דוחות חסרים לפי בחירה | הציון הוא דירוג תבנית, לא הסתברות לפריצה.')
st.caption('סינון מקדים: מעבר אוטומטי בין TradingView, Yahoo Finance ו-Nasdaq לפי זמינות. רק מועמדות מתאימות נבדקות בנרות. התוצאות מופיעות תוך כדי סריקה.')
@st.fragment(run_every=300 if auto else None)
def panel():
    now=datetime.now(ZoneInfo('America/New_York'))
    chosen=[PRE_MODE] if mode==PRE_MODE else (smart_choices(now) if mode=='חכמה לפי השעה' else (NAMES if mode=='כל האסטרטגיות' else manual))
    st.caption('מצב: '+mode+' | ניו יורק: '+now.strftime('%H:%M')+' | ישראל: '+now.astimezone(ZoneInfo('Asia/Jerusalem')).strftime('%H:%M'))
    st.write('אסטרטגיות פעילות: '+(' · '.join(chosen) if chosen else 'אין בחלון הזמן הנוכחי'))
    if mode=='חכמה לפי השעה' and not chosen:
        st.info('מחוץ לחלונות הסריקה. אפשר לבחור מצב ידני בהגדרות. חגים וימי מסחר מקוצרים אינם מזוהים אוטומטית.')
    veto=set(veto_text.upper().replace(',',' ').split())
    st.caption('עדכון פיננסי נפרד: דוחות נשמרים 7 ימים, כותרות 24 שעות. מומלץ להפעיל עדכון פעם ביום לכותרות ולמועמדות חדשות. אין בדיקת חדשות מקיפה; כותרת חשודה היא פסילה זהירה בלבד.')
    updating=st.button('עדכון נתונים פיננסיים',use_container_width=True)
    if updating:
        if lo>hi:
            st.error('מחיר מינימלי גבוה ממחיר מרבי');return
        try:
            with st.spinner('מאתר חברות לפי מחיר ושווי שוק...'):
                update_caps,source=get_candidates(lo,hi,cap*1e6,saved)
            st.caption(f'מקור הרשימה: {source} | {len(update_caps)} מועמדות')
            if update_caps:
                download_universe(update_caps,lo,hi,'financial_universe_download')
                financial_update(update_caps,force_fin,retry_unknown)
            else:st.info('לא התקבלו מועמדות לעדכון פיננסי.')
            st.session_state.pop('result',None)
        except Exception as ex:
            st.error('לא ניתן להתחיל עדכון: '+str(ex))
    finance=load_financial()
    known=st.session_state.get('universe_backup',{}) if st.session_state.get('universe_key')==(lo,hi,cap) else {}
    if known:
        eligible,audit=financial_summary(known,finance,veto,pre_allow_unknown and mode==PRE_MODE)
        st.write(f'בריאות פיננסית: {sum(x["מצב"]=="עבר" for x in audit)} עברו | {sum(x["מצב"]=="נפסל" for x in audit)} נפסלו | {sum(x["מצב"]=="חסר/ישן" for x in audit)} ללא בדיקה תקפה')
        st.caption(f'{len(eligible)} מניות ייכללו בסריקה לפי ההגדרה. לא מחושב ציון פיננסי מתוך נתונים חסרים.')
        with st.expander('פירוט הבדיקה הפיננסית (לא איתותי מסחר)'):
            st.dataframe(pd.DataFrame(audit),hide_index=True,use_container_width=True)
    elif not finance['financial']:
        st.info('הפעלה ראשונה: לחץ על עדכון נתונים פיננסיים לפני סריקה.')
    with st.expander('בדיקת דוחות למניה בודדת — אבחון מקור הנתונים'):
        st.caption('בודק את דוחות Yahoo, גם מחוץ למסחר. אם EBITDA חסר, נבדק גם דוח 12 חודשים או חישוב מסעיפים תואמים. הבדיקה אינה משנה את הדוחות השמורים אלא אם בחרת לשמור.')
        probe_symbol=st.text_input('סימול לבדיקה',value='HBAN',key='financial_probe_v20')
        if st.button('בדוק דוחות למניה',key='probe_fin_v20',use_container_width=True):
            probe=ordinary_symbol(probe_symbol)
            if not probe:st.error('הזן סימול מניה תקין.')
            else:
                with st.spinner(f'בודק דוחות עבור {probe}...'):
                    st.session_state['probe_result_v20']=(probe,financial_fetch(probe,diagnostic=True))
        if 'probe_result_v20' in st.session_state:
            probe,result=st.session_state['probe_result_v20']
            st.write(f'תוצאת בדיקה: {probe} | '+{'pass':'עבר','fail':'נפסל לפי הכללים','unknown':'אין בדיקה פיננסית מלאה'}.get(result['status'],'לא ידוע'))
            for reason in result.get('reasons',[]):st.write(reason)
            if result.get('details'):st.dataframe(pd.DataFrame(result['details']),hide_index=True,use_container_width=True)
            if result.get('source_failure'):st.warning('לא ניתן להסיק מהכשל שמצבה הפיננסי של החברה רע. ייתכנו הגבלת בקשות או נתונים חסרים במקור.')
            if result.get('metrics'):
                st.write('סעיפים שהתקבלו בדוחות')
                if result['metrics'].get('ebitda_source'):st.info('מקור EBITDA: '+result['metrics']['ebitda_source'])
                labels={'equity':'הון עצמי','revenue':'הכנסות ב-12 חודשים','net_income':'רווח נקי ב-12 חודשים','debt':'חוב כולל','cash':'מזומן והשקעות קצרות','ebitda':'EBITDA ב-12 חודשים','revenue_growth':'שינוי הכנסות שנתי','fcf':'תזרים חופשי רבעוני','share_growth':'שינוי במספר מניות'}
                rows=[]
                for k,label in labels.items():
                    v=result['metrics'].get(k)
                    display=('חסר' if v is None else (', '.join(f'{x:,.0f}' for x in v) if isinstance(v,list) else (f'{v:.1%}' if k.endswith('_growth') else f'{v:,.0f}')))
                    rows.append({'סעיף':label,'ערך בדוח':display})
                st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)
            if result['status'] in ('pass','fail') and not result.get('source_failure'):
                if st.button('שמור את תוצאת הבדיקה הפיננסית למניה',key='save_fin_probe_v20',use_container_width=True):
                    data=load_financial()
                    data['financial'][probe]={**result,'calc_version':20}
                    save_financial(data)
                    st.success(f'תוצאת {probe} נשמרה במטמון המקומי. הסיכום יתעדכן ברענון הבא.')
            if result['status']=='unknown' and not result.get('source_failure'):
                st.caption('נתון שלא התקבל ממקור תקף או לא ניתן לחשב נשאר חסר; החברה לא מקבלת אישור פיננסי אוטומטי.')
    if st.button('בדיקת מקורות נתונים',use_container_width=True):
        if mode==PRE_MODE:
            q,err=alpaca_quotes(['AAL'],alpaca_feed)
            if err:st.warning(err)
            elif q.get('AAL',{}).get(QUOTE_COL) is not None:st.success('Alpaca: התקבל ציטוט AAL | ספראד '+str(q['AAL'][QUOTE_COL])+' סנט | '+q['AAL']['זמן ספראד בישראל'])
            else:st.warning('Alpaca: אין ציטוט תקין ל-AAL')
        try:
            test,src,issues=universe(lo,hi,cap*1e6);st.success(f'{src}: התקבלו {len(test)} מניות')
            for issue in issues:st.warning(issue)
        except Exception as ex:st.error(f'סינון: {ex}')
        for interval in ('5m','1m'):
            try:
                d=session(frame('AAL','1d',interval))
                if d.empty:raise ValueError('אין נרות')
                st.info(f'Yahoo AAL {interval}: {len(d)} נרות; אחרון {d.index[-1]}')
            except Exception as ex:st.error(f'Yahoo {interval}: {ex}')
    if mode==PRE_MODE:
        prebreakout_panel(now,veto,updating)
        return
    if st.button('סרוק את כל המניות',type='primary',use_container_width=True,disabled=not chosen) or (auto and bool(chosen) and not updating):
        if lo>hi or not chosen:st.warning('בדוק את ההגדרות');return
        try:
            with st.spinner('מאתר מניות לפי מחיר ושווי שוק ממקורות זמינים...'):
                caps,source=get_candidates(lo,hi,cap*1e6,saved)
            st.caption(f'מקור סינון מקדים: {source} | מחירים ושווי שוק עשויים להיות מעוכבים')
            ts=list(caps)
        except Exception as ex:
            st.session_state.pop('result',None)
            st.error(str(ex));return
        download_universe(caps,lo,hi,'universe_download')
        st.write(f'עברו סינון מקדים: {len(ts):,} מניות')
        if not ts:st.info('לא התקבלו מניות מתאימות מהסורק');return
        finance=load_financial()
        caps,audit=financial_summary(caps,finance,veto)
        ts=list(caps)
        st.write(f'סינון פיננסי: {len(ts)} עברו | {sum(x["מצב"]=="נפסל" for x in audit)} נפסלו | {sum(x["מצב"]=="חסר/ישן" for x in audit)} חסרים/ישנים')
        if not ts:
            st.session_state.pop('result',None)
            st.warning('אין מניות עם אישור פיננסי תקף. לחץ על עדכון נתונים פיננסיים.');return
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
        results,errors,n,stamp=st.session_state['result']
        finance=load_financial()
        results=[r for r in results if financial_gate(r['Symbol'],finance,veto)[0]=='pass']
        st.write(f'בדיקה: {stamp} | סימולים שנבדקו: {n} | איתותים מלאים: {sum(x["ציון"]==100 for x in results)} | התאמות חלקיות: {sum(x["ציון"]<100 for x in results)} | חסרים/שגיאות: {len(errors)}')
        if results:
            df=ranked(results);st.dataframe(colored(df[COLS]),use_container_width=True,hide_index=True);
            with st.expander('פירוט מלא של האיתותים'): st.dataframe(df,use_container_width=True,hide_index=True)
            candidates=list(dict.fromkeys(df.loc[df['ציון']>=75,'Symbol']))[:20]
            if candidates:
                selected=st.selectbox('בדיקה ממוקדת בנרות דקה',candidates)
                if st.button('בדוק מניה בנרות דקה'):
                    if financial_gate(selected,load_financial(),veto)[0]!='pass':
                        st.warning('בדיקה פיננסית לא תקפה או שהמניה נפסלה');return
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




