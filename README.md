# Bay Area Family Events

A static, mobile-friendly family event finder for the Bay Area. The app supports East Bay, South Bay, West Bay and North Bay filters, list/calendar/map views, age/category filters, and a locally saved itinerary.

## Publish with GitHub Pages

1. In the repository, open **Settings → Pages**.
2. Under **Build and deployment**, select **GitHub Actions** as the source.
3. The `Deploy Bay Area Family Events` workflow deploys the site on every push to `main`.
4. Visit https://ishangajera.github.io/bay-area-family-events/.

## Automatic collection

The collector runs every six hours (UTC) and can also be run manually from **Actions → Collect family events → Run workflow**. It checks 92 enabled sources (93 source records, including one disabled duplicate) with a modest six-worker concurrency limit. It supports JSON-LD, BiblioCommons RSS, LibCal event pages, CivicPlus RSS, iCalendar, GCA/BATA/SEVA event-detail pages, and dated HTML event cards. It does not use RSS publication dates as event dates or invent dates from undated text.

Source coverage includes libraries, museums, parks, city calendars, Indian cultural associations, Hindu/Jain temples and Sikh gurdwaras. Each run writes a per-source audit (`ok`, `seeded`, `zero_events`, `dynamic_content`, `blocked`, `http_error`, or `parse_error`), event counts, HTTP status, parser, timing and error details into `data/events.json`. The `health.coverage_percent` and `source_coverage_gaps` fields explicitly show how many enabled sources returned at least one dated event and list every source that returned none. `dynamic_content` means a page is JavaScript-rendered or needs a public RSS/iCalendar feed; it is not treated as a genuinely empty calendar. The app displays a collection-health panel so empty, blocked and adapter-limited sources are visible. A `degraded` status means collection is running but coverage is incomplete; it is not a site outage. The family-facing app explains this plainly and keeps technical source diagnostics tucked away. A successful workflow means collection completed, not that every source was covered. `seeded` means an explicitly verified event or recurring schedule is temporarily supplied from the publisher's official public page because the automated parser cannot currently collect it. These entries expire after their event dates and are not a substitute for a live feed. Never treat a zero-event source as covered or invent a placeholder event.

## Independent editorial curation

The app uses an independent, source-first editorial approach inspired by what makes local family calendars useful: dated activities, clear venue/time details, family relevance, and a short weekly shortlist. We do not copy another publisher's calendar or reuse its editorial content as event records.

- The editorial policy is maintained in `data/editorial_policy.json`.
- We include the full Bay Area, not just the East Bay, and do not silently exclude paid, ticketed, registered, recurring, cultural or faith-community events. Those details should be shown honestly when publishers provide them.
- Primary event records come from official organizer, library, museum, park, city and community calendars. Editorial articles and social posts are discovery leads only; publication dates are never treated as event dates.
- The collector generates up to 10 weekly family picks from verified event records. Picks use a transparent score that prioritizes ages 5–6, family relevance, free/low-cost activities, hands-on learning, drop-in options, weekend timing, and clear venue details. Missing information is not guessed.
- The picks are a convenience layer, not a substitute for the full event list or source-coverage audit. A source is not considered covered just because it contributed an editorial article or a manually seeded event.

## Discovery engine and daily audit

Each collection run now produces a second, independent discovery audit:

- `scripts/discovery_audit.py` compares the new event feed with the previous collection snapshot and records newly discovered event occurrences.
- `data/discovery_audit.json` contains the event delta, per-source status/count changes, all current coverage gaps, and explicit status for the four discovery channels.
- `data/discovery_candidates.json` is a persistent human-review queue for public editorial/community signals. Candidate status and reviewer notes are preserved between runs.
- Editorial/community posts are never converted directly into events. A reviewer must verify an explicit event date, year, primary organizer page, venue and current status before an event can be added.
- The audit runs after each six-hour collection, so it is more frequent than a once-daily audit. It does not claim to detect every change on the internet; it compares what the configured collectors can currently see.

Channel implementation status is intentionally explicit: official calendars are active; public community/editorial signals are captured when available; public Eventbrite search pages are being trialed for East and South Bay using exposed event metadata only. The official Eventbrite API requires authentication, so the collector does not pretend to have API access or use private endpoints. Platform listings are filtered for child/family relevance and still require the organizer's event page as the source of truth. No login, gated endpoint, bot-protection bypass or invented platform coverage is used.

## Human event review and approval

The discovery audit and candidate queue are maintainer-side diagnostics and are not exposed in the family-facing app. If maintainers choose to review a lead, the optional issue workflow can still be used; it is not part of the normal family browsing experience.

- To approve: keep `Decision: approve`, then fill the actual event title, explicit event date (YYYY-MM-DD), primary event URL, source publisher, region, and at least a venue or city. Add times only when explicitly published; leave them blank when unknown.
- To reject: change the decision to `reject`; no event fields are required.
- The issue workflow validates dates, URLs, region, time and age fields. Invalid submissions remain open and can be corrected by editing the issue.
- Approved records are stored in `data/approved_events.json` and merged into the next collector run. They carry `verification: human_verified` and retain a link to the discovery lead.
- Review decisions are preserved in `data/discovery_candidates.json`; the audit never resets approved or rejected candidates to pending.
- Expired events are not added to the live feed. Unknown times remain unknown; the workflow never invents a time.

The public GitHub Pages app cannot safely write to the repository directly, so the review action is completed through GitHub Issues and a permission-scoped GitHub Actions workflow. No personal access token is embedded in the website.

## Add a source

Add a source object to `data/sources.json` with a public URL, region, and enabled flag, then commit it. Respect each site's terms, robots.txt, rate limits and attribution requirements. Do not bypass logins, paywalls, bot protections, or access controls. Prefer official APIs, RSS/Atom, iCalendar feeds, or documented embeds where available.

The in-app “Add a source” panel saves personal shortcuts in this browser only; it does not silently modify the repository or the scheduled collector.

## Current limitations

- Some websites block automated requests, require JavaScript, or publish calendars in embedded widgets. Those sources remain visible as blocked or `dynamic_content` until a supported public feed or adapter is available. The 510 Families calendar and several municipal, museum and retailer pages currently return HTTP 403 to the scheduled collector; no bot-protection bypass is used. For 510 Families, the event RSS endpoint is blocked and the ordinary WordPress RSS feed contains editorial articles, not calendar entries. BATA and Berkeley's Communico calendar currently need an accessible public feed or browser-rendered event data; the collector does not fabricate events for them.
- The 50 newly added sources are not all confirmed collectors yet; `validation` metadata distinguishes official pages located from candidate URLs.
- The map shows only events with explicit latitude/longitude in source data; it does not guess venue coordinates.
- Itinerary ordering is local to this browser. Route distances, drive-time estimates, shared sync, recurring-event expansion, and cancellation monitoring are planned enhancements.
- Event data can change; confirm with the organizer before traveling.

## Stack

Static HTML/CSS/JavaScript, Leaflet + OpenStreetMap, Python collector, GitHub Actions and GitHub Pages.
