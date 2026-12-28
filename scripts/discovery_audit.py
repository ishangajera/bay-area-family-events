#!/usr/bin/env python3
"""Build a traceable discovery audit and human-review queue from each collection run.

This layer never promotes an article or social post into an event. Only the
collector's dated, source-attributed event records are considered verified.
"""
import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
LOCAL_TZ = __import__("zoneinfo").ZoneInfo("America/Los_Angeles")


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def norm(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def event_key(event):
    title = norm(event.get("title"))
    start = str(event.get("start") or "")
    try:
        from dateutil import parser
        dt = parser.parse(start)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=LOCAL_TZ)
        start = dt.isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    venue = norm(event.get("venue"))
    source_url = str(event.get("source_url") or "")
    raw = "|".join((title, start, venue, source_url))
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def candidate_from_signal(signal):
    url = str(signal.get("url") or signal.get("source_url") or "").strip()
    title = str(signal.get("title") or "").strip()
    summary = str(signal.get("summary") or signal.get("description") or "")
    haystack = (title + " " + summary).lower()
    # Keep likely family-activity leads; suppress unrelated sponsored profiles,
    # school spotlights, medical/service posts and camp roundups.
    relevant = re.search(r"\b(event|events|weekend|things to do|family|families|kids?|children|activity|activities|play|craft|storytime|museum|science|festival|workshop|ticket|snow play|tubing|hike|nature|outing|concert|show)\b", haystack)
    noise = re.search(r"\b(ear piercing|ears? pierced|piercing|school spotlight|spotlight on|sleepaway camp|preschool-5th)\b", haystack)
    if not url or not title or not relevant or noise or urlparse(url).scheme not in ("http", "https"):
        return None
    source_name = str(signal.get("source_name") or signal.get("publisher") or "Unknown publisher")
    candidate_id = hashlib.sha256((url + "|" + title).encode()).hexdigest()[:20]
    return {
        "candidate_id": candidate_id,
        "title": title,
        "url": url,
        "publisher": source_name,
        "published": signal.get("published") or signal.get("published_at"),
        "summary": summary[:700],
        "channel": signal.get("channel") or "editorial_discovery",
        "status": "needs_review",
        "review_note": "Discovery lead only. Verify event date, year, venue, organizer and current availability from the primary event page before adding.",
        "first_seen": datetime.now(timezone.utc).isoformat(),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--previous", default="/tmp/previous-events.json")
    args = parser.parse_args()

    current = read_json(ROOT / "data/events.json", {})
    previous = read_json(Path(args.previous), {})
    old_audit = read_json(ROOT / "data/discovery_audit.json", {})
    old_queue = read_json(ROOT / "data/discovery_candidates.json", {"candidates": []})

    current_events = current.get("events", [])
    previous_keys = {event_key(item) for item in previous.get("events", [])}
    current_by_key = {event_key(item): item for item in current_events}
    new_events = [item for key, item in current_by_key.items() if key not in previous_keys]

    statuses = current.get("source_status", [])
    prior_sources = {item.get("name"): item for item in old_audit.get("sources", [])}
    source_rows = []
    for item in statuses:
        prior = prior_sources.get(item.get("name"), {})
        source_rows.append({
            "name": item.get("name"),
            "url": item.get("url"),
            "region": item.get("region"),
            "status": item.get("status"),
            "automation_status": item.get("automation_status"),
            "found": item.get("found", 0),
            "previous_found": prior.get("found"),
            "event_count_delta": (item.get("found", 0) - prior["found"]) if isinstance(prior.get("found"), int) else None,
            "http_status": item.get("http_status"),
            "parser": item.get("parser"),
            "last_checked": current.get("generated_at"),
            "error": item.get("error"),
        })

    queue_by_id = {item.get("candidate_id"): item for item in old_queue.get("candidates", [])}
    signals = list(current.get("editorial_signals", []))
    for status in statuses:
        signals.extend(status.get("discovery_signals", []))
    newly_seen_candidates = []
    accepted_candidates_this_run = []
    for signal in signals:
        candidate = candidate_from_signal(signal)
        raw_url = str(signal.get("url") or signal.get("source_url") or "").strip()
        raw_title = str(signal.get("title") or "").strip()
        raw_id = hashlib.sha256((raw_url + "|" + raw_title).encode()).hexdigest()[:20] if raw_url and raw_title else None
        if not candidate:
            # If a currently re-published item no longer matches the family-event
            # discovery criteria, remove it from the pending queue without deleting
            # its audit trail.
            if raw_id in queue_by_id and queue_by_id[raw_id].get("status") == "needs_review":
                queue_by_id[raw_id]["status"] = "filtered_out"
                queue_by_id[raw_id]["review_note"] = "Automatically filtered: this post does not look like a dated family-event lead."
            continue
        candidate_id = candidate["candidate_id"]
        accepted_candidates_this_run.append(candidate)
        if candidate_id in queue_by_id:
            # Preserve human review decisions; refresh only the descriptive fields.
            existing = queue_by_id[candidate_id]
            for field in ("title", "url", "publisher", "published", "summary"):
                if candidate.get(field):
                    existing[field] = candidate[field]
            if existing.get("status") == "filtered_out":
                existing["status"] = "needs_review"
                existing["review_note"] = candidate["review_note"]
                newly_seen_candidates.append(existing)
        else:
            queue_by_id[candidate_id] = candidate
            newly_seen_candidates.append(candidate)

    # Retain reviewed items for auditability; cap only the oldest unreviewed backlog.
    candidates = list(queue_by_id.values())
    pending = [x for x in candidates if x.get("status") == "needs_review"]
    reviewed = [x for x in candidates if x.get("status") != "needs_review"]
    candidates = reviewed[-500:] + pending[-1000:]
    candidates.sort(key=lambda x: (x.get("status") != "needs_review", x.get("first_seen", "")))

    platform_sources = [x for x in statuses if x.get("discovery_channel") == "event_platforms"]
    channel_counts = {
        "official_calendars": sum(1 for x in statuses if x.get("discovery_channel") != "event_platforms" and x.get("found", 0) and x.get("status") in ("ok", "seeded")),
        "event_platforms": sum(1 for x in platform_sources if x.get("found", 0) and x.get("status") in ("ok", "seeded")),
        "community_discovery": sum(1 for x in accepted_candidates_this_run if x.get("channel") == "community_discovery"),
        "editorial_discovery": sum(1 for x in accepted_candidates_this_run if x.get("channel") != "community_discovery"),
    }
    gaps = current.get("source_coverage_gaps", [])
    audit = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "collection_generated_at": current.get("generated_at"),
        "summary": {
            "events_total": len(current_events),
            "new_events_since_previous_collection": len(new_events),
            "sources_total": len(statuses),
            "event_platform_sources_configured": len(platform_sources),
            "event_platform_sources_with_events": channel_counts["event_platforms"],
            "sources_with_events": (current.get("health") or {}).get("sources_with_events", 0),
            "sources_without_events": len(gaps),
            "sources_with_errors": (current.get("health") or {}).get("sources_with_errors", 0),
            "new_discovery_candidates": len(newly_seen_candidates),
            "candidates_needing_review": sum(1 for x in candidates if x.get("status") == "needs_review"),
        },
        "discovery_channels": {
            "official_calendars": {"status": "active", "description": "Configured organizer, library, museum, park, city and community calendars; source-by-source results are below."},
            "event_platforms": {"status": ("active" if channel_counts["event_platforms"] else ("blocked" if platform_sources and all(x.get("status") in ("blocked", "http_error") for x in platform_sources) else ("configured_no_events" if platform_sources else "not_configured"))), "description": "Public Eventbrite search pages are trialed for East and South Bay. Listings are accepted only when explicit event metadata is exposed and child/family relevance checks pass; organizer detail pages remain authoritative." if platform_sources else "No public event-platform adapter is configured yet."},
            "community_discovery": {"status": ("active" if channel_counts["community_discovery"] else "not_configured"), "description": "Public community announcements are retained as review leads only when a configured source exposes them."},
            "editorial_discovery": {"status": ("active" if channel_counts["editorial_discovery"] else "not_configured"), "description": "Public editorial RSS/articles are leads only; publication dates are never used as event dates."},
        },
        "channel_counts": channel_counts,
        "new_events": [{"key": event_key(item), "title": item.get("title"), "start": item.get("start"),
                        "source_name": item.get("source_name"), "source_url": item.get("source_url"),
                        "region": item.get("region")} for item in new_events],
        "source_coverage_gaps": gaps,
        "sources": source_rows,
        "notes": [
            "A successful collection is not proof of complete coverage.",
            "New event records are compared with the previous collection snapshot.",
            "Discovery candidates remain unverified until a reviewer confirms the primary event page and explicit event date.",
            "A source with zero events, an access error or a dynamic page remains a visible gap; no placeholder event is created."
        ],
    }
    (ROOT / "data/discovery_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (ROOT / "data/discovery_candidates.json").write_text(json.dumps({"updated_at": audit["generated_at"], "candidates": candidates}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Discovery audit:", json.dumps(audit["summary"], sort_keys=True))
    print("Channel status:", json.dumps({k: v["status"] for k, v in audit["discovery_channels"].items()}, sort_keys=True))


if __name__ == "__main__":
    main()
