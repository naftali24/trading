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
            out.append(dict(title=title,available=available,created=created,url=a.get('url') or '',symbols=[s.replace('.','-') for s in a.get('symbols',[])],label=news_label(title,str(a.get('summary') or '')),source='Alpaca',id=str(a.get('id',''))))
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
        url=(c.get('canonicalUrl') or {}).get('url') or (c.get('clickThroughUrl') or {}).get('url') or c.get('link') or ''
        result.append(dict(title=title,available=t,created=t,url=url,symbols=[symbol],label=news_label(title,str(c.get('summary') or '')),source='Yahoo Finance',id=str(c.get('id',''))))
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
