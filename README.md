# Bay Area Family Events

A static, mobile-friendly family event finder for the Bay Area. The app supports East Bay, South Bay, West Bay and North Bay filters, list/calendar/map views, age/category filters, and a locally saved itinerary.

## Publish with GitHub Pages

1. In the repository, open **Settings → Pages**.
2. Under **Build and deployment**, select **GitHub Actions** as the source.
3. The `Deploy Bay Area Family Events` workflow deploys the site on every push to `main`.
4. Visit https://ishangajera.github.io/bay-area-family-events/.

## Automatic collection

The collector runs every six hours (UTC) and can also be run manually from **Actions → Collect family events → Run workflow**. It intentionally publishes only explicit Event JSON-LD records or clearly dated feed entries. It does not guess dates, locations, ages, or event details from ordinary article text.

Initial source candidates are listed in `data/sources.json`. They are marked `validation: pending`: the collector may not find events on sites that use JavaScript calendars, embedded third-party widgets, or non-standard markup. A zero-event run is preferable to publishing fabricated or stale listings. Check the workflow logs and source_status in `data/events.json` when tuning adapters.

## Add a source

Add a source object to `data/sources.json` with a public URL, region, and enabled flag, then commit it. Respect each site's terms, robots.txt, rate limits and attribution requirements. Do not bypass logins, paywalls, bot protections, or access controls. Prefer official APIs, RSS/Atom, iCalendar feeds, or documented embeds where available.

The in-app “Add a source” panel saves personal shortcuts in this browser only; it does not silently modify the repository or the scheduled collector.

## Current limitations

- Initial source adapters are conservative and require validation against each site's live markup.
- The map shows only events with explicit latitude/longitude in source data; it does not guess venue coordinates.
- Itinerary ordering is local to this browser. Route distances, drive-time estimates, shared sync, recurring-event expansion, and cancellation monitoring are planned enhancements.
- Event data can change; confirm with the organizer before traveling.

## Stack

Static HTML/CSS/JavaScript, Leaflet + OpenStreetMap, Python collector, GitHub Actions and GitHub Pages.
