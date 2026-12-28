# TripAssembler

FastAPI app that turns a short trip form into a day-by-day plan. The home page, trip pages, assembly progress, and the 404 page share one header. **+ New Trip** links to `/#plan`, the form on the home page.

## Environment

### `GEO_BLOCK_ENABLED` and `BLOCKED_COUNTRIES`

On Render, visitors from China (`CN`) and India (`IN`) receive `403 Forbidden` with the plain-text body `Access restricted in your region.` The check runs in middleware before redirects, HTML rendering, and GA4 injection. DNS stays on Squarespace; this is an application-level IP country block.

| Variable | Default | Meaning |
|---|---|---|
| `GEO_BLOCK_ENABLED` | `1` | Set to `0` to turn the country block off. |
| `BLOCKED_COUNTRIES` | `CN,IN` | Comma-separated ISO 3166-1 alpha-2 country codes to refuse. |

The visitor IP uses the same header order as the rest of the app: `CF-Connecting-IP`, then `True-Client-IP`, then the first `X-Forwarded-For` hop, then the socket address. A valid `CF-IPCountry` value is used when present; otherwise the country is looked up in the committed DB-IP Country Lite database (`data/dbip-country-lite.mmdb.gz`, about 4 MB gzipped / 8 MB unpacked, memory-mapped at lookup). `/healthz`, loopback and private addresses, and verified Google/Bing crawlers stay allowed. Crawler checks use published IP ranges or reverse DNS, never the `User-Agent` string alone. If the IP cannot be parsed or the database is missing, the request is allowed.

Refresh the monthly database with `python3 scripts/fetch_geo_db.py`. Attribution: IP geolocation by [DB-IP](https://db-ip.com).

### `GA_MEASUREMENT_ID`

GA4 measurement ID, for example `G-XXXXXXXX`.

When it is set to an ID of that form, every HTML page includes the standard gtag.js snippet in `<head>`. When it is unset, or not a `G-` ID, no analytics snippet is added.

Custom events are sent only if `gtag` exists:

- `generate_trip` when the home form is submitted
- `trip_ready` when an assembled trip page finishes loading
- `save_trip`, `share_trip`, and `send_trip` when a traveler saves, shares, or sends a trip

On Render, add `GA_MEASUREMENT_ID` to the service environment. Leave it blank locally to keep pages free of the Google tag.


### `SITE_OWNER_NAME` and `CONTACT_EMAIL`

Shown on `/contact` and in a short “Who’s behind TripAssembler” section on `/about`. When both are unset, those name and email lines are omitted so a placeholder never goes live. The contact page itself stays up, with a note that there is no public inbox yet.

On Render, set them in the service environment if you want a public name or email.

### `SOCIAL_PROOF_MIN`

Minimum distinct travelers before a trip page shows “Saved or shared by N travelers”, and before a trip appears under Most-saved trips. The default is `50`, defined once as `SOCIAL_PROOF_MIN` in `social_proof.py`. Set this variable to override it. The count is real actions only. Nothing is seeded.

Shared links use `utm_source=share` and `utm_medium` of `gmail`, `whatsapp`, `sms`, `messenger`, `pinterest`, `copy`, or `native`. `https://www.tripassembler.com` keeps those parameters so GA4 can read them. `http` and the apex host still redirect to `https://www` in one hop, and the query string comes along. The `rel=canonical` link stays the clean URL.

### `FB_APP_ID`

Facebook app id used only for Messenger on a desktop browser (`facebook.com/dialog/send`). Phones open the Messenger app with `fb-messenger://` and do not need this. When it is unset, Messenger is hidden on desktop and still shown on a phone.

Counts are stored in SQLite on the persistent pages disk (`social_proof.sqlite` under `PAGES_DIR`, or `SOCIAL_PROOF_DB`). The anonymous ID is salted and hashed. Raw IP addresses are not stored. Records are deleted after 400 days.

### `UNSPLASH_ACCESS_KEY`

Unsplash API access key for city and area photos on trip pages. When it is set, the page hotlinks `images.unsplash.com` URLs from the API (the `ixid` is kept), shows “Photo by the photographer on Unsplash” with `utm_source=tripassembler&utm_medium=referral` on both links, and pings the photo’s `download_location` once per photo (recorded in the cache, so page views do not spend the hourly limit). Results are cached in SQLite (`unsplash_cache.sqlite` under `PAGES_DIR`, or `UNSPLASH_CACHE`) for 7 days; a real empty result is cached for 24 hours.

The trip hero prefers the hand-picked city photo in `city_guides.PHOTOS` (also used by the city guides), so a search cannot put Mt Fuji on a Kyoto page. Those are plain `images.unsplash.com/photo-…` hotlinks, shown with or without the key. When the key is set, each pick is looked up once by its Unsplash photo id (`GET /photos/:id`); the `download_location` is cached permanently and pinged once, the same as a search result. Failures are not cached. Unsplash search is used for the hero only when the city has no pick, and for stops only when the stop has coordinates.

A failed API call (non-200, timeout, bad JSON) is not cached. It logs one line, such as `Unsplash search failed (HTTP 403, rate limit remaining 0) …`, never the key, and pauses searches (1 hour after a 401, 15 minutes after a 403/429, 5 minutes otherwise). Each process also logs once whether `UNSPLASH_ACCESS_KEY` is set. A demo Unsplash app allows 50 API requests an hour.

When the key is unset, or the API fails, a trip uses its curated city photo, then a Wikipedia photo that is at least 400 pixels wide, or a sand card with the stop name. No weather is invented. Golden hour is shown only when the trip has a real date and coordinates.

### `TA_ADMIN_SECRET`

Turns on the admin review API for visitor-generated trips. **When it is unset or blank, every `/api/admin/*` route answers 404.** Set it in the Render service environment as a secret; never commit it.

Every request needs `Authorization: Bearer <secret>`. The compare is constant-time and the token is never logged. After 8 wrong tokens from one IP, that IP gets `429` (with `Retry-After`) for 10 minutes, even with the right token. The routes send `Cache-Control: no-store` and `X-Robots-Tag: noindex, nofollow`, sit under `/api/` (disallowed in robots.txt) and are not in the sitemap.

- `GET /api/admin/reviews?scope=attention|all&limit=N` lists visitor-generated trips, newest first (default `attention`, limit 50, at most 500). Curated trips and legacy pages are never listed. `attention` is every private trip plus every public trip the review heuristics flag (`trip_quality` and `trip_scan`, the same rules as `scripts/flag_test_trips.py`, plus test-like, gibberish and unsafe text in what the visitor typed), minus trips already decided. Each item has `slug`, `url`, `tier` (`private`/`public`), `reasons`, `created_at`, `title`, `location`, `from`, `to`, `request`, `inputs`, `stops`, `excerpt` and `decision`. Trips saved before this feature have no stored inputs, so `from`, `to`, `request` and `inputs` are `null` for them.
- `POST /api/admin/reviews/trips/{slug}` with `{"decision": "publish" | "keep_private" | "delete"}`. `publish` makes the trip indexable and puts it in the sitemap and the related, popular and hub lists. `keep_private` keeps (or puts back) `noindex` and keeps it out of those lists. `delete` writes a tombstone and the slug answers `410` from then on, out of the sitemap and every list; the page file stays on the disk. A curated or legacy slug returns `422`, an unknown slug `404`, and a slug listed in `content/private.json` cannot be published (`409`).

Decisions are stored with a UTC timestamp in `.trip-review.json` next to `.trip-quality.json` on the persistent pages disk, so they survive deploys and a decided trip is not queued again. The visitor's form inputs for new trips (From, To, budget, who, must-haves, timing, interests, free-text request) are kept in `.trip-quality.json` only, not in `index.json`.

### `TRIP_JOB_GEOCODE_BUDGET`

A new trip is streamed from the model, so a long answer is no longer cut off at 45 seconds and silently regenerated; a stall of 30 seconds between chunks, or 100 seconds in total, fails the job. After the model answers, photos, coordinates and hotel previews are fetched at the same time. Nominatim allows one lookup a second, so the job waits on it for at most `TRIP_JOB_GEOCODE_BUDGET` seconds (default 4, `none` to wait for every lookup). The page goes up, and the remaining map pins are looked up in the background and written into the same page file.

### `TRIP_RENDER_BUDGET` and `UNSPLASH_HOURLY_LIMIT`

A curated trip page view may spend at most `TRIP_RENDER_BUDGET` seconds (default 3) on uncached Nominatim and Unsplash calls. Past that, they answer from cache only, the page is served, and the skipped lookups finish in a background warm-up so the next view is complete. Blocking lookups run in a worker thread, so a slow page never stalls the rest of the site. A failed Nominatim call is not cached and pauses geocoding for 5 minutes.

Unsplash calls are counted per hour against `UNSPLASH_HOURLY_LIMIT` (default 50, the demo limit; raise it after Production approval) and the `X-Ratelimit-Remaining` header. Stop searches leave 15 calls free for city heroes and download pings. Lookups and pings for hand-picked city photos use that reserve, and if a page view is out of time or out of quota they finish in the background warm-up.

Stops without coordinates are geocoded with OpenStreetMap Nominatim (at most one request a second, cached permanently in `geocode_cache.sqlite` under `PAGES_DIR`, including misses). The map keeps the OpenStreetMap attribution. `GEOCODE_CACHE` overrides that database.

Other variables the app already reads: `OPENAI_API_KEY`, `GOOGLE_MAPS_API_KEY`, `BASE_URL`, `PAGES_DIR`, `INDEX_FILE`, `SITE_OWNER_NAME`, `CONTACT_EMAIL`, `FB_APP_ID`, `GEO_BLOCK_ENABLED`, and `BLOCKED_COUNTRIES`. An optional `SOCIAL_PROOF_SALT` overrides the salt file, and `SOCIAL_PROOF_DB` overrides the database path. Wikipedia image and coordinate caches default to `wiki_image_cache.json` and `coord_cache.json` under `PAGES_DIR`. `WIKI_CACHE` and `COORD_CACHE` override those paths.

## Quality gate for visitor trips

`POST /assemble` classifies every visitor trip as **rejected** (not built or saved; the form keeps what they typed), **private** (saved, `noindex`, out of the sitemap and every list) or **public**. The rules live in `trip_quality.py`. Curated trips are never touched. All variables below are optional.

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_IP_CIDRS` | none | Comma-separated CIDRs (staff). Trips from these addresses are private. |
| `ASSEMBLE_MAX_PER_10_MIN` | `5` | Trip starts per visitor per 10 minutes before a 429. |
| `ASSEMBLE_MAX_PER_HOUR` | `15` | Trip starts per visitor per hour before a 429. |
| `ASSEMBLE_MAX_SAVED_PER_HOUR` | `10` | Saved trips per visitor per hour before a 429. |
| `QUALITY_EXTRA_DENYLIST` | none | Extra comma-separated words to reject, on top of the short built-in list. |
| `GONE_FILE` | `content/gone.json` | Slugs that answer 410 Gone (tests and spam removed after review). |
| `PRIVATE_FILE` | `content/private.json` | Slugs kept `noindex` and out of the sitemap, but still served at 200 for a direct link. Applied on startup so they stay private after a deploy or re-registration. |

Visitor ids are hashed with a key derived from `FORM_TOKEN_SECRET` (or `OPENAI_API_KEY`); raw IPs are never stored or logged. Decisions are stored in `index.json` and in `.trip-quality.json`, both under `PAGES_DIR` on the persistent disk, so a deploy does not wipe them. `INDEX_FILE` overrides the index path. On startup, a leftover `index.json` from the old deploy directory is copied onto the disk if the new file is missing, generated trip HTML that is not in the index is re-registered (retreat-style or otherwise flaggable pages come back private), and slugs in `content/private.json` are marked private. Counters reset on restart.

Review existing trips (read only), then apply a reviewed CSV:

    python3 scripts/flag_test_trips.py > trips-review.csv   # never changes anything
    python3 scripts/review_trips.py reviewed.csv            # dry run
    python3 scripts/review_trips.py reviewed.csv --apply    # writes gone.json / redirects.json / visibility

## Programmatic pages (/best-places, /between)

Pages live in `content/programmatic/{best-places,between}/*.json` and are built at build
time from the topic files in `content/programmatic/topics/*.txt`. The web server never geocodes
or routes; it only reads the committed JSON.

**Daily batch (about 100 topics).** Append topic blocks to a file in
`content/programmatic/topics/` (or add a new `batch-NN-*.txt` file there), then run from the
repo root:

```
env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build.py
```

No code or template changes are needed. The build geocodes new or changed topics with
OpenStreetMap Nominatim (at most 1 request per second, identifying User-Agent, cached),
routes between pages with the OSRM demo server (one request every 1.5 s, cached), drops
places the gate rejects, writes the page JSON plus `content/programmatic/build-report.json`
(pages, gate drops by reason, dropped items), and refreshes `content/page_dates.json`.
Unchanged topics are reused without network calls, and an interrupted run can simply be
started again: everything already fetched is in the cache (`scripts/programmatic/cache/`,
git-ignored; override with `--cache DIR` or `TA_PG_CACHE`). Then run the tests:

```
env -u UNSPLASH_ACCESS_KEY python3 -m unittest discover -s tests
```

Hubs (`/best-places/{country}`, `/best-places/for-{criterion}`, `/between/{country}`), breadcrumbs and the sitemap index are derived from the page data at request time, so new
pages appear in them automatically. Related links are precomputed into
`content/programmatic/related.json`: `build.py` and `build_places.py` rewrite it at the end of
each run, so a batch needs no extra step. If the page data, places, redirects, countries or
trips change some other way, regenerate it from the repo root:

```
env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_related.py
env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_related.py --check   # exits 1 when missing or stale
```

`tests/test_related_precomputed.py` fails when the committed file is missing or stale. The web
server reads the file at startup instead of ranking Related links for every page on the first
request. If the file is missing or stale, it builds the links in a background thread, and pages
show the ranked links without the fill step until that finishes. A new country needs one entry in
`content/programmatic/countries.json` (code, region, neighbours); the build report lists any
page whose country is missing there.

Topic block format (one block per page):

```
== best-places-to-visit-in-calabria      # the query's suggested page key
query: best places to visit in calabria
also: other | supporting | queries
source: autocomplete
tier: deferred
destination: Calabria                    # best-places only
country: Italy
area: Calabria
criteria: general                        # e.g. kids, hiking, month-december, couples+beaches
h1: Best Places to Visit in Calabria
cc: it                                   # ISO country code(s) used to bound the geocoder
region: Calabria                         # optional: geocoder query for the region bounding box
a: Hanoi                                 # between only: start and end
b: Ho Chi Minh City
season: When to go, one sentence.
intro: One or two sentences.
- Place name {optional geocoder query} :: Why it fits, one sentence.
```

Blurbs are AI-drafted from general knowledge: no invented statistics, and no claims that
places or hotels were visited or verified in person.

## Place pages (/places, /places/<slug>)

Built by `scripts/programmatic/build_places.py` after `build.py`, into `content/programmatic/places/`:

    env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_places.py [--limit 600] [--offline]
    python page_dates.py

- Places are the list places, route stops and route endpoints on verified /best-places and /between pages that at least two pages mention. They are merged across pages by OpenStreetMap object, or by the same name within 30 km. They reuse those pages' build-time coordinates, and nothing is geocoded.
- The descriptions are the AI-written "why" lines from the lists and routes that mention the place, each linked to its page. The best time to visit comes from those pages' seasons.
- Nearest airports with scheduled service come from OurAirports (public domain). Road times from those airports and from nearby route towns come from one cached OSRM table request per place. All of this runs at build time and none of it on the web server. No bus data source is used.
- The gate is in `programmatic.place_problems`. A place needs at least 2 live mentions, at least 2 descriptions, a road time from an airport or a town, and at least 2 indexable places within 150 km. A thin place still renders but is noindex. It stays out of the sitemap and the /places hub, and no other page links to it.
- List and route pages link each item to its place page when that page is indexable, and the place page links back to every live page that mentions it. The footer links /places, and the hub links every indexable place.

