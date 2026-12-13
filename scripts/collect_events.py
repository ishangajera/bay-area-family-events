#!/usr/bin/env python3
"""Conservative event collector: publishes only explicit Event JSON-LD or RSS event items.
It does not invent dates/locations and deliberately skips ambiguous page content."""
import json, re, hashlib, html
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
ROOT=Path(__file__).resolve().parents[1]
HEADERS={"User-Agent":"BayAreaFamilyEventsBot/1.0 (+https://github.com/ishangajera/bay-area-family-events; public event discovery)"}
def clean(v):
    if isinstance(v,list): return ", ".join(clean(x) for x in v if x)
    if isinstance(v,dict): return clean(v.get("name") or v.get("streetAddress") or "")
    return re.sub(r"\s+"," ",html.unescape(str(v or ""))).strip()
def records(obj):
    if isinstance(obj,list):
        for x in obj: yield from records(x)
    elif isinstance(obj,dict):
        typ=obj.get("@type",[])
        if isinstance(typ,str): typ=[typ]
        if any(t.lower()=="event" for t in typ): yield obj
        for k,v in obj.items():
            if k in ("@graph","itemListElement"): yield from records(v)
def parse_jsonld(soup,source):
    out=[]
    for tag in soup.select('script[type="application/ld+json"]'):
        try: data=json.loads(tag.string or tag.get_text())
        except Exception: continue
        for x in records(data):
            start=x.get("startDate")
            if not start: continue
            loc=x.get("location") or {}
            addr=loc.get("address") or {}
            geo=loc.get("geo") or {}
            if isinstance(addr,str): city=addr; venue=clean(loc.get("name"))
            else: city=clean(addr.get("addressLocality")); venue=clean(loc.get("name"))
            title=clean(x.get("name"))
            if not title: continue
            url=x.get("url") or source["url"]
            key="|".join([title,start,clean(loc.get("name"))])
            out.append({"id":hashlib.sha1(key.encode()).hexdigest()[:14],"title":title,"description":clean(x.get("description"))[:900],"start":start,"end":x.get("endDate"),"venue":venue,"city":city,"region":source.get("region","East Bay"),"lat":geo.get("latitude"),"lon":geo.get("longitude"),"category":"Other","min_age":None,"max_age":None,"price":clean((x.get("offers") or {}).get("price")),"source_name":source["name"],"source_url":url,"registration_url":(x.get("offers") or {}).get("url") if isinstance(x.get("offers"),dict) else None})
    return out

def discover_event_links(soup, base_url):
    """Find explicit event-detail links exposed by library calendars."""
    found=[]
    for a in soup.find_all("a", href=True):
        href=urljoin(base_url,a["href"])
        label=clean(a.get_text(" ",strip=True))
        path=href.lower()
        if not label or len(label)<4: continue
        if any(token in path for token in ("/v2/events/","/event/","/events/event/","/event-details/","/calendar/event/")):
            if href not in found: found.append(href)
    return found

def collect_detail_pages(source, soup, limit=100):
    """Library calendars often expose event cards whose detail pages carry Event JSON-LD."""
    out=[]
    for url in discover_event_links(soup,source["url"])[:limit]:
        try:
            page=requests.get(url,headers=HEADERS,timeout=18); page.raise_for_status()
            detail=BeautifulSoup(page.text,"html.parser")
            records_found=parse_jsonld(detail,source)
            for event in records_found:
                event["source_url"]=url
                event["registration_url"]=event.get("registration_url") or url
                out.append(event)
        except Exception:
            continue
    return out

def collect(source):
    try:
        r=requests.get(source["url"],headers=HEADERS,timeout=25); r.raise_for_status()
        soup=BeautifulSoup(r.text,"html.parser")
        events=parse_jsonld(soup,source)
        # Follow only explicitly advertised RSS/Atom links; parse item-level structured summaries conservatively.
        if not events:
            links=[urljoin(source["url"],a.get("href")) for a in soup.select('link[rel="alternate"][type*="rss"],link[rel="alternate"][type*="atom"]') if a.get("href")]
            for feed in links[:2]:
                fr=requests.get(feed,headers=HEADERS,timeout=20); fr.raise_for_status()
                fs=BeautifulSoup(fr.text,"xml")
                for item in fs.find_all(["item","entry"]):
                    title=clean(item.find("title").get_text() if item.find("title") else "")
                    date=clean(item.find("startDate").get_text() if item.find("startDate") else (item.find("pubDate").get_text() if item.find("pubDate") else ""))
                    link=item.find("link"); href=(link.get("href") if link and link.get("href") else link.get_text() if link else source["url"])
                    if title and date and re.search(r"20\d\d",date):
                        key=title+"|"+date
                        events.append({"id":hashlib.sha1(key.encode()).hexdigest()[:14],"title":title,"description":"","start":date,"end":None,"venue":"","city":"","region":source.get("region","East Bay"),"lat":None,"lon":None,"category":"Other","min_age":None,"max_age":None,"price":"","source_name":source["name"],"source_url":urljoin(source["url"],href),"registration_url":None})
        # Many library and community calendars publish event cards without JSON-LD
        # on the listing page. Follow their explicitly linked event-detail pages,
        # where dates and Event JSON-LD are more commonly available.
        if not events:
            events.extend(collect_detail_pages(source, soup, limit=100))
        return events, None
    except Exception as e: return [], str(e)[:240]
def main():
    cfg=json.loads((ROOT/"data/sources.json").read_text()); all_events=[]; status=[]
    for source in cfg["sources"]:
        if not source.get("enabled",True): continue
        found,error=collect(source); all_events.extend(found); status.append({"name":source["name"],"found":len(found),"error":error})
    unique={e["id"]:e for e in all_events}
    events=sorted(unique.values(),key=lambda e:e["start"])
    output={"generated_at":datetime.now(timezone.utc).isoformat(),"events":events,"source_status":status,"notes":"Only structured event records are included. Confirm details with organizers."}
    (ROOT/"data/events.json").write_text(json.dumps(output,indent=2,ensure_ascii=False)+"\n")
    print(json.dumps(status,indent=2)); print(f"Published {len(events)} unique event records.")
if __name__=="__main__": main()
