#!/usr/bin/env python3
"""Conservative multi-format Bay Area event collector with source health reporting."""
import json, re, hashlib, html, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; BayAreaFamilyEventsBot/2.0; +https://github.com/ishangajera/bay-area-family-events)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE_PATTERNS = [
    re.compile(r"\b20\d{2}-\d{1,2}-\d{1,2}\b"),
    re.compile(r"\b" + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+20\d{2})?\b", re.I),
    re.compile(r"\b\d{1,2}\s+" + MONTH + r"(?:\s+20\d{2})?\b", re.I),
    re.compile(r"\b\d{1,2}/\d{1,2}/20\d{2}\b"),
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
        if not isinstance(typ, (list, tuple, set)): typ = [typ]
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
        start_dt = date_parser.parse(str(start))
        end_dt = date_parser.parse(str(x.get("endDate"))) if x.get("endDate") else None
        check_date = (end_dt or start_dt).date()
        if check_date < datetime.now().date() - timedelta(days=2): return None
        start_value = start_dt.isoformat()
        end_value = end_dt.isoformat() if end_dt else None
        time_known = start_dt.time() != datetime.min.time()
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
        "description": clean(x.get("description"))[:900], "start": start_value, "end": end_value, "time_known": time_known,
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
        "volunteer registration", "miscellaneous", "2026 temple calendar", "annual panjangam", "prayers / bhajans / slokas", "subscribe", "donate", "monthly seva recurring contribution"}
    generic_prefixes = ("view all events", "click here", "donate", "contact", "about", "read more", "learn more", "subscribe", "monthly seva")
    base_host = urlparse(page_url).netloc.lower()
    for a in soup.find_all("a", href=True):
        title = clean(a.get_text(" ", strip=True))
        lower_title = title.lower()
        if len(title) < 5 or len(title) > 180: continue
        if re.search(r"view all dates|find more events in", lower_title): continue
        # Prevent branch/city headings and operational notices from becoming events.
        locality = clean(source.get("locality", "")).lower()
        if locality and lower_title.rstrip(" -|") == locality: continue
        if re.search(r"\b(?:city hall|nonessential services|office closure|library closure|closed for)\b", lower_title, re.I): continue
        title = re.sub(r"(?i)\s*featured event\.?\s*", " ", title).strip()
        lower_title = title.lower()
        if lower_title in generic_titles or lower_title.startswith(generic_prefixes): continue
        if re.search(r"@|www\.", title, re.I): continue
        href = urljoin(page_url, a["href"])
        parsed = urlparse(href)
        if parsed.netloc and parsed.netloc.lower() != base_host: continue
        path = parsed.path.lower().rstrip("/")
        if not path or path in ("/", "/events", "/calendar", "/donate", "/contact", "/about"): continue
        node, card_text, event_date, nearby = a, "", extract_date(title), title
        for _ in range(4):
            if event_date: break
            if not node or not getattr(node, "parent", None): break
            node = node.parent
            card_text = clean(node.get_text(" ", strip=True))
            if len(card_text) > 1400: break
            pos = card_text.lower().find(lower_title)
            if pos < 0: continue
            nearby = card_text[max(0, pos - 220):pos + len(title) + 220]
            candidate = extract_date(nearby)
            if candidate:
                event_date = candidate
                break
        if not event_date or len(card_text) < 25: continue
        # Only use a time found close to this event title; distant card times may belong to another event.
        time_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\b", nearby, re.I)
        start_value = event_date
        if time_match:
            try:
                event_day = date_parser.parse(event_date).date()
                hour, minute = int(time_match.group(1)), int(time_match.group(2) or 0)
                if time_match.group(3).upper() == "PM" and hour != 12: hour += 12
                if time_match.group(3).upper() == "AM" and hour == 12: hour = 0
                start_value = datetime.combine(event_day, datetime.min.time()).replace(
                    hour=hour, minute=minute, tzinfo=ZoneInfo("America/Los_Angeles")).isoformat()
            except (ValueError, TypeError): pass
        if re.search(r"\b(?:copyright|privacy policy|terms of use|all rights reserved)\b", card_text, re.I): continue
        if href in seen: continue
        seen.add(href)
        clean_title = re.sub(r"(?i)(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)?[,]?\s*" + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s*20\d{2}", "", title).strip(" •,-")
        clean_title = clean_title or title
        key = clean_title.lower() + "|" + event_date + "|" + href
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": clean_title,
            "description": card_text[:900], "start": start_value, "end": None, "time_known": bool(time_match), "venue": "",
            "city": source.get("locality", ""), "region": source.get("region", "East Bay"),
            "lat": None, "lon": None, "category": "Other", "min_age": None, "max_age": None,
            "price": "", "community": source.get("community", ""), "source_name": source["name"],
            "source_url": href, "registration_url": href})
    return out

def parse_heading_event_cards(soup, source, page_url):
    """Fallback for server-rendered calendars whose event title is a heading, not a linked card."""
    out, seen = [], set()
    ignored = {"events", "upcoming events", "calendar", "special events", "today", "this week",
               "more events", "view all events", "location", "hours", "contact", "search events"}
    for heading in soup.find_all(["h2", "h3", "h4"]):
        title = clean(heading.get_text(" ", strip=True))
        if len(title) < 5 or len(title) > 180 or title.lower() in ignored:
            continue
        node, card_text, event_date = heading, "", None
        for _ in range(7):
            if not getattr(node, "parent", None): break
            node = node.parent
            candidate = clean(node.get_text(" ", strip=True))
            if len(candidate) > 2200: break
            if title.lower() not in candidate.lower(): continue
            found_date = extract_date(candidate)
            if found_date:
                card_text, event_date = candidate, found_date
                break
        if not event_date or not card_text: continue
        try:
            day = date_parser.parse(event_date).date()
            if day < datetime.now().date() - timedelta(days=2): continue
        except (ValueError, TypeError, OverflowError): continue
        link = heading.find("a", href=True)
        if not link and node:
            link = next((a for a in node.find_all("a", href=True)
                         if len(clean(a.get_text(" ", strip=True))) > 3
                         and any(x in urlparse(urljoin(page_url, a["href"])).path.lower()
                                 for x in ("/event", "/program", "/class", "/calendar"))), None)
        href = urljoin(page_url, link["href"]) if link else page_url
        if href in seen: continue
        seen.add(href)
        tm = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\b", card_text, re.I)
        start_dt = datetime.combine(day, datetime.min.time())
        if tm:
            hour, minute = int(tm.group(1)), int(tm.group(2) or 0)
            if tm.group(3).upper() == "PM" and hour != 12: hour += 12
            if tm.group(3).upper() == "AM" and hour == 12: hour = 0
            start_dt = start_dt.replace(hour=hour, minute=minute)
        start_dt = start_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        low = (title + " " + card_text).lower()
        category = "Other"
        if re.search(r"story ?time|storytime|reading|children.?s book", low): category = "Storytime"
        elif re.search(r"craft|art|paint|make|color|colour", low): category = "Arts & crafts"
        elif re.search(r"science|stem|robot|museum|nature|animal", low): category = "Learning"
        elif re.search(r"family|kids|children|toddler|preschool", low): category = "Family"
        key = title.lower() + "|" + start_dt.isoformat() + "|" + href
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": card_text[:900], "start": start_dt.isoformat(), "end": None,
            "time_known": bool(tm), "venue": "", "city": source.get("locality", ""),
            "region": source.get("region", "East Bay"), "lat": None, "lon": None,
            "category": category, "min_age": None, "max_age": None, "price": "",
            "community": source.get("community", ""), "source_name": source["name"],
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

def xml_tag(block, tag):
    match = re.search(r"<" + re.escape(tag) + r"(?:\s[^>]*)?>([\s\S]*?)</" + re.escape(tag) + r"\s*>", block, re.I)
    if not match: return ""
    value = match.group(1)
    cdata = re.search(r"<!\[CDATA\[([\s\S]*?)\]\]>", value)
    return clean(cdata.group(1) if cdata else BeautifulSoup(value, "html.parser").get_text(" ", strip=True))

def xml_tags(block, tag):
    return [xml_tag(m.group(0), tag) for m in re.finditer(r"<" + re.escape(tag) + r"(?:\s[^>]*)?>[\s\S]*?</" + re.escape(tag) + r"\s*>", block, re.I)]

def parse_bibliocommons_xml(xml, source, page_url):
    """Parse BiblioCommons' documented RSS fields, including its bc:* event timestamps."""
    out = []
    kids_terms = ("kids", "children", "baby", "babies", "toddler", "preschool", "pre-school",
                  "family", "families", "storytime", "youth", "grades k", "everyone")
    adult_only = ("adults", "seniors", "teens", "tweens", "adult learning")
    for block in re.findall(r"<item\b[\s\S]*?</item\s*>", xml, re.I):
        if xml_tag(block, "bc:is_cancelled").lower() == "true": continue
        title = xml_tag(block, "title")
        description = xml_tag(block, "description")
        categories = xml_tags(block, "category")
        category_text = " ".join(categories).lower()
        haystack = (title + " " + description + " " + category_text).lower()
        if any(term in category_text for term in adult_only) and not any(term in category_text for term in kids_terms):
            continue
        if not any(term in haystack for term in kids_terms): continue
        start_raw = xml_tag(block, "bc:start_date_local")
        end_raw = xml_tag(block, "bc:end_date_local")
        if not start_raw: continue
        try:
            start_dt = date_parser.parse(start_raw)
            if start_dt.tzinfo is None: start_dt = start_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
            if start_dt.date() < datetime.now(ZoneInfo("America/Los_Angeles")).date() - timedelta(days=2): continue
            end_dt = date_parser.parse(end_raw) if end_raw else None
            if end_dt and end_dt.tzinfo is None: end_dt = end_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        except (ValueError, TypeError, OverflowError): continue
        link = xml_tag(block, "link") or xml_tag(block, "guid") or page_url
        loc_match = re.search(r"<bc:location\b[^>]*>([\s\S]*?)</bc:location\s*>", block, re.I)
        loc_block = loc_match.group(1) if loc_match else ""
        branch = xml_tag(loc_block, "bc:name")
        branch_filter = source.get("branch_filter") or []
        if branch_filter and not any(term.lower() in branch.lower() for term in branch_filter): continue
        street = xml_tag(loc_block, "bc:street")
        city = xml_tag(loc_block, "bc:city")
        venue = ", ".join(x for x in (branch, street) if x)
        key = "|".join((title.lower(), start_dt.isoformat(), link))
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": description[:900], "start": start_dt.isoformat(),
            "end": end_dt.isoformat() if end_dt else None, "venue": venue,
            "city": city or source.get("locality", ""), "region": source.get("region", "East Bay"),
            "lat": None, "lon": None, "category": "Library", "min_age": None, "max_age": None,
            "price": "Free", "community": source.get("community", "Library"),
            "source_name": source["name"], "source_url": urljoin(page_url, link),
            "registration_url": urljoin(page_url, link)})
    return out

def parse_civicplus_rss(xml, source, page_url):
    out = []
    for block in re.findall(r"<item\b[\s\S]*?</item\s*>", xml, re.I):
        title = xml_tag(block, "title")
        description = xml_tag(block, "description")
        link = xml_tag(block, "link")
        date_text = title + " " + description
        event_date = extract_date(date_text)
        if not event_date or not title: continue
        key = title.lower() + "|" + event_date + "|" + link
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": description[:900], "start": event_date, "end": None,
            "venue": "", "city": source.get("locality", ""), "region": source.get("region", "East Bay"),
            "lat": None, "lon": None, "category": "Library", "min_age": None, "max_age": None,
            "price": "Free", "community": source.get("community", "Library"),
            "source_name": source["name"], "source_url": urljoin(page_url, link),
            "registration_url": urljoin(page_url, link)})
    return out

def unfold_ical(text):
    return re.sub(r"\r?\n[ \t]", "", text)

def parse_ical_date(value, params=""):
    value = value.strip()
    if not value: return None
    try:
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if "T" in value:
            dt = datetime.strptime(value, "%Y%m%dT%H%M%S") if len(value) >= 15 else datetime.strptime(value, "%Y%m%dT%H%M")
            tz = re.search(r"TZID=([^;:]+)", params)
            return dt.replace(tzinfo=ZoneInfo(tz.group(1)) if tz else ZoneInfo("America/Los_Angeles"))
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=ZoneInfo("America/Los_Angeles"))
    except (ValueError, TypeError): return None

def parse_libcal_html(soup, source, page_url):
    """Extract dated child/family events from the public LibCal upcoming-events page."""
    out, seen = [], set()
    child_terms = ("children", "child", "kids", "family", "families", "storytime", "story time",
                   "toddler", "preschool", "baby", "babies", "craft", "lego", "stem", "robot", "puppet")
    for heading in soup.find_all(["h2", "h3", "h4"]):
        title = clean(heading.get_text(" ", strip=True))
        if len(title) < 4 or title.lower() in ("check out these upcoming library events", "upcoming events", "events"):
            continue
        node, card_text, event_date = heading, "", None
        for _ in range(5):
            if not node or not getattr(node, "parent", None): break
            node = node.parent
            card_text = clean(node.get_text(" ", strip=True))
            if len(card_text) > 1800: break
            if title.lower() not in card_text.lower(): continue
            if not any(term in card_text.lower() for term in child_terms): continue
            event_date = extract_date(card_text)
            if event_date: break
        if not event_date: continue
        try:
            day = date_parser.parse(event_date).date()
            if day < datetime.now().date() - timedelta(days=2): continue
        except (ValueError, TypeError): continue
        tm = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)", card_text, re.I)
        start_dt = datetime.combine(day, datetime.min.time())
        if tm:
            hour, minute = int(tm.group(1)), int(tm.group(2) or 0)
            if tm.group(3).upper() == "PM" and hour != 12: hour += 12
            if tm.group(3).upper() == "AM" and hour == 12: hour = 0
            start_dt = start_dt.replace(hour=hour, minute=minute)
        start_dt = start_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        href = ""
        for a in heading.find_all("a", href=True) + (node.find_all("a", href=True) if node else []):
            if "/event/" in a.get("href", "").lower():
                href = urljoin(page_url, a["href"]); break
        if not href:
            parent_link = heading.find_parent("a", href=True)
            if parent_link: href = urljoin(page_url, parent_link["href"])
        if not href: href = page_url
        if href in seen: continue
        seen.add(href)
        room = re.search(r"(?:Room|Location)\s*:\s*([^|]{3,100})", card_text, re.I)
        venue = room.group(1).strip() if room else source.get("locality", "")
        key = "|".join((title.lower(), start_dt.isoformat(), href))
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": card_text[:900], "start": start_dt.isoformat(), "end": None,
            "venue": venue, "city": source.get("locality", ""), "region": source.get("region", "South Bay"),
            "lat": None, "lon": None, "category": "Library", "min_age": None, "max_age": None,
            "price": "Free", "community": source.get("community", "Library"),
            "source_name": source["name"], "source_url": href, "registration_url": href})
    return out

def parse_ical_feed(text, source, page_url, include_all=False):
    out = []
    child_terms = ("kid", "child", "family", "families", "storytime", "story time", "toddler",
                   "preschool", "baby", "babies", "craft", "lego", "stem", "robot", "puppet")
    for block in re.findall(r"BEGIN:VEVENT([\s\S]*?)END:VEVENT", unfold_ical(text), re.I):
        fields = {}
        for line in block.splitlines():
            if ":" not in line: continue
            key, value = line.split(":", 1)
            prop = key.split(";", 1)[0].upper()
            fields[prop] = value.replace(r"\n", " ").replace(r"\,", ",").replace(r"\;", ";").strip()
        title = fields.get("SUMMARY", "")
        desc = fields.get("DESCRIPTION", "")
        if not include_all and not any(term in (title + " " + desc).lower() for term in child_terms): continue
        start_line = next((x for x in block.splitlines() if x.upper().startswith("DTSTART")), "")
        end_line = next((x for x in block.splitlines() if x.upper().startswith("DTEND")), "")
        if ":" not in start_line: continue
        start_key, start_val = start_line.split(":", 1)
        start_dt = parse_ical_date(start_val, start_key)
        end_dt = None
        if ":" in end_line:
            end_key, end_val = end_line.split(":", 1)
            end_dt = parse_ical_date(end_val, end_key)
        if not start_dt or start_dt.date() < datetime.now(ZoneInfo("America/Los_Angeles")).date() - timedelta(days=2): continue
        url = fields.get("URL", page_url)
        uid = fields.get("UID", title + start_dt.isoformat())
        key = "|".join((title.lower(), start_dt.isoformat(), uid))
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": desc[:900], "start": start_dt.isoformat(),
            "end": end_dt.isoformat() if end_dt else None, "venue": fields.get("LOCATION", ""),
            "city": source.get("locality", ""), "region": source.get("region", "South Bay"),
            "lat": None, "lon": None, "category": "Library", "min_age": None, "max_age": None,
            "price": "Free", "community": source.get("community", "Library"),
            "source_name": source["name"], "source_url": urljoin(page_url, url),
            "registration_url": urljoin(page_url, url)})
    return out

def parse_community_event_detail(soup, source, page_url):
    """Parse dated event-detail pages for GCA and BATA; do not infer from undated listings."""
    lines = [clean(x) for x in soup.stripped_strings if clean(x)]
    full = " ".join(lines)
    heading = next((clean(x.get_text(" ", strip=True)) for x in soup.find_all(["h1", "h2"])
                    if clean(x.get_text(" ", strip=True)).lower() not in ("events", "upcoming events")), "")
    title = heading or clean(soup.title.get_text(" ", strip=True) if soup.title else "")
    if not title or title.lower() in ("events", "upcoming events"): return []
    date_line = next((line for line in lines if re.search(r"\b20\d{2}\b", line) and extract_date(line)), "")
    date_match = re.search(r"(?:" + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+20\d{2}|\d{1,2}\s+" + MONTH + r"\s+20\d{2})", date_line, re.I)
    if not date_match: return []
    try:
        day = date_parser.parse(date_match.group(0), fuzzy=False).date()
        if day < datetime.now().date() - timedelta(days=2): return []
    except (ValueError, TypeError): return []
    date_idx = lines.index(date_line)
    time_text = date_line
    location = ""
    if source.get("adapter") == "gca_events":
        for idx, line in enumerate(lines):
            if line.lower() == "date" and idx + 1 < len(lines): date_line = lines[idx + 1]
            if line.lower() == "time" and idx + 1 < len(lines): time_text = lines[idx + 1]
            if line.lower() == "location" and idx + 1 < len(lines): location = lines[idx + 1]
        date_match = re.search(r"(?:" + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+20\d{2}|\d{1,2}\s+" + MONTH + r"\s+20\d{2})", date_line, re.I)
        if date_match:
            try: day = date_parser.parse(date_match.group(0)).date()
            except ValueError: pass
    elif source.get("adapter") == "seva_events":
        time_text = next((line for line in lines if re.search(r"\d{1,2}(?::\d{2})?\s*(?:AM|PM)", line, re.I)), date_line)
        location = source.get("venue_default", "")
    else:
        time_text = date_line
        if date_idx + 1 < len(lines):
            candidate = lines[date_idx + 1]
            if len(candidate) < 180 and not any(x in candidate.lower() for x in ("buy tickets", "register", "event details")):
                location = candidate
    tm = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)", time_text, re.I)
    start_dt = datetime.combine(day, datetime.min.time())
    if tm:
        hour, minute = int(tm.group(1)), int(tm.group(2) or 0)
        if tm.group(3).upper() == "PM" and hour != 12: hour += 12
        if tm.group(3).upper() == "AM" and hour == 12: hour = 0
        start_dt = start_dt.replace(hour=hour, minute=minute)
    start_dt = start_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
    desc = clean(soup.get_text(" ", strip=True))
    price_match = re.search(r"\$\s?\d+(?:\.\d{2})?", desc)
    key = "|".join((title.lower(), start_dt.isoformat(), page_url))
    return [{"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
        "description": desc[:900], "start": start_dt.isoformat(), "end": None,
        "venue": location, "city": source.get("locality", ""), "region": source.get("region", "Bay Area"),
        "lat": None, "lon": None, "category": "Community", "min_age": None, "max_age": None,
        "price": price_match.group(0) if price_match else "See organizer",
        "community": source.get("community", "Indian community"), "source_name": source["name"],
        "source_url": page_url, "registration_url": page_url}]

def discover_community_event_urls(soup, source, base_url):
    found = []
    pattern = r"/events/[a-z0-9][a-z0-9-]*"
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        path = urlparse(href).path.lower().rstrip("/")
        if re.fullmatch(pattern, path) and href not in found:
            found.append(href)
    if source.get("adapter") == "bata_events":
        raw = str(soup)
        for match in re.findall(r"(?:https?://(?:www\.)?bata\.org)?(/events/\d+)", raw, re.I):
            href = urljoin(base_url, match)
            if href not in found: found.append(href)
    return found


def parse_510_calendar(soup, source, page_url):
    """Parse the live 510 Families Events Manager calendar grouped under day headings."""
    out, seen = [], set()
    current_day = None
    for heading in soup.find_all(["h2", "h3", "h4"]):
        heading_text = clean(heading.get_text(" ", strip=True))
        day = extract_date(heading_text)
        if day:
            current_day = day
            continue
        link = heading.find("a", href=True)
        if not current_day or not link:
            continue
        title = clean(link.get_text(" ", strip=True))
        if len(title) < 4 or title.lower() in {"events", "calendar", "view all", "more"}:
            continue
        href = urljoin(page_url, link["href"])
        if href in seen or "/quickview/" in urlparse(href).path.lower():
            continue
        seen.add(href)

        # Event Manager places title, time and venue in a card/container, not
        # necessarily as siblings of the heading. Walk up to the nearest useful card.
        detail = ""
        container = heading
        for _ in range(4):
            if getattr(container, "parent", None) is None:
                break
            container = container.parent
            candidate = clean(container.get_text(" ", strip=True))
            if len(candidate) > len(title) and len(candidate) <= 1400:
                detail = candidate
                if re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:AM|PM)\b", candidate, re.I):
                    break
        time_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\b", detail, re.I)
        start_value = current_day
        if time_match:
            try:
                event_day = date_parser.parse(current_day).date()
                hour, minute = int(time_match.group(1)), int(time_match.group(2) or 0)
                if time_match.group(3).upper() == "PM" and hour != 12: hour += 12
                if time_match.group(3).upper() == "AM" and hour == 12: hour = 0
                start_value = datetime.combine(event_day, datetime.min.time()).replace(
                    hour=hour, minute=minute, tzinfo=ZoneInfo("America/Los_Angeles")).isoformat()
            except (ValueError, TypeError):
                pass
        venue = ""
        for a in container.find_all("a", href=True):
            label = clean(a.get_text(" ", strip=True))
            if label and label != title and not any(w in label.lower() for w in ("register", "tickets", "details", "view all")):
                venue = label
                break
        category = "Other"
        text_for_classification = (title + " " + detail).lower()
        if re.search(r"story ?time|story time|book read", text_for_classification): category = "Storytime"
        elif re.search(r"art|craft|weav|paint|make.?and.?take", text_for_classification): category = "Arts & crafts"
        elif re.search(r"science|stem|robot|build it|museum|planetarium", text_for_classification): category = "Learning"
        elif re.search(r"skate|splash|jump|hike|sports|play", text_for_classification): category = "Sports & play"
        elif re.search(r"festival|wonderland|holiday|kwanzaa|christmas", text_for_classification): category = "Festivals"
        elif re.search(r"music|concert|dance", text_for_classification): category = "Music"
        key = title.lower() + "|" + current_day + "|" + href
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": detail[:900], "start": start_value, "end": None, "time_known": bool(time_match),
            "venue": venue, "city": source.get("locality", ""), "region": source.get("region", "East Bay"),
            "lat": None, "lon": None, "category": category, "min_age": None, "max_age": None,
            "price": "", "community": source.get("community", ""), "source_name": source["name"],
            "source_url": href, "registration_url": href})
    return out

def build_manual_fallback_events(source):
    """Build explicitly configured, source-verified fallback entries when automated extraction fails."""
    out = []
    now_local = datetime.now(ZoneInfo("America/Los_Angeles"))
    today = now_local.date()
    def add(seed, day_override=None):
        title = clean(seed.get("title"))
        if not title: return
        start_raw = seed.get("start")
        if day_override:
            start_raw = day_override.isoformat() + "T" + seed.get("start_time", "00:00")
        end_raw = seed.get("end") or (day_override.isoformat() + "T" + seed["end_time"] if day_override and seed.get("end_time") else None)
        if not start_raw: return
        try:
            start_dt = date_parser.parse(str(start_raw))
            if start_dt.tzinfo is None: start_dt = start_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
            end_dt = date_parser.parse(str(end_raw)) if end_raw else None
            if end_dt and end_dt.tzinfo is None: end_dt = end_dt.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
            if end_dt and end_dt < now_local: return
            if not end_dt and start_dt.time() != datetime.min.time() and start_dt < now_local: return
            if not end_dt and start_dt.date() < today: return
        except (ValueError, TypeError, OverflowError): return
        href = seed.get("url") or source.get("url")
        key = "|".join((title.lower(), start_dt.isoformat(), href))
        out.append({"id": hashlib.sha1(key.encode()).hexdigest()[:14], "title": title,
            "description": clean(seed.get("description"))[:900], "start": start_dt.isoformat(),
            "end": end_dt.isoformat() if end_dt else None, "time_known": start_dt.time() != datetime.min.time(),
            "venue": clean(seed.get("venue")), "city": clean(seed.get("city") or source.get("locality", "")),
            "region": source.get("region", "East Bay"), "lat": None, "lon": None,
            "category": clean(seed.get("category") or "Family"), "min_age": seed.get("min_age"),
            "max_age": seed.get("max_age"), "price": clean(seed.get("price")),
            "community": source.get("community", ""), "source_name": source["name"],
            "source_url": href, "registration_url": seed.get("registration_url") or href})
    for seed in source.get("manual_events", []):
        add(seed)
    for series in source.get("manual_daily_series", []):
        try:
            first = date_parser.parse(series["start_date"]).date()
            last = date_parser.parse(series["end_date"]).date()
        except (KeyError, ValueError, TypeError): continue
        closed = set(series.get("exclude_dates", []))
        day = max(today, first)
        while day <= last:
            weekdays = series.get("weekdays")
            if day.isoformat() not in closed and (weekdays is None or day.weekday() in weekdays):
                add(series, day)
            day += timedelta(days=1)
    return out


def merge_verified_fallback_events(automated, verified):
    """Supplement partial live extraction with source-verified entries without duplicating sessions."""
    merged = list(automated)

    def identity(event):
        title = re.sub(r"[^a-z0-9]+", " ", clean(event.get("title")).lower()).strip()
        try:
            start = date_parser.parse(str(event.get("start")))
            day = start.date().isoformat()
            has_time = bool(event.get("time_known", start.time() != datetime.min.time()))
            clock = start.strftime("%H:%M") if has_time else ""
        except (ValueError, TypeError, OverflowError):
            return title, "", "", ""
        venue = re.sub(r"[^a-z0-9]+", " ", clean(event.get("venue")).lower()).strip()
        return title, day, clock, venue

    for candidate in verified:
        title, day, clock, venue = identity(candidate)
        duplicate_index = None
        for index, current in enumerate(merged):
            c_title, c_day, c_clock, c_venue = identity(current)
            if title != c_title or day != c_day:
                continue
            if venue and c_venue and venue != c_venue:
                continue
            # Keep genuinely separate timed sessions. If either record lacks a time,
            # treat it as the same event and retain the verified time where available.
            if clock and c_clock and clock != c_clock:
                continue
            duplicate_index = index
            break

        if duplicate_index is None:
            merged.append(candidate)
            continue

        current = merged[duplicate_index]
        combined = dict(candidate)
        combined.update(current)  # preserve the live event's specific detail URL
        for field in ("venue", "city", "description", "price", "min_age", "max_age"):
            if not combined.get(field) and candidate.get(field):
                combined[field] = candidate[field]
        if (not current.get("time_known")) and candidate.get("time_known"):
            combined["start"] = candidate["start"]
            combined["time_known"] = True
        if (not current.get("end")) and candidate.get("end"):
            combined["end"] = candidate["end"]
        if (not current.get("category") or current.get("category") == "Other") and candidate.get("category"):
            combined["category"] = candidate["category"]
        if len(clean(candidate.get("description"))) > len(clean(current.get("description"))):
            combined["description"] = candidate["description"]
        merged[duplicate_index] = combined
    return merged

def collect(source):
    started = time.time()
    events = []
    status = {"name": source["name"], "url": source["url"], "region": source.get("region"),
        "community": source.get("community"), "discovery_channel": source.get("discovery_channel", "official_calendars"), "found": 0, "status": "unknown",
        "http_status": None, "parser": None, "duration_seconds": 0, "error": None}
    try:
        if source.get("adapter") == "510families_events_rss_probe":
            feed_urls = source.get("feed_urls") or [
                "https://www.510families.com/calendar/rss/",
                "https://www.510families.com/events/feed/",
                "https://www.510families.com/feed/",
            ]
            status["feed_probes"] = []
            events = []
            parser_used = "510families_events_rss_probe"
            for feed_url in feed_urls:
                try:
                    response = SESSION.get(feed_url, timeout=20)
                    probe = {"url": feed_url, "http_status": response.status_code,
                        "content_type": response.headers.get("content-type", ""),
                        "bytes": len(response.content)}
                    status["feed_probes"].append(probe)
                    xml = response.text
                    probe["root"] = re.search(r"<\s*([A-Za-z0-9:_-]+)", xml).group(1) if re.search(r"<\s*([A-Za-z0-9:_-]+)", xml) else "unknown"
                    probe["item_count"] = len(re.findall(r"<item\b", xml, re.I))
                    first_item = re.search(r"<item\b[\s\S]*?</item\s*>", xml, re.I)
                    probe["first_item_sample"] = first_item.group(0)[:1800] if first_item else xml[:1800]
                    # The ordinary WordPress feed is editorial, not an event feed.
                    # Keep its articles as review signals only; never convert publication
                    # dates into event dates or silently add articles to the event list.
                    if response.status_code == 200 and feed_url.rstrip("/").endswith("feed"):
                        editorial = BeautifulSoup(xml, "xml")
                        signals = []
                        for item in editorial.find_all("item")[:15]:
                            article_title = clean(item.find("title").get_text(" ", strip=True) if item.find("title") else "")
                            article_link = clean(item.find("link").get_text(" ", strip=True) if item.find("link") else "")
                            pub_date = clean(item.find("pubDate").get_text(" ", strip=True) if item.find("pubDate") else "")
                            summary = clean(item.find("description").get_text(" ", strip=True) if item.find("description") else "")
                            if article_title and article_link:
                                signals.append({"title": article_title, "url": article_link,
                                    "published": pub_date, "summary": summary[:500],
                                    "signal_type": "editorial_review_only"})
                        if signals:
                            status["editorial_signals"] = signals
                except requests.RequestException as exc:
                    status["feed_probes"].append({"url": feed_url, "error": str(exc)[:180]})
        elif source.get("adapter") == "bibliocommons_rss":
            library_id = source.get("library_id")
            feed_params = ["size=200"]
            if source.get("branch_code"): feed_params.append("locations=" + source["branch_code"])
            feed_url = f"https://gateway.bibliocommons.com/v2/libraries/{library_id}/rss/events?" + "&".join(feed_params)
            response = SESSION.get(feed_url, timeout=30)
            status["url"] = feed_url
            status["http_status"] = response.status_code
            response.raise_for_status()
            events = parse_bibliocommons_xml(response.text, source, feed_url)
            parser_used = "bibliocommons_rss"
        elif source.get("adapter") == "libcal_ical":
            feed_url = source.get("feed_url")
            response = SESSION.get(feed_url, timeout=30)
            status["url"] = feed_url
            status["http_status"] = response.status_code
            response.raise_for_status()
            status["feed_event_blocks"] = len(re.findall(r"BEGIN:VEVENT", response.text, re.I))
            events = parse_ical_feed(response.text, source, feed_url)
            parser_used = "libcal_ical"
        elif source.get("adapter") == "civicplus_rss":
            feed_url = source.get("feed_url")
            response = SESSION.get(feed_url, timeout=30)
            status["url"] = feed_url
            status["http_status"] = response.status_code
            response.raise_for_status()
            events = parse_civicplus_rss(response.text, source, feed_url)
            parser_used = "civicplus_rss"
        elif source.get("adapter") == "libcal_html":
            response = SESSION.get(source["url"], timeout=30)
            status["http_status"] = response.status_code
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            status["content_type"] = response.headers.get("content-type", "")
            events = parse_libcal_html(soup, source, response.url)
            parser_used = "libcal_html"
        else:
            response = SESSION.get(source["url"], timeout=30)
            status["http_status"] = response.status_code
            response.raise_for_status()
            status["content_type"] = response.headers.get("content-type", "")
            soup = BeautifulSoup(response.text, "html.parser")
            if source.get("adapter") == "bata_events":
                status["html_bytes"] = len(response.content)
                status["html_links"] = len(soup.find_all("a", href=True))
                status["html_event_link_samples"] = [a.get("href") for a in soup.find_all("a", href=True) if "/events/" in a.get("href", "").lower()][:8]
                status["html_has_event_16"] = "/events/16" in response.text
            events = parse_jsonld(soup, source, response.url)
            parser_used = "jsonld"
            if source.get("adapter") == "eventbrite_search":
                family_terms = re.compile(r"\b(kids?|children|child|family|families|youth|toddler|preschool|storytime|craft|art|science|stem|robot|museum|zoo|aquarium|animal|maker|workshop|play|festival|music|dance|theatre|theater)\b", re.I)
                adult_terms = re.compile(r"\b(speed dating|singles|nightclub|bar crawl|adult only|18\+|21\+)\b", re.I)
                events = [event for event in events if family_terms.search(event.get("title", "") + " " + event.get("description", ""))
                          and not adult_terms.search(event.get("title", "") + " " + event.get("description", ""))]
                parser_used = "eventbrite_jsonld"
            if source.get("adapter") == "510families_calendar":
                events = parse_510_calendar(soup, source, response.url) or events
                parser_used = "510families_calendar"
            elif source.get("adapter") == "retail_event_cards" and not events:
                events = parse_event_cards(soup, source, response.url)
                parser_used = "retail_event_cards"
            if source.get("adapter") in ("gca_events", "bata_events", "seva_events"):
                event_urls = discover_community_event_urls(soup, source, response.url)
                status["detail_links_discovered"] = len(event_urls)
                detail_count = 0
                for event_url in event_urls[:80]:
                    try:
                        detail_response = SESSION.get(event_url, timeout=20)
                        detail_response.raise_for_status()
                        detail_soup = BeautifulSoup(detail_response.text, "html.parser")
                        parsed_detail = parse_community_event_detail(detail_soup, source, event_url)
                        if parsed_detail: detail_count += 1
                        events.extend(parsed_detail)
                    except requests.RequestException:
                        continue
                status["detail_pages_with_events"] = detail_count
                parser_used = "community_event_details"
                if not events: events = parse_community_event_detail(soup, source, response.url)
            if not events:
                events = parse_rss(soup, source, response.url)
                parser_used = "rss"
            if not events:
                events = parse_event_cards(soup, source, response.url)
                parser_used = "html_cards"
            if not events:
                events = parse_heading_event_cards(soup, source, response.url)
                if events: parser_used = "heading_date_cards"
            if not events and source.get("adapter") not in ("gca_events", "bata_events", "seva_events"):
                details = collect_detail_pages(source, soup)
                if details: events, parser_used = details, "detail_pages"
        if source.get("adapter") == "eventbrite_search":
            family_terms = re.compile(r"\b(kids?|children|child|family|families|youth|toddler|preschool|storytime|craft|art|science|stem|robot|museum|zoo|aquarium|animal|maker|workshop|play|festival|music|dance|theatre|theater)\b", re.I)
            adult_terms = re.compile(r"\b(speed dating|singles|nightclub|bar crawl|adult only|18\+|21\+)\b", re.I)
            events = [event for event in events if family_terms.search(event.get("title", "") + " " + event.get("description", ""))
                      and not adult_terms.search(event.get("title", "") + " " + event.get("description", ""))]
            for event in events:
                event["category"] = event.get("category") if event.get("category") != "Other" else "Family"
                event["community"] = "Event platform"

        # Always merge configured, source-verified entries with live results. A live
        # parser returning one event must not suppress other verified events from the
        # same publisher's calendar.
        if events:
            verified = build_manual_fallback_events(source)
            if verified:
                before = len(events)
                events = merge_verified_fallback_events(events, verified)
                status["verified_fallback_events_configured"] = len(verified)
                status["verified_fallback_events_added"] = max(0, len(events) - before)
                status["coverage_mode"] = "automated_plus_verified_fallback"
        status["found"] = len(events)
        status["parser"] = parser_used if events else "none"
        status["status"] = "ok" if events else "zero_events"
        if not events and source.get("adapter") == "510families_events_rss_probe":
            probes = status.get("feed_probes", [])
            primary = probes[0] if probes else {}
            status["http_status"] = primary.get("http_status")
            if primary.get("http_status") in (403, 406, 429):
                status["status"] = "blocked"
                status["error"] = "The official Events Manager RSS route is blocked by the site's access challenge (HTTP 403). The /events/feed/ candidate returned 404; /feed/ is the editorial WordPress feed, not the event calendar. A site-provided public feed or permission change is needed; no access-control workaround is used."
            else:
                status["status"] = "dynamic_content"
                status["error"] = "No verified public event feed was available from the tested official RSS routes."
        elif not events and source.get("adapter") in ("retail_event_cards", "510families_calendar"):
            status["status"] = "dynamic_content"
            status["error"] = "Official page loaded, but no dated event cards were exposed to the collector; requires a verified public feed or page-data adapter."
        if not events and source.get("adapter") == "libnet":
            status["status"] = "dynamic_content"
            status["error"] = "Communico/LibNet calendar shell did not expose event records; a public RSS/iCalendar feed may need to be enabled."
        if not events and source.get("adapter") == "bata_events" and status.get("html_bytes", 99999) < 5000 and status.get("html_links", 1) == 0:
            status["status"] = "dynamic_content"
            status["error"] = "BATA page returned a small JavaScript shell with no event links; no public feed/API was exposed to the collector."
        status["duration_seconds"] = round(time.time() - started, 2)
        if not events:
            fallback = build_manual_fallback_events(source)
            if fallback:
                status["automation_status"] = status["status"]
                status["status"] = "seeded"
                status["found"] = len(fallback)
                status["parser"] = "manual_verified_fallback"
                status["coverage_mode"] = "manual_fallback"
                status["error"] = "Automated extraction did not return events; showing manually verified upcoming entries from the source's official public calendar. This fallback is not a complete live feed and expires after the listed event dates."
                status["duration_seconds"] = round(time.time() - started, 2)
                return fallback, status
        return events, status
    except requests.RequestException as exc:
        status["status"] = "blocked" if status["http_status"] in (403, 405, 406, 429) else "http_error"
        status["error"] = ("Public Eventbrite search pages returned HTTP 405 to automated collection; no access workaround is used. Eventbrite API access requires authentication." if source.get("adapter") == "eventbrite_search" and status["http_status"] == 405 else str(exc)[:300])
    except Exception as exc:
        status["status"] = "parse_error"; status["error"] = str(exc)[:300]
    if not events:
        fallback = build_manual_fallback_events(source)
        if fallback:
            status["automation_status"] = status["status"]
            status["status"] = "seeded"
            status["found"] = len(fallback)
            status["parser"] = "manual_verified_fallback"
            status["coverage_mode"] = "manual_fallback"
            status["error"] = "Automated extraction did not return events; showing manually verified upcoming entries from the source's official public calendar. This fallback is not a complete live feed and expires after the listed event dates."
            status["duration_seconds"] = round(time.time() - started, 2)
            return fallback, status
    status["duration_seconds"] = round(time.time() - started, 2)
    return [], status


ADDRESS_RE = re.compile(
    # Reject time prefixes such as "4 pm" so the venue name/time cannot become an address.
    r"\b(?!\d{1,2}\s*(?:AM|PM)\b)\d{1,6}\s+(?!AM\b|PM\b)"
    r"(?:[A-Za-z][A-Za-z0-9.'#-]*\s+){1,6}"
    r"(?:Street|St\.?|Avenue|Ave\.?|Boulevard|Blvd\.?|Road|Rd\.?|Drive|Dr\.?|"
    r"Way|Lane|Ln\.?|Court|Ct\.?|Circle|Cir\.?|Parkway|Pkwy\.?|Place|Pl\.?|"
    r"Terrace|Ter\.?|Trail|Trl\.?|Highway|Hwy\.?)\b"
    r"(?:[ \t]*,?[ \t]*(?:Suite|Ste\.?|Unit|#)\s*[A-Za-z0-9-]+)?"
    r"(?:[ \t]*,?[ \t]+[A-Za-z][A-Za-z .'-]{1,45},[ \t]*CA(?:[ \t]+\d{5}(?:-\d{4})?)?)?",
    re.I
)

def extract_event_address(event):
    """Extract a street address, preferring venue text and rejecting time/venue-name prefixes."""
    venue = clean(event.get("venue"))
    desc = BeautifulSoup(event.get("description") or "", "html.parser").get_text(" ", strip=True)
    match = ADDRESS_RE.search(venue) if venue else None
    if not match and desc:
        # Description addresses are a fallback; venue text is more authoritative.
        match = ADDRESS_RE.search(desc)
    if not match:
        return ""
    address = clean(match.group(0)).strip(" ,|")
    # Do not turn a time or a named venue into an address.
    if re.match(r"^\d{1,2}\s*(?:AM|PM)\b", address, re.I):
        return ""
    state_zip = re.search(r"\bCA\s+\d{5}(?:-\d{4})?\b", address, re.I)
    if state_zip:
        return address
    city = clean(event.get("city"))
    if city and city.lower() not in ("bay area", "peninsula", "east bay", "south bay", "north bay", "san francisco"):
        return address + ", " + city + ", CA"
    # Only append California when the event itself clearly identifies the state.
    if re.search(r"\b(?:CA|California)\b", venue + " " + desc, re.I):
        return address + ", California, USA"
    return ""

def geocode_events(events):
    """Geocode validated street addresses and cache successful/negative lookups."""
    cache_path = ROOT / "data/geocode_cache.json"
    try:
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    except Exception:
        cache = {}
    pending = {}
    for event in events:
        # Clear previous geocoder results before revalidating the address; preserve source-provided geo.
        if event.get("geocode_precision") == "street address":
            event.pop("lat", None)
            event.pop("lon", None)
        event.pop("address", None)
        if event.get("geocode_precision") != "source coordinates":
            event.pop("geocode_precision", None)
        address = extract_event_address(event)
        if not address:
            continue
        event["address"] = address
        if not event.get("venue"):
            event["venue"] = address
        key = address.lower()
        if key not in cache:
            pending[key] = address
    for key, address in pending.items():
        try:
            response = SESSION.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": address + ", USA", "format": "jsonv2", "limit": 1, "addressdetails": 1},
                timeout=20,
            )
            response.raise_for_status()
            results = response.json()
            if results:
                result = results[0]
                details = result.get("address", {})
                if details.get("country_code") == "us" and details.get("state", "").lower() in ("california", "ca"):
                    lat, lon = float(result["lat"]), float(result["lon"])
                    # Reject implausible coordinates outside the broad Bay Area region.
                    if 36.5 <= lat <= 39.0 and -123.2 <= lon <= -120.8:
                        cache[key] = {"lat": lat, "lon": lon, "display_name": result.get("display_name", "")}
                    else:
                        cache[key] = None
                else:
                    cache[key] = None
            else:
                cache[key] = None
        except (requests.RequestException, ValueError, TypeError, KeyError):
            # Leave transient failures uncached so the next scheduled run can retry.
            continue
        time.sleep(1.1)  # Respect the public Nominatim usage limit.
    for event in events:
        address = event.get("address")
        if address:
            result = cache.get(address.lower())
            if result:
                event["lat"], event["lon"] = result["lat"], result["lon"]
                event["geocode_precision"] = "street address"
            elif event.get("lat") is None or event.get("lon") is None:
                event.pop("lat", None)
                event.pop("lon", None)
    cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False) + "\n")
    return sum(1 for event in events if event.get("geocode_precision") == "street address")


def build_editorial_picks(events, policy):
    """Create a transparent weekly-style shortlist from verified event records."""
    settings = policy.get("weekly_picks", {})
    horizon = int(settings.get("horizon_days", 14))
    limit = int(settings.get("limit", 10))
    target_min, target_max = settings.get("target_age_range", [5, 6])
    weights = settings.get("ranking_weights", {})
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    picks = []
    family_terms = re.compile(r"\b(family|families|kids?|children|child|toddler|preschool|youth|all ages|caregiver)\b", re.I)
    hands_on_terms = re.compile(r"\b(art|craft|maker|science|stem|library|story ?time|museum|nature|outdoor|park|zoo|aquarium|festival|cultural|music|theater|theatre|workshop|play)\b", re.I)
    dropin_terms = re.compile(r"\b(drop.?in|walk.?in|no registration|no reservation|open house|free play)\b", re.I)
    paid_terms = re.compile(r"\b(registration required|advance registration|required ticket|tickets required|pre.?register)\b", re.I)
    for event in events:
        try:
            start = date_parser.parse(str(event.get("start", "")))
            if start.tzinfo is None:
                start = start.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        except (ValueError, TypeError, OverflowError):
            continue
        days = (start.date() - now.date()).days
        if days < 0 or days > horizon:
            continue
        title = str(event.get("title", ""))
        description = BeautifulSoup(event.get("description") or "", "html.parser").get_text(" ", strip=True)
        text_blob = " ".join((title, description, str(event.get("category", "")), str(event.get("community", ""))))
        score, reasons = 0, []
        min_age, max_age = event.get("min_age"), event.get("max_age")
        if min_age is not None or max_age is not None:
            low = min_age if min_age is not None else 0
            high = max_age if max_age is not None else 99
            if low <= target_max and high >= target_min:
                score += int(weights.get("age_match", 4))
                reasons.append("Age range includes 5–6")
        else:
            score += 1
            reasons.append("Age guidance not listed")
        if family_terms.search(text_blob):
            score += int(weights.get("family_or_child_relevance", 3))
            reasons.append("Family/child-focused")
        elif any(term in str(event.get("community", "")).lower() for term in ("library", "museum", "parks", "family", "attraction")):
            score += 2
            reasons.append("Family-friendly venue/source")
        if re.search(r"\bfree\b", str(event.get("price", "")) + " " + description, re.I):
            score += int(weights.get("free_or_low_cost", 3))
            reasons.append("Free")
        else:
            amount = re.search(r"\$\s*(\d+(?:\.\d{1,2})?)", str(event.get("price", "")))
            if amount and float(amount.group(1)) <= 10:
                score += int(weights.get("free_or_low_cost", 3))
                reasons.append("Low cost (listed at $10 or less)")
        if hands_on_terms.search(text_blob):
            score += int(weights.get("arts_science_library_or_outdoors", 2))
            reasons.append("Learning, creativity or outdoor activity")
        if dropin_terms.search(text_blob):
            score += int(weights.get("drop_in_or_walk_in", 2))
            reasons.append("Drop-in friendly")
        if start.weekday() >= 4:
            score += int(weights.get("weekend_occurrence", 2))
            reasons.append("Weekend")
        if event.get("venue") and event.get("city"):
            score += int(weights.get("has_venue_and_city", 1))
            reasons.append("Venue and city listed")
        if paid_terms.search(text_blob):
            score -= int(settings.get("paid_or_registration_required_penalty", 1))
            reasons.append("Registration/ticket requirement noted")
        # A pick must have a source link and some family relevance; this prevents
        # a generic adult listing from winning solely on date or metadata.
        if not event.get("source_url") or not (family_terms.search(text_blob) or
                any(term in str(event.get("community", "")).lower() for term in
                    ("library", "museum", "parks", "family", "attraction", "kids", "temple", "community"))):
            continue
        pick = dict(event)
        pick["editorial_score"] = score
        pick["editorial_reasons"] = reasons[:4]
        picks.append(pick)
    picks.sort(key=lambda item: (-item["editorial_score"], item["start"], item["title"].lower()))
    return picks[:limit]

def is_non_event_record(event):
    """Reject navigation/contact/operating-hours artifacts that parsers can mistake for events."""
    title = clean(event.get("title", ""))
    url = clean(event.get("source_url", ""))
    low = title.lower()
    digits = re.sub(r"\\D", "", title)
    if urlparse(url).scheme.lower() in ("tel", "mailto"):
        return True
    # Telephone numbers and contact labels are never event titles.
    if len(digits) >= 7 and len(digits) >= max(7, len(re.sub(r"\\s", "", title)) * 0.55):
        return True
    if re.search(r"(?i)^\\s*(?:closed|closure|library closed|all libraries closed|holiday closure)\\b", title):
        return True
    if re.search(r"(?i)\\b(?:today's hours|regular hours|open all day|regular park hours)\\b", low):
        return True
    return False

def main():
    cfg = json.loads((ROOT / "data/sources.json").read_text())
    policy_path = ROOT / "data/editorial_policy.json"
    policy = json.loads(policy_path.read_text()) if policy_path.exists() else {}
    all_events, statuses = [], []
    sources = [source for source in cfg["sources"] if source.get("enabled", True)]
    # Keep a modest concurrency limit: finish a broad source list quickly
    # without hammering individual publishers.
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(collect, sources))
    for source, (found, status) in zip(sources, results):
        all_events.extend(found); statuses.append(status)
        print(f'{status["status"]:12} {status["found"]:3} {source["name"]} {status.get("error") or ""}')
    # Human-approved discoveries are stored separately so routine collection
    # cannot overwrite or erase editorial review decisions.
    approved_path = ROOT / "data/approved_events.json"
    try:
        approved_data = json.loads(approved_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        approved_data = {"events": []}
    today_local = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    for approved_event in approved_data.get("events", []):
        try:
            event_start = date_parser.parse(str(approved_event.get("start", "")))
            event_end = date_parser.parse(str(approved_event.get("end"))) if approved_event.get("end") else event_start
            if event_end.date() < today_local:
                continue
            approved_event["verification"] = "human_verified"
            all_events.append(approved_event)
        except (ValueError, TypeError, OverflowError):
            print("Skipping malformed human-approved event:", approved_event.get("title"))
    # Drop false positives such as telephone links and library holiday-hours cards.
    before_filter = len(all_events)
    all_events = [event for event in all_events if not is_non_event_record(event)]
    print(f\"Filtered {before_filter - len(all_events)} non-event/contact records.\")
    unique = {}
    for event in all_events:
        dedupe = "|".join([re.sub(r"\s+", " ", event["title"]).strip().lower(), str(event["start"]), (event.get("source_url") or "").lower()])
        unique.setdefault(dedupe, event)
    events = sorted(unique.values(), key=lambda e: e["start"])
    geocoded_count = geocode_events(events)
    print(f"Geocoded {geocoded_count}/{len(events)} events from venue street addresses.")
    editorial_picks = build_editorial_picks(events, policy)
    total = len(statuses)
    zero = sum(s["status"] == "zero_events" for s in statuses)
    dynamic = sum(s["status"] == "dynamic_content" for s in statuses)
    errors = sum(s["status"] in ("blocked", "http_error", "parse_error") or s.get("automation_status") in ("blocked", "http_error", "parse_error") for s in statuses)
    automated_healthy = sum(s["status"] == "ok" for s in statuses)
    seeded = sum(s["status"] == "seeded" for s in statuses)
    healthy = automated_healthy + seeded
    zero_ratio = (zero + dynamic) / total if total else 1
    health = "healthy" if total and healthy == total and errors == 0 else ("degraded" if total and healthy else "critical")
    no_event_sources = [{"name": s["name"], "url": s["url"], "status": s["status"],
        "found": s["found"], "http_status": s.get("http_status"), "parser": s.get("parser"),
        "error": s.get("error")} for s in statuses if s["found"] == 0]
    editorial_signals = []
    for source_status in statuses:
        for signal in source_status.get("editorial_signals", []):
            editorial_signals.append({"source_name": source_status["name"], **signal})
    output = {"generated_at": datetime.now(timezone.utc).isoformat(), "events": events,
        "editorial_picks": editorial_picks,
        "editorial_signals": editorial_signals,
        "source_status": statuses, "health": {"status": health, "coverage_complete": bool(total and healthy == total), "sources_total": total,
        "sources_with_events": healthy, "sources_automated_with_events": automated_healthy, "sources_seeded_fallback": seeded, "sources_without_events": len(no_event_sources),
        "sources_zero_events": zero, "sources_with_errors": errors, "sources_dynamic": dynamic,
        "coverage_percent": round(100 * healthy / total, 1) if total else 0,
        "zero_event_ratio": round(zero_ratio, 3), "events_total": len(events)},
        "source_coverage_gaps": no_event_sources,
        "notes": "Every enabled source is audited each run. A source is covered only when at least one dated event is extracted; zero results are not fabricated and require source/feed/parser review. Confirm details with organizers."}
    (ROOT / "data/events.json").write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    summary = f"Collection health: {health}; {len(events)} events; {healthy}/{total} sources returned events ({automated_healthy} automated + {seeded} verified fallback); {len(no_event_sources)} sources returned no events; {zero} were empty, {dynamic} need feed/JS support, {errors} errored."
    print(summary)
    if health == "degraded": print(f"::warning::{summary}")
    if health == "critical":
        print(f"::error::{summary}")
        raise SystemExit(1)

if __name__ == "__main__": main()
