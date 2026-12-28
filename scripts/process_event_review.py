#!/usr/bin/env python3
"""Apply a human decision submitted through a GitHub event-review issue."""
import hashlib
import json
import os
import re
from datetime import date, datetime, time
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("America/Los_Angeles")


def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def fields_from_body(body):
    fields = {}
    for line in (body or "").splitlines():
        match = re.match(r"^\s*([A-Za-z][A-Za-z0-9 _()/+-]*):\s*(.*?)\s*$", line)
        if match:
            fields[match.group(1).strip().lower()] = match.group(2).strip().strip(chr(96))
    return fields


def required(fields, key):
    value = fields.get(key, "").strip()
    if not value or value.lower() in ("[required]", "todo", "tbd", "yyyy-mm-dd"):
        raise ValueError(f"Missing required field: {key}")
    return value


def safe_url(value, key):
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{key} must be a complete http(s) URL.")
    return value


def optional_int(fields, key):
    value = fields.get(key, "").strip()
    if not value:
        return None
    result = int(value)
    if result < 0 or result > 99:
        raise ValueError(f"{key} must be between 0 and 99.")
    return result


def main():
    event_path = Path(os.environ["GITHUB_EVENT_PATH"])
    issue_event = json.loads(event_path.read_text(encoding="utf-8"))
    body = issue_event.get("issue", {}).get("body", "")
    issue_number = os.environ.get("ISSUE_NUMBER", "")
    fields = fields_from_body(body)
    candidate_id = required(fields, "candidate id")
    decision = required(fields, "decision").lower()
    if decision not in ("approve", "reject"):
        raise ValueError("Decision must be exactly approve or reject.")

    queue_path = ROOT / "data/discovery_candidates.json"
    queue = read(queue_path, {"candidates": []})
    candidate = next((x for x in queue["candidates"] if x.get("candidate_id") == candidate_id), None)
    if not candidate:
        raise ValueError("Candidate ID was not found in the current review queue.")
    if candidate.get("status") != "needs_review":
        raise ValueError(f"Candidate is already {candidate.get('status')}; refusing to process it twice.")

    if decision == "reject":
        candidate["status"] = "rejected"
        candidate["review_note"] = "Rejected by human reviewer via GitHub issue #" + str(issue_number)
        candidate["reviewed_at"] = datetime.now().astimezone().isoformat()
        candidate["review_issue"] = str(issue_number)
        print("Rejected candidate", candidate_id)
    else:
        title = required(fields, "event title")
        event_day = date.fromisoformat(required(fields, "event date (yyyy-mm-dd)"))
        end_day_raw = fields.get("end date (yyyy-mm-dd)", "").strip()
        end_day = date.fromisoformat(end_day_raw) if end_day_raw else None
        if (end_day or event_day) < datetime.now(TZ).date():
            raise ValueError("This event has already ended. Do not add expired events.")
        if end_day and end_day < event_day:
            raise ValueError("End date cannot be before event date.")
        primary_url = safe_url(required(fields, "primary event url"), "Primary event URL")
        publisher = required(fields, "source publisher")
        region = required(fields, "region").title()
        if region not in ("East Bay", "South Bay", "West Bay", "North Bay", "Peninsula", "San Francisco"):
            raise ValueError("Region must be East Bay, South Bay, West Bay, North Bay, Peninsula or San Francisco.")
        start_time = fields.get("start time (hh:mm, 24h)", "").strip()
        end_time = fields.get("end time (hh:mm, 24h)", "").strip()
        time_known = bool(start_time)
        if start_time:
            parsed_time = time.fromisoformat(start_time)
            start = datetime.combine(event_day, parsed_time, TZ).isoformat()
        else:
            start = datetime.combine(event_day, time.min, TZ).isoformat()
        end = None
        if end_time:
            parsed_end = time.fromisoformat(end_time)
            end = datetime.combine(end_day or event_day, parsed_end, TZ).isoformat()
        elif end_day:
            end = datetime.combine(end_day, time.min, TZ).isoformat()
        registration = fields.get("registration url", "").strip()
        if registration:
            registration = safe_url(registration, "Registration URL")
        city = fields.get("city", "").strip()
        venue = fields.get("venue", "").strip()
        if not city and not venue:
            raise ValueError("Provide at least a venue or city.")
        min_age, max_age = optional_int(fields, "minimum age"), optional_int(fields, "maximum age")
        if min_age is not None and max_age is not None and max_age < min_age:
            raise ValueError("Maximum age cannot be less than minimum age.")
        event_key = "|".join((candidate_id, title.lower(), start, primary_url))
        event_id = hashlib.sha1(event_key.encode()).hexdigest()[:14]
        event = {
            "id": event_id, "title": title, "description": fields.get("description", "").strip(),
            "start": start, "end": end, "time_known": time_known, "venue": venue, "city": city,
            "region": region, "lat": None, "lon": None,
            "category": fields.get("category", "Family").strip() or "Family",
            "min_age": min_age, "max_age": max_age, "price": fields.get("price", "").strip(),
            "community": "Human verified", "source_name": publisher, "source_url": primary_url,
            "registration_url": registration or primary_url, "verification": "human_verified",
            "discovery_candidate_id": candidate_id, "discovery_lead_url": candidate.get("url"),
        }
        approved_path = ROOT / "data/approved_events.json"
        approved = read(approved_path, {"events": []})
        if any(x.get("id") == event_id for x in approved["events"]):
            raise ValueError("This event is already in the approved event store.")
        approved["events"].append(event)
        approved["updated_at"] = datetime.now().astimezone().isoformat()
        approved_path.write_text(json.dumps(approved, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        candidate["status"] = "approved"
        candidate["review_note"] = "Approved after primary event-page verification via GitHub issue #" + str(issue_number)
        candidate["reviewed_at"] = datetime.now().astimezone().isoformat()
        candidate["review_issue"] = str(issue_number)
        candidate["approved_event_id"] = event_id
        print("Approved event", event_id, title)

    queue["updated_at"] = datetime.now().astimezone().isoformat()
    queue_path.write_text(json.dumps(queue, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
