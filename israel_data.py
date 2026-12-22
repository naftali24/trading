"""Provider adapters; no order submission, no credentials or paid data assumptions."""
import re, math
from datetime import datetime
import requests
import pandas as pd
import yfinance as yf
from israel_engine import IL,agorot_multiplier,number

def symbol(raw):
    s=str(raw or "").strip().upper()
    if s.startswith("TASE:"):s=s[5:]
    if s.endswith(".TA"):s=s[:-3]
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,15}",s) or s.startswith("^"):return None
    return s+".TA"

def regular(desc,typ="",specs=None):
    if str(typ or "").lower() not in ("","equity","stock"):return False
    sp={str(a).lower() for a in (specs if isinstance(specs,list) else [specs])}
    if sp&{"preferred","warrant","right","unit","fund","etf","bond","etn","spac","closed_end_fund"}:return False
    return not re.search(r"\b(?:warrants?|rights?|preferred stock|preferred shares|exchange.traded fund|closed.end fund|bonds?|notes?)\b|(?:קרן סל|קרן נאמנות|כתב אופציה|אג\W?ח|תעודת סל)",str(desc or ""),re.I)

def yahoo_universe():
    query=yf.EquityQuery("and",[yf.EquityQuery("eq",["region","il"]),yf.EquityQuery("eq",["exchange","TLV"])])
    out={};offset=0;raw_count=0
    while True:
        payload=yf.screen(query,offset=offset,size=250,sortField="intradaymarketcap",sortAsc=False)
        if not isinstance(payload,dict) or "quotes" not in payload:raise RuntimeError("Yahoo לא החזיר רשימה תקינה")
        quotes=payload["quotes"];total=int(payload.get("total",offset+len(quotes)))
        if not quotes and offset<total:raise RuntimeError("Yahoo החזיר רשימה חלקית")
        for q in quotes:
            raw_count+=1;t=symbol(q.get("symbol"));name=q.get("longName") or q.get("shortName") or t
            if not t or not str(q.get("symbol","")).upper().endswith(".TA") or not regular(name,q.get("quoteType")):continue
            price=number(q.get("regularMarketPrice"));mult=agorot_multiplier(q.get("currency"))
            avg=number(q.get("averageDailyVolume3Month"))
            if avg is None:avg=number(q.get("averageDailyVolume10Day"))
            ag=price*mult if price and mult else None
            out[t]={"symbol":t,"name":str(name),"price_ag":ag,"currency":q.get("currency"),"turnover":ag*avg/100 if ag is not None and avg is not None and avg>=0 else None,"source":"Yahoo (מחיר × נפח יומי ממוצע)"}
        offset+=len(quotes)
        if offset>=total:break
    if not out:raise RuntimeError("Yahoo לא החזיר מניות תל אביב")
    return out,raw_count

def tradingview_universe():
    out={};offset=0;raw_count=0
    while True:
        payload={"filter":[{"left":"exchange","operation":"equal","right":"TASE"},{"left":"type","operation":"equal","right":"stock"}],"columns":["name","description","close","currency","average_volume_30d_calc","typespecs"],"sort":{"sortBy":"volume","sortOrder":"desc"},"range":[offset,offset+499]}
        r=requests.post("https://scanner.tradingview.com/israel/scan",json=payload,timeout=20);r.raise_for_status()
        data=r.json();rows=data["data"];total=int(data["totalCount"])
        if not rows and offset<total:raise RuntimeError("TradingView החזיר רשימה חלקית")
        for row in rows:
            raw_count+=1
            if not str(row.get("s","")).startswith("TASE:"):continue
            t,desc,price,curr,avg,spec=row["d"];t=symbol(t)
            if not t or not regular(desc,"stock",spec):continue
            p=number(price);v=number(avg);m=agorot_multiplier(curr);ag=p*m if p and m else None
            out[t]={"symbol":t,"name":str(desc or t),"price_ag":ag,"currency":None,"turnover":ag*v/100 if ag is not None and v is not None and v>=0 else None,"source":"TradingView (מחיר × נפח ממוצע 30 יום)"}
        offset+=len(rows)
        if offset>=total:break
    if not out:raise RuntimeError("TradingView לא החזיר מניות תל אביב")
    return out,raw_count

def universe():
    allrows={};messages=[]
    # Combine available lists. Yahoo identifiers preferred; fill missing liquidity from TV.
    for name,fn in (("Yahoo",yahoo_universe),("TradingView",tradingview_universe)):
        try:
            r,count=fn();messages.append(f"{name}: {len(r)} מניות מתוך {count} ניירות")
            for t,item in r.items():
                old=allrows.get(t)
                if old is None:allrows[t]=item
                elif old["turnover"] is None and item["turnover"] is not None:old.update(turnover=item["turnover"],source=item["source"])
        except Exception as ex:messages.append(f"{name}: {str(ex)[:180]}")
    if not allrows:raise RuntimeError(" | ".join(messages))
    return list(allrows.values()),messages

def csv_universe(upload):
    df=pd.read_csv(upload)
    names={str(c).strip().lower():c for c in df.columns}
    if "symbol" not in names:raise ValueError("נדרשת עמודה Symbol עם סימולי המניות בלבד")
    out={}
    for _,r in df.iterrows():
        t=symbol(r[names["symbol"]])
        if t:out[t]={"symbol":t,"name":str(r[names["name"]]) if "name" in names else t,"price_ag":None,"currency":None,"turnover":None,"source":"קובץ סימולים — הסחירות תיבדק מ-Yahoo"}
    return list(out.values())

def currency_for(ticker,known=None):
    try:
        md=ticker.get_history_metadata()
        curr=md.get("currency")
        if agorot_multiplier(curr):return curr
    except Exception:pass
    return known if agorot_multiplier(known) else None

def daily_liquidity(item):
    t=yf.Ticker(item["symbol"])
    raw=t.history(period="1mo",interval="1d",auto_adjust=False,prepost=False,timeout=12)
    if raw.empty or raw.index.tz is None:return None,"אין נתונים יומיים"
    m=agorot_multiplier(currency_for(t,item.get("currency")))
    if m is None:return None,"יחידת מחיר לא אומתה"
    dates=raw.index.tz_convert(IL).date
    prior=raw[dates<datetime.now(IL).date()].tail(20)
    vals=(prior.Close*prior.Volume*m/100)
    vals=vals[vals.map(lambda v:number(v) is not None and v>=0)]
    return (float(vals.mean()),None) if len(vals)>=5 else (None,"פחות מ-5 ימי מחזור")

def intraday(item,interval,history=False):
    t=yf.Ticker(item["symbol"])
    d=t.history(period="5d" if history else "1d",interval=f"{interval}m",auto_adjust=False,prepost=False,timeout=12)
    if d.empty:return d,None,"אין נרות"
    m=agorot_multiplier(currency_for(t,item.get("currency")))
    if m is None:return pd.DataFrame(),None,"יחידת שער לא אומתה (ILA/ILS)"
    return d,m,None

def news(symbol_):
    a=yf.Ticker(symbol_).get_news(count=10)
    if not isinstance(a,list):raise ValueError("תשובת חדשות לא תקינה")
    out=[]
    for n in a:
        c=n.get("content") or n
        title=str(c.get("title") or "")
        if not title:continue
        url=(c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url") or c.get("link")
        d=c.get("pubDate") or n.get("providerPublishTime")
        try:date=pd.Timestamp(d,unit="s",tz="UTC") if isinstance(d,(int,float)) else pd.Timestamp(d);date=date.tz_localize("UTC") if date.tzinfo is None else date;date=date.tz_convert(IL).strftime("%d/%m %H:%M")
        except Exception:date="מועד לא זמין"
        out.append({"title":title,"date":date,"url":url if isinstance(url,str) and url.startswith("https://") else None})
    return out

def financial(symbol_):
    t=yf.Ticker(symbol_)
    b=t.quarterly_balance_sheet;i=t.quarterly_income_stmt
    def value(table,names,n=1):
        if table is None or table.empty:return None,None
        x=table.copy();x.columns=pd.to_datetime(x.columns,errors="coerce",utc=True).tz_convert(None)
        x=x.loc[:,x.columns.notna()].dropna(axis=1,how="all").sort_index(axis=1,ascending=False)
        if len(x.columns)<n:return None,None
        age=(pd.Timestamp.now(tz="UTC").tz_localize(None)-x.columns[0]).days
        if not -1<=age<=180 or any(not 65<=(x.columns[j]-x.columns[j+1]).days<=120 for j in range(n-1)):return None,None
        for k in names:
            if k in x.index:
                vals=[number(v) for v in x.loc[k].iloc[:n]]
                if all(v is not None for v in vals):return sum(vals),str(x.columns[0].date())
        return None,None
    eq,d1=value(b,["StockholdersEquity","CommonStockEquity"])
    profit,d2=value(i,["NetIncome","NetIncomeCommonStockholders"],4)
    revenue,d3=value(i,["TotalRevenue"],4)
    debt,_=value(b,["TotalDebt"])
    cash,_=value(b,["CashCashEquivalentsAndShortTermInvestments","CashAndCashEquivalents"])
    return {"הון עצמי":eq,"רווח נקי 12 חודשים":profit,"הכנסות 12 חודשים":revenue,"חוב כולל":debt,"מזומן":cash,"תאריך מאזן":d1,"תאריך רווח והפסד":d2,"תאריך הכנסות":d3}
