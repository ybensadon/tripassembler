# TripAssembler

FastAPI app that turns a short trip form into a day-by-day plan. The home page, trip pages, assembly progress, and the 404 page share one header. **+ New Trip** links to `/#plan`, the form on the home page.

## Environment

### `GA_MEASUREMENT_ID`

GA4 measurement ID, for example `G-XXXXXXXX`.

When it is set to an ID of that form, every HTML page includes the standard gtag.js snippet in `<head>`. When it is unset, or not a `G-` ID, no analytics snippet is added.

Two custom events are sent only if `gtag` exists:

- `generate_trip` when the home form is submitted
- `trip_ready` when an assembled trip page finishes loading

On Render, add `GA_MEASUREMENT_ID` to the service environment. Leave it blank locally to keep pages free of the Google tag.

Other variables the app already reads: `OPENAI_API_KEY`, `GOOGLE_MAPS_API_KEY`, `BASE_URL`, `PAGES_DIR`, and `INDEX_FILE`.
