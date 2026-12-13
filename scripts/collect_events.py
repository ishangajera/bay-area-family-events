#!/usr/bin/env python3
"""Conservative multi-format Bay Area event collector with source health reporting."""
import json, re, hashlib, html, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BayAreaFamilyEventsBot/2.0; +https://github.com/ishangajera/bay-area-family-events)"}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE_PATTERNS = [
    re.compile(r"\b20\d{2}-\d{1,2}-\d{1,2}\b"),
    re.compile(r"\b" + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+20\d{2})?\b", re.I),
    re.compile(r"\b\d{1,2}\s+" + MONTH + r"(?:\s+20\d{2})?\b", re.I),
]

def clean(v):
    if isinstance(v, list): return ", ".join(clean(x) for x in v if x)
    if isinstance(v, dict): return clean(v.get("name") or v.get("streetAddress") or "")
    return re.sub(r"\s+", " ", html.unescape(str(v or ""))).strip()

def event_records(obj):
    if isinstance(obj, list):
        for x in obj: yield from event_records(x)
    elif isinstance(obj, dict):
        typ = obj.get("@type", [])
        if isinstance(typ, str): typ = [typ]
        if any(str(t).lower() == "event" for t in typ):
            yield obj
        for value in obj.values():
            if isinstance(value, (dict, list)): yield from event_records(value)

def normalize_event(x, source, page_url):
    start = x.get("startDate") or x.get("start_date")
    title = clean(x.get("name") or x.get("title"))
    if not start or not title: return None
    # Drop stale one-time events, but keep ongoing events whose end date is still current.
    try:
        check_date = date_parser.parse(str(x.get("endDate") or start)).date()
        if check_date < datetime.now().date() - timedelta(days=2): return None
    except (ValueError, TypeError, OverflowError): return None
    loc = x.get("location") or {}
    if isinstance(loc, list): loc = loc[0] if loc else {}
    if not isinstance(loc, dict): loc = {"name": clean(loc)}
    addr = loc.get("address") or {}
    if isinstance(addr, dict): city = clean(addr.get("addressLocality") or addr.get("addressRegion")); venue = clean(loc.get("name"))
    else: city = clean(addr); venue = clean(loc.get("name"))
    geo = loc.get("geo") or {}
    offers = x.get("offers") or {}
    if isinstance(offers, list): offers = offers[0] if offers else {}
    if not isinstance(offers, dict): offers = {}
    url = urljoin(page_url, x.get("url") or page_url)
    key = "|".join([title.lower(), str(start), url])
    return {"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
        "description": clean(x.get("description"))[:900], "start": str(start), "end": x.get("endDate"),
        "venue": venue, "city": city, "region": source.get("region", "East Bay"),
        "lat": geo.get("latitude") if isinstance(geo, dict) else None,
        "lon": geo.get("longitude") if isinstance(geo, dict) else None,
        "category": "Other", "min_age": None, "max_age": None,
        "price": clean(offers.get("price")), "community": source.get("community", ""), "source_name": source["name"],
        "source_url": url, "registration_url": urljoin(page_url, offers.get("url")) if offers.get("url") else None}

def parse_jsonld(soup, source, page_url):
    out = []
    for tag in soup.select('script[type="application/ld+json"]'):
        try: data = json.loads(tag.string or tag.get_text())
        except Exception: continue
        for item in event_records(data):
            event = normalize_event(item, source, page_url)
            if event: out.append(event)
    # Some platforms embed serialized page state (Next.js/Nuxt) rather than JSON-LD.
    for tag in soup.select('script#__NEXT_DATA__,script[type="application/json"]'):
        raw = tag.string or tag.get_text()
        if not raw or len(raw) > 2_000_000: continue
        try: data = json.loads(raw)
        except Exception: continue
        for item in event_records(data):
            event = normalize_event(item, source, page_url)
            if event: out.append(event)
    return out

def parse_rss(soup, source, page_url):
    out = []
    for item in soup.find_all(["item", "entry"]):
        title = clean(item.find("title").get_text() if item.find("title") else "")
        # Deliberately do not mistake RSS publication dates for event dates.
        date_node = item.find(["startDate", "startdate", "eventdate", "event-start"])
        date = clean(date_node.get_text() if date_node else "")
        link = item.find("link")
        href = link.get("href") if link and link.get("href") else (link.get_text() if link else page_url)
        if not title or not date or not re.search(r"20\d{2}", date): continue
        key = title + "|" + date + "|" + href
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": clean(item.find("description").get_text() if item.find("description") else ""),
            "start": date, "end": None, "venue": "", "city": "", "region": source.get("region", "East Bay"),
            "lat": None, "lon": None, "category": "Other", "min_age": None, "max_age": None,
            "price": "", "community": source.get("community", ""), "source_name": source["name"], "source_url": urljoin(page_url, href), "registration_url": None})
    return out

def extract_date(text):
    for pattern in DATE_PATTERNS:
        match = pattern.search(text or "")
        if not match: continue
        raw = match.group(0)
        try:
            parsed = date_parser.parse(raw, fuzzy=False, default=datetime(datetime.now().year, 1, 1))
            now = datetime.now()
            if parsed.year == now.year and parsed.date() < now.date() - timedelta(days=180):
                parsed = parsed.replace(year=now.year + 1)
            if parsed.date() < now.date() - timedelta(days=2) or parsed.date() > (now + timedelta(days=550)).date():
                continue
            return parsed.isoformat()
        except (ValueError, OverflowError): continue
    return None

def parse_event_cards(soup, source, page_url):
    """Extract linked event cards only when a nearby card contains an explicit date."""
    out, seen = [], set()
    generic_titles = {"events", "event details", "view event", "view all events", "view more events",
        "more events", "read more", "learn more", "register", "details", "click here",
        "donate", "donate now", "contact us", "about", "about temple", "festivals",
        "activities", "services", "donations", "gallery", "priests", "preetibhoj",
        "volunteer registration", "miscellaneous", "2026 temple calendar", "annual panjangam", "prayers / bhajans / slokas"}
    generic_prefixes = ("view all events", "click here", "donate", "contact", "about", "read more", "learn more")
    base_host = urlparse(page_url).netloc.lower()
    for a in soup.find_all("a", href=True):
        title = clean(a.get_text(" ", strip=True))
        lower_title = title.lower()
        if len(title) < 5 or len(title) > 180: continue
        if lower_title in generic_titles or lower_title.startswith(generic_prefixes): continue
        if re.search(r"@|www\.", title, re.I): continue
        href = urljoin(page_url, a["href"])
        parsed = urlparse(href)
        if parsed.netloc and parsed.netloc.lower() != base_host: continue
        path = parsed.path.lower().rstrip("/")
        if not path or path in ("/", "/events", "/calendar", "/donate", "/contact", "/about"): continue
        node, card_text, event_date = a, "", None
        for _ in range(4):
            if not node or not getattr(node, "parent", None): break
            node = node.parent
            card_text = clean(node.get_text(" ", strip=True))
            if len(card_text) > 1000: break
            candidate = extract_date(card_text)
            if candidate and lower_title in card_text.lower():
                event_date = candidate
                break
        if not event_date or len(card_text) < 25: continue
        if re.search(r"\b(?:copyright|privacy policy|terms of use|all rights reserved)\b", card_text, re.I): continue
        if href in seen: continue
        seen.add(href)
        key = title.lower() + "|" + event_date + "|" + href
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": card_text[:900], "start": event_date, "end": None, "venue": "",
            "city": source.get("locality", ""), "region": source.get("region", "East Bay"),
            "lat": None, "lon": None, "category": "Other", "min_age": None, "max_age": None,
            "price": "", "community": source.get("community", ""), "source_name": source["name"],
            "source_url": href, "registration_url": href})
    return out

def discover_event_links(soup, base_url):
    found = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        label = clean(a.get_text(" ", strip=True))
        path = href.lower()
        if len(label) < 4: continue
        if any(token in path for token in ("/v2/events/", "/event/", "/events/event/", "/event-details/", "/calendar/event/")):
            if href not in found: found.append(href)
    return found

def collect_detail_pages(source, soup, limit=80):
    out = []
    for url in discover_event_links(soup, source["url"])[:limit]:
        try:
            page = SESSION.get(url, timeout=18); page.raise_for_status()
            detail = BeautifulSoup(page.text, "html.parser")
            found = parse_jsonld(detail, source, url)
            if not found: found = parse_event_cards(detail, source, url)
            out.extend(found)
        except requests.RequestException: continue
    return out

def collect(source):
    started = time.time()
    status = {"name": source["name"], "url": source["url"], "region": source.get("region"),
        "community": source.get("community"), "found": 0, "status": "unknown",
        "http_status": None, "parser": None, "duration_seconds": 0, "error": None}
    try:
        response = SESSION.get(source["url"], timeout=30)
        status["http_status"] = response.status_code
        response.raise_for_status()
        status["content_type"] = response.headers.get("content-type", "")
        soup = BeautifulSoup(response.text, "html.parser")
        events = parse_jsonld(soup, source, response.url)
        parser_used = "jsonld"
        if not events:
            events = parse_rss(soup, source, response.url)
            parser_used = "rss"
        if not events:
            events = parse_event_cards(soup, source, response.url)
            parser_used = "html_cards"
        if not events:
            details = collect_detail_pages(source, soup)
            if details: events, parser_used = details, "detail_pages"
        status["found"] = len(events)
        status["parser"] = parser_used if events else "none"
        status["status"] = "ok" if events else "zero_events"
        status["duration_seconds"] = round(time.time() - started, 2)
        return events, status
    except requests.RequestException as exc:
        status["status"] = "blocked" if status["http_status"] in (403, 406, 429) else "http_error"
        status["error"] = str(exc)[:300]
    except Exception as exc:
        status["status"] = "parse_error"; status["error"] = str(exc)[:300]
    status["duration_seconds"] = round(time.time() - started, 2)
    return [], status

def main():
    cfg = json.loads((ROOT / "data/sources.json").read_text())
    all_events, statuses = [], []
    sources = [source for source in cfg["sources"] if source.get("enabled", True)]
    # Keep a modest concurrency limit: finish a broad source list quickly
    # without hammering individual publishers.
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(collect, sources))
    for source, (found, status) in zip(sources, results):
        all_events.extend(found); statuses.append(status)
        print(f'{status["status"]:12} {status["found"]:3} {source["name"]} {status.get("error") or ""}')
    unique = {}
    for event in all_events:
        dedupe = "|".join([re.sub(r"\s+", " ", event["title"]).strip().lower(), str(event["start"]), (event.get("venue") or event.get("city") or "").lower()])
        unique.setdefault(dedupe, event)
    events = sorted(unique.values(), key=lambda e: e["start"])
    total = len(statuses)
    zero = sum(s["status"] == "zero_events" for s in statuses)
    errors = sum(s["status"] in ("blocked", "http_error", "parse_error") for s in statuses)
    healthy = sum(s["status"] == "ok" for s in statuses)
    zero_ratio = zero / total if total else 1
    health = "healthy" if total and healthy / total >= .65 and errors / total < .15 else ("degraded" if total and healthy else "critical")
    output = {"generated_at": datetime.now(timezone.utc).isoformat(), "events": events,
        "source_status": statuses, "health": {"status": health, "sources_total": total,
        "sources_with_events": healthy, "sources_zero_events": zero, "sources_with_errors": errors,
        "zero_event_ratio": round(zero_ratio, 3), "events_total": len(events)},
        "notes": "Only dated, linked event records are published. Zero-event sources require adapter review; confirm details with organizers."}
    (ROOT / "data/events.json").write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    summary = f"Collection health: {health}; {len(events)} events; {healthy}/{total} sources returned events; {zero} returned zero; {errors} errored."
    print(summary)
    if health == "degraded": print(f"::warning::{summary}")
    if health == "critical":
        print(f"::error::{summary}")
        raise SystemExit(1)

if __name__ == "__main__": main()
