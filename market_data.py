"""Read-only data adapters. Never place orders."""
import os,re
import pandas as pd
from zoneinfo import ZoneInfo
NY=ZoneInfo('America/New_York')
IL=ZoneInfo('Asia/Jerusalem')

def creds():
    key=next((os.getenv(k) for k in ('APCA_API_KEY_ID','ALPACA_API_KEY_ID','ALPACA_KEY_ID','ALPACA_API_KEY','APCA-API-KEY-ID') if os.getenv(k)),None)
    sec=next((os.getenv(k) for k in ('APCA_API_SECRET_KEY','ALPACA_API_SECRET_KEY','ALPACA_SECRET_KEY','ALPACA_API_SECRET','APCA-API-SECRET-KEY') if os.getenv(k)),None)
    return {'APCA-API-KEY-ID':key,'APCA-API-SECRET-KEY':sec} if key and sec else None

def utc(t):return pd.Timestamp(t).tz_convert('UTC').isoformat()

def get_pages(path,params,key,pages=15):
    import requests
    h=creds()
    if not h:raise RuntimeError('חסרים מפתחות Alpaca בשרת')
    out=[]
    for _ in range(pages):
        r=requests.get('https://data.alpaca.markets'+path,params=params,headers=h,timeout=15)
        if not r.ok:raise RuntimeError(f'Alpaca HTTP {r.status_code}')
        j=r.json()
        v=j.get(key,[])
        if isinstance(v,dict):raise ValueError('פורמט נתונים לא צפוי')
        out.extend(v or [])
        token=j.get('next_page_token')
        if not token:return out,False
        params={**params,'page_token':token}
    return out,True

def bars(symbol,start,end,source='auto',feed='sip'):
    errors=[]
    if source!='yahoo' and creds():
        try:
            data,truncated=get_pages('/v2/stocks/'+symbol.replace('-','.')+'/bars',
                {'timeframe':'5Min','start':utc(start),'end':utc(end),'feed':feed,'adjustment':'raw','limit':10000},'bars')
            if truncated:raise RuntimeError('נתונים חלקיים: מגבלת עמודים')
            if not data:raise RuntimeError('אין נרות')
            d=pd.DataFrame(data).rename(columns={'o':'Open','h':'High','l':'Low','c':'Close','v':'Volume'})
            d.index=pd.to_datetime(d.pop('t'),utc=True).dt.tz_convert(NY)
            return clean(d),f'Alpaca {feed}',None
        except Exception as e:errors.append(str(e)[:150])
    elif source=='alpaca':errors.append('חסרים מפתחות Alpaca')
    if source=='alpaca':return pd.DataFrame(),'Alpaca','; '.join(errors)
    try:
        import yfinance as yf
        d=yf.Ticker(symbol).history(start=start,end=end,interval='5m',auto_adjust=False,prepost=False,timeout=15)
        if d.empty:raise RuntimeError('אין נרות Yahoo')
        return clean(d),'Yahoo Finance','; '.join(errors) or None
    except Exception as e:return pd.DataFrame(),'Yahoo Finance','; '.join(errors+[str(e)[:150]])

def clean(d):
    if d.index.tz is None:raise ValueError('חסר אזור זמן')
    d=d.tz_convert(NY).sort_index()
    return d.loc[~d.index.duplicated(keep='last')].between_time('09:30','15:55').dropna(subset=['Open','High','Low','Close'])

POS=re.compile(r'\b(beat[s]? (?:analyst |wall street |earnings |revenue )?(?:estimates|expectations)|rais(?:es|ed|ing) (?:its |full.year )?(?:guidance|forecast|outlook)|fda approv(?:al|es|ed)|wins? (?:a |new |major )?contract|awarded (?:a |new )?contract|positive (?:phase|trial|results)|record (?:revenue|earnings)|upgrade[ds]? (?:to|by)|acquisition agreement|buyout offer)\b',re.I)
NEG=re.compile(r'\b(bankruptcy|chapter 11|going concern|delist(?:ing|ed)?|public offering|direct offering|dilution|miss(?:es|ed) (?:estimates|expectations)|cut[s]? (?:guidance|forecast|outlook)|lower[s]? (?:guidance|forecast|outlook)|fda reject(?:s|ion)|fraud|investigation|reverse stock split)\b',re.I)
# Rule-based estimates; headlines are not a substitute for financial statements.
NEWS_WEIGHTS={'משמעות כלכלית':35,'הפתעה חיובית':25,'טריות':20,'מקור הידיעה':10,'תגובת מחיר':10}
_MATERIAL=[
    (35,r'\b(?:fda approv(?:al|es|ed)|regulatory approval)\b','אישור רגולטורי אפשרי'),
    (32,r'\b(?:rais(?:es|ed|ing) (?:its |full.year )?(?:guidance|forecast|outlook))\b','העלאת תחזית'),
    (28,r'\b(?:positive (?:phase|trial|results)|buyout offer)\b','תוצאות ניסוי או הצעת רכישה'),
    (26,r'\b(?:beat[s]? (?:analyst |wall street |earnings |revenue )?(?:estimates|expectations))\b','הכאה של ציפיות'),
    (23,r'\b(?:acquisition agreement|wins? (?:a |new |major )?contract|awarded (?:a |new )?contract)\b','הסכם/חוזה, השפעה כספית לא אומתה'),
    (20,r'\brecord (?:revenue|earnings)\b','שיא בהכנסות או ברווח'),
    (13,r'\bupgrade[ds]? (?:to|by)\b','שדרוג המלצה, לא בהכרח שינוי בפעילות'),
]
def news_label(title,summary=''):
    t=title+' '+summary
    p=bool(POS.search(t));n=bool(NEG.search(t))
    return 'מעורבת / סיכון' if n and p else 'סיכון אפשרי' if n else 'חיובית אפשרית' if p else 'לא מסווגת'

def alpaca_news(start,end,symbols=None,pages=12):
    p={'start':utc(start),'end':utc(end),'sort':'desc','limit':50,'include_content':'false'}
    if symbols:p['symbols']=','.join(s.replace('-','.') for s in symbols)
    data,truncated=get_pages('/v1beta1/news',p,'news',pages)
    out=[]
    for a in data:
        try:
            created=pd.Timestamp(a['created_at']).tz_convert(NY)
            updated=pd.Timestamp(a.get('updated_at') or a['created_at']).tz_convert(NY)
            available=max(created,updated)
            if not pd.Timestamp(start)<=available<=pd.Timestamp(end):continue
            title=str(a.get('headline') or '')
            out.append(dict(title=title,available=available,created=created,url=a.get('url') or '',symbols=[s.replace('.','-') for s in a.get('symbols',[])],label=news_label(title,str(a.get('summary') or '')),source='Alpaca',publisher=str(a.get('source') or ''),summary=str(a.get('summary') or ''),id=str(a.get('id',''))))
        except (ValueError,TypeError,KeyError):continue
    return out,truncated

def yahoo_news(symbol,start,end):
    import yfinance as yf
    result=[]
    for a in yf.Ticker(symbol).get_news(count=20):
        c=a.get('content') or a
        raw=c.get('pubDate') or c.get('providerPublishTime')
        if raw is None:continue
        try:
            t=pd.to_datetime(raw,unit='s',utc=True) if isinstance(raw,(int,float)) else pd.to_datetime(raw,utc=True)
            t=t.tz_convert(NY)
        except (ValueError,TypeError):continue
        if not pd.Timestamp(start)<=t<=pd.Timestamp(end):continue
        title=str(c.get('title') or '')
        provider=c.get('provider') or {}
        publisher=str((provider.get('displayName') if isinstance(provider,dict) else provider) or c.get('publisher') or '')
        url=(c.get('canonicalUrl') or {}).get('url') or (c.get('clickThroughUrl') or {}).get('url') or c.get('link') or ''
        result.append(dict(title=title,available=t,created=t,url=url,symbols=[symbol],label=news_label(title,str(c.get('summary') or '')),source='Yahoo Finance',publisher=publisher,summary=str(c.get('summary') or ''),id=str(c.get('id',''))))
    return result

def quotes(symbol,start,end,feed='sip'):
    q,truncated=get_pages('/v2/stocks/'+symbol.replace('-','.')+'/quotes',
        {'start':utc(start),'end':utc(end),'feed':feed,'limit':10000},'quotes',3)
    if not q:return pd.DataFrame(),truncated
    d=pd.DataFrame(q)
    d['זמן']=pd.to_datetime(d['t'],utc=True).dt.tz_convert(IL)
    d=d[(d.bp>0)&(d.ap>=d.bp)].copy()
    d['ספראד בסנט']=((d.ap-d.bp)*100).round(2)
    return d[['זמן','bp','ap','bs','as','ספראד בסנט']].sort_values('זמן'),truncated

def news_reaction(article,d,price_asof,interval_minutes=5):
    """Observed intraday return after publication, using only bars known at the signal."""
    if d is None or d.empty or price_asof is None or d.index.tz is None:return None
    t=pd.Timestamp(article['available']).tz_convert(NY)
    cutoff=pd.Timestamp(price_asof).tz_convert(NY)
    if t.date()!=cutoff.date():return None
    delta=pd.Timedelta(minutes=interval_minutes)
    x=d.sort_index().tz_convert(NY)
    x=x[(x.index.date==t.date())&(x.index+delta<=cutoff)].dropna(subset=['Close'])
    before=x[x.index+delta<=t]
    after=x[x.index>=t]
    # A complete post-release bar and a nearby observed pre-event close are required.
    if before.empty or after.empty or t-(before.index[-1]+delta)>delta:return None
    p=float(before.Close.iloc[-1]);q=float(after.Close.iloc[-1])
    if p<=0:return None
    return (q/p-1)*100

def score_news(article,now,d=None,price_asof=None,interval_minutes=5):
    """Supported points out of 100. Unknown evidence is not fabricated or imputed."""
    title=str(article.get('title') or '')
    summary=str(article.get('summary') or '')
    txt=title+' '+summary
    pub=str(article.get('publisher') or '').strip()
    available=pd.Timestamp(article['available'])
    created=pd.Timestamp(article.get('created',available))
    now=pd.Timestamp(now)
    age=max(0,(now-created).total_seconds()/3600)
    points={k:None for k in NEWS_WEIGHTS}
    reasons={k:'אין ראיה מספקת' for k in NEWS_WEIGHTS}
    label=article.get('label') or news_label(title,summary)
    if label!='חיובית אפשרית' or available>now or created>now:
        return {'ציון חדשות':None,'כיסוי ניקוד חדשות':0,'טווח ניקוד אפשרי':'—','מפרסם':pub or 'לא ידוע','תגובת מחיר מאז ידיעה %':None,
                **{f'חדשות — {k} /{w}':None for k,w in NEWS_WEIGHTS.items()},'פירוט ניקוד חדשות':'לא חושב ניקוד חיובי — הידיעה אינה חיובית בסיווג או טרם הייתה זמינה'}
    # Materiality based on event family, not estimated actual dollar effect.
    for value,pattern,why in _MATERIAL:
        if re.search(pattern,txt,re.I):
            points['משמעות כלכלית']=value;reasons['משמעות כלכלית']=why+' (הערכה לפי טקסט)';break
    # Do not assume an announcement was unexpected. Score only an explicit benchmark.
    if re.search(r'\b(?:beat[s]? (?:analyst |wall street |earnings |revenue )?(?:estimates|expectations)|above (?:analyst |wall street )?(?:estimates|expectations)|exceed(?:s|ed) (?:analyst |wall street )?(?:estimates|expectations))\b',txt,re.I):
        points['הפתעה חיובית']=25;reasons['הפתעה חיובית']='הטקסט מציין ביצועים מעל ציפיות; גודל ההפתעה לא אומת'
    elif re.search(r'\brais(?:es|ed|ing) (?:its |full.year )?(?:guidance|forecast|outlook)\b',txt,re.I):
        points['הפתעה חיובית']=16;reasons['הפתעה חיובית']='עלייה לעומת תחזית קודמת; לא ביחס לקונצנזוס מאומת'
    # Original publication time, not an updated headline timestamp.
    points['טריות']=round(20*max(0,1-age/24),1)
    reasons['טריות']=f'{age:.1f} שעות מהפרסום המקורי; דעיכה עד 24 שעות'
    # Original publisher, not the news aggregator. Unknown publishers stay unknown.
    name=re.sub(r'[^a-z0-9]','',pub.lower())
    independent={'reuters','bloomberg','bloombergnews','associatedpress','apnews','financialtimes','thewallstreetjournal','wallstreetjournal','cnbc','marketwatch','barrons'}
    issuer={'businesswire','prnewswire','globenewswire','accesswire','newsfilecorp'}
    if name in independent:
        points['מקור הידיעה']=9;reasons['מקור הידיעה']='מפרסם חדשות מזוהה; לא אימות עצמאי של הכתבה'
    elif name in issuer:
        points['מקור הידיעה']=5;reasons['מקור הידיעה']='הפצת הודעת חברה; מידע חד-צדדי אפשרי'
    else:
        from urllib.parse import urlparse
        host=(urlparse(str(article.get('url') or '')).hostname or '').lower()
        if host=='sec.gov' or host.endswith('.sec.gov'):
            points['מקור הידיעה']=10;reasons['מקור הידיעה']='קישור לדיווח SEC; לא אישור לתוכן חיובי'
    reaction=news_reaction(article,d,min(pd.Timestamp(price_asof),now) if price_asof is not None else None,interval_minutes)
    if reaction is not None:
        points['תגובת מחיר']=round(10*max(0,min(1,reaction/2)),1)
        reasons['תגובת מחיר']=f'{reaction:+.2f}% בין נר לפני הידיעה לנר זמין אחריה; לא הוכחת סיבתיות'
    coverage=sum(NEWS_WEIGHTS[k] for k,v in points.items() if v is not None)
    observed=round(sum(v for v in points.values() if v is not None),1)
    # Missing is displayed separately. Score is evidence points, not extrapolated to 100.
    score=round(observed) if coverage>=55 else None
    return {'ציון חדשות':score,'כיסוי ניקוד חדשות':coverage,'טווח ניקוד אפשרי':f'{observed:.0f}–{observed+100-coverage:.0f}' if coverage else '—',
            'מפרסם':pub or 'לא ידוע','תגובת מחיר מאז ידיעה %':round(reaction,2) if reaction is not None else None,
            **{f'חדשות — {k} /{w}':points[k] for k,w in NEWS_WEIGHTS.items()},
            'פירוט ניקוד חדשות':' | '.join(f'{k}: {points[k] if points[k] is not None else "חסר"}/{w} — {reasons[k]}' for k,w in NEWS_WEIGHTS.items())}

def evaluate_news(articles,now,d=None,price_asof=None,interval_minutes=5,positive_only=True,max_hours=24):
    """Pick the best-supported eligible article, not just the most recent headline."""
    now=pd.Timestamp(now)
    visible=[a for a in articles if pd.Timestamp(a['available'])<=now
             and pd.Timedelta(0)<=now-pd.Timestamp(a.get('created',a['available']))<=pd.Timedelta(hours=max_hours)]
    risks=[a['title'] for a in visible if a['label'] in ('סיכון אפשרי','מעורבת / סיכון')]
    if positive_only:visible=[a for a in visible if a['label']=='חיובית אפשרית']
    if not visible:return None,None,risks
    evaluated=[(a,score_news(a,now,d,price_asof,interval_minutes)) for a in visible]
    # If no supported positive score, retain the most recent eligible article.
    best=max(evaluated,key=lambda x:(x[1]['ציון חדשות'] if x[1]['ציון חדשות'] is not None else -1,x[1]['כיסוי ניקוד חדשות'],pd.Timestamp(x[0]['available'])))
    return best[0],best[1],risks
